"""INF-62 — ยกเลิกออร์เดอร์ที่ไม่ชำระ (`app/jobs/cancel_unpaid_orders.py`) กับ DB จริง

commit จริงลง `poster_nung_test` · เทส race ใช้สอง connection และ **ไม่มี sleep** —
ฝั่งหนึ่งถือล็อก อีกฝั่งเริ่มแล้ว `wait_for_lock_waiter()` พิสูจน์ว่าไปรอจริงก่อนปล่อย ·
ออร์เดอร์ทุกใบเกิดจาก `reserve_listing()` + `create_order()` จริง (กำหนดชำระ = `EXPIRES_AT`)
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from httpx import AsyncClient
from sqlalchemy import event, func, select, update

from app.core import security
from app.core.config import settings
from app.jobs import cancel_unpaid_orders as job
from app.jobs.release_expired_reservations import run_release_loop
from app.models.enums import (
    OrderStatus,
    PaymentStatus,
    PosterStatus,
    ReservationStatus,
)
from app.models.order import Order, OrderStatusHistory
from app.models.payment import Payment
from app.models.platform import NotificationOutbox
from app.models.poster import Poster
from app.models.poster_attribute_review import PosterAttributeReview
from app.models.reservation import Reservation
from app.repositories import order_repository, payment_repository, poster_repository
from app.services import order_service, poster_service
from tests.release_job_support import (
    ADDRESS,
    EXPIRES_AT,
    seed_poster,
    wait_for_lock_waiter,
)

REASON = "คำสั่งซื้อถูกยกเลิกเพราะเลยกำหนดชำระเงินแล้ว หากคุณโอนเงินไปแล้ว กรุณาติดต่อ LINE @frameshine"
GRACE = 60
CUTOFF = EXPIRES_AT + timedelta(minutes=GRACE)  # เวลาแรกที่ยกเลิกได้
LATE = CUTOFF + timedelta(minutes=5)
ORDERED_AT = EXPIRES_AT - timedelta(minutes=30)


# ── ฉาก ──────────────────────────────────────────────────────────────────


async def _order_for(factory, poster_id, buyer_id, *, at=ORDERED_AT) -> uuid.UUID:
    """จอง + สั่งซื้อผ่านทางจริง — กำหนดชำระ = `at` + TTL ของการจอง"""
    async with factory() as session:
        reserved = await order_service.reserve_listing(
            session, poster_id, buyer_user_id=buyer_id, at=at
        )
        await session.commit()
        reservation_id = reserved.reservation.id
    async with factory() as session:
        order = await order_service.create_order(
            session,
            reservation_id,
            buyer_user_id=buyer_id,
            shipping_address=ADDRESS,
            terms_version=settings.TERMS_VERSION,
            at=at,
        )
        await session.commit()
        return order.id


async def _unpaid_order(engine, factory, world, *, label="") -> tuple:
    poster_id = await seed_poster(
        engine, world, status=PosterStatus.available, label=label
    )
    order_id = await _order_for(factory, poster_id, world.buyer_a_id)
    async with factory() as session:
        # ตรึงกำหนดชำระให้ไม่ขึ้นกับค่า TTL ใน platform_settings
        await session.execute(
            update(Reservation)
            .where(Reservation.poster_id == poster_id)
            .values(expires_at=EXPIRES_AT)
        )
        await session.commit()
    return poster_id, order_id


async def _run(factory, at, *, grace=GRACE, reported=None) -> job.CancelRoundResult:
    return await job.cancel_unpaid_once(
        factory, at=at, grace_minutes=grace, reported=reported
    )


async def _cancel_directly(factory, order_id, at=LATE):
    async with factory() as session:
        result = await order_service.cancel_unpaid_order(
            session, order_id, at=at, grace=timedelta(minutes=GRACE)
        )
        await session.commit()
        return result.outcome


async def _order(factory, order_id) -> Order:
    async with factory() as session:
        return await session.get(Order, order_id)


async def _poster_status(factory, poster_id) -> PosterStatus:
    async with factory() as session:
        return (await session.get(Poster, poster_id)).status


async def _snapshot(factory, poster_id, order_id) -> dict:
    """ทุกอย่างที่การยกเลิกแตะได้ — เทียบก่อน/หลังแบบ closed-world"""
    async with factory() as session:
        order = await session.get(Order, order_id)
        return {
            "order": (order.status, order.cancellation_reason, order.cancelled_at),
            "poster": (await session.get(Poster, poster_id)).status,
            "reservations": sorted(
                (str(r.id), r.status.value, r.expires_at)
                for r in await session.scalars(
                    select(Reservation).where(Reservation.poster_id == poster_id)
                )
            ),
            "payments": sorted(
                (str(p.id), p.status.value)
                for p in await session.scalars(
                    select(Payment).where(Payment.order_id == order_id)
                )
            ),
            "history": await session.scalar(
                select(func.count())
                .select_from(OrderStatusHistory)
                .where(OrderStatusHistory.order_id == order_id)
            ),
            "reviews": await session.scalar(
                select(func.count())
                .select_from(PosterAttributeReview)
                .where(PosterAttributeReview.poster_id == poster_id)
            ),
            "outbox": await session.scalar(
                select(func.count())
                .select_from(NotificationOutbox)
                .where(NotificationOutbox.payload["poster_id"].astext == str(poster_id))
            ),
        }


async def _set_order(factory, order_id, **values) -> None:
    async with factory() as session:
        await session.execute(
            update(Order).where(Order.id == order_id).values(**values)
        )
        await session.commit()


async def _add_payment(factory, order_id, status: PaymentStatus, actor) -> None:
    extra = {}
    if status in (PaymentStatus.VERIFIED, PaymentStatus.REJECTED):
        extra = {"verified_by": actor, "verified_at": ORDERED_AT}
    if status is PaymentStatus.VERIFIED:
        extra["bank_statement_checked"] = True
    if status is PaymentStatus.REJECTED:
        extra["rejection_reason"] = "ทดสอบ"
    async with factory() as session:
        session.add(
            Payment(order_id=order_id, status=status, amount_expected=4500, **extra)
        )
        await session.commit()


# ── ขอบเวลา ──────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "at, expect_cancelled",
    [
        (EXPIRES_AT, 0),
        (EXPIRES_AT + timedelta(minutes=59), 0),
        (CUTOFF - timedelta(microseconds=1), 0),
        (CUTOFF, 1),
    ],
    ids=["at-due", "59-min", "just-before-60", "60-min"],
)
async def test_an_order_is_cancelled_only_after_the_full_grace_period(
    inf61_engine, inf61_session_factory, inf61_world, at, expect_cancelled
) -> None:
    poster_id, order_id = await _unpaid_order(
        inf61_engine, inf61_session_factory, inf61_world
    )

    result = await _run(inf61_session_factory, at)

    assert result == job.CancelRoundResult(cancelled=expect_cancelled, failed=0)
    order = await _order(inf61_session_factory, order_id)
    assert order.status is (
        OrderStatus.CANCELLED if expect_cancelled else OrderStatus.AWAITING_PAYMENT
    )
    assert await _poster_status(inf61_session_factory, poster_id) is (
        PosterStatus.available if expect_cancelled else PosterStatus.reserved
    )


@pytest.mark.parametrize("grace", [0, -1])
async def test_grace_zero_turns_the_step_off_and_reads_nothing(
    inf61_engine, inf61_session_factory, inf61_world, grace
) -> None:
    poster_id, order_id = await _unpaid_order(
        inf61_engine, inf61_session_factory, inf61_world
    )
    before = await _snapshot(inf61_session_factory, poster_id, order_id)

    def _no_session():
        raise AssertionError("grace ปิดอยู่ ต้องไม่เปิด session")

    result = await _run(_no_session, LATE + timedelta(days=365), grace=grace)

    assert result == job.CancelRoundResult(cancelled=0, failed=0)
    assert await _snapshot(inf61_session_factory, poster_id, order_id) == before


# ── ผลของการยกเลิก ───────────────────────────────────────────────────────


async def test_cancelling_writes_both_histories_and_the_outbox_and_frees_the_poster(
    inf61_engine, inf61_session_factory, inf61_world
) -> None:
    poster_id, order_id = await _unpaid_order(
        inf61_engine, inf61_session_factory, inf61_world
    )

    assert (await _run(inf61_session_factory, LATE)).cancelled == 1

    async with inf61_session_factory() as session:
        order = await session.get(Order, order_id)
        assert order.status is OrderStatus.CANCELLED
        assert order.cancellation_reason == REASON
        assert order.cancelled_at == LATE
        assert (await session.get(Poster, poster_id)).status is PosterStatus.available
        [history] = list(
            await session.scalars(
                select(OrderStatusHistory).where(
                    OrderStatusHistory.order_id == order_id,
                    OrderStatusHistory.to_status == "CANCELLED",
                )
            )
        )
        assert history.from_status == "AWAITING_PAYMENT"
        assert history.actor_user_id is None
        assert history.reason == REASON
        reviews = list(
            await session.scalars(
                select(PosterAttributeReview).where(
                    PosterAttributeReview.poster_id == poster_id,
                    PosterAttributeReview.value_after == "available",
                )
            )
        )
        assert [(r.value_before, r.reviewed_by) for r in reviews] == [
            ("reserved", "system")
        ]
        keys = sorted(
            await session.scalars(
                select(NotificationOutbox.template_key).where(
                    NotificationOutbox.payload["poster_id"].astext == str(poster_id),
                    NotificationOutbox.template_key.in_(
                        [
                            "order_cancelled_buyer",
                            "order_cancelled_seller",
                            "listing_available_seller",
                        ]
                    ),
                )
            )
        )
        assert keys == [
            "listing_available_seller",
            "order_cancelled_buyer",
            "order_cancelled_seller",
        ]
        # A4-D5 — การจองคง converted · ไม่มีแถว payment เกิดขึ้น
        [reservation] = list(
            await session.scalars(
                select(Reservation).where(Reservation.poster_id == poster_id)
            )
        )
        assert reservation.status is ReservationStatus.converted
        assert not list(
            await session.scalars(select(Payment).where(Payment.order_id == order_id))
        )


@pytest.mark.parametrize("buyer", ["another", "same"])
async def test_the_freed_poster_can_really_be_reserved_and_ordered_again(
    inf61_engine, inf61_session_factory, inf61_world, buyer
) -> None:
    poster_id, _ = await _unpaid_order(inf61_engine, inf61_session_factory, inf61_world)
    await _run(inf61_session_factory, LATE)
    buyer_id = inf61_world.buyer_b_id if buyer == "another" else inf61_world.buyer_a_id

    new_order_id = await _order_for(
        inf61_session_factory, poster_id, buyer_id, at=LATE + timedelta(minutes=1)
    )

    new_order = await _order(inf61_session_factory, new_order_id)
    assert new_order.status is OrderStatus.AWAITING_PAYMENT
    assert new_order.buyer_id == buyer_id


async def test_a_second_round_changes_nothing(
    inf61_engine, inf61_session_factory, inf61_world
) -> None:
    poster_id, order_id = await _unpaid_order(
        inf61_engine, inf61_session_factory, inf61_world
    )
    await _run(inf61_session_factory, LATE)
    before = await _snapshot(inf61_session_factory, poster_id, order_id)

    again = await _run(inf61_session_factory, LATE + timedelta(days=1))

    assert again == job.CancelRoundResult(cancelled=0, failed=0)
    assert await _snapshot(inf61_session_factory, poster_id, order_id) == before


# ── สิ่งที่ห้ามแตะ ────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "status", [s for s in OrderStatus if s is not OrderStatus.AWAITING_PAYMENT]
)
async def test_no_other_order_status_is_touched(
    inf61_engine, inf61_session_factory, inf61_world, status
) -> None:
    """ไม่มีแถว payment โดยตั้งใจ — ด่านเดียวที่กันคือการตรวจสถานะใต้ล็อก"""
    poster_id, order_id = await _unpaid_order(
        inf61_engine, inf61_session_factory, inf61_world
    )
    reason = (
        {"cancellation_reason": "ทดสอบ"}
        if status in (OrderStatus.CANCELLED, OrderStatus.REFUNDED)
        else {}
    )
    await _set_order(inf61_session_factory, order_id, status=status, **reason)
    before = await _snapshot(inf61_session_factory, poster_id, order_id)

    assert await _run(inf61_session_factory, LATE) == job.CancelRoundResult(0, 0)
    assert (
        await _cancel_directly(inf61_session_factory, order_id)
        is order_service.UnpaidCancelOutcome.NOT_DUE
    )
    assert await _snapshot(inf61_session_factory, poster_id, order_id) == before


async def test_the_service_itself_refuses_an_order_that_is_not_yet_due(
    inf61_engine, inf61_session_factory, inf61_world
) -> None:
    """ไม่พึ่งการคัดก่อนล็อกของ job"""
    poster_id, order_id = await _unpaid_order(
        inf61_engine, inf61_session_factory, inf61_world
    )
    before = await _snapshot(inf61_session_factory, poster_id, order_id)

    outcome = await _cancel_directly(
        inf61_session_factory, order_id, at=CUTOFF - timedelta(microseconds=1)
    )

    assert outcome is order_service.UnpaidCancelOutcome.NOT_DUE
    assert await _snapshot(inf61_session_factory, poster_id, order_id) == before


async def test_an_order_without_a_due_date_is_never_cancelled(
    inf61_engine, inf61_session_factory, inf61_world
) -> None:
    poster_id, order_id = await _unpaid_order(
        inf61_engine, inf61_session_factory, inf61_world
    )
    await _set_order(inf61_session_factory, order_id, reservation_id=None)
    before = await _snapshot(inf61_session_factory, poster_id, order_id)

    assert await _run(inf61_session_factory, LATE + timedelta(days=365)) == (
        job.CancelRoundResult(0, 0)
    )
    assert (
        await _cancel_directly(inf61_session_factory, order_id)
        is order_service.UnpaidCancelOutcome.NOT_DUE
    )
    assert await _snapshot(inf61_session_factory, poster_id, order_id) == before


@pytest.mark.parametrize("payment_status", list(PaymentStatus))
async def test_any_payment_row_blocks_the_cancellation_and_is_warned(
    inf61_engine, inf61_session_factory, inf61_world, payment_status, caplog
) -> None:
    caplog.set_level(logging.INFO, logger="app.jobs")
    poster_id, order_id = await _unpaid_order(
        inf61_engine, inf61_session_factory, inf61_world
    )
    await _add_payment(
        inf61_session_factory, order_id, payment_status, inf61_world.buyer_b_id
    )
    before = await _snapshot(inf61_session_factory, poster_id, order_id)

    result = await _run(inf61_session_factory, LATE)

    assert result == job.CancelRoundResult(cancelled=0, failed=0)
    assert await _snapshot(inf61_session_factory, poster_id, order_id) == before
    assert [(r.levelname, r.getMessage()) for r in caplog.records] == [
        (
            "WARNING",
            "unpaid order not cancelled, payment row exists "
            f"order_id={order_id} poster_id={poster_id}",
        )
    ]


async def test_an_anomalous_order_is_warned_once_per_process_not_every_round(
    inf61_engine, inf61_session_factory, inf61_world, caplog
) -> None:
    caplog.set_level(logging.INFO, logger="app.jobs")
    _, order_id = await _unpaid_order(inf61_engine, inf61_session_factory, inf61_world)
    await _add_payment(
        inf61_session_factory, order_id, PaymentStatus.CLAIMED, inf61_world.buyer_b_id
    )
    reported: set[uuid.UUID] = set()

    for minute in range(3):
        await _run(
            inf61_session_factory,
            LATE + timedelta(minutes=minute),
            reported=reported,
        )

    assert len(caplog.records) == 1
    assert reported == {order_id}
    # ใบพ้น AWAITING_PAYMENT แล้ว = ออกจาก set
    await _set_order(inf61_session_factory, order_id, status=OrderStatus.PAYMENT_REVIEW)
    await _run(inf61_session_factory, LATE, reported=reported)
    assert reported == set()


# ── ใบงานและนิยามเวลา (AC-5) ─────────────────────────────────────────────


async def test_the_work_list_is_filtered_by_status_only_never_by_time(
    inf61_engine, inf61_session_factory, inf61_world
) -> None:
    _, stale = await _unpaid_order(
        inf61_engine, inf61_session_factory, inf61_world, label="stale"
    )
    _, fresh = await _unpaid_order(
        inf61_engine, inf61_session_factory, inf61_world, label="fresh"
    )
    far = datetime.now(UTC) + timedelta(days=3650)
    fresh_reservation = (await _order(inf61_session_factory, fresh)).reservation_id
    async with inf61_session_factory() as session:
        await session.execute(
            update(Reservation)
            .where(Reservation.id == fresh_reservation)
            .values(expires_at=far)
        )
        await session.commit()
    _, undated = await _unpaid_order(
        inf61_engine, inf61_session_factory, inf61_world, label="undated"
    )
    await _set_order(inf61_session_factory, undated, reservation_id=None)
    _, review = await _unpaid_order(
        inf61_engine, inf61_session_factory, inf61_world, label="review"
    )
    await _set_order(inf61_session_factory, review, status=OrderStatus.PAYMENT_REVIEW)

    async with inf61_session_factory() as session:
        work = await order_repository.list_awaiting_payment_work(session)

    ours = {i: due for i, due in work if i in {stale, fresh, undated, review}}
    assert ours == {stale: EXPIRES_AT, fresh: far, undated: None}
    assert [i for i, _ in work] == sorted(i for i, _ in work)


async def test_both_the_prefilter_and_the_decision_use_is_payment_overdue(
    inf61_engine, inf61_session_factory, inf61_world, monkeypatch
) -> None:
    poster_id, order_id = await _unpaid_order(
        inf61_engine, inf61_session_factory, inf61_world
    )
    calls: list[tuple] = []
    original = order_service.is_payment_overdue

    def _spy(status, due_at, at):
        calls.append((status, due_at, at))
        return original(status, due_at, at)

    monkeypatch.setattr(order_service, "is_payment_overdue", _spy)
    assert (await _run(inf61_session_factory, LATE)).cancelled == 1
    expected = (
        OrderStatus.AWAITING_PAYMENT,
        EXPIRES_AT,
        LATE - timedelta(minutes=GRACE),
    )
    assert calls == [expected, expected]  # คัดก่อนล็อก + ตัดสินใต้ล็อก

    # และเป็นผู้ตัดสินตัวเดียว: มันบอกว่าไม่ = ไม่มีใครยกเลิก แม้เลยมาเป็นปี
    _, other = await _unpaid_order(
        inf61_engine, inf61_session_factory, inf61_world, label="other"
    )
    monkeypatch.setattr(order_service, "is_payment_overdue", lambda *a: False)
    assert await _run(inf61_session_factory, LATE + timedelta(days=365)) == (
        job.CancelRoundResult(0, 0)
    )
    assert (
        await _cancel_directly(
            inf61_session_factory, other, at=LATE + timedelta(days=365)
        )
        is order_service.UnpaidCancelOutcome.NOT_DUE
    )


# ── ใบล้ม · session · log ────────────────────────────────────────────────


async def _three_unpaid(engine, factory, world) -> list[tuple]:
    rows = [
        await _unpaid_order(engine, factory, world, label=label)
        for label in ("one", "two", "three")
    ]
    return sorted(rows, key=lambda r: r[1])  # ใบงานเรียงตาม order_id


def _fail_after_writing(monkeypatch, victim_poster, message) -> None:
    """ให้ขั้นคืนของของใบ victim **ทำงานจริงเสร็จก่อนแล้วค่อยล้ม** — ต้อง rollback ทั้งใบ"""
    original = poster_service.apply_listing_transition

    async def _flaky(session, poster_id, **kwargs):
        result = await original(session, poster_id, **kwargs)
        if poster_id == victim_poster:
            raise RuntimeError(message)
        return result

    monkeypatch.setattr(poster_service, "apply_listing_transition", _flaky)


async def test_a_failing_order_is_rolled_back_and_does_not_stop_the_others(
    inf61_engine, inf61_session_factory, inf61_world, monkeypatch, caplog
) -> None:
    first, middle, last = await _three_unpaid(
        inf61_engine, inf61_session_factory, inf61_world
    )
    before = await _snapshot(inf61_session_factory, *middle)
    _fail_after_writing(monkeypatch, middle[0], "SECRET-message-9f3a")
    caplog.set_level(logging.INFO, logger="app.jobs")

    result = await _run(inf61_session_factory, LATE)

    assert result == job.CancelRoundResult(cancelled=2, failed=1)
    for poster_id, order_id in (first, last):
        assert (await _order(inf61_session_factory, order_id)).status is (
            OrderStatus.CANCELLED
        )
        assert await _poster_status(inf61_session_factory, poster_id) is (
            PosterStatus.available
        )
    assert await _snapshot(inf61_session_factory, *middle) == before
    assert [r.getMessage() for r in caplog.records] == [
        f"unpaid order cancelled order_id={first[1]} poster_id={first[0]}",
        f"unpaid order cancel failed order_id={middle[1]} error_class=RuntimeError",
        f"unpaid order cancelled order_id={last[1]} poster_id={last[0]}",
        "unpaid cancel round finished cancelled=2 failed=1",
    ]
    assert all(r.exc_info is None and not r.exc_text for r in caplog.records)


async def test_every_order_gets_its_own_session(
    inf61_engine, inf61_session_factory, inf61_world, monkeypatch
) -> None:
    await _three_unpaid(inf61_engine, inf61_session_factory, inf61_world)
    seen: list = []  # เก็บ object ไว้ ไม่ใช่ id() — กัน id ถูกใช้ซ้ำหลัง GC
    original = order_service.cancel_unpaid_order

    async def _spy(session, order_id, **kwargs):
        seen.append(session)
        return await original(session, order_id, **kwargs)

    monkeypatch.setattr(order_service, "cancel_unpaid_order", _spy)

    assert (await _run(inf61_session_factory, LATE)).cancelled == 3
    assert len(seen) == 3
    assert len({id(s) for s in seen}) == 3


async def test_a_quiet_round_logs_nothing(
    inf61_engine, inf61_session_factory, inf61_world, caplog
) -> None:
    await _unpaid_order(inf61_engine, inf61_session_factory, inf61_world)
    caplog.set_level(logging.INFO, logger="app.jobs")

    await _run(inf61_session_factory, EXPIRES_AT)

    assert caplog.records == []


# ── ล็อกและการแข่งกัน — สอง connection จริง ──────────────────────────────


async def test_locks_are_taken_posters_then_orders_then_payments(
    inf61_engine, inf61_session_factory, inf61_world
) -> None:
    _, order_id = await _unpaid_order(inf61_engine, inf61_session_factory, inf61_world)
    statements: list[str] = []

    def _record(conn, cursor, statement, parameters, context, executemany):
        if "FOR UPDATE" in statement:
            statements.append(statement.split("FROM ")[1].split()[0])

    event.listen(inf61_engine.sync_engine, "before_cursor_execute", _record)
    try:
        assert (await _run(inf61_session_factory, LATE)).cancelled == 1
    finally:
        event.remove(inf61_engine.sync_engine, "before_cursor_execute", _record)

    assert statements[:3] == ["posters", "orders", "payments"]


async def test_the_job_waits_on_the_poster_before_touching_the_order_row(
    inf61_engine, inf61_session_factory, inf61_world
) -> None:
    """ผู้ถือล็อก `posters` ต้องยังล็อก `orders` ได้ทันทีขณะ job รออยู่ — ถ้า job ล็อก
    `orders` ก่อน `NOWAIT` จะล้ม (= สูตร deadlock กับเส้นอื่นของระบบ)"""
    poster_id, order_id = await _unpaid_order(
        inf61_engine, inf61_session_factory, inf61_world
    )
    async with inf61_session_factory() as holder:
        await poster_repository.get_for_update(holder, poster_id)
        task = asyncio.create_task(_run(inf61_session_factory, LATE))
        try:
            await wait_for_lock_waiter()
            await holder.execute(
                select(Order.id)
                .where(Order.id == order_id)
                .with_for_update(nowait=True)
            )
        finally:
            await holder.rollback()
            result = await asyncio.wait_for(task, 10)

    assert result == job.CancelRoundResult(cancelled=1, failed=0)


async def _run_behind(factory, hold) -> job.CancelRoundResult:
    """ให้ `hold(session)` ถือทรานแซกชันค้าง → เริ่ม job → พิสูจน์ว่ารอล็อก → commit"""
    async with factory() as holder:
        await hold(holder)
        task = asyncio.create_task(_run(factory, LATE))
        try:
            await wait_for_lock_waiter()
            assert not task.done()
        finally:
            await holder.commit()
        return await asyncio.wait_for(task, 10)


async def test_race_claim_first_then_the_job_does_not_cancel(
    inf61_engine, inf61_session_factory, inf61_world
) -> None:
    poster_id, order_id = await _unpaid_order(
        inf61_engine, inf61_session_factory, inf61_world
    )

    async def _claim(session):
        await order_service.claim_payment(
            session, order_id, inf61_world.buyer_a_id, at=LATE
        )

    result = await _run_behind(inf61_session_factory, _claim)

    assert result == job.CancelRoundResult(cancelled=0, failed=0)
    order = await _order(inf61_session_factory, order_id)
    assert order.status is OrderStatus.PAYMENT_REVIEW
    assert await _poster_status(inf61_session_factory, poster_id) is (
        PosterStatus.reserved
    )


async def test_the_status_read_under_the_lock_decides_not_the_one_read_before(
    inf61_engine, inf61_session_factory, inf61_world
) -> None:
    """สถานะเปลี่ยนระหว่างรอล็อกโดย **ไม่มี** แถว payment มาช่วยกัน"""
    poster_id, order_id = await _unpaid_order(
        inf61_engine, inf61_session_factory, inf61_world
    )

    async def _cancel_elsewhere(session):
        await order_service.apply_order_transition(
            session,
            order_id,
            to_status=OrderStatus.CANCELLED,
            actor_user_id=None,
            reason="ทดสอบ",
            at=LATE,
        )

    result = await _run_behind(inf61_session_factory, _cancel_elsewhere)

    assert result == job.CancelRoundResult(cancelled=0, failed=0)
    assert (await _order(inf61_session_factory, order_id)).cancellation_reason == (
        "ทดสอบ"
    )
    assert await _poster_status(inf61_session_factory, poster_id) is (
        PosterStatus.reserved
    )


async def test_the_due_date_read_under_the_lock_decides_not_the_one_read_before(
    inf61_engine, inf61_session_factory, inf61_world
) -> None:
    poster_id, order_id = await _unpaid_order(
        inf61_engine, inf61_session_factory, inf61_world
    )

    async def _extend(session):
        await poster_repository.get_for_update(session, poster_id)
        await session.execute(
            update(Reservation)
            .where(Reservation.poster_id == poster_id)
            .values(expires_at=LATE)
        )

    result = await _run_behind(inf61_session_factory, _extend)

    assert result == job.CancelRoundResult(cancelled=0, failed=0)
    assert (await _order(inf61_session_factory, order_id)).status is (
        OrderStatus.AWAITING_PAYMENT
    )


class _HoldAfterLocks:
    """ครอบ `payment_repository.list_for_order()` — ครั้งแรกหยุดค้าง **หลังล็อก
    `posters → orders` แล้ว** จนกว่าเทสจะสั่ง `go`"""

    def __init__(self, monkeypatch) -> None:
        self._original = payment_repository.list_for_order
        self.calls = 0
        self.locked = asyncio.Event()
        self.go = asyncio.Event()
        monkeypatch.setattr(payment_repository, "list_for_order", self)

    async def __call__(self, session, order_id, **kwargs):
        self.calls += 1
        if self.calls == 1:
            self.locked.set()
            await self.go.wait()
        return await self._original(session, order_id, **kwargs)


async def test_race_cancel_first_then_the_real_claim_request_gets_409(
    real_client: AsyncClient,
    inf61_engine,
    inf61_session_factory,
    inf61_world,
    monkeypatch,
) -> None:
    poster_id, order_id = await _unpaid_order(
        inf61_engine, inf61_session_factory, inf61_world
    )
    hold = _HoldAfterLocks(monkeypatch)
    token = security.create_access_token(str(inf61_world.buyer_a_id))

    job_task = asyncio.create_task(_run(inf61_session_factory, LATE))
    claim_task = None
    try:
        await asyncio.wait_for(hold.locked.wait(), 5)
        claim_task = asyncio.create_task(
            real_client.post(
                f"/api/v1/orders/{order_id}/payment/claim",
                headers={"Authorization": f"Bearer {token}"},
            )
        )
        await wait_for_lock_waiter()
        assert not claim_task.done()
    finally:
        hold.go.set()
    result, response = await asyncio.wait_for(asyncio.gather(job_task, claim_task), 10)

    assert result == job.CancelRoundResult(cancelled=1, failed=0)
    assert response.status_code == 409, response.text
    assert response.json()["error_code"] == "ORDER_TRANSITION_NOT_ALLOWED"
    snapshot = await _snapshot(inf61_session_factory, poster_id, order_id)
    assert snapshot["order"][0] is OrderStatus.CANCELLED
    assert snapshot["poster"] is PosterStatus.available
    assert snapshot["payments"] == []


async def test_race_two_runners_cancel_exactly_once(
    inf61_engine, inf61_session_factory, inf61_world, monkeypatch
) -> None:
    poster_id, order_id = await _unpaid_order(
        inf61_engine, inf61_session_factory, inf61_world
    )
    before = await _snapshot(inf61_session_factory, poster_id, order_id)
    hold = _HoldAfterLocks(monkeypatch)

    first = asyncio.create_task(_run(inf61_session_factory, LATE))
    second = None
    try:
        await asyncio.wait_for(hold.locked.wait(), 5)
        second = asyncio.create_task(_run(inf61_session_factory, LATE))
        await wait_for_lock_waiter()
    finally:
        hold.go.set()
    results = await asyncio.wait_for(asyncio.gather(first, second), 10)

    assert sorted(r.cancelled for r in results) == [0, 1]
    assert [r.failed for r in results] == [0, 0]
    after = await _snapshot(inf61_session_factory, poster_id, order_id)
    assert after["history"] == before["history"] + 1
    assert after["reviews"] == before["reviews"] + 1
    assert after["outbox"] == before["outbox"] + 3


# ── log ไม่มี PII ────────────────────────────────────────────────────────


async def test_the_logs_carry_no_buyer_data_or_reason(
    inf61_engine, inf61_session_factory, inf61_world, caplog
) -> None:
    await _unpaid_order(inf61_engine, inf61_session_factory, inf61_world)
    caplog.set_level(logging.DEBUG, logger="app")

    await _run(inf61_session_factory, LATE)

    logged = "\n".join(r.getMessage() for r in caplog.records)
    assert "unpaid order cancelled" in logged
    for secret in (
        str(inf61_world.buyer_a_id),
        ADDRESS.recipient_name,
        ADDRESS.recipient_phone,
        ADDRESS.address_line,
        "example.test",
        REASON,
    ):
        assert secret not in logged


# ── ลูปจริงกับขั้นจริง ───────────────────────────────────────────────────


async def test_the_real_loop_runs_both_real_steps(
    inf61_engine, inf61_session_factory, inf61_world
) -> None:
    """ไม่ปลอมขั้นไหนเลย — ลูปกลืน exception ลง log ⇒ ถ้าลายเซ็นสองฝั่งคลาดกัน
    เทสที่ปลอมขั้นเขียวหมดแต่ของจริงไม่เคยรัน"""
    now = datetime.now(UTC)
    held_poster = await seed_poster(
        inf61_engine, inf61_world, status=PosterStatus.available, label="held"
    )
    async with inf61_session_factory() as session:
        await order_service.reserve_listing(
            session,
            held_poster,
            buyer_user_id=inf61_world.buyer_b_id,
            at=now - timedelta(days=1),
        )
        await session.commit()
    due_poster, due_order = await _unpaid_order(
        inf61_engine, inf61_session_factory, inf61_world, label="due"
    )
    async with inf61_session_factory() as session:
        await session.execute(
            update(Reservation)
            .where(Reservation.poster_id == due_poster)
            .values(expires_at=now - timedelta(minutes=GRACE + 1))
        )
        await session.commit()

    async def _until_cancelled() -> None:
        while (
            await _order(inf61_session_factory, due_order)
        ).status is not OrderStatus.CANCELLED:
            await asyncio.sleep(0.02)

    task = asyncio.create_task(
        run_release_loop(
            inf61_session_factory, interval_seconds=3600, cancel_grace_minutes=GRACE
        )
    )
    try:
        await asyncio.wait_for(_until_cancelled(), 5)
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    # ขั้นปล่อยรันก่อนขั้นยกเลิกในรอบเดียวกัน ⇒ ถึงตรงนี้ต้องเสร็จแล้วทั้งคู่
    assert (
        await _poster_status(inf61_session_factory, held_poster)
        is PosterStatus.available
    )
    assert (
        await _poster_status(inf61_session_factory, due_poster)
        is PosterStatus.available
    )
