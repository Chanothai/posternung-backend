#!/usr/bin/env python3
"""ประตูของเส้นตั้งค่า `platform_settings` ที่เจ้าของทำมือ — INF-46 (ADR-0015 Amendment 11)

วันนี้เปิดคีย์เดียว: `bank_transfer` (บัญชีรับโอน) · สอง subcommand:

    python -m scripts.platform_settings.platform_settings_ops set-bank-transfer \\
        --actor <อีเมลแอดมิน> --target dev|sit|production            # dry-run (default)

    python -m scripts.platform_settings.platform_settings_ops set-bank-transfer --commit ... \\
        --audit-log <path> [--plan-hash <จาก dry-run> --backup-ref <pg_dump -Fc>]

    python -m scripts.platform_settings.platform_settings_ops clear-bank-transfer ...   # ล้างเป็นค่าว่าง

🔴 **ค่าเข้าทาง prompt บน TTY เท่านั้น** (A11-D3) — ไม่มี option รับค่า ไม่อ่าน env ไม่อ่าน stdin ที่ไม่ใช่ TTY
ไม่อ่านไฟล์ · เลขบัญชีและ PromptPay พิมพ์แบบไม่สะท้อนจอ · stdout/stderr/audit แสดงเลขเป็น mask เท่านั้น
(`app/core/bank_transfer.mask_digits`) · ตัวตรวจรูปของค่าคือ `app/core/bank_transfer.py` ตัวเดียวกับเส้นอ่าน

กฎ gate/target/audit ใช้ของกลางโดย import ไม่ประกาศซ้ำ (A11-D2): production ผ่าน
`production_gate(lane="bank_transfer")` ทั้งก้อน · dev/sit ด่านเท่า `order_ops` (A11-D8) ·
คำสั่ง production ที่ก๊อปได้อยู่ที่ `scripts/platform_settings/README.md`
"""

from __future__ import annotations

import argparse
import asyncio
import getpass
import hashlib
import hmac
import os
import socket
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Protocol

PLATFORM_SETTINGS_DIR = Path(__file__).resolve().parent
REPO_ROOT = PLATFORM_SETTINGS_DIR.parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts import _totp  # noqa: E402
from scripts._audit import AuditWriteFailed, append_audit_line  # noqa: E402
from scripts._production_gate import plan_digest  # noqa: E402
from scripts.seed._shared import PrecheckError  # noqa: E402
from scripts.seed.apply_suggestions import _load_env  # noqa: E402
from scripts.seed.manual_entry import SIT_ENV_FILE, TARGETS, assert_target  # noqa: E402

LANE = "bank_transfer"
COMMAND_SET = "set-bank-transfer"
COMMAND_CLEAR = "clear-bank-transfer"

# ป้ายแยกวัตถุประสงค์ของกุญแจลายนิ้วมือ (A11-D5) — ห้ามใช้ secret ของ TOTP ตรง ๆ และห้ามพิมพ์กุญแจ
FINGERPRINT_LABEL = b"posternung/platform-settings/bank-transfer/fingerprint/v1"
# dev/sit: กุญแจคงที่ — ค่าบน target นั้นเป็นค่าปลอมโดยกติกา A11-D9 ไม่ใช่ความลับ
_DEV_SIT_KEY_SEED = b"dev-sit-fixed-seed-not-a-secret"


class Prompter(Protocol):
    def ask_text(self, label: str) -> str: ...

    def ask_hidden(self, label: str) -> str: ...


class TtyPrompter:
    """ถามค่าจาก TTY จริงเท่านั้น (A11-D3) — สร้างไม่ได้ถ้า stdin ไม่ใช่ TTY ทุก target"""

    def __init__(self) -> None:
        if not sys.stdin.isatty():
            raise PrecheckError(
                "ต้องมี TTY เพื่อพิมพ์ค่าบัญชี — ไม่รับค่าผ่าน argv/env/stdin-pipe/ไฟล์ "
                "(ADR-0015 A11-D3) · ใช้ `docker exec -it`"
            )

    def ask_text(self, label: str) -> str:
        try:
            return input(f"{label}: ")
        except EOFError:
            raise PrecheckError("ไม่ได้รับค่า (stdin ปิด)") from None

    def ask_hidden(self, label: str) -> str:
        try:
            return getpass.getpass(f"{label} (ไม่แสดงบนจอ): ")
        except EOFError:
            raise PrecheckError("ไม่ได้รับค่า (stdin ปิด)") from None


def derive_fingerprint_key(target: str) -> bytes:
    """กุญแจ HMAC ของลายนิ้วมือ (A11-D5)

    production: derive จากไฟล์ที่ `OPS_TOTP_SECRET_PATH` ด้วยป้ายแยกวัตถุประสงค์ — **อ่านไม่ได้ = ปฏิเสธ**
    (ไม่ตกไปใช้กุญแจคงที่) · dev/sit: กุญแจคงที่ · ข้อความ error ไม่มีเนื้อไฟล์
    """
    if target != "production":
        return hmac.new(_DEV_SIT_KEY_SEED, FINGERPRINT_LABEL, hashlib.sha256).digest()
    path_raw = os.environ.get("OPS_TOTP_SECRET_PATH", "")
    if not path_raw:
        raise PrecheckError(
            "OPS_TOTP_SECRET_PATH ไม่ได้ตั้งในสภาพแวดล้อมนี้ — สร้างลายนิ้วมือของแผนไม่ได้"
        )
    secret = _totp.read_secret(Path(path_raw))
    if not secret:
        raise PrecheckError("ไฟล์ secret ของ TOTP ว่าง — สร้างลายนิ้วมือของแผนไม่ได้")
    return hmac.new(secret.encode("utf-8"), FINGERPRINT_LABEL, hashlib.sha256).digest()


def fingerprint(key: bytes, raw: str) -> str:
    """HMAC-SHA256 ของค่าที่เก็บ (canonical) — เลขที่เดาได้ครบในเวลาสั้นจึงห้ามใช้ hash ธรรมดา"""
    return hmac.new(key, raw.encode("utf-8"), hashlib.sha256).hexdigest()


def collect_input(prompter: Prompter) -> dict[str, str]:
    """พิมพ์ค่าสี่ช่อง — ชื่อสะท้อนจอ · เลขไม่สะท้อน (A11-D3)"""
    return {
        "bank_name": prompter.ask_text("ชื่อธนาคาร"),
        "account_name": prompter.ask_text("ชื่อบัญชี"),
        "account_no": prompter.ask_hidden("เลขบัญชี"),
        "promptpay_id": prompter.ask_hidden(
            "PromptPay (เลข 15 หลัก หรือเบอร์ 10 หลักขึ้นต้น 0 · เว้นว่าง = ไม่ใช้)"
        ),
    }


def policy_problems(target: str, value: Any) -> list[str]:
    """ค่าปลอม/ค่าจริงตาม target (ADR-0035 A11-D9) — dev/sit รับเฉพาะเลขตัวเดียวซ้ำ · production ปฏิเสธเลขแบบนั้น"""
    from app.core.bank_transfer import is_repeated_digit

    numbers = {"account_no": value.account_no}
    if value.promptpay_id is not None:
        numbers["promptpay_id"] = value.promptpay_id
    problems: list[str] = []
    for name, digits in numbers.items():
        fake = is_repeated_digit(digits)
        if target == "production" and fake:
            problems.append(
                f"{name}: เลขตัวเดียวซ้ำคือค่าปลอม — production ปฏิเสธ (ADR-0035 A11-D9)"
            )
        elif target != "production" and not fake:
            problems.append(
                f"{name}: dev/sit รับเฉพาะเลขตัวเดียวซ้ำ (ค่าปลอม) — ห้ามใส่เลขจริงลงฐานที่ทิ้งได้ "
                "(ADR-0035 A11-D9)"
            )
    return problems


def _side(reading: Any) -> dict[str, Any]:
    """สถานะของค่าสำหรับ audit — 4 หลักท้าย + จำนวนหลัก + ชื่อธนาคาร · ไม่มีชื่อบัญชี (A11-D4)"""
    value = reading.value
    if value is None:
        return {"state": reading.state.value}
    return {
        "state": reading.state.value,
        "bank_name": value.bank_name,
        "account_no_last4": value.account_no[-4:],
        "account_no_digits": len(value.account_no),
        "promptpay_last4": value.promptpay_id[-4:] if value.promptpay_id else None,
        "promptpay_digits": len(value.promptpay_id) if value.promptpay_id else None,
    }


def _print_side(title: str, reading: Any) -> None:
    from app.core.bank_transfer import BankTransferState, mask_digits

    if reading.state is BankTransferState.UNSET:
        print(f"{title} : (ยังไม่ตั้ง)")
    elif reading.value is None:
        print(f"{title} : ใช้ไม่ได้ (รูปของค่าเสีย — จะถูกทับ)")
    else:
        v = reading.value
        print(
            f"{title} : {v.bank_name} · เลขบัญชี {mask_digits(v.account_no)} · "
            f"PromptPay {mask_digits(v.promptpay_id)}"
        )


async def dispatch(
    session,
    args: argparse.Namespace,
    target_label: str,
    *,
    now: datetime,
    prompter: Prompter | None = None,
) -> int:
    """แกนของสคริปต์ — แยกจาก `run()` ให้เทสฉีด session และ prompter เข้ามาได้ (ทรง seller_ops)"""
    from app.core.bank_transfer import (
        BankTransferInvalid,
        BankTransferReading,
        BankTransferState,
        normalize_bank_transfer,
    )
    from app.core.exceptions import PlatformSettingMissing
    from app.repositories import platform_setting_repository
    from app.services import order_service
    from scripts import _production_gate
    from scripts._actor import (
        ActorNotAdmin,
        ActorNotFound,
        ActorNotGoogleOnly,
        resolve_admin_actor,
    )

    target = getattr(args, "target", "dev")
    command = args.command

    new_value = None
    if command == COMMAND_SET:
        asker = prompter if prompter is not None else TtyPrompter()
        typed = collect_input(asker)
        try:
            new_value = normalize_bank_transfer(**typed)
            problems = policy_problems(target, new_value)
            if problems:
                raise BankTransferInvalid(problems)
        except BankTransferInvalid as exc:
            # ข้อความมีแต่ชื่อฟิลด์กับกติกา ไม่มีค่าที่พิมพ์ (app/core/bank_transfer.py)
            for problem in exc.problems:
                print(f"🔴 ปฏิเสธ: {problem}", file=sys.stderr)
            return 1
        new_raw = new_value.to_stored()
        new_reading = BankTransferReading(BankTransferState.VALID, new_value)
    else:
        new_raw = ""
        new_reading = BankTransferReading(BankTransferState.UNSET, None)

    key = derive_fingerprint_key(target)
    try:
        row = await platform_setting_repository.get_bank_transfer_row(session)
    except PlatformSettingMissing:
        print(
            "🔴 ไม่พบแถวบัญชีรับโอนใน platform_settings — รัน `alembic upgrade head` ก่อน",
            file=sys.stderr,
        )
        return 1
    seeing = await order_service.count_orders_showing_payment_destination(
        session, at=now
    )
    # 🔴 พิมพ์จำนวนและเวลาที่นับ **ก่อนเข้า gate** ทั้ง dry-run และ commit — plan-hash ผูกจำนวนนี้ (มติ ADR)
    # ถ้า hash ไม่ตรงผู้รันเทียบสองบรรทัดนี้ของสองรอบได้ว่า "พิมพ์ผิด" หรือ "จำนวนขยับ" (ไม่พิมพ์เลขเต็ม/ลายนิ้วมือ)
    print(f"ออร์เดอร์ที่กำลังเห็นบัญชี ณ {now.isoformat()} : {seeing}")
    # ลายนิ้วมือ (HMAC) ของค่าเดิมและค่าใหม่ + นาฬิกาของแถว + จำนวนออร์เดอร์ที่เห็นบัญชี (A11-D5)
    plan = (
        LANE,
        command,
        fingerprint(key, row.raw),
        fingerprint(key, new_raw),
        row.updated_at.isoformat(),
        seeing,
    )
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

    print()
    print("=" * 72)
    print(f"ปลายทาง : {target_label}")
    print(f"เส้น : {LANE} / {command}")
    _print_side("ค่าเดิม", row.reading)
    _print_side("ค่าใหม่", new_reading)
    old_name = row.reading.value.account_name if row.reading.value else None
    new_name = new_value.account_name if new_value else None
    account_name_changed = old_name != new_name
    print(f"ชื่อบัญชี : {'เปลี่ยน' if account_name_changed else 'ไม่เปลี่ยน'}")
    print(f"actor_user_id (attribution ไม่ใช่ authentication) : {actor_user_id}")
    print(f"plan-hash : {digest}")

    if row.raw == new_raw:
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
        "command": command,
        "target": target,
        "before": _side(row.reading),
        "after": _side(new_reading),
        "account_name_changed": account_name_changed,
        "orders_showing_destination": seeing,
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

    commit_started = False
    try:
        locked = await platform_setting_repository.get_bank_transfer_row(
            session, for_update=True
        )
        if (locked.raw, locked.updated_at) != (row.raw, row.updated_at):
            raise PrecheckError(
                "แถวบัญชีรับโอนเปลี่ยนไประหว่างรอบนี้ — รัน dry-run ใหม่"
            )
        await platform_setting_repository.set_bank_transfer_raw(
            session, new_raw, updated_by=actor_user_id
        )
        commit_started = (
            True  # จากบรรทัดนี้ error อาจเกิดหลัง DB commit แล้ว — สถานะ DB ไม่ทราบ
        )
        await session.commit()
    except Exception as exc:
        # 🔴 พิมพ์ได้แค่ชื่อชนิด — ข้อความของ driver ฝัง "Failing row contains (...)" ซึ่งมีเลขเต็ม
        # (`hide_parameters` ไม่แตะ `str(exc.orig)` — project-gotchas §6)
        # rollback ล้มซ้ำต้องไม่ลาก traceback ที่ chain ข้อความเดิม (มีเลขเต็ม) ออกไป
        try:
            await session.rollback()
        except Exception:  # noqa: BLE001
            pass
        # 🔴 error ก่อนเรียก commit = ไม่ได้เขียนแน่ (`failed`) · error จากตัว commit = ไม่ทราบ
        # (`commit_unknown`) — อาจ commit สำเร็จแล้วแต่การเชื่อมต่อหลุดก่อนตอบ จะบอกว่า "ล้มเหลว" เฉย ๆ ไม่ได้
        phase = "commit_unknown" if commit_started else "failed"
        try:
            append_audit_line(
                audit_path, {"phase": phase, **record, "error": type(exc).__name__}
            )
        except AuditWriteFailed:
            pass
        if isinstance(exc, PrecheckError):
            print(f"🔴 ปฏิเสธ: {exc}", file=sys.stderr)
        elif commit_started:
            print(
                f"🔴 commit ไม่ทราบผล ({type(exc).__name__}) — DB อาจเขียนแล้วหรือยังไม่เขียน "
                "ห้ามเดาและห้ามรันซ้ำทันที · เช็กโดยรัน dry-run (ไม่ใส่ --commit) ด้วยค่าเดิมที่เพิ่งพิมพ์: "
                'ขึ้น "ไม่มีอะไรเปลี่ยน" = เขียนแล้ว (audit ไม่มีบรรทัด committed — ทำตาม '
                "scripts/platform_settings/README.md หัวข้อ \"ถ้าขึ้น 'commit ไม่ทราบผล'\") · "
                "ขึ้น plan-hash ปกติ = ยังไม่ได้เขียน รันขั้น commit ใหม่ได้",
                file=sys.stderr,
            )
        else:
            print(
                f"🔴 ล้มเหลว (ยังไม่ได้เขียน DB): {type(exc).__name__}", file=sys.stderr
            )
        return 1

    try:
        append_audit_line(audit_path, {"phase": "committed", **record})
    except AuditWriteFailed as exc:
        print(
            f"🔴 เขียน DB สำเร็จแล้วแต่เขียน audit 'committed' ไม่สำเร็จ ({exc}) — "
            "มีบรรทัด intent อยู่แล้ว · ห้ามรันซ้ำ (รันซ้ำเป็น no-op และไม่เพิ่ม "
            "'committed') และห้ามเขียนบรรทัด 'committed' ลงไฟล์เอง · ขั้นตอนบันทึกเหตุการณ์: "
            "scripts/platform_settings/README.md หัวข้อ \"ถ้าขึ้น 'เขียน DB สำเร็จแล้ว…'\"",
            file=sys.stderr,
        )
        return 1
    print(f"\nสำเร็จ: {command}")
    return 0


async def run(args: argparse.Namespace, target_label: str, *, now: datetime) -> int:
    from app.core.database import async_session_maker

    async with async_session_maker() as session:
        return await dispatch(session, args, target_label, now=now)


def _add_common_options(sp: argparse.ArgumentParser) -> None:
    """เซตปิดของ option (A11-D3) — **ไม่มี option รับค่าบัญชี** · เทสล็อกเซตนี้ทั้งสอง subcommand"""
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


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="platform_settings_ops.py",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    subparsers = parser.add_subparsers(dest="command", required=True)
    _add_common_options(
        subparsers.add_parser(
            COMMAND_SET, help="ตั้งบัญชีรับโอน (พิมพ์ค่าที่ prompt เท่านั้น)"
        )
    )
    _add_common_options(
        subparsers.add_parser(COMMAND_CLEAR, help="ล้างบัญชีรับโอนเป็นค่าว่าง")
    )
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
        # ชื่อชนิดเท่านั้น (ข้อความของ OSError ไม่รับประกันว่าไม่มีค่า) · แยกไฟล์/สิทธิ์ออกจากเครือข่าย
        # เพราะ audit-log หรือไฟล์ secret ที่เปิดไม่ได้ไม่ใช่ "ต่อ database ไม่ได้"
        if isinstance(exc, (PermissionError, FileNotFoundError, IsADirectoryError)):
            print(
                f"เข้าถึงไฟล์/ไดเรกทอรีไม่ได้ ({type(exc).__name__}) — ตรวจสิทธิ์และ path ของ "
                "--audit-log / ไฟล์ secret",
                file=sys.stderr,
            )
        else:
            print(
                f"ติดต่อระบบ/เครือข่ายไม่ได้ (target={args.target}): {type(exc).__name__}",
                file=sys.stderr,
            )
        return 1
    except (PostgresError, SQLAlchemyError) as exc:
        # error จาก DB อาจเกิดตอนต่อ ตอนอ่าน หรือหลังพิมพ์ค่าสำเร็จแล้ว — ไม่เหมารวมว่าต่อไม่ได้
        print(
            f"ฐานข้อมูลตอบ error ({type(exc).__name__}) — ต่อไม่ได้หรือคำสั่งล้มระหว่างทาง · "
            "ถ้าใส่ --audit-log ให้ตรวจ: มีบรรทัด intent ล่าสุดโดยไม่มีบรรทัดจบ "
            "(committed / failed / commit_unknown) = ทำตาม scripts/platform_settings/README.md",
            file=sys.stderr,
        )
        return 1
    except Exception as exc:  # noqa: BLE001
        # 🔴 ชั้นสุดท้าย: ไม่ปล่อย traceback หลุดออกไป — ข้อความ exception ใด ๆ อาจฝังค่าที่เพิ่งพิมพ์
        # (เลขเต็มอยู่ในแผนก่อนถึงขั้นเขียน) · พิมพ์ได้แค่ชื่อชนิดเหมือนทุกจุดของ lane นี้
        print(f"ล้มเหลวที่ไม่คาดคิด ({type(exc).__name__})", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
