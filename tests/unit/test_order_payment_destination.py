"""นิยาม "เลยกำหนดชำระ" ที่เดียว + ตัวนับ "ออร์เดอร์ที่กำลังเห็นบัญชีรับโอน" (INF-46 · ADR-0035 A11-D4/D6)

`order_service.is_payment_overdue()` เป็นนิยามเดียวที่ `list_my_orders()`, `shows_payment_destination()` และ
`count_orders_showing_payment_destination()` ใช้ร่วมกัน — เส้นอ่านของผู้ซื้อ (รอบถัดไป) ต้องเรียกตัวเดียวกัน
เทสที่ **เทียบ list กับ count ทีละใบที่ขอบ** คือสิ่งที่จับ "เงื่อนไขชุดที่สอง"

ตัวนับเป็นของ lane ตั้งค่าบัญชี (`scripts/platform_settings/platform_settings_ops.py`) — เทสพฤติกรรมของ lane ที่ใช้ตัวนับ
อยู่ที่ `test_platform_settings_ops.py`
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.enums import OrderStatus
from app.services import order_service
from tests.unit.test_order_list_service import (
    _a_seller,
    _a_user,
    _seed_order,
)

AT = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)
SECOND = timedelta(seconds=1)


async def _count(session: AsyncSession) -> int:
    return await order_service.count_orders_showing_payment_destination(session, at=AT)


# --------------------------------------------------------------------------
# predicate
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "due_at,overdue",
    [
        (AT - SECOND, True),
        (
            AT,
            True,
        ),  # ขอบ `<=` — ตรงกับ create_order() (reservation.expires_at <= at = หมดแล้ว)
        (AT + timedelta(microseconds=1), False),
        (AT + SECOND, False),
        (None, False),  # ไม่มีการจอง = ไม่เลยกำหนด
    ],
)
def test_overdue_boundary_is_inclusive(due_at: datetime | None, overdue: bool) -> None:
    assert (
        order_service.is_payment_overdue(OrderStatus.AWAITING_PAYMENT, due_at, AT)
        is overdue
    )


@pytest.mark.parametrize(
    "status", [s for s in OrderStatus if s is not OrderStatus.AWAITING_PAYMENT]
)
def test_only_awaiting_payment_can_be_overdue_and_only_it_shows_the_destination(
    status: OrderStatus,
) -> None:
    assert order_service.is_payment_overdue(status, AT - SECOND, AT) is False
    assert order_service.shows_payment_destination(status, AT + SECOND, AT) is False
    assert order_service.shows_payment_destination(status, None, AT) is False


@pytest.mark.parametrize(
    "due_at,shows",
    [(AT - SECOND, False), (AT, False), (AT + SECOND, True), (None, True)],
)
def test_destination_is_shown_exactly_when_awaiting_and_not_overdue(
    due_at: datetime | None, shows: bool
) -> None:
    assert (
        order_service.shows_payment_destination(
            OrderStatus.AWAITING_PAYMENT, due_at, AT
        )
        is shows
    )


# --------------------------------------------------------------------------
# ตัวนับ — เทียบกับ list_my_orders() ทีละใบ
# --------------------------------------------------------------------------


async def test_count_is_zero_when_no_order_is_waiting_for_payment(
    db_session: AsyncSession,
) -> None:
    baseline = await _count(db_session)
    seller = await _a_seller(db_session)
    me = await _a_user(db_session, "me")
    for status in (
        OrderStatus.PAYMENT_REVIEW,
        OrderStatus.AWAITING_SHIPMENT,
        OrderStatus.CANCELLED,
    ):
        await _seed_order(db_session, seller, me, status=status, expires_at=AT + SECOND)
    assert await _count(db_session) == baseline


async def test_count_agrees_with_the_list_definition_at_every_edge(
    db_session: AsyncSession,
) -> None:
    """🔴 mutation: ใช้ `<` แทน `<=` ใน predicate · นับด้วยเงื่อนไขเวลาของตัวเอง · นับทุกสถานะที่ไม่จบ
    — แต่ละอย่างทำให้ตัวนับกับ `is_payment_overdue` ของ list ไม่ตรงกันที่ขอบใบใดใบหนึ่ง
    """
    baseline = await _count(db_session)
    seller = await _a_seller(db_session)
    me = await _a_user(db_session, "me")
    seeded = {
        "past": await _seed_order(db_session, seller, me, expires_at=AT - SECOND),
        "edge": await _seed_order(db_session, seller, me, expires_at=AT),
        "just_after": await _seed_order(
            db_session, seller, me, expires_at=AT + timedelta(microseconds=1)
        ),
        "future": await _seed_order(db_session, seller, me, expires_at=AT + SECOND),
        "no_reservation": await _seed_order(db_session, seller, me, expires_at=None),
        # สถานะอื่นที่ "ยังไม่จบ" ต้องไม่ถูกนับแม้การจองยังไม่หมด
        "review": await _seed_order(
            db_session,
            seller,
            me,
            status=OrderStatus.PAYMENT_REVIEW,
            expires_at=AT + SECOND,
        ),
    }

    items, _ = await order_service.list_my_orders(
        db_session, me.id, limit=50, offset=0, at=AT
    )
    by_id = {i.id: i for i in items}
    # list กับ predicate ต้องเห็นตรงกันที่ขอบก่อน (กัน list เองเพี้ยน)
    assert by_id[seeded["edge"].id].is_payment_overdue is True
    assert by_id[seeded["just_after"].id].is_payment_overdue is False

    visible_by_list = {
        o.id
        for name, o in seeded.items()
        if by_id[o.id].status == OrderStatus.AWAITING_PAYMENT.value
        and not by_id[o.id].is_payment_overdue
    }
    assert visible_by_list == {
        seeded[k].id for k in ("just_after", "future", "no_reservation")
    }
    assert await _count(db_session) - baseline == len(visible_by_list) == 3


async def test_count_moves_with_the_clock_it_is_given(db_session: AsyncSession) -> None:
    baseline_now = await _count(db_session)
    seller = await _a_seller(db_session)
    me = await _a_user(db_session, "me")
    await _seed_order(db_session, seller, me, expires_at=AT + SECOND)

    assert await _count(db_session) == baseline_now + 1
    later = await order_service.count_orders_showing_payment_destination(
        db_session, at=AT + SECOND
    )
    # ที่ขอบพอดีใบนั้นเลยกำหนดแล้ว (ขอบ `<=`) — ตัวนับต้องใช้ `at` ที่ส่งเข้ามา ไม่ใช่นาฬิกาของมันเอง
    assert later == baseline_now


async def test_count_covers_every_buyer_not_only_one(db_session: AsyncSession) -> None:
    baseline = await _count(db_session)
    seller = await _a_seller(db_session)
    first = await _a_user(db_session, "first")
    second = await _a_user(db_session, "second")
    await _seed_order(db_session, seller, first, expires_at=AT + SECOND)
    await _seed_order(db_session, seller, second, expires_at=AT + SECOND)
    assert await _count(db_session) == baseline + 2
