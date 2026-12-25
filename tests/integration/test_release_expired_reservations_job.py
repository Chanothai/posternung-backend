"""INF-61 — ตัวปล่อยการจองที่หมดเวลา (`app/jobs/release_expired_reservations.py`) กับ DB จริง

ทุกเทสที่นี่ commit จริงลง `poster_nung_test` และใช้ connection แยกต่อฝั่ง (เทส race
ต้องมองเห็นกันข้าม connection) · **เทส race ไม่มี sleep** — ฝั่งหนึ่งถือล็อกด้วย event
(`_Holder`) อีกฝั่งเริ่มแล้ว `wait_for_lock_waiter()` พิสูจน์ว่าไปรอล็อกจริงก่อนปล่อย

🔴 ฉาก BR-P9 **จัดมือ** — เส้นแจ้งโอนเป็นของ SCR-08 ซึ่งยังไม่มี ทางจริงที่ทำให้
การจอง `active` มีออร์เดอร์ที่แจ้งโอนแล้วจึงยังไม่มีในระบบ · เทสด้านล่างเลย
สร้างออร์เดอร์ผ่าน `create_order()` จริงแล้ว **ย้อน** การจองกลับเป็น `active` เอง
เพื่อพิสูจน์ว่าตัวรันไม่ปล่อยของที่ถูกแจ้งโอนไปแล้ว — สภาพนี้ไม่ได้เกิดจากเส้นทางจริง
และเทสนี้**พิสูจน์ไม่ได้**ว่าเส้นแจ้งโอนของ SCR-08 จะเรียกด่านนี้ถูก (ต้องมีเทสของ
SCR-08 เอง)
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from datetime import timedelta

import pytest
from sqlalchemy import func, select, update

from app.core.config import settings
from app.core.exceptions import ReservationNotActive
from app.jobs import release_expired_reservations as job
from app.models.enums import (
    OrderStatus,
    PaymentStatus,
    PosterStatus,
    ReservationStatus,
)
from app.models.order import Order
from app.models.payment import Payment
from app.models.platform import NotificationOutbox
from app.models.poster import Poster
from app.models.poster_attribute_review import PosterAttributeReview
from app.models.reservation import Reservation
from app.repositories import reservation_repository
from app.services import order_service
from tests.release_job_support import (
    ADDRESS,
    AFTER_EXPIRY,
    BEFORE_EXPIRY,
    EXPIRES_AT,
    seed_poster,
    seed_reservation,
    wait_for_lock_waiter,
)


class _Holder:
    """ครอบ `release_due_reservations()` — การเรียกครั้งแรก **หยุดค้างหลังล็อก `posters`
    แล้ว** จนกว่าเทสจะสั่ง `go` (ตัวรันเรียกมันหลัง `get_for_update()` เสมอ) · การเรียก
    ครั้งต่อไปผ่านตรง ๆ"""

    def __init__(self, original) -> None:
        self._original = original
        self.calls = 0
        self.locked = asyncio.Event()
        self.go = asyncio.Event()

    async def __call__(self, session, *, poster_id, at):
        self.calls += 1
        if self.calls == 1:
            self.locked.set()
            await self.go.wait()
        return await self._original(session, poster_id=poster_id, at=at)


@pytest.fixture
def holder(monkeypatch: pytest.MonkeyPatch) -> _Holder:
    h = _Holder(order_service.release_due_reservations)
    monkeypatch.setattr(order_service, "release_due_reservations", h)
    return h


async def _reservations(factory, poster_id) -> list[Reservation]:
    async with factory() as session:
        rows = await session.execute(
            select(Reservation).where(Reservation.poster_id == poster_id)
        )
        return list(rows.scalars())


async def _poster_status(factory, poster_id) -> PosterStatus:
    async with factory() as session:
        return (await session.get(Poster, poster_id)).status


async def _count(factory, model, *where) -> int:
    async with factory() as session:
        return await session.scalar(
            select(func.count()).select_from(model).where(*where)
        )


async def _status_reviews(factory, poster_id) -> list[PosterAttributeReview]:
    async with factory() as session:
        rows = await session.execute(
            select(PosterAttributeReview)
            .where(
                PosterAttributeReview.poster_id == poster_id,
                PosterAttributeReview.field == "status",
            )
            .order_by(
                PosterAttributeReview.reviewed_at, PosterAttributeReview.created_at
            )
        )
        return list(rows.scalars())


async def _reserved_poster_with_expired_reservation(
    engine, world, *, label=""
) -> tuple:
    poster_id = await seed_poster(
        engine, world, status=PosterStatus.reserved, label=label
    )
    reservation_id = await seed_reservation(engine, poster_id, world.buyer_a_id)
    return poster_id, reservation_id


# ══════════════════════════════════════════════════════════════════════════
# พฤติกรรมพื้นฐาน
# ══════════════════════════════════════════════════════════════════════════


async def test_an_expired_reservation_is_released_by_the_round(
    inf61_engine, inf61_session_factory, inf61_world
) -> None:
    poster_id, reservation_id = await _reserved_poster_with_expired_reservation(
        inf61_engine, inf61_world
    )

    result = await job.release_expired_once(inf61_session_factory, at=AFTER_EXPIRY)

    assert result == job.RoundResult(released=1, failed=0)
    assert (
        await _poster_status(inf61_session_factory, poster_id) is PosterStatus.available
    )
    [reservation] = await _reservations(inf61_session_factory, poster_id)
    assert reservation.id == reservation_id
    assert reservation.status is ReservationStatus.expired
    # ร่องรอยผ่านประตูของเครื่อง listing — ผู้เปลี่ยนคือ "system" (A1-D5)
    [review] = await _status_reviews(inf61_session_factory, poster_id)
    assert (review.value_before, review.value_after) == ("reserved", "available")
    assert review.reviewed_by == "system"


async def test_a_reservation_that_has_not_expired_is_left_alone(
    inf61_engine, inf61_session_factory, inf61_world
) -> None:
    poster_id, _ = await _reserved_poster_with_expired_reservation(
        inf61_engine, inf61_world
    )

    # `at` น้อยกว่า expires_at → ยังไม่หมดเวลา
    result = await job.release_expired_once(inf61_session_factory, at=BEFORE_EXPIRY)

    assert result == job.RoundResult(released=0, failed=0)
    assert (
        await _poster_status(inf61_session_factory, poster_id) is PosterStatus.reserved
    )
    [reservation] = await _reservations(inf61_session_factory, poster_id)
    assert reservation.status is ReservationStatus.active
    assert await _status_reviews(inf61_session_factory, poster_id) == []


async def test_the_boundary_expires_at_equal_to_at_counts_as_expired(
    inf61_engine, inf61_session_factory, inf61_world
) -> None:
    """`expires_at == at` = หมดเวลาแล้ว (ตรงกับ `create_order()` ที่ปฏิเสธเมื่อ
    `expires_at <= at`) — และ `at` น้อยกว่าหนึ่งไมโครวินาทีต้องยังไม่หมด"""
    poster_id, _ = await _reserved_poster_with_expired_reservation(
        inf61_engine, inf61_world
    )

    just_before = await job.release_expired_once(
        inf61_session_factory, at=EXPIRES_AT - timedelta(microseconds=1)
    )
    assert just_before.released == 0
    assert (
        await _poster_status(inf61_session_factory, poster_id) is PosterStatus.reserved
    )

    exactly = await job.release_expired_once(inf61_session_factory, at=EXPIRES_AT)
    assert exactly.released == 1
    assert (
        await _poster_status(inf61_session_factory, poster_id) is PosterStatus.available
    )


async def test_a_second_run_changes_nothing(
    inf61_engine, inf61_session_factory, inf61_world
) -> None:
    poster_id, _ = await _reserved_poster_with_expired_reservation(
        inf61_engine, inf61_world
    )
    await job.release_expired_once(inf61_session_factory, at=AFTER_EXPIRY)

    def _snapshot():
        return asyncio.gather(
            _status_reviews(inf61_session_factory, poster_id),
            _count(
                inf61_session_factory,
                NotificationOutbox,
                NotificationOutbox.template_key == "listing_available_seller",
                NotificationOutbox.payload["poster_id"].astext == str(poster_id),
            ),
            _reservations(inf61_session_factory, poster_id),
        )

    reviews_1, outbox_1, reservations_1 = await _snapshot()
    again = await job.release_expired_once(inf61_session_factory, at=AFTER_EXPIRY)
    reviews_2, outbox_2, reservations_2 = await _snapshot()

    assert again == job.RoundResult(released=0, failed=0)
    assert [r.id for r in reviews_2] == [r.id for r in reviews_1]
    assert len(reviews_2) == 1
    assert outbox_2 == outbox_1 == 1
    assert [(r.id, r.status) for r in reservations_2] == [
        (r.id, r.status) for r in reservations_1
    ]


async def test_work_list_is_ids_of_every_poster_with_an_active_reservation_regardless_of_time(
    inf61_engine, inf61_session_factory, inf61_world
) -> None:
    stale, _ = await _reserved_poster_with_expired_reservation(
        inf61_engine, inf61_world, label="stale"
    )
    fresh = await seed_poster(
        inf61_engine, inf61_world, status=PosterStatus.reserved, label="fresh"
    )
    await seed_reservation(
        inf61_engine,
        fresh,
        inf61_world.buyer_a_id,
        expires_at=EXPIRES_AT + timedelta(days=365),
    )
    done = await seed_poster(
        inf61_engine, inf61_world, status=PosterStatus.available, label="done"
    )
    await seed_reservation(
        inf61_engine,
        done,
        inf61_world.buyer_a_id,
        status=ReservationStatus.expired,
    )
    sold = await seed_poster(
        inf61_engine, inf61_world, status=PosterStatus.reserved, label="converted"
    )
    await seed_reservation(
        inf61_engine,
        sold,
        inf61_world.buyer_a_id,
        status=ReservationStatus.converted,
    )

    async with inf61_session_factory() as session:
        ids = await reservation_repository.list_poster_ids_with_active_reservation(
            session
        )

    assert {stale, fresh} <= set(ids)
    assert done not in ids and sold not in ids
    assert len(ids) == len(set(ids))  # distinct


# ══════════════════════════════════════════════════════════════════════════
# BR-P9 (ฉากจัดมือ) และออร์เดอร์
# ══════════════════════════════════════════════════════════════════════════


async def _order_on_reservation(engine, factory, world, poster_id, reservation_id):
    """สร้างออร์เดอร์ผ่าน `create_order()` จริง แล้ว **ย้อน** การจองกลับเป็น `active`
    (จัดมือ — ดู docstring ของไฟล์) คืน order_id"""
    async with factory() as session:
        order = await order_service.create_order(
            session,
            reservation_id,
            buyer_user_id=world.buyer_a_id,
            shipping_address=ADDRESS,
            terms_version=settings.TERMS_VERSION,
            at=BEFORE_EXPIRY,
        )
        await session.commit()
        order_id = order.id
    async with factory() as session:
        await session.execute(
            update(Reservation)
            .where(Reservation.id == reservation_id)
            .values(status=ReservationStatus.active)
        )
        await session.commit()
    return order_id


@pytest.mark.parametrize(
    "scene, expect_released",
    [
        # 🔴 SCR-08 critic M-2: ฉากนี้สร้างด้วย `claim_payment()` จริง (ไม่จัดฉาก status ด้วยมือ)
        ("claimed_via_service", 0),
        ("order_in_payment_review", 0),
        ("payment_claimed", 0),
        # ตัวควบคุม: ออร์เดอร์ยังไม่แจ้งโอน → ด่านไม่ทำงาน → ปล่อยตามปกติ
        # (พิสูจน์ว่าสองฉากข้างบนไม่รอดเพราะเหตุอื่น เช่นเวลาหรือล็อก)
        ("order_awaiting_payment_control", 1),
    ],
)
async def test_br_p9_a_reservation_whose_buyer_already_claimed_the_transfer_is_never_released(
    inf61_engine, inf61_session_factory, inf61_world, scene, expect_released
) -> None:
    poster_id, reservation_id = await _reserved_poster_with_expired_reservation(
        inf61_engine, inf61_world
    )
    order_id = await _order_on_reservation(
        inf61_engine, inf61_session_factory, inf61_world, poster_id, reservation_id
    )
    async with inf61_session_factory() as session:
        if scene == "claimed_via_service":
            await order_service.claim_payment(
                session, order_id, inf61_world.buyer_a_id, at=BEFORE_EXPIRY
            )
        elif scene == "order_in_payment_review":
            await session.execute(
                update(Order)
                .where(Order.id == order_id)
                .values(status=OrderStatus.PAYMENT_REVIEW)
            )
        elif scene == "payment_claimed":
            session.add(
                Payment(
                    order_id=order_id,
                    status=PaymentStatus.CLAIMED,
                    amount_expected=4500,
                    amount_claimed=4500,
                    claimed_transferred_at=BEFORE_EXPIRY,
                )
            )
        await session.commit()

    result = await job.release_expired_once(inf61_session_factory, at=AFTER_EXPIRY)

    assert result == job.RoundResult(released=expect_released, failed=0)
    expected_reservation = (
        ReservationStatus.expired if expect_released else ReservationStatus.active
    )
    expected_poster = (
        PosterStatus.available if expect_released else PosterStatus.reserved
    )
    [reservation] = await _reservations(inf61_session_factory, poster_id)
    assert reservation.status is expected_reservation
    assert await _poster_status(inf61_session_factory, poster_id) is expected_poster


async def test_a_listing_with_an_order_created_through_the_real_path_is_untouched_as_time_passes(
    inf61_engine, inf61_session_factory, inf61_world
) -> None:
    """reserve → create_order จริงทั้งคู่ (ไม่จัดมือ) แล้วเวลาผ่านไปหลายชั่วโมง"""
    poster_id = await seed_poster(
        inf61_engine, inf61_world, status=PosterStatus.available
    )
    async with inf61_session_factory() as session:
        reserved = await order_service.reserve_listing(
            session, poster_id, buyer_user_id=inf61_world.buyer_a_id, at=BEFORE_EXPIRY
        )
        await session.commit()
        reservation_id = reserved.reservation.id
    async with inf61_session_factory() as session:
        order = await order_service.create_order(
            session,
            reservation_id,
            buyer_user_id=inf61_world.buyer_a_id,
            shipping_address=ADDRESS,
            terms_version=settings.TERMS_VERSION,
            at=BEFORE_EXPIRY,
        )
        await session.commit()
        order_id = order.id
    reviews_before = await _status_reviews(inf61_session_factory, poster_id)

    result = await job.release_expired_once(
        inf61_session_factory, at=BEFORE_EXPIRY + timedelta(hours=5)
    )

    assert result == job.RoundResult(released=0, failed=0)
    assert (
        await _poster_status(inf61_session_factory, poster_id) is PosterStatus.reserved
    )
    [reservation] = await _reservations(inf61_session_factory, poster_id)
    assert reservation.status is ReservationStatus.converted
    async with inf61_session_factory() as session:
        order = await session.get(Order, order_id)
    assert order.status is OrderStatus.AWAITING_PAYMENT
    assert [r.id for r in await _status_reviews(inf61_session_factory, poster_id)] == [
        r.id for r in reviews_before
    ]


# ══════════════════════════════════════════════════════════════════════════
# ใบล้มไม่หยุดใบอื่น · log
# ══════════════════════════════════════════════════════════════════════════


async def _three_expired_posters(engine, world) -> list[uuid.UUID]:
    ids = []
    for label in ("one", "two", "three"):
        poster_id, _ = await _reserved_poster_with_expired_reservation(
            engine, world, label=label
        )
        ids.append(poster_id)
    return ids


def _fail_after_working_on(monkeypatch, victim: uuid.UUID, message: str) -> None:
    """ให้ `release_due_reservations()` ของใบ `victim` **ทำงานจริงเสร็จก่อนแล้วค่อยล้ม**
    — การเขียนครึ่งทางต้องถูก rollback ไม่ใช่ถูก commit ไปกับใบอื่น"""
    original = order_service.release_due_reservations

    async def _flaky(session, *, poster_id, at):
        released = await original(session, poster_id=poster_id, at=at)
        if poster_id == victim:
            raise RuntimeError(message)
        return released

    monkeypatch.setattr(order_service, "release_due_reservations", _flaky)


async def test_a_failing_poster_does_not_stop_the_others_and_is_rolled_back(
    inf61_engine,
    inf61_session_factory,
    inf61_world,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ids = sorted(await _three_expired_posters(inf61_engine, inf61_world))
    first, middle, last = (
        ids  # รอบเรียงตาม poster_id → ใบกลางล้ม สองใบข้าง ๆ ต้องสำเร็จ
    )
    _fail_after_working_on(monkeypatch, middle, "boom")

    result = await job.release_expired_once(inf61_session_factory, at=AFTER_EXPIRY)

    assert result == job.RoundResult(released=2, failed=1)
    assert await _poster_status(inf61_session_factory, first) is PosterStatus.available
    assert await _poster_status(inf61_session_factory, last) is PosterStatus.available
    # ใบที่ล้ม: การเขียนครึ่งทาง (reservation=expired · poster=available) ต้องไม่หลุดไป commit
    assert await _poster_status(inf61_session_factory, middle) is PosterStatus.reserved
    [reservation] = await _reservations(inf61_session_factory, middle)
    assert reservation.status is ReservationStatus.active
    assert await _status_reviews(inf61_session_factory, middle) == []


async def test_failure_log_names_the_poster_and_exception_class_but_never_its_message(
    inf61_engine,
    inf61_session_factory,
    inf61_world,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO, logger="app.jobs")
    poster_id, _ = await _reserved_poster_with_expired_reservation(
        inf61_engine, inf61_world
    )
    _fail_after_working_on(monkeypatch, poster_id, "SECRET-message-9f3a")

    await job.release_expired_once(inf61_session_factory, at=AFTER_EXPIRY)

    logged = "\n".join(r.getMessage() for r in caplog.records)
    assert str(poster_id) in logged
    assert "RuntimeError" in logged
    assert "SECRET-message-9f3a" not in logged
    # ไม่มี traceback ติดไปกับ record ใด ๆ (traceback มีข้อความ exception)
    assert all(r.exc_info is None and not r.exc_text for r in caplog.records)
    # ไม่มี user id
    assert str(inf61_world.buyer_a_id) not in logged


async def test_release_log_names_poster_and_reservation_and_a_quiet_round_logs_nothing(
    inf61_engine,
    inf61_session_factory,
    inf61_world,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO, logger="app.jobs")
    poster_id, reservation_id = await _reserved_poster_with_expired_reservation(
        inf61_engine, inf61_world
    )

    await job.release_expired_once(inf61_session_factory, at=AFTER_EXPIRY)
    logged = [r.getMessage() for r in caplog.records]
    assert logged == [f"released poster_id={poster_id} reservation_id={reservation_id}"]

    caplog.clear()
    await job.release_expired_once(inf61_session_factory, at=AFTER_EXPIRY)
    assert caplog.records == []  # รอบที่ไม่มีอะไรทำต้องเงียบ


# ══════════════════════════════════════════════════════════════════════════
# race จริงข้าม connection — ไม่มี sleep
# ══════════════════════════════════════════════════════════════════════════


async def test_race_job_holds_the_lock_while_reserve_listing_waits_then_reserves_the_freed_poster(
    inf61_engine, inf61_session_factory, inf61_world, holder: _Holder
) -> None:
    poster_id, old_reservation_id = await _reserved_poster_with_expired_reservation(
        inf61_engine, inf61_world
    )

    async def _reserve():
        async with inf61_session_factory() as session:
            result = await order_service.reserve_listing(
                session,
                poster_id,
                buyer_user_id=inf61_world.buyer_b_id,
                at=AFTER_EXPIRY,
            )
            await session.commit()
            return result

    job_task = asyncio.create_task(
        job.release_expired_once(inf61_session_factory, at=AFTER_EXPIRY)
    )
    try:
        await asyncio.wait_for(holder.locked.wait(), 5)
        reserve_task = asyncio.create_task(_reserve())
        await wait_for_lock_waiter()
    finally:
        holder.go.set()
    round_result, reserved = await asyncio.gather(job_task, reserve_task)

    assert round_result == job.RoundResult(released=1, failed=0)
    assert reserved.created is True
    assert (
        await _poster_status(inf61_session_factory, poster_id) is PosterStatus.reserved
    )
    by_id = {r.id: r for r in await _reservations(inf61_session_factory, poster_id)}
    assert by_id[old_reservation_id].status is ReservationStatus.expired
    active = [r for r in by_id.values() if r.status is ReservationStatus.active]
    assert [r.user_id for r in active] == [inf61_world.buyer_b_id]
    assert [
        (r.value_before, r.value_after)
        for r in await _status_reviews(inf61_session_factory, poster_id)
    ] == [("reserved", "available"), ("available", "reserved")]


async def test_race_reserve_listing_holds_the_lock_while_the_job_waits_and_must_not_release_the_new_reservation(
    inf61_engine, inf61_session_factory, inf61_world
) -> None:
    poster_id, old_reservation_id = await _reserved_poster_with_expired_reservation(
        inf61_engine, inf61_world
    )
    async with inf61_session_factory() as reserving:
        # reserve_listing ปล่อยการจองเก่าเอง (lazy) แล้วจองใหม่ให้ผู้ซื้ออีกคน — ยังไม่ commit
        reserved = await order_service.reserve_listing(
            reserving,
            poster_id,
            buyer_user_id=inf61_world.buyer_b_id,
            at=AFTER_EXPIRY,
        )
        job_task = asyncio.create_task(
            job.release_expired_once(inf61_session_factory, at=AFTER_EXPIRY)
        )
        try:
            await wait_for_lock_waiter()
        finally:
            await reserving.commit()
    round_result = await job_task

    assert reserved.created is True
    assert round_result == job.RoundResult(released=0, failed=0)
    # ตัวรันเห็นการจองใหม่ (ยังไม่หมดเวลา) ใต้ล็อก → ไม่แตะ · ของต้องยัง reserved
    assert (
        await _poster_status(inf61_session_factory, poster_id) is PosterStatus.reserved
    )
    by_id = {r.id: r for r in await _reservations(inf61_session_factory, poster_id)}
    assert by_id[old_reservation_id].status is ReservationStatus.expired
    active = [r for r in by_id.values() if r.status is ReservationStatus.active]
    assert [r.user_id for r in active] == [inf61_world.buyer_b_id]


async def test_race_job_holds_the_lock_while_create_order_waits_and_create_order_is_refused(
    inf61_engine, inf61_session_factory, inf61_world, holder: _Holder
) -> None:
    """ต่างจาก `test_create_order_rereads_reservation_under_lock.py` ตรงที่ผู้ปล่อยคือ
    **ตัวรันจริง** (ไม่ใช่ตัวแทนที่เขียนมือ)"""
    poster_id, reservation_id = await _reserved_poster_with_expired_reservation(
        inf61_engine, inf61_world
    )

    async def _create_order():
        async with inf61_session_factory() as session:
            try:
                order = await order_service.create_order(
                    session,
                    reservation_id,
                    buyer_user_id=inf61_world.buyer_a_id,
                    shipping_address=ADDRESS,
                    terms_version=settings.TERMS_VERSION,
                    at=BEFORE_EXPIRY,
                )
                await session.commit()
                return order
            except Exception as exc:
                await session.rollback()
                return exc

    job_task = asyncio.create_task(
        job.release_expired_once(inf61_session_factory, at=AFTER_EXPIRY)
    )
    try:
        await asyncio.wait_for(holder.locked.wait(), 5)
        order_task = asyncio.create_task(_create_order())
        await wait_for_lock_waiter()
    finally:
        holder.go.set()
    round_result, order_result = await asyncio.gather(job_task, order_task)

    assert round_result == job.RoundResult(released=1, failed=0)
    assert isinstance(order_result, ReservationNotActive), order_result
    assert await _count(inf61_session_factory, Order, Order.poster_id == poster_id) == 0
    assert (
        await _poster_status(inf61_session_factory, poster_id) is PosterStatus.available
    )


async def test_race_two_runners_on_the_same_poster_leave_exactly_one_trace_row(
    inf61_engine, inf61_session_factory, inf61_world, holder: _Holder
) -> None:
    poster_id, _ = await _reserved_poster_with_expired_reservation(
        inf61_engine, inf61_world
    )

    first = asyncio.create_task(
        job.release_expired_once(inf61_session_factory, at=AFTER_EXPIRY)
    )
    second = None
    try:
        await asyncio.wait_for(holder.locked.wait(), 5)
        second = asyncio.create_task(
            job.release_expired_once(inf61_session_factory, at=AFTER_EXPIRY)
        )
        await wait_for_lock_waiter()
    finally:
        holder.go.set()
    results = await asyncio.gather(first, second)

    assert sorted(r.released for r in results) == [0, 1]
    assert all(r.failed == 0 for r in results)
    reviews = await _status_reviews(inf61_session_factory, poster_id)
    assert [(r.value_before, r.value_after) for r in reviews] == [
        ("reserved", "available")
    ]
    assert (
        await _count(
            inf61_session_factory,
            NotificationOutbox,
            NotificationOutbox.template_key == "listing_available_seller",
            NotificationOutbox.payload["poster_id"].astext == str(poster_id),
        )
        == 1
    )
    reservations = await _reservations(inf61_session_factory, poster_id)
    assert [r.status for r in reservations] == [ReservationStatus.expired]
