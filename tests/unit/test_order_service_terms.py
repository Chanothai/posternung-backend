"""`create_order()` กับหลักฐานการยอมรับเงื่อนไข — SCR-08 AC-19 · ADR-0038 D2/D3

ฉบับปัจจุบันอ่านจาก `settings.TERMS_VERSION` เสมอ — **ห้ามเขียนค่า `"beta-1"` ซ้ำในเทสนี้**
(เทสที่ต้องการ "ฉบับอื่น" ใช้ monkeypatch ค่า config แล้วอ้างผ่าน `settings`)
"""

from __future__ import annotations

import uuid
from datetime import timedelta

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.exceptions import ReservationNotFound, TermsVersionMismatch
from app.models.enums import PosterStatus, ReservationStatus
from app.models.order import Order
from app.services import order_service
from tests.unit.test_order_service import (
    NOW,
    _a_listing,
    _a_seller,
    _a_user,
    _an_address,
    _reserve_and_order,
)


async def _reserved(db_session: AsyncSession):
    seller = await _a_seller(db_session)
    poster = await _a_listing(db_session, seller)
    buyer = await _a_user(db_session, "buyer")
    reservation, _ = await order_service.reserve_listing(
        db_session, poster.id, buyer_user_id=buyer.id, at=NOW
    )
    return poster, buyer, reservation


async def _order_count(session: AsyncSession) -> int:
    return await session.scalar(select(func.count()).select_from(Order))


async def test_the_accepted_version_and_the_server_time_are_stored_on_the_order(
    db_session: AsyncSession,
) -> None:
    _, buyer, reservation = await _reserved(db_session)
    accepted_at = NOW + timedelta(minutes=3)

    order = await order_service.create_order(
        db_session,
        reservation.id,
        buyer_user_id=buyer.id,
        shipping_address=_an_address(),
        terms_version=settings.TERMS_VERSION,
        at=accepted_at,
    )

    assert order.terms_version == settings.TERMS_VERSION
    assert order.terms_accepted_at == accepted_at


async def test_a_different_version_is_refused_before_anything_is_written(
    db_session: AsyncSession,
) -> None:
    poster, buyer, reservation = await _reserved(db_session)
    before = await _order_count(db_session)

    with pytest.raises(TermsVersionMismatch) as caught:
        await order_service.create_order(
            db_session,
            reservation.id,
            buyer_user_id=buyer.id,
            shipping_address=_an_address(),
            terms_version="not-the-current-version-xyz",
            at=NOW,
        )

    assert await _order_count(db_session) == before
    # การจองยังอยู่ (ไม่ถูก converted) และของยังถูกกันไว้
    await db_session.refresh(reservation)
    assert reservation.status is ReservationStatus.active
    await db_session.refresh(poster)
    assert poster.status is PosterStatus.reserved
    # ไม่ echo ค่าที่ส่งมา และไม่บอกฉบับปัจจุบัน
    assert caught.value.details is None
    assert "not-the-current-version-xyz" not in caught.value.message
    assert settings.TERMS_VERSION not in caught.value.message


@pytest.mark.parametrize(
    "wrong",
    [
        pytest.param(lambda: settings.TERMS_VERSION.upper() + "x", id="different"),
        pytest.param(lambda: f" {settings.TERMS_VERSION}", id="leading-space"),
        pytest.param(lambda: f"{settings.TERMS_VERSION} ", id="trailing-space"),
        pytest.param(lambda: settings.TERMS_VERSION[:-1], id="prefix-of-current"),
    ],
)
async def test_the_comparison_is_exact_not_normalised(
    db_session: AsyncSession, wrong
) -> None:
    _, buyer, reservation = await _reserved(db_session)
    with pytest.raises(TermsVersionMismatch):
        await order_service.create_order(
            db_session,
            reservation.id,
            buyer_user_id=buyer.id,
            shipping_address=_an_address(),
            terms_version=wrong(),
            at=NOW,
        )


async def test_the_version_is_checked_before_the_reservation_is_even_looked_up(
    db_session: AsyncSession,
) -> None:
    """ADR-0038 D3 "ตรวจก่อนอย่างอื่น" — การจองที่ไม่มี/ของคนอื่น/หมดอายุ + ฉบับผิด ⇒ ต้องได้
    `TermsVersionMismatch` ไม่ใช่ข้อผิดพลาดของการจอง (ลำดับของ error เป็นส่วนของสัญญา)
    """
    _, buyer, reservation = await _reserved(db_session)
    stranger = await _a_user(db_session, "stranger")
    reservation.expires_at = NOW - timedelta(minutes=1)
    await db_session.flush()

    for reservation_id, who in (
        (uuid.uuid4(), buyer),  # ไม่มีอยู่
        (reservation.id, stranger),  # ของคนอื่น
        (reservation.id, buyer),  # หมดอายุ
    ):
        with pytest.raises(TermsVersionMismatch):
            await order_service.create_order(
                db_session,
                reservation_id,
                buyer_user_id=who.id,
                shipping_address=_an_address(),
                terms_version="stale",
                at=NOW,
            )

    # ควบคุม: ฉบับถูก + การจองไม่มี ⇒ ได้ error ของการจองตามเดิม (เทสไม่โมฆะ)
    with pytest.raises(ReservationNotFound):
        await order_service.create_order(
            db_session,
            uuid.uuid4(),
            buyer_user_id=buyer.id,
            shipping_address=_an_address(),
            terms_version=settings.TERMS_VERSION,
            at=NOW,
        )


async def test_the_current_version_comes_only_from_config(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, buyer, reservation = await _reserved(db_session)
    old = settings.TERMS_VERSION
    monkeypatch.setattr(settings, "TERMS_VERSION", "next-version")

    with pytest.raises(TermsVersionMismatch):
        await order_service.create_order(
            db_session,
            reservation.id,
            buyer_user_id=buyer.id,
            shipping_address=_an_address(),
            terms_version=old,
            at=NOW,
        )
    order = await order_service.create_order(
        db_session,
        reservation.id,
        buyer_user_id=buyer.id,
        shipping_address=_an_address(),
        terms_version="next-version",
        at=NOW,
    )
    assert order.terms_version == "next-version"


# ══════════════════════════════════════════════════════════════════════════
# CHECK ระดับ DB — ADR-0038 D2
# ══════════════════════════════════════════════════════════════════════════


async def test_the_db_refuses_a_version_without_a_time_and_a_time_without_a_version(
    db_session: AsyncSession,
) -> None:
    seller = await _a_seller(db_session)
    buyer = await _a_user(db_session, "buyer")
    order = await _reserve_and_order(
        db_session, await _a_listing(db_session, seller), buyer
    )

    for sql in (
        "UPDATE orders SET terms_version = NULL WHERE id = :id",
        "UPDATE orders SET terms_accepted_at = NULL WHERE id = :id",
    ):
        with pytest.raises(
            IntegrityError, match="terms_version_pairs_with_accepted_at"
        ):
            async with db_session.begin_nested():
                await db_session.execute(text(sql), {"id": order.id})

    # ทั้งคู่ว่างพร้อมกัน = แถวเก่าก่อน ADR-0038 · ต้องผ่าน
    await db_session.execute(
        text(
            "UPDATE orders SET terms_version = NULL, terms_accepted_at = NULL "
            "WHERE id = :id"
        ),
        {"id": order.id},
    )


async def test_orders_without_terms_evidence_stay_null_nothing_is_backfilled(
    db_session: AsyncSession,
) -> None:
    """แถวที่สร้างก่อน ADR-0038 (จัดฉากตรง ไม่ผ่าน service) ต้องอ่านกลับเป็น NULL ทั้งคู่"""
    from tests.unit.test_order_list_service import _a_seller as _seller
    from tests.unit.test_order_list_service import _a_user as _user
    from tests.unit.test_order_list_service import _seed_order

    seller = await _seller(db_session)
    buyer = await _user(db_session, "old")
    old = await _seed_order(db_session, seller, buyer)

    row = (
        await db_session.execute(
            select(Order.terms_version, Order.terms_accepted_at).where(
                Order.id == old.id
            )
        )
    ).one()
    assert row == (None, None)
