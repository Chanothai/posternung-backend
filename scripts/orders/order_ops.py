#!/usr/bin/env python3
"""ประตูของเส้นธุรกรรม (order/payment) ที่แอดมินทำมือ — INF-41 (ADR-0035 D2)

แทน `SCR-15` ใน Closed Beta: ตอนนี้มีแอดมินคนเดียว ไม่มี UI แอดมิน ⇒ สคริปต์นี้เป็น
ทางเข้าเดียวที่ทำให้ออร์เดอร์เดินต่อจาก `PAYMENT_REVIEW` ได้ (ไม่มีมันเลย ออร์เดอร์ทุกใบ
ใน Beta ค้างตายที่ `PAYMENT_REVIEW` — ดู `docs/status/gates/INF-41-gate1.md` §why)

    ./venv/bin/python scripts/orders/order_ops.py verify-payment \\
        --order-no <PN-YYMMDD-NNNN> --actor <อีเมลแอดมิน> \\
        --at <เวลาที่ยืนยัน ISO-8601 พร้อม timezone> \\
        --bank-statement-checked                                   # dry-run (default)

    ./venv/bin/python scripts/orders/order_ops.py verify-payment --commit \\
        --order-no <PN-YYMMDD-NNNN> --actor <อีเมลแอดมิน> \\
        --at <เวลาที่ยืนยัน ISO-8601 พร้อม timezone> \\
        --bank-statement-checked --audit-log var/order-ops.jsonl   # เขียนจริง

    ./venv/bin/python scripts/orders/order_ops.py reject-payment --commit \\
        --order-no <PN-YYMMDD-NNNN> --actor <อีเมลแอดมิน> \\
        --at <เวลาที่ตัดสิน ISO-8601 พร้อม timezone> \\
        --reason <ข้อความถึงผู้ซื้อ — ผู้ซื้ออ่านตรงตัวในแอป> \\
        --audit-log var/order-ops.jsonl

    ./venv/bin/python scripts/orders/order_ops.py ship --commit \\
        --order-no <PN-YYMMDD-NNNN> --actor <อีเมลแอดมิน> \\
        --at <เวลาที่กดส่ง ISO-8601 พร้อม timezone> \\
        --tracking-no <เลขพัสดุ> --carrier <ผู้ให้บริการขนส่ง> \\
        --audit-log var/order-ops.jsonl

    ./venv/bin/python scripts/orders/order_ops.py complete --commit \\
        --order-no <PN-YYMMDD-NNNN> --actor <อีเมลแอดมิน> \\
        --at <เวลาที่ปิดออร์เดอร์ ISO-8601 พร้อม timezone> \\
        --audit-log var/order-ops.jsonl

🔴 **ค่าตัวอย่างข้างบนเป็น placeholder ที่ก๊อปทั้งบรรทัดแล้วรันไม่ผ่านโดยตั้งใจ** —
ทรงเดียวกับ `scripts/seed/manual_entry.py` (เหตุการณ์ 2026-08-08: ตัวอย่างที่เป็นเวลาจริง
ถูกก๊อปมาทั้งบรรทัดแล้วลงข้อมูลผิดไป 232 แถว) `assert_not_in_the_future()` ปฏิเสธเวลา
อนาคตตั้งแต่ `main()` แล้ว (ADR-0010 D5)

## มติ AC-8 — ทำไมเป็น dispatcher ตัวที่สอง ไม่ใช่ lane ใน `poster_ops.py`

`poster_ops.py` เป็นประตูของ**เส้นทางเขียน `posters`** (ADR-0015 D1 — "คนละแหล่งค่า
คนละกฎ") เส้นธุรกรรมในไฟล์นี้**ไม่เขียน `posters` เลยสักคอลัมน์**โดยตรง (เขียนผ่าน
`apply_order_transition()` ที่ไปเรียก `mark_sold_by_order()` เองอีกที) — ยัดเข้าไปใน
`poster_ops.py` จะทำให้ชื่อไฟล์โกหกและทำให้ `LANES` numbering ของมันผูกกับ README §5
ที่พูดถึงคนละเรื่อง จึงแยกเป็นไฟล์ที่สองแทน (รายละเอียดเต็ม:
`docs/status/gates/INF-41-gate1.md` §03) ราคาที่จ่ายคือมี "ที่ที่สองที่ต้องคุม
`--target`" ให้ตรงกัน — แก้ด้วยการ **import ของเดิมมาใช้ ไม่ประกาศเอง** (ดูส่วน import
ด้านล่าง: `TARGETS` / `assert_target` / `_load_env` / `append_audit_line` ทุกตัวเป็น
`object` เดียวกับที่ `scripts/seed/manual_entry.py` และ `scripts/grant_admin.py` ใช้)

หนึ่งไฟล์นี้มีสี่ subcommand ผ่าน `argparse` subparsers ไม่ใช่สี่ไฟล์ + เรียก
subprocess เหมือน `poster_ops.py` — เหตุผลที่ `poster_ops.py` แยกเป็น subprocess
(คนละ venv คนละด่าน import-time) ไม่มีในเส้นเหล่านี้ ทุกเส้นอยู่ใน process/venv เดียวกัน
และแชร์ด่าน `assert_target()` จุดเดียวกันอยู่แล้ว

## 🔴 OD-3 — `--actor` คือ attribution ไม่ใช่ authentication (**เฉพาะ `--target dev|sit`**)

‹แก้ 2026-12-25 · SCR-08› ย่อหน้านี้ใช้กับ dev/sit เท่านั้น — บน **production** ผู้สั่งต้องผ่าน
`production_gate()` ด่าน ① (แอดมิน provider google-only) และ ② (TOTP) จึงเป็น authentication
จริงและสคริปต์ไม่พิมพ์ป้ายนี้บนจอ · ที่เหลือของย่อหน้าอธิบายเหตุผลเดิมของ INF-41 สำหรับ dev/sit:

`--actor <email>` ถูก lookup เป็น `users.id` แล้วบังคับว่าต้อง `is_admin` — แต่ **นี่คือ
attribution ไม่ใช่ authentication** ตัวยืนยันตัวตนจริงที่ปกป้องเส้นทางนี้อยู่คือ
**credential ของฐานข้อมูลที่คนรันสคริปต์ถืออยู่** ไม่ใช่ค่าที่พิมพ์ผ่าน `--actor` (ใครก็พิมพ์
อีเมลของคนอื่นได้ถ้าเข้าถึง DB ได้อยู่แล้ว) ⇒ ใช้ได้เฉพาะช่วง **Closed Beta ที่มีแอดมิน
คนเดียว** เท่านั้น เมื่อมีแอดมินคนที่สองหรือเข้า Phase ถัดไป ด่านตัวตนจริง (provider
`google` + 2-Step Verification) เป็นของ **`INF-44` AC-2** และเส้นทางที่ควรแทนสคริปต์นี้
ทั้งก้อนคือ **endpoint ที่มี token** (`SCR-15` · `INF-35` gap2) — ไม่ใช่การเติมด่านใน
ไฟล์นี้

## `--target production` — เปิดแล้ว (SCR-08 · ADR-0015 Amendment 12)

`"order_ops"` อยู่ใน `PRODUCTION_LANES` (`scripts/_production_gate.py`) ทั้งสี่ subcommand
ผ่าน `production_gate()` ด่าน ①–⑧ ทั้งก้อน · `dispatch()` อ่านออร์เดอร์และแถว `payments`
**ก่อน**เข้า gate แล้วคิด plan-hash จากแผน (lane · subcommand · ออร์เดอร์ · สถานะเดิม/ใหม่ ·
payments · ค่าที่ผู้รันพิมพ์) ⇒ `--commit` ต้องมี `--plan-hash` ที่ตรงกับ dry-run และ
`--backup-ref` สด · หลังล็อก `posters → orders` ตรวจแผนซ้ำ ไม่ตรง = ปฏิเสธก่อนเขียน ·
dev/sit ใช้ด่านเดิมของ lane (actor `is_admin` · ไม่มี TOTP · A12-D6)
คำสั่ง production ที่ก๊อปได้อยู่ที่ `scripts/orders/README.md` §production

## 🔴 `reject-payment` = ยกเลิกออร์เดอร์ ไม่มีหน้าต่างแก้ตัวในระบบอีกแล้ว (A2-D3)

ลงแล้วตาม `ADR-0033` Amendment 2 (A2-D1/A2-D2 — เจ้าของเคาะทาง (ก) ที่ GATE 1 ของ
`/feature INF-41` สไลซ์ B) — `PAYMENT_REVIEW → CANCELLED` ทันที + ปล่อยของกลับขึ้น
ชั้น**ทันทีไม่พึ่งนาฬิกา** (ไม่ใช่ `→ AWAITING_PAYMENT` ให้จ่ายใหม่ที่ออร์เดอร์เดิม
อย่างที่เคยออกแบบไว้ — ทำไม่ได้จริง อ่านเหตุผลเต็มที่ ADR)

**ขั้นตอน concierge (กระบวนการ ไม่ใช่โค้ด — A2-D3):**

- 🔴 **แอดมินต้องติดต่อผู้ซื้อก่อนกดปฏิเสธเสมอ** — ปฏิเสธ = ยกเลิกออร์เดอร์และปล่อย
  ของทันที ไม่มีหน้าต่างแก้ตัวให้ผู้ซื้อคนเดิมอีกเลย (ช่องทางติดต่อดูจาก
  `order_shipping_details`)
- 🔴 **`--reason` คือข้อความที่ผู้ซื้ออ่านตรงตัวในแอป** (ADR-0035 A7-D2) — ห้ามใส่
  บันทึกภายใน/ผลการติดต่อ · ผลการติดต่อบันทึกนอกระบบ (audit log ไม่มีฟิลด์เหตุผล
  และ lane ไม่มี argument บันทึกภายใน)
- **ผู้ที่โอนจริงแต่ถูกปฏิเสธ** (โอนผิดยอด/โอนช้าจนแอดมินตัดสินไปแล้ว) = **คืนเงินด้วย
  มือตาม BR-P9** — ทำได้เพราะเป็นโอนธนาคาร ไม่มีโค้ดของเรื่องนี้ในสคริปต์นี้
- BR-P10 เดิมเขียนว่า "จ่ายใหม่ได้อีก 30 นาที" — **ความหมายเปลี่ยนเป็น "จองและ
  สั่งใหม่ได้"** ผ่านแอป (`reserve_listing()`/`create_order()` ปกติ) ไม่มีหน้าต่าง
  30 นาทีพิเศษให้ผู้ซื้อคนเดิมอีกแล้ว — แข่งกับคนอื่นตามกติกาสต็อก=1 ปกติ

## audit สองจังหวะ (มติเจ้าของ)

`--commit` เขียน audit **สองบรรทัด**: `phase="intent"` **ก่อน**เรียก service ·
`phase="committed"` **หลัง** `session.commit()` สำเร็จ · ถ้าระหว่างนั้นล้มเหลว →
`session.rollback()` + เขียนบรรทัดปิดพร้อม `error=<ชื่อคลาส exception>` (**ไม่มี message** —
ป้องกันข้อความ error รั่ว PII/detail ลง log) แล้ว exit 1: **service raise / ตรวจแผนซ้ำไม่ผ่าน =
`phase="failed"`** (ไม่ได้เขียน DB แน่) · **`commit()` เองล้ม = `phase="commit_unknown"`**
(DB อาจเขียนแล้ว — ห้ามอ่านเป็น failed) · ถ้าเขียน `phase="intent"` เองไม่สำเร็จ (`AuditWriteFailed`) →
**ไม่เรียก service เลย ไม่แตะ DB** (ทรงเดียวกับ `grant_admin.py` D6-b: "เขียนร่องรอย
ไม่ได้ ต้องไม่มีผลข้างเคียงเกิดขึ้น")

audit record: `{phase, lane, order_no, order_id, from_status, to_status, actor_user_id,
at, ran_at, hostname, target, plan_hash, backup_ref, image_tag}` (+ `error` เฉพาะ
`phase="failed"`/`"commit_unknown"`) · `failed` = ไม่ได้เขียน DB แน่ · `commit_unknown` =
error มาจากตัว `commit()` เอง (DB อาจเขียนแล้ว — A12-D5 · A11-D4) — 🔴 **ห้ามมี email /
DATABASE_URL / password ในบรรทัดไหนเลย** (`security-baseline` §2) `ran_at` มาจาก
ตัวแปร `now` ตัวเดียวกับที่ป้อนด่าน `assert_not_in_the_future`
"""

from __future__ import annotations

import argparse
import asyncio
import os
import socket
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path

ORDERS_DIR = Path(__file__).resolve().parent
REPO_ROOT = ORDERS_DIR.parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

# 🔴 import ของเดิม ไม่ประกาศเอง — ทรงเดียวกับที่ `sold_entry.py` ทำกับ `manual_entry.py`
from scripts._audit import AuditWriteFailed, append_audit_line  # noqa: E402
from scripts._production_gate import plan_digest  # noqa: E402
from scripts.seed._shared import (  # noqa: E402
    PrecheckError,
    _parse_reviewed_at,
    assert_not_in_the_future,
)
from scripts.seed.apply_suggestions import _load_env  # noqa: E402
from scripts.seed.manual_entry import SIT_ENV_FILE, TARGETS, assert_target  # noqa: E402

LANES = ("verify-payment", "reject-payment", "ship", "complete")

# ปลายทางของแต่ละเส้น — ใช้แค่พิมพ์รายงาน/เขียน audit ไม่ใช่ตัวตัดสิน (ตัวตัดสินจริง
# คือ `app/core/state_machine.py` ผ่าน `apply_order_transition()`) จึงเป็น literal
# string พอ ไม่ต้อง import `OrderStatus` มาที่ระดับโมดูล (เลี่ยงการ import `app.*`
# ก่อน `_load_env()` — ดู "ทำไมเรียกเป็น subprocess" ใน `poster_ops.py` เทียบ)
_LANE_TO_STATUS = {
    "verify-payment": "AWAITING_SHIPMENT",
    "reject-payment": "CANCELLED",
    "ship": "SHIPPED",
    "complete": "COMPLETED",
}


LANE = "order_ops"  # ชื่อ lane ที่ `production_gate()` รู้จัก (A12-D1) — ไม่ใช่ชื่อ subcommand

# หัวข้อใน `scripts/orders/README.md` ที่ข้อความ error ของ lane ชี้ไป — ค่าเดียวที่ทั้งโค้ดและเทส
# ใช้ (เทสยืนยันว่ามี `### <ค่านี้>` ใน README จริง ไม่ปล่อยให้ข้อความชี้ไปหัวข้อที่ไม่มี)
README_HEADING_COMMIT_UNKNOWN = 'ถ้าขึ้น "commit ไม่ทราบผล"'
README_HEADING_COMMITTED_AUDIT_FAILED = (
    "ถ้าขึ้น \"เขียน DB สำเร็จแล้วแต่เขียน audit 'committed' ไม่สำเร็จ\""
)


def _payments_state(payments) -> tuple[tuple[str, str, str, str], ...]:
    """(id · สถานะ · `updated_at` · `amount_expected`) ของทุกแถว `payments` — ส่วนของแผน (A12-D3)

    ยอดเป็นของออร์เดอร์ ไม่ใช่ข้อมูลส่วนบุคคลของผู้ซื้อ · เรียงตาม id ให้ผลคงที่
    """
    return tuple(
        sorted(
            (
                str(p.id),
                p.status.value,
                p.updated_at.isoformat(),
                str(p.amount_expected),
            )
            for p in payments
        )
    )


def _has_claimed(payments_state) -> bool:
    return any(row[1] == "CLAIMED" for row in payments_state)


def build_plan(
    args: argparse.Namespace,
    *,
    order_id: uuid.UUID,
    from_status: str,
    to_status: str,
    total_amount: str,
    payments_state: tuple[tuple[str, str, str, str], ...],
    auto_confirm_due_at: str | None = None,
) -> tuple:
    """แผนของรอบนี้ (A12-D3) — ทุกอย่างที่ถ้าเปลี่ยนแล้วผู้รันต้องได้ดูใหม่

    lane · subcommand · ออร์เดอร์ (id และ order_no) · สถานะเดิม/ใหม่ · ยอดออร์เดอร์ ·
    แถว payments ที่เกี่ยว (รวม `amount_expected`) · `auto_confirm_due_at` ที่คำนวณได้ (เฉพาะ
    `ship`) · ค่าที่ผู้รันพิมพ์ (เหตุผล · ขนส่ง · เลขพัสดุ · เวลา · ติ๊กบัญชีธนาคาร) — ค่าเหล่านี้เข้า
    hash เท่านั้น ไม่ลง stdout/audit (เหตุผลคือข้อความถึงผู้ซื้อ)
    """
    return (
        LANE,
        args.lane,
        str(order_id),
        args.order_no,
        from_status,
        to_status,
        total_amount,
        payments_state,
        auto_confirm_due_at,
        getattr(args, "reason", None),
        getattr(args, "carrier", None),
        getattr(args, "tracking_no", None),
        args.at.isoformat(),
        bool(getattr(args, "bank_statement_checked", False)),
    )


def plan_hash_of(plan: tuple) -> str:
    """ด่าน ④ ของ lane นี้ = `plan_digest(b"", <แผน>)` (A12-D3 — lane นี้ไม่มีไฟล์ input)"""
    return plan_digest(b"", repr(plan))


def _report(
    *,
    lane: str,
    order_no: str,
    from_status: str,
    to_status: str,
    actor_user_id: uuid.UUID,
    at: datetime,
    target_label: str,
    plan_hash: str,
    committed: bool,
    target: str,
    total_amount: str,
    payments_state: tuple[tuple[str, str, str, str], ...],
    auto_confirm_due_at: datetime | None,
) -> None:
    print()
    print("=" * 72)
    print(f"ปลายทาง : {target_label}")
    print(f"เส้น : {lane}")
    print(f"order_no : {order_no}")
    print(f"สถานะ : {from_status} → {to_status}")
    # 🔴 พิมพ์ user_id ไม่ใช่อีเมล — stdout ของ `docker exec` ถูก redirect/paste ลงแชทบ่อย
    # ให้ stdout กับไฟล์ audit พูดภาษาเดียวกัน (มติเจ้าของ GATE 3 · security-baseline §2)
    # ป้าย "attribution ไม่ใช่ authentication" พิมพ์เฉพาะ dev/sit — บน production ตัวตนผ่านด่าน ①②
    # (google-only + TOTP) จึงเป็น authentication จริง ห้ามพิมพ์ป้ายที่โกหก
    if target == "production":
        print(f"actor_user_id (ผ่านด่าน google-only + TOTP) : {actor_user_id}")
    else:
        print(f"actor_user_id (attribution ไม่ใช่ authentication) : {actor_user_id}")
    print(f"at : {at.isoformat()}")
    # ทุกค่าที่จะถูกเขียนหรือถูกยืนยันต้องขึ้นจอ (A12-D3) — ยอดและวันครบกำหนดเป็นส่วนของ plan-hash
    print(f"ยอดออร์เดอร์ (total_amount) : {total_amount} บาท")
    for _pid, status, _updated, expected in payments_state:
        print(
            f"การชำระเงิน {status} : ยอดที่ต้องได้รับ (amount_expected) {expected} บาท"
        )
    if any(row[1] == "CLAIMED" and row[3] != total_amount for row in payments_state):
        print(
            "⚠️ ยอดที่ต้องได้รับของแถว CLAIMED ไม่เท่ากับยอดออร์เดอร์ — ข้อมูลผิดปกติ "
            "(ADR-0033 A3-D1) ตรวจก่อนตัดสินใจ"
        )
    if lane == "verify-payment":
        claimed = [row[3] for row in payments_state if row[1] == "CLAIMED"]
        print(
            "🔴 ยอดที่ต้องเห็นใน bank statement ก่อนยืนยัน : "
            f"{', '.join(claimed)} บาท — เทียบกับ statement จริงก่อนใส่ --commit"
        )
    if auto_confirm_due_at is not None:
        print(f"auto_confirm_due_at (ที่จะเขียน) : {auto_confirm_due_at.isoformat()}")
    print(f"plan-hash : {plan_hash}")
    print()
    if not committed:
        print(
            "DRY-RUN — ไม่ได้เรียก service และไม่ได้เขียนอะไรลง database (ใส่ --commit)"
        )
    print("=" * 72)


async def _recheck_after_lock(
    session,
    order_id: uuid.UUID,
    *,
    from_status: str,
    total_amount: str,
    payments_state: tuple[tuple[str, str, str, str], ...],
    auto_confirm_due_at: datetime | None,
    at: datetime,
) -> None:
    """A12-D4 — ล็อก `posters → orders` ผ่านประตูของ service แล้วตรวจว่าแผนยังจริงก่อนเขียนอะไร

    ไม่ตรง = `PrecheckError` (ปฏิเสธก่อนเรียก service ที่เขียน) · ข้อความมีแต่สถานะ ไม่มีข้อมูลผู้ซื้อ
    """
    from app.repositories import payment_repository
    from app.services import order_service

    _poster, locked_order = await order_service.lock_poster_then_order(
        session, order_id
    )
    if locked_order.status.value != from_status:
        raise PrecheckError(
            f"ออร์เดอร์เปลี่ยนสถานะระหว่างรอบนี้ (แผน {from_status} → ตอนนี้ "
            f"{locked_order.status.value}) — รัน dry-run ใหม่"
        )
    if str(locked_order.total_amount) != total_amount:
        raise PrecheckError("ยอดออร์เดอร์เปลี่ยนระหว่างรอบนี้ — รัน dry-run ใหม่")
    locked_payments = await payment_repository.list_for_order(
        session, order_id, for_update=True
    )
    if _payments_state(locked_payments) != payments_state:
        raise PrecheckError(
            "แถวการชำระเงินของออร์เดอร์เปลี่ยนระหว่างรอบนี้ — รัน dry-run ใหม่"
        )
    if auto_confirm_due_at is not None:
        # `inspection_period_days` อ่านจาก platform_settings ตอน commit — ตรวจว่ายังได้ค่าเดิมที่เห็นบนจอ
        due_now = await order_service.compute_auto_confirm_due_at(session, at)
        if due_now != auto_confirm_due_at:
            raise PrecheckError(
                "วันครบกำหนดยืนยันอัตโนมัติ (inspection_period_days) เปลี่ยนระหว่างรอบนี้ "
                "— รัน dry-run ใหม่"
            )


async def dispatch(
    session,
    args: argparse.Namespace,
    target_label: str,
    *,
    now: datetime,
) -> int:
    """แกนของสคริปต์ — แยกจาก `run()` เพื่อให้เทสฉีด session ของตัวเองเข้ามาได้

    ทรงเดียวกับ `grant_admin.grant()`/`run()` — `run()` เป็นตัวเปิด session จริง
    การผูกกับ `async_session_maker` ตรง ๆ จะทำให้เทสที่ต้องใช้ `db_session` fixture
    (transaction แยกที่ rollback ทิ้งเองตาม `conftest.py`) มองไม่เห็นข้อมูลที่เขียนไว้

    ลำดับ (ADR-0015 A12): อ่านออร์เดอร์+payments → สร้างแผนและ plan-hash → gate (production)
    หรือ actor `is_admin` (dev/sit) → dry-run จบที่นี่ · commit: audit intent → ล็อกแล้วตรวจแผนซ้ำ
    → service → commit → audit ปิด (committed / failed / commit_unknown)
    """
    from app.core.exceptions import AppError
    from app.core.state_machine import is_order_transition_allowed
    from app.models.enums import OrderStatus
    from app.repositories import order_repository, payment_repository
    from app.services import order_service
    from app.services.order_service import (
        complete_order,
        reject_payment,
        ship_order,
        verify_payment,
    )
    from scripts import _production_gate
    from scripts._actor import (
        ActorNotAdmin,
        ActorNotFound,
        ActorNotGoogleOnly,
        resolve_admin_actor,
    )

    hostname = socket.gethostname()
    to_status = _LANE_TO_STATUS[args.lane]
    target = getattr(args, "target", "dev")

    # A12-D3 — อ่านออร์เดอร์ **ก่อน** เข้า gate: plan-hash ผูกกับสถานะจริงของออร์เดอร์
    order = await order_repository.get_by_order_no(session, args.order_no)
    if order is None:
        print(f"ไม่พบคำสั่งซื้อ {args.order_no}", file=sys.stderr)
        return 1

    from_status = order.status.value
    order_id = order.id

    # 🔴 `code-critic` รอบ 1 Low-4 — ไม่เช็คมาก่อนหน้านี้ทำให้ dry-run พิมพ์เหมือน
    # ทุกอย่างจะสำเร็จ ทั้งที่ `--commit` จะโดนประตูปฏิเสธด้วย `OrderTransitionNotAllowed`
    # (pure function ตัวเดียวกับที่ `_lock_order_and_check_transition()` ใช้จริง —
    # ไม่ใช่การเรียก service ซึ่งจะผิดมติ (c) ที่ dry-run ห้ามเรียก service)
    if not is_order_transition_allowed(order.status, OrderStatus(to_status)):
        print(
            f"🔴 เส้นนี้จะถูกปฏิเสธ: {from_status} → {to_status} ไม่อยู่ในตารางกฎ "
            "(app/core/state_machine.py) — --commit จะได้ ORDER_TRANSITION_NOT_ALLOWED",
            file=sys.stderr,
        )
        return 1

    payments_state = _payments_state(
        await payment_repository.list_for_order(session, order_id)
    )
    # verify/reject ทำงานกับแถว CLAIMED เท่านั้น — ไม่มี = ปฏิเสธก่อนเข้า gate พร้อมบอกเหตุ (A12-D3)
    if args.lane in ("verify-payment", "reject-payment") and not _has_claimed(
        payments_state
    ):
        print(
            f"🔴 เส้นนี้จะถูกปฏิเสธ: ออร์เดอร์ {args.order_no} ไม่มีแถวการชำระเงินสถานะ CLAIMED "
            "(ผู้ซื้อยังไม่แจ้งโอน หรือถูกตัดสินไปแล้ว) — ไม่มีอะไรให้ยืนยัน/ปฏิเสธ",
            file=sys.stderr,
        )
        return 1

    total_amount = str(order.total_amount)
    # ADR-0033 A3-D1: ยอดที่ต้องได้รับของแถว CLAIMED = ยอดออร์เดอร์เสมอ — ต่างกัน = ข้อมูลผิดปกติ
    # verify-payment ปฏิเสธก่อน gate (ผู้รันจะเทียบ statement กับยอดไหนไม่ได้) · reject แค่เตือนบนจอ
    mismatch = [
        row[3]
        for row in payments_state
        if row[1] == "CLAIMED" and row[3] != total_amount
    ]
    if mismatch and args.lane == "verify-payment":
        print(
            f"🔴 เส้นนี้จะถูกปฏิเสธ: ยอดออร์เดอร์ (total_amount) {total_amount} บาท ไม่เท่ากับ "
            f"ยอดที่ต้องได้รับของแถว CLAIMED (amount_expected) {', '.join(mismatch)} บาท — "
            "ข้อมูลผิดปกติ (ADR-0033 A3-D1 กำหนดให้เท่ากันเสมอ) ห้ามยืนยัน ให้ตรวจข้อมูลก่อน",
            file=sys.stderr,
        )
        return 1
    auto_confirm_due_at = (
        await order_service.compute_auto_confirm_due_at(session, args.at)
        if args.lane == "ship"
        else None
    )
    plan = build_plan(
        args,
        order_id=order_id,
        from_status=from_status,
        to_status=to_status,
        total_amount=total_amount,
        payments_state=payments_state,
        auto_confirm_due_at=(
            auto_confirm_due_at.isoformat() if auto_confirm_due_at else None
        ),
    )
    digest = plan_hash_of(plan)

    image_tag: str | None = None
    if target == "production":
        # ด่าน ①–⑧ ทั้งก้อน (A12-D2) — เส้นที่ไม่อยู่ใน PRODUCTION_LANES ถูกปฏิเสธที่ด่าน 0
        # actor มาจากผลของ gate ไม่ resolve ซ้ำเอง (A12-D5)
        gate = await _production_gate.production_gate(
            session, args, lane=LANE, plans_digest=digest, now=now
        )
        actor_user_id = gate.actor_user_id
        image_tag = gate.image_tag
    else:
        # A12-D6 — dev/sit ใช้ด่านเดิมของ lane: actor `is_admin` ไม่บังคับ google ไม่มี TOTP
        try:
            actor = await resolve_admin_actor(
                session, args.actor, require_google_only=False
            )
        except ActorNotFound:
            print("ไม่พบบัญชีตามอีเมลที่ระบุใน --actor", file=sys.stderr)
            return 1
        except ActorNotAdmin as exc:
            print(f"{exc} — ปฏิเสธ (OD-3)", file=sys.stderr)
            return 1
        except (
            ActorNotGoogleOnly
        ) as exc:  # pragma: no cover — require_google_only=False
            print(str(exc), file=sys.stderr)
            return 1
        actor_user_id = actor.id

    _report(
        lane=args.lane,
        order_no=args.order_no,
        from_status=from_status,
        to_status=to_status,
        actor_user_id=actor_user_id,
        at=args.at,
        target_label=target_label,
        plan_hash=digest,
        committed=args.commit,
        target=target,
        total_amount=total_amount,
        payments_state=payments_state,
        auto_confirm_due_at=auto_confirm_due_at,
    )

    if not args.commit:
        return 0

    record = {
        "lane": args.lane,
        "order_no": args.order_no,
        "order_id": str(order_id),
        "from_status": from_status,
        "to_status": to_status,
        "actor_user_id": str(actor_user_id),
        "at": args.at.isoformat(),
        "ran_at": now.isoformat(),
        "hostname": hostname,
        "target": target,
        "plan_hash": digest,
        "backup_ref": getattr(args, "backup_ref", None),
        "image_tag": image_tag,
    }
    audit_path = Path(args.audit_log)

    try:
        append_audit_line(audit_path, {**record, "phase": "intent"})
    except AuditWriteFailed as exc:
        print(
            f"เขียน audit ไม่สำเร็จ ({exc}) — ไม่เรียก service ไม่แตะ DB",
            file=sys.stderr,
        )
        return 1

    commit_started = False
    try:
        await _recheck_after_lock(
            session,
            order_id,
            from_status=from_status,
            total_amount=total_amount,
            payments_state=payments_state,
            auto_confirm_due_at=auto_confirm_due_at,
            at=args.at,
        )
        if args.lane == "verify-payment":
            await verify_payment(
                session,
                order_id,
                actor_user_id=actor_user_id,
                bank_statement_checked=args.bank_statement_checked,
                at=args.at,
            )
        elif args.lane == "reject-payment":
            await reject_payment(
                session,
                order_id,
                actor_user_id=actor_user_id,
                reason=args.reason,
                at=args.at,
            )
        elif args.lane == "ship":
            shipped = await ship_order(
                session,
                order_id,
                actor_user_id=actor_user_id,
                tracking_no=args.tracking_no,
                carrier=args.carrier,
                at=args.at,
            )
            # `ship_order()` อ่าน inspection_period_days เองอีกรอบหลัง recheck — ค่าที่ถูกเขียนต้องเท่ากับ
            # ค่าที่เห็นบนจอ/ผูกในแผน ไม่ตรง = raise ก่อน commit() (rollback + audit `failed`)
            if shipped.auto_confirm_due_at != auto_confirm_due_at:
                raise PrecheckError(
                    "auto_confirm_due_at ที่ ship_order() เขียนไม่ตรงกับที่เห็นบนจอ "
                    "(inspection_period_days เปลี่ยนระหว่างทาง) — ไม่ commit · รัน dry-run ใหม่"
                )
        elif args.lane == "complete":
            await complete_order(
                session, order_id, actor_user_id=actor_user_id, at=args.at
            )
        else:  # pragma: no cover — argparse choices ของ subparsers กันไว้แล้ว
            raise AssertionError(f"lane ไม่รู้จัก: {args.lane}")

        # จากบรรทัดถัดไป error อาจเกิดหลัง DB commit แล้ว — สถานะ DB ไม่ทราบ (A11-D4 / A12-D5)
        commit_started = True
        await session.commit()
    except Exception as exc:
        try:
            await session.rollback()
        except Exception:  # noqa: BLE001 — rollback ล้มซ้ำต้องไม่ลาก traceback ออกไป
            pass
        # `failed` = ไม่ได้เขียนแน่ · `commit_unknown` = error มาจากตัว commit เอง (อาจเขียนแล้ว)
        phase = "commit_unknown" if commit_started else "failed"
        try:
            append_audit_line(
                audit_path, {**record, "phase": phase, "error": type(exc).__name__}
            )
        except AuditWriteFailed:
            pass  # DB rollback ไปแล้ว — เขียน audit ไม่ได้ก็ไม่มีอะไรให้ทำต่อ
        if commit_started:
            print(
                f"🔴 commit ไม่ทราบผล ({type(exc).__name__}) — DB อาจเขียนแล้วหรือยังไม่เขียน "
                "ห้ามเดาและห้ามรันซ้ำทันที · ทำตาม scripts/orders/README.md "
                f"หัวข้อ {README_HEADING_COMMIT_UNKNOWN}",
                file=sys.stderr,
            )
        elif isinstance(exc, AppError):
            print(f"🔴 ปฏิเสธ: {exc.message}", file=sys.stderr)
        elif isinstance(exc, PrecheckError):
            print(f"🔴 ปฏิเสธ: {exc}", file=sys.stderr)
        else:
            print(f"🔴 ล้มเหลว: {type(exc).__name__}", file=sys.stderr)
        return 1

    try:
        append_audit_line(audit_path, {**record, "phase": "committed"})
    except AuditWriteFailed as exc:
        print(
            f"🔴 เขียน DB สำเร็จแล้วแต่เขียน audit 'committed' ไม่สำเร็จ ({exc}) — "
            "มีบรรทัด intent อยู่แล้ว · ห้ามรันซ้ำ (ออร์เดอร์ขยับสถานะแล้ว) และห้ามเขียนบรรทัด "
            "'committed' ลงไฟล์เอง · ทำตาม scripts/orders/README.md หัวข้อ "
            f"{README_HEADING_COMMITTED_AUDIT_FAILED}",
            file=sys.stderr,
        )
        return 1

    print(f"\nสำเร็จ: {args.order_no} · {args.lane} · {from_status} → {to_status}")
    return 0


async def run(args: argparse.Namespace, target_label: str, *, now: datetime) -> int:
    """เปิด session จริงแล้วมอบงานต่อให้ `dispatch()` — ทางเข้าจริงของ `main()`"""
    from app.core.database import async_session_maker

    async with async_session_maker() as session:
        return await dispatch(session, args, target_label, now=now)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="order_ops.py",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    subparsers = parser.add_subparsers(dest="lane", required=True)

    def add_common(sp: argparse.ArgumentParser) -> None:
        sp.add_argument(
            "--order-no",
            required=True,
            metavar="PN-YYMMDD-NNNN",
            help="เลขที่คำสั่งซื้อ",
        )
        sp.add_argument(
            "--actor",
            required=True,
            metavar="<อีเมลแอดมินผู้สั่ง>",
            help="อีเมลของผู้สั่ง — lookup users.id แล้วบังคับ is_admin "
            "🔴 dev/sit: attribution ไม่ใช่ authentication · production: ผ่านด่าน ①② "
            "(ดู docstring หัวไฟล์)",
        )
        sp.add_argument(
            "--at",
            required=True,
            metavar="<เวลาที่เหตุการณ์นี้เกิด ISO-8601 พร้อม timezone>",
            help="ไม่มี default เป็นเวลาปัจจุบัน (ADR-0010 D5) · ปฏิเสธเวลาในอนาคต",
        )
        sp.add_argument(
            "--target",
            choices=TARGETS,
            default="dev",
            help="ปลายทาง — dev/sit ด่านเดิม · production ผ่าน production_gate() ①–⑧ "
            "ทั้งก้อน (ADR-0015 A12 — ต้องมี TOTP · --plan-hash · --backup-ref) · "
            f"sit ต้องรันข้างในคอนเทนเนอร์ sit และ DATABASE_URL ต้องตรงกับ {SIT_ENV_FILE} เป๊ะ",
        )
        sp.add_argument(
            "--commit",
            action="store_true",
            help="เขียนจริง — ไม่ใส่ = dry-run พิมพ์สรุปอย่างเดียว ไม่เรียก service เลย",
        )
        sp.add_argument(
            "--audit-log",
            metavar="<path>",
            help="path ของไฟล์ audit แบบ append-only (JSONL) — บังคับเมื่อ --commit "
            "(production: บังคับแม้ dry-run — ด่าน ⑥ ตรวจ path)",
        )
        sp.add_argument(
            "--plan-hash",
            metavar="<sha256 จาก dry-run>",
            help="production + --commit เท่านั้น — plan-hash ที่ dry-run รอบล่าสุดพิมพ์ "
            "(ด่าน ④ · ADR-0015 A12-D3)",
        )
        sp.add_argument(
            "--backup-ref",
            metavar="<pg_dump -Fc>",
            help="production + --commit เท่านั้น — ไฟล์ `pg_dump -Fc` สด ≤ 60 นาที ใต้ "
            "OPS_BACKUP_DIR (ด่าน ⑦)",
        )

    verify_payment_parser = subparsers.add_parser(
        "verify-payment",
        help="ยืนยันเงินเข้า (BR-P2) — PAYMENT_REVIEW → AWAITING_SHIPMENT",
    )
    add_common(verify_payment_parser)
    verify_payment_parser.add_argument(
        "--bank-statement-checked",
        action="store_true",
        help="ยืนยันว่าเห็นยอดในบัญชีจริงแล้ว (SCR-15 AC-3) — ไม่ใส่ = ปฏิเสธก่อนเปิด session",
    )

    reject_payment_parser = subparsers.add_parser(
        "reject-payment",
        help="ปฏิเสธสลิป = ยกเลิกออร์เดอร์ทันที — PAYMENT_REVIEW → CANCELLED",
    )
    add_common(reject_payment_parser)
    reject_payment_parser.add_argument(
        "--reason",
        required=True,
        metavar="<เหตุผล>",
        help="บังคับ ห้ามว่าง — ข้อความถึงผู้ซื้อ: ผู้ซื้อเห็นข้อความนี้ตรงตัวในแอป "
        "(ลง cancellation_reason + payments.rejection_reason) เขียนให้สุภาพ บอกว่า"
        "ทำไมและต้องทำอะไรต่อ ห้ามใส่บันทึกภายในหรือผลการติดต่อ "
        "(ติดต่อผู้ซื้อก่อนเสมอ ตาม A2-D3 แล้วบันทึกผลนอกระบบ)",
    )

    ship_parser = subparsers.add_parser(
        "ship", help="กดส่งของแทนผู้ขาย — AWAITING_SHIPMENT → SHIPPED"
    )
    add_common(ship_parser)
    ship_parser.add_argument(
        "--tracking-no", required=True, metavar="<เลขพัสดุ>", help="ห้ามว่าง"
    )
    ship_parser.add_argument("--carrier", default=None, metavar="<ผู้ให้บริการขนส่ง>")

    complete_parser = subparsers.add_parser(
        "complete", help="ปิดออร์เดอร์ — SHIPPED → COMPLETED"
    )
    add_common(complete_parser)

    return parser


# ข้อความต่อท้ายของสาขา OSError / DB error ใน `main()` — error เหล่านี้เกิดได้หลังที่ `run()`
# เขียน audit `intent` ไปแล้ว (เช่น เครือข่ายหลุดระหว่าง commit) ⇒ ต้องชี้ไปดู audit ก่อนรันซ้ำ
# เหมือน catch-all ด้านล่าง (ห้ามรันซ้ำจนกว่าจะรู้ว่า DB เขียนหรือยัง)
_CHECK_AUDIT_BEFORE_RERUN = (
    " — ถ้าใส่ --commit ให้ตรวจไฟล์ audit ก่อนรันซ้ำ: มีบรรทัด intent ล่าสุดโดยไม่มีบรรทัดจบ "
    "(committed / failed / commit_unknown) = ทำตาม scripts/orders/README.md"
)


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()

    if args.commit and not args.audit_log:
        parser.error("--commit ต้องระบุ --audit-log ด้วย")

    if args.lane == "verify-payment" and not args.bank_statement_checked:
        parser.error(
            "verify-payment ต้องระบุ --bank-statement-checked เสมอ "
            "(SCR-15 AC-3 — สลิปไม่ใช่หลักฐาน ต้องเห็นยอดในบัญชีจริงก่อน)"
        )
    if args.lane == "ship" and not (args.tracking_no or "").strip():
        parser.error("ship ต้องระบุ --tracking-no ที่ไม่ว่าง")
    if args.lane == "reject-payment" and not (args.reason or "").strip():
        parser.error("reject-payment ต้องระบุ --reason ที่ไม่ว่าง")

    now = datetime.now(timezone.utc)
    try:
        args.at = _parse_reviewed_at(args.at, flag="--at")
        # 🔴 จุดเดียวในโมดูลที่อ่านนาฬิกา — และอ่านเพื่อ **ปฏิเสธ** เท่านั้น (ADR-0010 D5)
        # `now` ตัวเดียวกันนี้ถูกส่งต่อไปเป็น `ran_at` ของ audit ใน run()
        assert_not_in_the_future(args.at, now=now)
    except PrecheckError as exc:
        parser.error(str(exc))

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
        # ต่อ DB ไม่ติดระดับเครือข่าย — precheck ผ่านถูกต้องแล้ว ที่พังคือ network
        # ข้อความชั้นนี้เป็นของ socket/DNS ไม่มี username/รหัสผ่านปนมาด้วย
        # ชื่อชนิดเท่านั้น (ข้อความของ OSError ไม่รับประกันว่าไม่มีค่า) · แยกไฟล์/สิทธิ์ออกจากเครือข่าย
        if isinstance(exc, (PermissionError, FileNotFoundError, IsADirectoryError)):
            print(
                f"เข้าถึงไฟล์/ไดเรกทอรีไม่ได้ ({type(exc).__name__}) — ตรวจสิทธิ์และ path ของ "
                "--audit-log / --backup-ref / ไฟล์ secret" + _CHECK_AUDIT_BEFORE_RERUN,
                file=sys.stderr,
            )
        else:
            print(
                f"ติดต่อระบบ/เครือข่ายไม่ได้ (target={args.target}): {type(exc).__name__}"
                + _CHECK_AUDIT_BEFORE_RERUN,
                file=sys.stderr,
            )
        return 1
    except (PostgresError, SQLAlchemyError) as exc:
        # ‹INF-51 · มติ 2 GATE 1› `resolve_admin_actor()`/`order_repository.*` ใน
        # `dispatch()` เป็นจุดที่แตะ DB จริงครั้งแรก และอยู่นอก `except Exception` ของ
        # `dispatch()` เอง (ด่านนั้นครอบเฉพาะช่วง --commit เขียนจริง) ⇒ error ตอน
        # connect ล้มเหลว (รหัสผ่านผิด) ไม่งั้นจะหลุดออกไปเป็น traceback ดิบที่มี
        # username/connection string ปนอยู่ — พิมพ์แค่ชื่อ exception (ทรงเดียวกับ
        # `make_manual_sheet.py:271-284`)
        print(
            f"ต่อ database ไม่ได้ (target={args.target}): {type(exc).__name__}"
            + _CHECK_AUDIT_BEFORE_RERUN,
            file=sys.stderr,
        )
        return 1
    except Exception as exc:  # noqa: BLE001
        # 🔴 ชั้นสุดท้าย: ไม่ปล่อย traceback หลุดออกไป — ข้อความ exception ใด ๆ อาจฝังค่าที่ไม่ควรเห็น
        # (ทรงเดียวกับ `platform_settings_ops.main()`) · พิมพ์ได้แค่ชื่อชนิด
        print(
            f"ล้มเหลวที่ไม่คาดคิด ({type(exc).__name__}) — ถ้าใส่ --commit ให้ตรวจไฟล์ audit ก่อนรันซ้ำ: "
            "มีบรรทัด intent ล่าสุดโดยไม่มีบรรทัดจบ (committed / failed / commit_unknown) = "
            "ทำตาม scripts/orders/README.md (ห้ามรันซ้ำจนกว่าจะรู้ว่า DB เขียนหรือยัง)",
            file=sys.stderr,
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
