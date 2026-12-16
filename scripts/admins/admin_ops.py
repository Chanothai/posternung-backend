#!/usr/bin/env python3
"""ประตูของเส้นแอดมินที่ทำมือ — INF-55 (ADR-0031 Amendment 2 · ADR-0015 Amendment 7)

วันนี้มี subcommand เดียว: `revoke` — ถอน `users.is_admin` ของบัญชีเดียว (ไม่ลบ user ·
ไม่แตะ `oauth_identities`) · ฝั่ง "ให้สิทธิ์" คือ `scripts/grant_admin.py` (คนละไฟล์ คนละมาตรฐาน)

    python -m scripts.admins.admin_ops revoke \\
        --user-email <อีเมลบัญชีที่จะถอน> --actor <อีเมลแอดมินผู้สั่ง> \\
        --target dev|sit|production                                  # dry-run (default)

    python -m scripts.admins.admin_ops revoke --commit ... \\
        --audit-log <path> [--plan-hash <จาก dry-run> --backup-ref <pg_dump -Fc>]

🔴 **ไม่บันทึกหรือพิมพ์อีเมลที่ไหนเลย** (audit · stdout · stderr · exception) — ใช้ `user_id`
(ADR-0031 A2-D6 · security-baseline §2) · เงื่อนไขปฏิเสธอยู่ที่ ADR-0031 A2-D4 ที่เดียว
ห้ามเล่าซ้ำที่นี่ · คำสั่ง production ที่ก๊อปได้อยู่ที่ `scripts/admins/README.md`

กฎ gate/target/audit ใช้ของกลางโดย import ไม่ประกาศซ้ำ (A7-D2): production ผ่าน
`production_gate(lane="admin")` ทั้งก้อน · dev/sit ด่านเท่า `order_ops` (A7-D6)
"""

from __future__ import annotations

import argparse
import asyncio
import os
import socket
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ADMINS_DIR = Path(__file__).resolve().parent
REPO_ROOT = ADMINS_DIR.parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts._audit import AuditWriteFailed, append_audit_line  # noqa: E402
from scripts._production_gate import plan_digest  # noqa: E402
from scripts.seed._shared import PrecheckError  # noqa: E402
from scripts.seed.apply_suggestions import _load_env  # noqa: E402
from scripts.seed.manual_entry import SIT_ENV_FILE, TARGETS, assert_target  # noqa: E402

LANE = "admin"
COMMAND = "revoke"


async def _load_admins(session) -> tuple:
    """แอดมินทุกแถว + provider ของแต่ละแถว — เรียงแล้ว เทียบด้วย `==` ได้ (A7-D3)

    อ่านด้วย column select (ไม่ผ่าน identity map) เพื่อไม่ได้ค่าเก่าค้างใน session
    """
    from sqlalchemy import select

    from app.models.user import User
    from scripts._actor import load_oauth_providers

    ids = (
        await session.scalars(
            select(User.id).where(User.is_admin.is_(True)).order_by(User.id)
        )
    ).all()
    rows = []
    for admin_id in ids:
        providers = await load_oauth_providers(session, admin_id)
        rows.append((str(admin_id), tuple(sorted(p.value for p in providers))))
    return tuple(sorted(rows))


def _google_only_admins_after(admins: tuple, subject_id: str) -> int:
    """จำนวนแอดมินที่ providers == {google} พอดี โดยไม่นับ subject (A2-D4 ข้อ 2)"""
    return sum(
        1
        for admin_id, provs in admins
        if admin_id != subject_id and provs == ("google",)
    )


async def _load_state(session, user_email: str) -> dict[str, Any]:
    """อ่านเงียบ ๆ (ไม่พิมพ์อะไร) — ใช้คำนวณ plan-hash ก่อนผ่าน gate

    🔴 ข้อความ error ทุกข้อถูกสร้างหลังผ่าน gate เท่านั้น (production: หลัง TOTP) —
    ไม่ให้การพิมพ์ผิดอีเมลกลายเป็น oracle ถามหาบัญชีก่อนยืนยันตัวตน
    """
    from sqlalchemy import select

    from app.models.user import User
    from app.repositories import user_repository

    found = await user_repository.get_by_email(session, user_email)
    subject_id = found.id if found is not None else None
    subject_is_admin = None
    if subject_id is not None:
        subject_is_admin = await session.scalar(
            select(User.is_admin).where(User.id == subject_id)
        )
    return {
        "subject_id": subject_id,
        "subject_is_admin": subject_is_admin,
        "admins": await _load_admins(session),
    }


def _plan_of(state: dict[str, Any]) -> tuple:
    subject_id = state["subject_id"]
    return (
        LANE,
        COMMAND,
        str(subject_id) if subject_id is not None else None,
        state["subject_is_admin"],
        state["admins"],
    )


async def dispatch(
    session, args: argparse.Namespace, target_label: str, *, now: datetime
) -> int:
    """แกนของสคริปต์ — แยกจาก `run()` ให้เทสฉีด session เข้ามาได้ (ทรง seller_ops)"""
    from sqlalchemy import select, update

    from app.models.user import User
    from scripts import _production_gate
    from scripts._actor import (
        ActorNotAdmin,
        ActorNotFound,
        ActorNotGoogleOnly,
        resolve_admin_actor,
    )

    target = getattr(args, "target", "dev")
    state = await _load_state(session, args.user_email)
    digest = plan_digest(b"", repr(_plan_of(state)))

    image_tag: str | None = None
    if target == "production":
        gate = await _production_gate.production_gate(
            session, args, lane=LANE, plans_digest=digest, now=now
        )
        actor_user_id = gate.actor_user_id
        image_tag = gate.image_tag
    else:
        try:
            actor = await resolve_admin_actor(
                session, args.actor, require_google_only=False
            )
        except ActorNotFound:
            print("ไม่พบบัญชีตามอีเมลที่ระบุใน --actor", file=sys.stderr)
            return 1
        except ActorNotAdmin as exc:
            print(f"{exc} — ปฏิเสธ", file=sys.stderr)
            return 1
        except (
            ActorNotGoogleOnly
        ) as exc:  # pragma: no cover — require_google_only=False
            print(str(exc), file=sys.stderr)
            return 1
        actor_user_id = actor.id

    # ---- ด่านนี้ลงไปคือหลังผ่าน gate: พิมพ์ข้อความปฏิเสธได้ ----
    subject_id = state["subject_id"]
    if subject_id is None:
        print("🔴 ปฏิเสธ: ไม่พบบัญชีตามอีเมลที่ระบุใน --user-email", file=sys.stderr)
        return 1
    if subject_id == actor_user_id:
        print(
            f"🔴 ปฏิเสธ: user {subject_id} คือ --actor เอง — ถอดสิทธิ์ตัวเองไม่ได้ (A2-D4)",
            file=sys.stderr,
        )
        return 1

    admins = state["admins"]
    google_only_after = _google_only_admins_after(admins, str(subject_id))

    print()
    print("=" * 72)
    print(f"ปลายทาง : {target_label}")
    print(f"เส้น : {LANE} / {COMMAND}")
    print(f"subject_user_id : {subject_id}")
    print(f"actor_user_id (attribution ไม่ใช่ authentication) : {actor_user_id}")

    if not state["subject_is_admin"]:
        print(
            "\nไม่มีอะไรเปลี่ยน — บัญชีนี้ไม่ได้เป็นแอดมินอยู่แล้ว ไม่เขียน DB ไม่เขียน audit"
        )
        print("=" * 72)
        return 0

    if google_only_after < 1:
        print(
            "🔴 ปฏิเสธ: ถอนแล้วจะไม่เหลือแอดมินที่เข้าได้ทางเดียวคือ google "
            "(A2-D4 ข้อ 2) — ไม่ได้เขียนอะไร",
            file=sys.stderr,
        )
        print("=" * 72)
        return 1

    print("is_admin : True → False")
    print(
        f"แอดมินที่มีอยู่ : {len(admins)} · google-only ที่เหลือหลังถอน : {google_only_after}"
    )
    print(f"plan-hash : {digest}")

    if not args.commit:
        print("\nDRY-RUN — ไม่ได้เขียนอะไรลง database (ใส่ --commit)")
        print("=" * 72)
        return 0
    print("=" * 72)

    if not args.audit_log:
        print("--commit ต้องระบุ --audit-log", file=sys.stderr)
        return 1
    audit_path = Path(args.audit_log)
    record = {
        "lane": LANE,
        "command": COMMAND,
        "target": target,
        "subject_user_id": str(subject_id),
        "is_admin_before": True,
        "is_admin_after": False,
        "google_only_admins_after": google_only_after,
        "actor_user_id": str(actor_user_id),
        "ran_at": now.isoformat(),
        "hostname": socket.gethostname(),
        "plan_hash": digest,
        "backup_ref": getattr(args, "backup_ref", None),
        "image_tag": image_tag,
    }
    try:
        append_audit_line(audit_path, {"phase": "intent", **record})
    except AuditWriteFailed as exc:
        print(f"เขียน audit ไม่สำเร็จ ({exc}) — ไม่แตะ DB", file=sys.stderr)
        return 1

    try:
        # lock แถวแอดมินทุกแถวเรียง id (กัน deadlock) แล้วตรวจซ้ำใต้ lock
        await session.execute(
            select(User.id)
            .where(User.is_admin.is_(True))
            .order_by(User.id)
            .with_for_update()
        )
        if await _load_admins(session) != admins:
            raise PrecheckError(
                "เซตแอดมิน/provider เปลี่ยนไประหว่างรอบนี้ — รัน dry-run ใหม่"
            )
        result = await session.execute(
            update(User)
            .where(User.id == subject_id, User.is_admin.is_(True))
            .values(is_admin=False)
        )
        if result.rowcount != 1:
            raise PrecheckError(
                "ไม่มีแถวที่ถูกถอนสิทธิ์ (rowcount != 1) — ไม่ได้เขียนอะไร"
            )
        await session.commit()
    except Exception as exc:
        await session.rollback()
        try:
            append_audit_line(
                audit_path, {"phase": "failed", **record, "error": type(exc).__name__}
            )
        except AuditWriteFailed:
            pass
        if isinstance(exc, PrecheckError):
            print(f"🔴 ปฏิเสธ: {exc}", file=sys.stderr)
        else:
            print(f"🔴 ล้มเหลว: {type(exc).__name__}", file=sys.stderr)
        return 1

    try:
        append_audit_line(audit_path, {"phase": "committed", **record})
    except AuditWriteFailed as exc:
        print(
            f"🔴 เขียน DB สำเร็จแล้วแต่เขียน audit 'committed' ไม่สำเร็จ ({exc}) — "
            "มีบรรทัด intent อยู่แล้ว · ห้ามรันซ้ำ (รันซ้ำเป็น no-op และไม่เพิ่ม "
            "'committed') และห้ามเขียนบรรทัด 'committed' ลงไฟล์เอง · ขั้นตอนบันทึกเหตุการณ์: "
            "scripts/admins/README.md หัวข้อ \"ถ้าขึ้น 'เขียน DB สำเร็จแล้ว…'\"",
            file=sys.stderr,
        )
        return 1
    print(f"\nสำเร็จ: ถอนสิทธิ์แอดมิน user {subject_id}")
    return 0


async def run(args: argparse.Namespace, target_label: str, *, now: datetime) -> int:
    from app.core.database import async_session_maker

    async with async_session_maker() as session:
        return await dispatch(session, args, target_label, now=now)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="admin_ops.py",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    subparsers = parser.add_subparsers(dest="command", required=True)
    sp = subparsers.add_parser(COMMAND, help="ถอน is_admin ของบัญชีเดียว")
    sp.add_argument("--user-email", required=True, metavar="<อีเมลบัญชีที่จะถอน>")
    sp.add_argument("--actor", required=True, metavar="<อีเมลแอดมินผู้สั่ง>")
    sp.add_argument(
        "--target",
        choices=TARGETS,
        default="dev",
        help=f"ปลายทาง — sit ต้องรันในคอนเทนเนอร์ sit และตรงกับ {SIT_ENV_FILE} · "
        "production ผ่าน production_gate ทั้งก้อน",
    )
    sp.add_argument("--commit", action="store_true", help="ไม่ใส่ = dry-run")
    sp.add_argument("--audit-log", metavar="<path>")
    sp.add_argument("--plan-hash", metavar="<sha256 จาก dry-run>")
    sp.add_argument("--backup-ref", metavar="<pg_dump -Fc>")
    return parser


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()

    if args.commit and not args.audit_log:
        parser.error("--commit ต้องระบุ --audit-log ด้วย")

    now = datetime.now(timezone.utc)

    try:
        _load_env(args.target)
    except PrecheckError as exc:
        print(f"precheck ไม่ผ่าน: {exc}", file=sys.stderr)
        return 1
    database_url = os.environ.get("DATABASE_URL", "")
    if not database_url:
        print("ไม่พบ DATABASE_URL", file=sys.stderr)
        return 1

    try:
        target_label = assert_target(database_url, args.target)
    except PrecheckError as exc:
        print(f"precheck ไม่ผ่าน: {exc}", file=sys.stderr)
        return 1

    from asyncpg.exceptions import PostgresError
    from sqlalchemy.exc import SQLAlchemyError

    try:
        return asyncio.run(run(args, target_label, now=now))
    except PrecheckError as exc:
        print(f"precheck ไม่ผ่าน: {exc}", file=sys.stderr)
        return 1
    except OSError as exc:
        print(f"ต่อ database ไม่ได้ (target={args.target}): {exc}", file=sys.stderr)
        return 1
    except (PostgresError, SQLAlchemyError) as exc:
        print(
            f"ต่อ database ไม่ได้ (target={args.target}): {type(exc).__name__}",
            file=sys.stderr,
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
