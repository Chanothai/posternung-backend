#!/usr/bin/env python3
"""ประตูของเส้นผู้ขายที่แอดมินทำมือ — INF-47 (ADR-0015 Amendment 6)

วันนี้มี subcommand เดียว: `repoint-house` — ผูกแถว `HOUSE_SELLER_ID` ใน `seller_profiles`
เข้ากับบัญชีของผู้ขายจริง + ตั้งชื่อร้าน (`listing` ไม่ต้องย้าย: `posters.seller_id` คงที่)

    python -m scripts.sellers.seller_ops repoint-house \\
        --user-email <อีเมลผู้ขาย> --display-name "<ชื่อร้าน>" \\
        --actor <อีเมลแอดมิน> --target dev|sit|production            # dry-run (default)

    python -m scripts.sellers.seller_ops repoint-house --commit ... \\
        --audit-log <path> [--plan-hash <จาก dry-run> --backup-ref <pg_dump -Fc>]

ไม่มี default ของ `--display-name` (ชื่อแพลตฟอร์มไม่ใช่ชื่อร้านผู้ขาย) · ค่าจริงของอีเมล/ชื่อร้าน
ไม่อยู่ใน repo — พิมพ์ตอนรันเท่านั้น

🔴 **ไม่บันทึกหรือพิมพ์อีเมลผู้ขายที่ไหนเลย** (audit · stdout · stderr · exception) — ใช้
`user_id` (ADR-0015 A6-D8 · security-baseline §2)

กฎ gate/target/audit ใช้ของกลางโดย import ไม่ประกาศซ้ำ (A6-D3): production ผ่าน
`production_gate(lane="seller")` ทั้งก้อน · dev/sit ด่านเท่า `order_ops` (A6-D6)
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

SELLERS_DIR = Path(__file__).resolve().parent
REPO_ROOT = SELLERS_DIR.parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts._audit import AuditWriteFailed, append_audit_line  # noqa: E402
from scripts._production_gate import plan_digest  # noqa: E402
from scripts.seed._shared import PrecheckError  # noqa: E402
from scripts.seed.apply_suggestions import _load_env  # noqa: E402
from scripts.seed.manual_entry import SIT_ENV_FILE, TARGETS, assert_target  # noqa: E402

LANE = "seller"
COMMAND = "repoint-house"
DISPLAY_NAME_MAX = 80  # ตรงกับ SellerProfile.display_name String(80)


def normalize_display_name(raw: str | None) -> str:
    """strip แล้วปฏิเสธว่าง/เกิน 80 — ไม่มี default (AC-4)"""
    name = (raw or "").strip()
    if not name:
        raise PrecheckError("--display-name ต้องไม่ว่าง (ไม่มีค่า default)")
    if len(name) > DISPLAY_NAME_MAX:
        raise PrecheckError(
            f"--display-name ยาว {len(name)} ตัวอักษร เกิน {DISPLAY_NAME_MAX}"
        )
    return name


async def _load_state(session, user_email: str) -> dict[str, Any]:
    """อ่านเงียบ ๆ (ไม่พิมพ์อะไร) — ใช้คำนวณ plan-hash ก่อนผ่าน gate

    🔴 ข้อความ error ทุกข้อถูกสร้างหลังผ่าน gate เท่านั้น (production: หลัง TOTP) —
    ไม่ให้การพิมพ์ผิดอีเมลกลายเป็น oracle ถามหาบัญชีก่อนยืนยันตัวตน
    """
    from sqlalchemy import select

    from app.models.seller import HOUSE_SELLER_ID, SellerProfile
    from app.repositories import user_repository
    from scripts._actor import load_oauth_providers

    house = (
        await session.execute(
            select(
                SellerProfile.user_id,
                SellerProfile.display_name,
                SellerProfile.is_house_account,
            ).where(SellerProfile.id == HOUSE_SELLER_ID)
        )
    ).one_or_none()
    target = await user_repository.get_by_email(session, user_email)
    providers: set = set()
    other_profile = False
    if target is not None:
        providers = await load_oauth_providers(session, target.id)
        other_profile = (
            await session.scalar(
                select(SellerProfile.id).where(
                    SellerProfile.user_id == target.id,
                    SellerProfile.id != HOUSE_SELLER_ID,
                )
            )
            is not None
        )
    return {
        "house": house,
        "target": target,
        "providers": providers,
        "other_profile": other_profile,
    }


def _problems(state: dict[str, Any]) -> list[str]:
    """รายงานทุกข้อที่ผิดครั้งเดียว — ไม่มีอีเมลในข้อความ (A6-D8)"""
    from app.models.enums import OAuthProvider
    from app.models.seller import HOUSE_USER_ID

    problems: list[str] = []
    house = state["house"]
    if house is None:
        problems.append("ไม่พบแถว HOUSE_SELLER_ID ใน seller_profiles")
    elif not house.is_house_account:
        problems.append("แถว HOUSE_SELLER_ID ไม่ใช่ is_house_account — ปฏิเสธ")
    target = state["target"]
    if target is None:
        problems.append("ไม่พบบัญชีตามอีเมลที่ระบุใน --user-email")
        return problems
    if target.id == HOUSE_USER_ID:
        problems.append(f"user {target.id} คือ HOUSE_USER_ID (user สังเคราะห์)")
    if target.is_admin:
        problems.append(
            f"user {target.id} เป็นแอดมิน — สิทธิ์กับตัวตนคนละเรื่อง (A6-D5)"
        )
    if not target.is_verified:
        problems.append(f"user {target.id} ยังไม่ is_verified")
    if OAuthProvider.google not in state["providers"]:
        problems.append(f"user {target.id} ไม่มี sign-in provider google")
    if state["other_profile"]:
        problems.append(
            f"user {target.id} ถือ seller_profiles แถวอื่นอยู่แล้ว (uq_seller_profiles_user_id)"
        )
    return problems


def _plan_of(state: dict[str, Any], display_name: str) -> tuple:
    from app.models.seller import HOUSE_SELLER_ID

    house, target = state["house"], state["target"]
    return (
        str(HOUSE_SELLER_ID),
        str(house.user_id) if house is not None else None,
        str(target.id) if target is not None else None,
        house.display_name if house is not None else None,
        display_name,
    )


async def dispatch(
    session, args: argparse.Namespace, target_label: str, *, now: datetime
) -> int:
    """แกนของสคริปต์ — แยกจาก `run()` ให้เทสฉีด session เข้ามาได้ (ทรง order_ops)"""
    from sqlalchemy import select, update
    from sqlalchemy.exc import IntegrityError

    from app.models.seller import HOUSE_SELLER_ID, SellerProfile
    from scripts import _production_gate
    from scripts._actor import (
        ActorNotAdmin,
        ActorNotFound,
        ActorNotGoogleOnly,
        resolve_admin_actor,
    )

    target = getattr(args, "target", "dev")
    try:
        display_name = normalize_display_name(args.display_name)
    except PrecheckError as exc:
        print(f"🔴 ปฏิเสธ: {exc}", file=sys.stderr)
        return 1

    state = await _load_state(session, args.user_email)
    plan = _plan_of(state, display_name)
    digest = plan_digest(b"", repr(plan))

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

    problems = _problems(state)
    if problems:
        for p in problems:
            print(f"🔴 ปฏิเสธ: {p}", file=sys.stderr)
        return 1

    house = state["house"]
    new_user_id = state["target"].id
    print()
    print("=" * 72)
    print(f"ปลายทาง : {target_label}")
    print(f"เส้น : {LANE} / {COMMAND}")
    print(f"seller_id : {HOUSE_SELLER_ID}")
    print(f"user_id : {house.user_id} → {new_user_id}")
    print(f"display_name : {house.display_name!r} → {display_name!r}")
    print(f"actor_user_id (attribution ไม่ใช่ authentication) : {actor_user_id}")
    print(f"plan-hash : {digest}")

    if house.user_id == new_user_id and house.display_name == display_name:
        print("\nไม่มีอะไรเปลี่ยน — ไม่เขียน DB ไม่เขียน audit")
        print("=" * 72)
        return 0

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
        "seller_id": str(HOUSE_SELLER_ID),
        "user_id_before": str(house.user_id),
        "user_id_after": str(new_user_id),
        "display_name_before": house.display_name,
        "display_name_after": display_name,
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
        locked = (
            await session.execute(
                select(SellerProfile.user_id, SellerProfile.display_name)
                .where(SellerProfile.id == HOUSE_SELLER_ID)
                .with_for_update()
            )
        ).one()
        if (locked.user_id, locked.display_name) != (house.user_id, house.display_name):
            raise PrecheckError(
                "แถว house seller เปลี่ยนไประหว่างรอบนี้ — รัน dry-run ใหม่"
            )
        # คำสั่ง UPDATE เดียวเขียนสองคอลัมน์ + commit ครั้งเดียว (AC-4)
        await session.execute(
            update(SellerProfile)
            .where(SellerProfile.id == HOUSE_SELLER_ID)
            .values(user_id=new_user_id, display_name=display_name)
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
        if isinstance(exc, IntegrityError):
            print(
                "🔴 ล้มเหลว: ชนข้อจำกัดของฐานข้อมูล (user นี้อาจถือ seller profile อื่น"
                "อยู่แล้ว) — ไม่ได้เขียนอะไร",
                file=sys.stderr,
            )
        elif isinstance(exc, PrecheckError):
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
            "scripts/sellers/README.md หัวข้อ \"ถ้าขึ้น 'เขียน DB สำเร็จแล้ว…'\"",
            file=sys.stderr,
        )
        return 1
    print(f"\nสำเร็จ: repoint seller {HOUSE_SELLER_ID} → user {new_user_id}")
    return 0


async def run(args: argparse.Namespace, target_label: str, *, now: datetime) -> int:
    from app.core.database import async_session_maker

    async with async_session_maker() as session:
        return await dispatch(session, args, target_label, now=now)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="seller_ops.py",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    subparsers = parser.add_subparsers(dest="command", required=True)
    sp = subparsers.add_parser(
        COMMAND, help="ผูก HOUSE_SELLER_ID เข้ากับบัญชีผู้ขาย + ชื่อร้าน"
    )
    sp.add_argument("--user-email", required=True, metavar="<อีเมลผู้ขาย>")
    sp.add_argument("--display-name", required=True, metavar="<ชื่อร้าน>")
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
    try:
        args.display_name = normalize_display_name(args.display_name)
    except PrecheckError as exc:
        parser.error(str(exc))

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
