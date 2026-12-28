"""`orders` / `order_status_history` table access — thin DB layer (ไม่มี business logic)

ตัวตัดสินว่า transition ไหนถูกกฎอยู่ที่ `app/core/state_machine.py` และผู้เขียน
`orders.status` มีไฟล์เดียวคือ `app/services/order_service.py` (ADR-0033 D1/D5) —
ไฟล์นี้ทำแค่ **ยิง SQL ให้** ไม่ตัดสินอะไรเลย
"""

import uuid
from datetime import datetime
from typing import NamedTuple
from zoneinfo import ZoneInfo

from sqlalchemy import BigInteger, Integer, cast, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.enums import OrderStatus, PaymentStatus
from app.models.order import TERMINAL_ORDER_STATUSES, Order, OrderStatusHistory
from app.models.payment import Payment
from app.models.reservation import Reservation

# ADR-0033 D6 · ADR-0032 D5 — `order_no` ใช้ **วันที่ไทย** ไม่ใช่วันที่ UTC
# (ต่างกันจริงช่วง 17:00–23:59 UTC ซึ่งเทสที่รันกลางวันจับไม่ได้)
BANGKOK = ZoneInfo("Asia/Bangkok")

ORDER_NO_PREFIX = "PN"


class OrderListRow(NamedTuple):
    order: Order
    reservation_expires_at: datetime | None
    latest_payment_status: PaymentStatus | None


def _latest_payment_status():
    """สถานะ payment = แถว **ล่าสุด** ของออร์เดอร์ (`created_at desc, id desc`) — นิยามเดียว

    ใช้ทั้ง `list_for_buyer()` (`GET /orders`) และ `get_for_buyer()` (`GET .../payment` ·
    `POST .../payment/claim`) ⇒ `payment_status` ของสองหน้าไม่มีวันเห็นไม่ตรงกัน
    (ADR-0035 A12-D4 — ห้ามคำนวณชุดที่สอง)
    """
    return (
        select(Payment.status)
        .where(Payment.order_id == Order.id)
        .order_by(Payment.created_at.desc(), Payment.id.desc())
        .limit(1)
        .correlate(Order)
        .scalar_subquery()
    )


async def list_awaiting_payment_due_dates(
    session: AsyncSession,
) -> list[tuple[OrderStatus, datetime | None]]:
    """(สถานะ, กำหนดชำระ = `reservations.expires_at`) ของออร์เดอร์ `AWAITING_PAYMENT` ทุกใบ — **อ่านอย่างเดียว ไม่ล็อก**

    ไม่ตัดสิน "เลยกำหนดหรือยัง" ที่นี่ (นิยามอยู่ที่ `order_service.is_payment_overdue` ที่เดียว —
    ADR-0035 A11-D4) · `NULL` = ออร์เดอร์ไม่มี `reservation_id` · เงื่อนไข status ที่นี่เป็นแค่ตัวกรอง
    จำนวนแถว ผู้เรียกยังต้องส่งต่อให้ predicate ของ service ตัดสิน
    """
    stmt = (
        select(Order.status, Reservation.expires_at)
        .select_from(Order)
        .outerjoin(Reservation, Reservation.id == Order.reservation_id)
        .where(Order.status == OrderStatus.AWAITING_PAYMENT)
    )
    return [(status, due_at) for status, due_at in (await session.execute(stmt)).all()]


async def list_awaiting_payment_work(
    session: AsyncSession,
) -> list[tuple[uuid.UUID, datetime | None]]:
    """(order_id, กำหนดชำระ) ของทุกใบ `AWAITING_PAYMENT` เรียงตาม id — ใบงานของตัวยกเลิก (INF-62)

    🔴 **กรองด้วยสถานะอย่างเดียว ห้ามเติมเงื่อนไขเวลา** (ADR-0034 A2-D3) · อ่านโดยไม่ล็อก
    จึงอาจเก่าได้ — ผู้ตัดสินคือ `order_service.cancel_unpaid_order()` ซึ่งอ่านใหม่ใต้ล็อก
    """
    stmt = (
        select(Order.id, Reservation.expires_at)
        .outerjoin(Reservation, Reservation.id == Order.reservation_id)
        .where(Order.status == OrderStatus.AWAITING_PAYMENT)
        .order_by(Order.id)
    )
    return [(order_id, due_at) for order_id, due_at in await session.execute(stmt)]


async def get_for_buyer(
    session: AsyncSession, order_id: uuid.UUID, buyer_id: uuid.UUID
) -> OrderListRow | None:
    """ออร์เดอร์ใบเดียวของผู้ซื้อคนนั้น + `reservations.expires_at` + สถานะ payment ล่าสุด
    — **อ่านอย่างเดียว ไม่ล็อก**

    🔴 `buyer_id` อยู่ใน query เอง (ไม่ใช่เช็คทีหลัง) — ของคนอื่นกับไม่มีอยู่จึงให้ผลเดียวกัน
    คือ `None` ตั้งแต่ชั้นนี้ ไม่มีโอกาสที่ชั้นบนลืมเช็ค (ADR-0035 A7-D4)
    """
    stmt = (
        select(Order, Reservation.expires_at, _latest_payment_status())
        .outerjoin(Reservation, Reservation.id == Order.reservation_id)
        .where(Order.id == order_id, Order.buyer_id == buyer_id)
    )
    row = (await session.execute(stmt)).first()
    return OrderListRow(*row) if row else None


async def list_for_buyer(
    session: AsyncSession, buyer_id: uuid.UUID, *, limit: int, offset: int
) -> tuple[list[OrderListRow], int]:
    """ออร์เดอร์ของผู้ซื้อคนเดียว เรียงใหม่สุดก่อน + จำนวนทั้งหมด — **อ่านอย่างเดียว ไม่ล็อก**

    `expires_at` มาจาก `reservations` ผ่าน `orders.reservation_id` (outer join —
    `reservation_id` เป็น NULL ได้) · สถานะ payment คือแถว **ล่าสุด** ของออร์เดอร์
    (`created_at desc, id desc`) เพราะหนึ่งออร์เดอร์มีหลายแถวได้ · ไม่อ่านนาฬิกาที่นี่
    — การตัดสิน "เลยกำหนด" เป็นของ service (ADR-0035 A7-D3)
    """
    stmt = (
        select(Order, Reservation.expires_at, _latest_payment_status())
        .outerjoin(Reservation, Reservation.id == Order.reservation_id)
        .where(Order.buyer_id == buyer_id)
        .order_by(Order.created_at.desc(), Order.id.desc())
        .limit(limit)
        .offset(offset)
    )
    rows = (await session.execute(stmt)).all()
    total = await session.scalar(
        select(func.count()).select_from(Order).where(Order.buyer_id == buyer_id)
    )
    return [OrderListRow(*r) for r in rows], total or 0


async def get_for_update(session: AsyncSession, order_id: uuid.UUID) -> Order | None:
    """`SELECT ... FOR UPDATE` แถว `orders`

    🔴 **ต้องถูกเรียก *หลัง* ล็อกแถว `posters` เสมอ** — ลำดับล็อกเดียวทั้งระบบคือ
    `posters → orders` (ADR-0033 D3) การสลับลำดับระหว่างสองเส้นทาง = deadlock

    `populate_existing=True` ด้วยเหตุผลเดียวกับ `poster_repository.get_for_update()`
    (identity map จะคืน object เดิมที่โหลดมา *ก่อน* ล็อก ทำให้ตัดสินด้วยค่าเก่า)
    """
    stmt = (
        select(Order)
        .where(Order.id == order_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    return await session.scalar(stmt)


async def get_by_order_no(session: AsyncSession, order_no: str) -> Order | None:
    """หา order ด้วยเลขที่อ่านออก (`PN-YYMMDD-NNNN`) — ทางเข้าของ `scripts/orders/order_ops.py`

    อ่าน **ไม่ล็อก** โดยตั้งใจ — คนละหน้าที่กับ `get_for_update()`: ที่นี่แค่แปลง
    เลขที่คนพิมพ์ให้เป็น `order_id` เพื่อส่งต่อให้ `order_service.*` ที่ล็อกเองตาม
    ลำดับ `posters → orders` (ADR-0033 D3) — ล็อกที่นี่ซ้ำจะผิดลำดับถ้า caller
    ยังไม่ได้ล็อก `posters` มาก่อน
    """
    return await session.scalar(select(Order).where(Order.order_no == order_no))


async def get_poster_id(session: AsyncSession, order_id: uuid.UUID) -> uuid.UUID | None:
    """อ่านเฉพาะ `poster_id` เพื่อไปล็อกแถว `posters` ก่อน (ADR-0033 D3)

    อ่าน **ไม่ล็อก** โดยตั้งใจ — `poster_id` เขียนครั้งเดียวตอนสร้างออร์เดอร์แล้ว
    ไม่มีใครแก้อีกเลย จึงไม่มี race ให้กัน และการล็อก `orders` ก่อนตรงนี้จะกลับ
    ลำดับล็อกที่ D3 บังคับไว้
    """
    return await session.scalar(select(Order.poster_id).where(Order.id == order_id))


async def get_live_for_poster(
    session: AsyncSession, poster_id: uuid.UUID
) -> Order | None:
    """ออร์เดอร์ที่ **ยังไม่จบ** ของโปสเตอร์ใบนี้ ถ้ามี — ADR-0037 A5-D4

    "ยังไม่จบ" = `status NOT IN TERMINAL_ORDER_STATUSES` **ชุดเดียวกับ WHERE ของ
    `uq_live_order_per_poster`** (ห้ามเขียนชุดใหม่ที่นี่) ⇒ มีได้อย่างมาก 1 แถว ·
    `.first()` ไม่ใช่ `.one()` ด้วยเหตุผลเดียวกับ
    `reservation_repository.get_active_reservation()`

    อ่าน **ไม่ล็อก** — ผู้เรียก (`order_service.reserve_listing()`) ถือ `FOR UPDATE`
    บนแถว `posters` ซึ่งเป็นสมอเดียวของทั้งระบบอยู่แล้ว (ADR-0033 D3) และที่นี่
    ไม่เขียน `orders` เลยสักคอลัมน์
    """
    result = await session.execute(
        select(Order).where(
            Order.poster_id == poster_id,
            Order.status.notin_(TERMINAL_ORDER_STATUSES),
        )
    )
    return result.scalars().first()


async def next_order_no(session: AsyncSession, *, at: datetime) -> str:
    """`PN-YYMMDD-NNNN` ของ **วันที่ไทย** — สร้างใต้ `pg_advisory_xact_lock` (ADR-0033 D6)

    ทำไมต้องมีล็อก: `orders.order_no` เป็น `unique` ⇒ อ่าน `max()` แล้วเขียนโดยไม่มี
    อะไรคั่นคือ **read-then-write เปล่า ๆ** ที่ `stock-integrity` ห้ามไว้ตรงตัว
    สองคนสั่งซื้อพร้อมกันจะได้ `IntegrityError`

    ล็อกเป็นของ **ทรานแซกชัน** — ปลดเองตอน commit/rollback ไม่มีอะไรให้ลืมปล่อย
    และไม่ต้องมีตารางตัวนับใหม่

    🔴 ตัวเลขรันมาจากการนับของจริงในตาราง ไม่ใช่ตัวนับที่หลุด sync ได้
    (proposal §1 ข้อ 4 — "สถานะเป็นความจริง ตัวนับไม่ใช่")
    """
    local_date = at.astimezone(BANGKOK).date()
    await session.execute(
        select(
            func.pg_advisory_xact_lock(
                cast(func.hashtext(f"order_no:{local_date.isoformat()}"), BigInteger)
            )
        )
    )

    prefix = f"{ORDER_NO_PREFIX}-{local_date:%y%m%d}-"
    # 🔴 **เทียบเป็นตัวเลข ไม่ใช่สตริง** ‹แก้ 2026-08-26 ตาม `code-critic`›
    # `max()` แบบสตริงจะหยุดโตที่ `"9999"` (เพราะ `"10000" < "9999"` ตามลำดับตัวอักษร)
    # ⇒ ใบที่ 10001 ของวันจะได้เลขซ้ำแล้วชน `unique` เงียบ ๆ · วันนี้ไกลจากเพดานนั้นมาก
    # แต่เป็นความพังที่จะเกิดตอนขายดีที่สุด ซึ่งเป็นวันที่แย่ที่สุดที่จะพัง
    highest = await session.scalar(
        select(
            func.max(cast(func.substr(Order.order_no, len(prefix) + 1), Integer))
        ).where(Order.order_no.startswith(prefix))
    )
    running = (highest or 0) + 1
    # `:04d` เป็น **ความกว้างขั้นต่ำ** ไม่ใช่เพดาน — เลข 5 หลักยังพอดี `String(20)`
    return f"{prefix}{running:04d}"


def add_status_history(
    session: AsyncSession,
    *,
    order_id: uuid.UUID,
    from_status: str | None,
    to_status: str,
    actor_user_id: uuid.UUID | None,
    reason: str | None,
) -> OrderStatusHistory:
    """ร่องรอยหนึ่งแถวต่อหนึ่งจุดเปลี่ยน — ไม่ `flush` (ผู้เรียกคุม transaction)

    `actor_user_id = None` แปลว่า **ระบบเปลี่ยนเอง** ไม่ใช่ "ไม่รู้ว่าใคร"
    (docstring ของ `OrderStatusHistory` เป็นเจ้าของนิยามนี้)
    """
    row = OrderStatusHistory(
        order_id=order_id,
        from_status=from_status,
        to_status=to_status,
        actor_user_id=actor_user_id,
        reason=reason,
    )
    session.add(row)
    return row
