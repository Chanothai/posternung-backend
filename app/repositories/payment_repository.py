"""`payments` table access — thin DB layer (ไม่มี business logic)

🔴 **`payments` ยังไม่มีผู้เขียน `status` ก่อน INF-41** (ADR-0033 D5 · closed-world
ของ `tests/unit/test_status_writer_invariant.py`) — ไฟล์นี้คือจุดแรกที่มี
`UPDATE payments SET status = ...` และผู้เขียนตัวเดียวคือ `app/services/order_service.py`
(สไลซ์ A: `verify_payment()` · สไลซ์ B: `reject_payment()` — ทั้งคู่ลงแล้ว)

**INSERT ของ `payments` มีผู้เขียนคนเดียวคือ `order_service.claim_payment()`** (SCR-08 ·
ADR-0035 A12-D1) ⇒ ไฟล์นี้ยังมีแต่ read/UPDATE ไม่มีฟังก์ชันสร้างแถว — ตัวสร้างแถวต้องอยู่ใน
service เพราะ closed-world ของ `test_status_writer_invariant.py` จำแนก INSERT จากไฟล์ที่เรียก
`Payment(status=...)`
"""

import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.enums import PaymentStatus
from app.models.payment import Payment


async def get_claimed_for_order(
    session: AsyncSession, order_id: uuid.UUID
) -> Payment | None:
    """`SELECT ... FOR UPDATE` แถว `payments` ที่ `status == CLAIMED` ของออร์เดอร์นี้

    คืน `None` ถ้าไม่มีแถวที่ `CLAIMED` ของออร์เดอร์นี้ — ผู้เรียกเดียววันนี้คือ
    `order_service.verify_payment()` ซึ่งแปลเป็น `PaymentNotClaimed` (409)

    🔴 **ตัวแปรที่รับค่ากลับต้องตั้งชื่อ `payment` ที่ call site** — ตัวสแกน AST ของ
    `tests/unit/test_status_writer_invariant.py` จำแนกว่าการเขียน `<expr>.status = ...`
    เป็นของตารางไหนจาก **ชื่อตัวแปร** (`VARIABLE_TABLES["payment"] == "payments"`)
    ไม่ใช่จาก type — ตั้งชื่ออื่นแล้ว closed-world ของตารางนี้จะจำแนกไม่ได้และเทสแดง
    (`test_no_status_write_is_unclassified`)

    `populate_existing=True` เหตุผลเดียวกับ `poster_repository.get_for_update()` /
    `order_repository.get_for_update()` — identity map จะคืน object เดิมที่โหลดมา
    *ก่อน* ล็อก ทำให้ตัดสินด้วยค่าเก่าถ้าไม่บังคับ
    """
    stmt = (
        select(Payment)
        .where(Payment.order_id == order_id, Payment.status == PaymentStatus.CLAIMED)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    return await session.scalar(stmt)


async def list_for_order(
    session: AsyncSession, order_id: uuid.UUID, *, for_update: bool = False
) -> list[Payment]:
    """ทุกแถว `payments` ของออร์เดอร์ — อ่านอย่างเดียว เรียงตาม id ให้ผลคงที่

    ผู้เรียกคือ `scripts/orders/order_ops.py` (ADR-0015 A12-D3/D4): อ่านครั้งแรก
    ไม่ล็อกเพื่อสร้างแผน · อ่านครั้งที่สอง `for_update=True` **หลัง**ล็อก
    `posters → orders` เพื่อตรวจว่าแผนยังจริง · `populate_existing=True` เหตุผลเดียวกับ
    `get_claimed_for_order()` — ไม่งั้นได้ค่าเก่าจาก identity map
    """
    stmt = (
        select(Payment)
        .where(Payment.order_id == order_id)
        .order_by(Payment.id)
        .execution_options(populate_existing=True)
    )
    if for_update:
        stmt = stmt.with_for_update()
    return list((await session.scalars(stmt)).all())
