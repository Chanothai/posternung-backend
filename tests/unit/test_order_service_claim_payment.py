"""`order_service.claim_payment()` — SCR-08 สไลซ์ A (ADR-0035 Amendment 12 · ADR-0033 A3)

🔴 **ทุกเทสให้ service เป็นคนสร้างสถานะของ `orders`/`posters`/`payments`** — แถว `payments`
ในไฟล์นี้เกิดจาก `claim_payment()` จริงเสมอ ยกเว้นเทสเดียวที่จัดฉากแถวค้าง `AWAITING`
เพื่อบังคับ `IntegrityError` (`test_a_leftover_open_payment_row_is_409_not_a_500`)
helper ที่ใช้ร่วมกัน import จาก `test_order_service` / `test_order_service_admin_lanes`
"""

from __future__ import annotations

import inspect
import uuid
from datetime import timedelta

import pytest
from sqlalchemy import event, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.exceptions import OrderNotFound, OrderTransitionNotAllowed
from app.models.enums import OrderStatus, PaymentStatus, PosterStatus
from app.models.payment import Payment
from app.models.platform import NotificationOutbox
from app.models.poster import Poster
from app.services import order_service
from tests.unit.test_order_service import (
    NOW,
    _a_listing,
    _a_seller,
    _a_user,
    _an_address,
    _reserve_and_order,
)
from tests.unit.test_order_service_admin_lanes import (
    _advance_order,
    _an_admin,
    _history_rows,
    _outbox_templates_for,
    _the_row_to,
)


async def _scene(db_session: AsyncSession):
    seller = await _a_seller(db_session)
    poster = await _a_listing(db_session, seller)
    buyer = await _a_user(db_session, "buyer")
    order = await _reserve_and_order(db_session, poster, buyer)
    return seller, poster, buyer, order


async def _payments(session: AsyncSession, order_id: uuid.UUID) -> list[Payment]:
    result = await session.execute(select(Payment).where(Payment.order_id == order_id))
    return list(result.scalars().all())


async def _claim(session, order, buyer, *, at=NOW):
    return await order_service.claim_payment(session, order.id, buyer.id, at=at)


# ══════════════════════════════════════════════════════════════════════════
# กดครั้งแรก
# ══════════════════════════════════════════════════════════════════════════


async def test_claiming_moves_the_order_and_writes_exactly_one_claimed_payment(
    db_session: AsyncSession,
) -> None:
    _, _, buyer, order = await _scene(db_session)
    claimed_at = NOW + timedelta(minutes=7)

    result = await _claim(db_session, order, buyer, at=claimed_at)

    assert order.status is OrderStatus.PAYMENT_REVIEW
    rows = await _payments(db_session, order.id)
    assert len(rows) == 1
    payment = rows[0]
    assert payment.status is PaymentStatus.CLAIMED
    # ยอดมาจากออร์เดอร์ (ไม่ใช่จากผู้ซื้อ) และเป็น *total* ไม่ใช่ราคาของ — ค่าส่งต้องรวมอยู่
    assert payment.amount_expected == order.total_amount
    assert payment.amount_expected != order.item_price
    # เวลาเป็นของ server (`at`) — ผู้ซื้อไม่มีช่องส่งอะไรมาเลย
    assert payment.claimed_transferred_at == claimed_at
    assert payment.amount_claimed is None
    assert payment.slip_image_key is None
    assert payment.bank_statement_checked is False
    assert payment.verified_by is None
    assert payment.verified_at is None

    assert result.status.value == "PAYMENT_REVIEW"
    assert (
        result.payment_status is not None and result.payment_status.value == "CLAIMED"
    )
    assert result.bank_transfer is None
    assert result.cancellation_reason is None
    assert result.total_amount == order.total_amount


async def test_claiming_writes_the_history_row_and_notifies_both_parties(
    db_session: AsyncSession,
) -> None:
    seller, _, buyer, order = await _scene(db_session)

    await _claim(db_session, order, buyer)

    history = await _history_rows(db_session, order.id)
    row = _the_row_to(history, OrderStatus.PAYMENT_REVIEW)
    assert row.from_status == OrderStatus.AWAITING_PAYMENT.value
    assert row.actor_user_id == buyer.id
    assert "order_payment_review_buyer" in await _outbox_templates_for(
        db_session, buyer.id
    )
    assert "order_payment_review_seller" in await _outbox_templates_for(
        db_session, seller.user_id
    )


async def test_claiming_after_the_payment_deadline_still_works(
    db_session: AsyncSession,
) -> None:
    """A12-D3 — เลยกำหนด = ออร์เดอร์ยังเป็น AWAITING_PAYMENT (ไม่มีใครยกเลิกเอง) ⇒ แจ้งได้"""
    _, _, buyer, order = await _scene(db_session)
    way_after_the_deadline = NOW + timedelta(days=3)

    result = await _claim(db_session, order, buyer, at=way_after_the_deadline)

    assert order.status is OrderStatus.PAYMENT_REVIEW
    assert len(await _payments(db_session, order.id)) == 1
    assert result.payment_status is not None
    # PAYMENT_REVIEW ไม่ใช่ AWAITING_PAYMENT ⇒ ไม่เลยกำหนดในนิยามของ A7-D3
    assert result.is_payment_overdue is False


async def test_the_function_takes_nothing_from_the_buyer_but_the_order_id() -> None:
    """A12-D1 — ไม่มีพารามิเตอร์ยอด/เวลา/สลิป ⇒ ไม่มีทางที่ client จะป้อนค่าเข้าแถว payments"""
    params = set(inspect.signature(order_service.claim_payment).parameters)
    assert params == {"session", "order_id", "buyer_id", "at"}


# ══════════════════════════════════════════════════════════════════════════
# กดซ้ำ — คืนผลเดิม ไม่เขียนอะไร
# ══════════════════════════════════════════════════════════════════════════


async def _outbox_total(session: AsyncSession) -> int:
    return await session.scalar(select(func.count()).select_from(NotificationOutbox))


async def test_claiming_again_returns_the_same_answer_and_writes_nothing(
    db_session: AsyncSession,
) -> None:
    _, _, buyer, order = await _scene(db_session)
    first = await _claim(db_session, order, buyer)
    first_row = (await _payments(db_session, order.id))[0]
    history_before = len(await _history_rows(db_session, order.id))
    outbox_before = await _outbox_total(db_session)

    second = await _claim(db_session, order, buyer, at=NOW + timedelta(hours=1))

    assert second == first
    rows = await _payments(db_session, order.id)
    assert [r.id for r in rows] == [first_row.id]
    # เวลาแจ้งครั้งแรกไม่ถูกเขียนทับด้วยเวลาของการกดซ้ำ
    assert rows[0].claimed_transferred_at == NOW
    assert len(await _history_rows(db_session, order.id)) == history_before
    assert await _outbox_total(db_session) == outbox_before
    assert order.status is OrderStatus.PAYMENT_REVIEW


# ══════════════════════════════════════════════════════════════════════════
# ownership · ประตูสถานะ
# ══════════════════════════════════════════════════════════════════════════


async def test_someone_elses_order_is_not_found_and_nothing_is_written(
    db_session: AsyncSession,
) -> None:
    _, _, _, order = await _scene(db_session)
    stranger = await _a_user(db_session, "stranger")

    with pytest.raises(OrderNotFound):
        await _claim(db_session, order, stranger)

    assert order.status is OrderStatus.AWAITING_PAYMENT
    assert await _payments(db_session, order.id) == []


async def test_a_missing_order_is_not_found(db_session: AsyncSession) -> None:
    buyer = await _a_user(db_session, "buyer")
    with pytest.raises(OrderNotFound):
        await order_service.claim_payment(db_session, uuid.uuid4(), buyer.id, at=NOW)


@pytest.mark.parametrize(
    "to",
    [
        OrderStatus.CANCELLED,
        OrderStatus.AWAITING_SHIPMENT,
        OrderStatus.SHIPPED,
        OrderStatus.COMPLETED,
    ],
)
async def test_an_order_past_or_off_the_claim_step_is_409_and_nothing_is_written(
    db_session: AsyncSession, to: OrderStatus
) -> None:
    _, _, buyer, order = await _scene(db_session)
    if to is OrderStatus.CANCELLED:
        await order_service.apply_order_transition(
            db_session,
            order.id,
            to_status=OrderStatus.CANCELLED,
            actor_user_id=None,
            reason="ทดสอบ",
            at=NOW,
        )
    else:
        await _advance_order(db_session, order, actor=buyer, to=to)
    history_before = len(await _history_rows(db_session, order.id))

    with pytest.raises(OrderTransitionNotAllowed) as caught:
        await _claim(db_session, order, buyer)

    assert order.status is to
    assert await _payments(db_session, order.id) == []
    assert len(await _history_rows(db_session, order.id)) == history_before
    assert caught.value.details == [
        {"from_status": to.value, "to_status": OrderStatus.PAYMENT_REVIEW.value}
    ]


async def test_a_leftover_open_payment_row_is_409_not_a_500(
    db_session: AsyncSession,
) -> None:
    """`uq_open_payment_per_order` — แถวค้าง `AWAITING` ทั้งที่ออร์เดอร์ยังรอชำระ = ไม่สอดคล้อง
    ⇒ `IntegrityError` ต้องไม่หลุดเป็น 500 และต้องไม่ทำให้ทรานแซกชันที่ถือล็อกพังทั้งก้อน
    (savepoint) · ออร์เดอร์ต้องยังเป็น AWAITING_PAYMENT และไม่มีแถวใหม่
    """
    _, _, buyer, order = await _scene(db_session)
    leftover = Payment(
        order_id=order.id,
        status=PaymentStatus.AWAITING,
        amount_expected=order.total_amount,
    )
    db_session.add(leftover)
    await db_session.flush()

    with pytest.raises(OrderTransitionNotAllowed):
        await _claim(db_session, order, buyer)

    # session ยังใช้ต่อได้ (ไม่ค้างสถานะ failed) และไม่มีอะไรถูกเขียนเพิ่ม
    rows = await _payments(db_session, order.id)
    assert [r.id for r in rows] == [leftover.id]
    assert rows[0].status is PaymentStatus.AWAITING
    await db_session.refresh(order)
    assert order.status is OrderStatus.AWAITING_PAYMENT


# ══════════════════════════════════════════════════════════════════════════
# ลำดับล็อก
# ══════════════════════════════════════════════════════════════════════════


async def test_locks_posters_then_orders_then_writes_payments(
    db_session: AsyncSession,
) -> None:
    """ADR-0033 D3 — `posters → orders → payments` เหมือน `scripts/orders/order_ops.py`
    ลำดับสลับ = deadlock กับสคริปต์ operator · พิสูจน์จาก SQL ที่ยิงจริง ไม่ใช่จากการอ่านโค้ด
    """
    _, _, buyer, order = await _scene(db_session)
    seen: list[str] = []
    conn = db_session.bind.sync_connection

    def _spy(_c, _cur, statement, *_a):
        seen.append(" ".join(statement.split()).lower())

    event.listen(conn, "before_cursor_execute", _spy)
    try:
        await _claim(db_session, order, buyer)
    finally:
        event.remove(conn, "before_cursor_execute", _spy)

    def _first(pred) -> int:
        for i, stmt in enumerate(seen):
            if pred(stmt):
                return i
        raise AssertionError("ไม่พบ statement ที่ต้องการ:\n" + "\n".join(seen))

    posters_lock = _first(lambda s: "from posters" in s and "for update" in s)
    orders_lock = _first(lambda s: "from orders" in s and "for update" in s)
    payments_insert = _first(lambda s: s.startswith("insert into payments"))
    assert posters_lock < orders_lock < payments_insert


# ══════════════════════════════════════════════════════════════════════════
# เส้นเต็ม — claim จริง แทนการจัดฉากแถว payments (เศษของสไลซ์ก่อน)
# ══════════════════════════════════════════════════════════════════════════


async def test_full_lane_claim_verify_ship_complete_sells_the_listing(
    db_session: AsyncSession,
) -> None:
    _, poster, buyer, order = await _scene(db_session)
    admin = await _an_admin(db_session)

    await _claim(db_session, order, buyer)
    await order_service.verify_payment(
        db_session,
        order.id,
        actor_user_id=admin.id,
        bank_statement_checked=True,
        at=NOW,
    )
    payment = (await _payments(db_session, order.id))[0]
    assert payment.status is PaymentStatus.VERIFIED
    assert payment.verified_by == admin.id
    assert order.status is OrderStatus.AWAITING_SHIPMENT

    await order_service.ship_order(
        db_session,
        order.id,
        actor_user_id=admin.id,
        tracking_no="TH1234567890",
        carrier="Kerry",
        at=NOW,
    )
    assert order.status is OrderStatus.SHIPPED

    await order_service.complete_order(
        db_session, order.id, actor_user_id=admin.id, at=NOW
    )
    assert order.status is OrderStatus.COMPLETED
    poster_after = await db_session.get(Poster, poster.id)
    assert poster_after.status is PosterStatus.sold

    # ปิดซ้ำที่ปลายทาง: กดแจ้งโอนหลังจบแล้ว = 409 ไม่ใช่สร้างแถวใหม่
    with pytest.raises(OrderTransitionNotAllowed):
        await _claim(db_session, order, buyer)
    assert len(await _payments(db_session, order.id)) == 1


async def test_full_lane_claim_reject_returns_the_listing_to_the_next_buyer(
    db_session: AsyncSession,
) -> None:
    _, poster, buyer, order = await _scene(db_session)
    admin = await _an_admin(db_session)
    await _claim(db_session, order, buyer)

    await order_service.reject_payment(
        db_session,
        order.id,
        actor_user_id=admin.id,
        reason="ไม่พบยอดเข้าบัญชี",
        at=NOW,
    )

    payment = (await _payments(db_session, order.id))[0]
    assert payment.status is PaymentStatus.REJECTED
    assert order.status is OrderStatus.CANCELLED
    poster_after = await db_session.get(Poster, poster.id)
    assert poster_after.status is PosterStatus.available

    # ผู้ซื้อคนอื่นจองและสั่งซื้อใบเดิมได้ — ออร์เดอร์เก่าที่ถูกยกเลิกไม่บัง `uq_live_order_per_poster`
    other = await _a_user(db_session, "other-buyer")
    reservation, created = await order_service.reserve_listing(
        db_session, poster.id, buyer_user_id=other.id, at=NOW
    )
    assert created is True
    second_order = await order_service.create_order(
        db_session,
        reservation.id,
        buyer_user_id=other.id,
        shipping_address=_an_address(),
        terms_version=settings.TERMS_VERSION,
        at=NOW,
    )
    assert second_order.status is OrderStatus.AWAITING_PAYMENT
    assert second_order.id != order.id
    # ออร์เดอร์เก่ากดแจ้งโอนอีกไม่ได้ (CANCELLED) และไม่เกิดแถว payments เพิ่ม
    with pytest.raises(OrderTransitionNotAllowed):
        await _claim(db_session, order, buyer)
    assert len(await _payments(db_session, order.id)) == 1
