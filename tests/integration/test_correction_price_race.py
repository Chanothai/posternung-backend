"""INF-60 AC-4 — เส้นที่ 5 แก้ราคา ชนกับ `POST /listings/{id}/reserve` จริง สอง session จริง

ADR-0015 **A9-D6/D7** — ล็อกแถว `posters` เรียงตาม id แล้วตรวจแผนซ้ำใต้ล็อก · ทรงเดียวกับ
`test_reserve_listing_endpoint_race.py` (`real_client` = session+connection ต่อ request) แต่ฝั่ง
ที่สองคือ **`correction_entry.run()` ตัวจริง** บน session ของมันเอง (patch เฉพาะ
`app.core.database.async_session_maker` ให้ชี้ engine ของ DB ทดสอบ — ที่เหลือเป็นของจริงหมด)

สามเทส ตอบสามคำถามที่ต่างกัน:

1. **ล็อกของเส้นนี้บล็อกการจองจริงไหม** — จับสถานะ "correction ถือล็อกอยู่ใต้ทรานแซกชัน" แล้วยิงคำขอจอง
   พร้อมกัน ต้องเห็น backend ที่รอ lock จริงใน `pg_stat_activity` (ไม่ใช่แค่ช้า) แล้วจองสำเร็จ
   *หลัง* ราคา commit · ถอดล็อก (mutation) ⇒ ไม่มีการรอ ⇒ เทสแดง
2. **ถ้าการจองชนะก่อนได้ล็อก** (ผ่านด่านตอนยังว่าง · ถูกจองระหว่างรอ) ⇒ ต้องปฏิเสธใต้ล็อก ราคาไม่ถูกเขียน
3. **ยิงพร้อมกันเปล่า ๆ ไม่มี hook** — ต้องจบทั้งสองฝั่ง ไม่ค้าง ไม่ 500 และผลลัพธ์อยู่ในสองลำดับที่ถูกเท่านั้น

🔴 `real_client` พิสูจน์แล้วว่าชนกันจริง (`test_real_client_concurrent_locking.py`) — เทส 1 ใช้ตัวตรวจ
เดียวกันนั้นต่อ ไม่พิสูจน์ซ้ำ
"""

from __future__ import annotations

import asyncio
import time
import uuid
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pytest
from httpx import AsyncClient
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from app.core import security
from app.models.enums import PosterCondition, PosterStatus, ReservationStatus
from app.models.poster import Poster
from app.models.poster_attribute_review import PosterAttributeReview
from app.models.reservation import Reservation
from app.models.seller import SellerProfile
from app.models.user import User
from scripts.seed import correction_entry as mod
from scripts.seed._shared import PrecheckError
from tests.conftest import TEST_DATABASE_URL
from tests.integration.test_real_client_concurrent_locking import (
    _waiting_lock_seen_while_posters_row_is_held,
)
from tests.unit.test_correction_entry_run_harness import _args, _sheet

PUBLISHED_AT = datetime(2026, 1, 1, tzinfo=UTC)
VERIFIED_AT = datetime(2026, 1, 1, 6, 0, tzinfo=UTC)
APPROVED_AT = datetime(2026, 1, 2, tzinfo=UTC)
REVIEWED_AT = datetime(2026, 12, 22, 9, 0, tzinfo=UTC)

EMAIL_MARKER = "inf60-race-%@example.test"
POSTER_MARKER = "INF60 Race Target"
SELLER_MARKER = "ร้านแข่งแก้ราคา INF60"
WHY_PRICE = "ลดตามเกรดจริงของชิ้นนี้ (ขั้นละ 200 จากฐาน mint)"

OLD_PRICE = Decimal("1890.00")
NEW_PRICE = Decimal("1490.00")


async def _cleanup(engine) -> None:
    async with AsyncSession(engine, expire_on_commit=False) as session:
        poster_ids = select(Poster.id).where(Poster.title == POSTER_MARKER)
        await session.execute(
            delete(PosterAttributeReview).where(
                PosterAttributeReview.poster_id.in_(poster_ids)
            )
        )
        await session.execute(
            delete(Reservation).where(Reservation.poster_id.in_(poster_ids))
        )
        await session.execute(delete(Poster).where(Poster.title == POSTER_MARKER))
        await session.execute(
            delete(SellerProfile).where(SellerProfile.display_name == SELLER_MARKER)
        )
        await session.execute(delete(User).where(User.email.like(EMAIL_MARKER)))
        await session.commit()


async def _seed(engine) -> tuple[uuid.UUID, uuid.UUID]:
    """ใบที่ publish + เซ็นแล้ว ว่าง ราคา 1,890 — คืน (poster_id, buyer_id)"""
    async with AsyncSession(engine, expire_on_commit=False) as session:
        seller_user = User(
            email=f"inf60-race-seller-{uuid.uuid4().hex[:8]}@example.test",
            is_verified=True,
        )
        buyer = User(
            email=f"inf60-race-buyer-{uuid.uuid4().hex[:8]}@example.test",
            is_verified=True,
        )
        session.add_all([seller_user, buyer])
        await session.flush()
        seller = SellerProfile(
            user_id=seller_user.id,
            display_name=SELLER_MARKER,
            real_name="ผู้ขายทดสอบ",
            bank_name="ธนาคารทดสอบ",
            bank_account_name="ผู้ขายทดสอบ",
            bank_account_no="0000000000",
        )
        session.add(seller)
        await session.flush()
        poster = Poster(
            seller_id=seller.id,
            approved_at=APPROVED_AT,
            title=POSTER_MARKER,
            price=OLD_PRICE,
            shipping_fee=Decimal("0.00"),
            condition_grade=PosterCondition.very_fine,
            status=PosterStatus.available,
            published_at=PUBLISHED_AT,
            verified_at=VERIFIED_AT,
        )
        session.add(poster)
        await session.flush()
        await session.commit()
        return poster.id, buyer.id


def _correction_args(tmp_path: Path, poster_id: uuid.UUID):
    sheet = _sheet(
        tmp_path,
        [{"poster_uuid": str(poster_id), "price": "1490", "price_reason": WHY_PRICE}],
    )
    return _args(sheet, commit=True)


@pytest.fixture
def correction_session_factory(monkeypatch: pytest.MonkeyPatch):
    """`run()` เปิด session จาก `app.core.database.async_session_maker` — ชี้ไปที่ engine ของ DB
    ทดสอบ ⇒ connection ของ correction **คนละตัว** กับของ `real_client` ทุกคำขอ"""
    import app.core.database as db_mod

    engine = create_async_engine(TEST_DATABASE_URL)
    monkeypatch.setattr(
        db_mod,
        "async_session_maker",
        lambda: AsyncSession(engine, expire_on_commit=False),
    )
    yield engine  # ผู้ใช้ fixture เป็นคน `await engine.dispose()` (ใน finally ของเทส)


async def _read_state(engine, poster_id: uuid.UUID):
    async with AsyncSession(engine, expire_on_commit=False) as session:
        poster = await session.get(Poster, poster_id)
        reservations = (
            (
                await session.execute(
                    select(Reservation).where(Reservation.poster_id == poster_id)
                )
            )
            .scalars()
            .all()
        )
        audits = (
            (
                await session.execute(
                    # เฉพาะประวัติราคา — เส้นทางจองเขียนแถว `field='status'` ของตัวเองด้วย
                    select(PosterAttributeReview).where(
                        PosterAttributeReview.poster_id == poster_id,
                        PosterAttributeReview.field == "price",
                    )
                )
            )
            .scalars()
            .all()
        )
        return poster, list(reservations), list(audits)


def _hook_second_state_read(
    monkeypatch: pytest.MonkeyPatch, paused: asyncio.Event, release: asyncio.Event
) -> None:
    """หยุด `run()` ไว้ **ใต้ล็อก** (การอ่านสถานะซ้ำครั้งที่สอง เกิดหลัง `get_for_update()`)
    จนกว่าเทสจะสั่งปล่อย — แทนการ sleep แบบเดาเวลา"""
    original = mod._load_state
    calls = 0

    async def hooked(session, poster_ids):
        nonlocal calls
        result = await original(session, poster_ids)
        calls += 1
        if calls == 2:
            paused.set()
            await asyncio.wait_for(release.wait(), timeout=30)
        return result

    monkeypatch.setattr(mod, "_load_state", hooked)


# ══════════════════════════════════════════════════════════════════════════
# 1 — ล็อกของเส้นนี้บล็อกคำขอจองจริง (backend รอ lock จริง) แล้วจองสำเร็จหลังราคา commit
# ══════════════════════════════════════════════════════════════════════════


async def test_a_reserve_fired_while_the_price_is_being_committed_waits_on_the_row_lock(
    real_client: AsyncClient,
    correction_session_factory,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    engine = correction_session_factory
    try:
        await _cleanup(engine)
        poster_id, buyer_id = await _seed(engine)
        token = security.create_access_token(str(buyer_id))
        args = _correction_args(tmp_path, poster_id)
        paused, release = asyncio.Event(), asyncio.Event()
        _hook_second_state_read(monkeypatch, paused, release)

        correction = asyncio.create_task(mod.run(args, "race", now=REVIEWED_AT))
        await asyncio.wait_for(
            paused.wait(), timeout=15
        )  # correction ถือล็อกอยู่ตอนนี้

        reserve = asyncio.create_task(
            real_client.post(
                f"/api/v1/listings/{poster_id}/reserve",
                headers={"Authorization": f"Bearer {token}"},
            )
        )
        blocked = await _waiting_lock_seen_while_posters_row_is_held(
            time.monotonic() + 8
        )
        reserve_done_while_locked = reserve.done()

        release.set()
        rc = await asyncio.wait_for(correction, timeout=30)
        response = await asyncio.wait_for(reserve, timeout=30)

        # 🔴 หัวใจ: คำขอจองต้อง *รอ lock จริง* (ไม่ใช่เสร็จก่อน ไม่ใช่แค่ช้า)
        assert (
            blocked
        ), "ไม่เจอ backend ที่รอ lock — การล็อกของเส้นที่ 5 ไม่ได้บล็อกการจองจริง"
        assert (
            not reserve_done_while_locked
        ), "คำขอจองเสร็จทั้งที่ correction ถือล็อกอยู่"

        assert rc == 0
        assert response.status_code == 201, response.text
        poster, reservations, audits = await _read_state(engine, poster_id)
        assert poster.price == NEW_PRICE
        # แก้ราคาอย่างเดียว ไม่ล้างลายเซ็น (A9-D2) แม้ถูกจองตามหลัง
        assert poster.verified_at == VERIFIED_AT and poster.published_at == PUBLISHED_AT
        assert poster.status is PosterStatus.reserved
        assert [r.status for r in reservations] == [ReservationStatus.active]
        assert [(a.field, a.value_before, a.value_after) for a in audits] == [
            ("price", "1890.00", "1490.00")
        ]
    finally:
        await _cleanup(engine)
        await engine.dispose()


# ══════════════════════════════════════════════════════════════════════════
# 2 — การจองชนะก่อนได้ล็อก: ผ่านด่านตอนว่าง ถูกจองระหว่างรอ ⇒ ปฏิเสธใต้ล็อก ราคาไม่ถูกเขียน
# ══════════════════════════════════════════════════════════════════════════


async def test_a_reservation_that_lands_between_the_gate_and_the_lock_stops_the_price_write(
    real_client: AsyncClient,
    correction_session_factory,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    engine = correction_session_factory
    try:
        await _cleanup(engine)
        poster_id, buyer_id = await _seed(engine)
        token = security.create_access_token(str(buyer_id))
        args = _correction_args(tmp_path, poster_id)

        gate_passed, go = asyncio.Event(), asyncio.Event()
        original_gate = mod.assert_price_rows_are_unheld
        gate_calls = 0

        async def pause_after_the_first_gate(*a, **kw):
            nonlocal gate_calls
            gate_calls += 1
            await original_gate(*a, **kw)  # ครั้งที่สองโยน PrecheckError จากตรงนี้
            if gate_calls == 1:  # ด่านของตอนวางแผน — ผ่านเพราะตอนนี้ยังว่าง
                gate_passed.set()
                await asyncio.wait_for(go.wait(), timeout=30)

        monkeypatch.setattr(
            mod, "assert_price_rows_are_unheld", pause_after_the_first_gate
        )

        correction = asyncio.create_task(mod.run(args, "race", now=REVIEWED_AT))
        await asyncio.wait_for(gate_passed.wait(), timeout=15)

        # ระหว่างที่ correction รอ (ยังไม่ได้ล็อกอะไร) การจองเข้ามาและ commit ได้เต็มที่
        response = await real_client.post(
            f"/api/v1/listings/{poster_id}/reserve",
            headers={"Authorization": f"Bearer {token}"},
        )
        assert response.status_code == 201, response.text

        go.set()
        with pytest.raises(PrecheckError, match="A9-D7"):
            await asyncio.wait_for(correction, timeout=30)

        poster, reservations, audits = await _read_state(engine, poster_id)
        assert poster.price == OLD_PRICE  # ไม่ถูกเขียนทับของที่มีคนถืออยู่
        assert poster.status is PosterStatus.reserved
        assert [r.status for r in reservations] == [ReservationStatus.active]
        assert audits == []
        assert gate_calls == 2  # ด่านถูกรันซ้ำใต้ล็อกจริง (ครั้งที่สอง = ที่จับได้)
    finally:
        await _cleanup(engine)
        await engine.dispose()


# ══════════════════════════════════════════════════════════════════════════
# 3 — ยิงพร้อมกันเปล่า ๆ (ไม่มี hook) — ผลลัพธ์ต้องเป็นหนึ่งในสองลำดับที่ถูกเท่านั้น
# ══════════════════════════════════════════════════════════════════════════


async def test_an_unsynchronised_race_ends_in_one_of_the_two_valid_orders(
    real_client: AsyncClient,
    correction_session_factory,
    tmp_path: Path,
) -> None:
    engine = correction_session_factory
    try:
        await _cleanup(engine)
        poster_id, buyer_id = await _seed(engine)
        token = security.create_access_token(str(buyer_id))
        args = _correction_args(tmp_path, poster_id)

        async def correction():
            try:
                return await mod.run(args, "race", now=REVIEWED_AT)
            except PrecheckError:
                return "refused"

        rc, response = await asyncio.wait_for(
            asyncio.gather(
                correction(),
                real_client.post(
                    f"/api/v1/listings/{poster_id}/reserve",
                    headers={"Authorization": f"Bearer {token}"},
                ),
            ),
            timeout=60,
        )

        poster, reservations, audits = await _read_state(engine, poster_id)
        assert response.status_code == 201, response.text  # การจองไม่มีวันถูกเราทำพัง
        assert [r.status for r in reservations] == [ReservationStatus.active]
        if rc == 0:
            # ลำดับ A: ราคาลงก่อน แล้วถูกจอง
            assert poster.price == NEW_PRICE
            assert len(audits) == 1
        else:
            # ลำดับ B: ถูกจองก่อน ⇒ ปฏิเสธ ราคาไม่ขยับ ไม่มีประวัติ
            assert rc == "refused"
            assert poster.price == OLD_PRICE
            assert audits == []
        assert poster.status is PosterStatus.reserved
    finally:
        await _cleanup(engine)
        await engine.dispose()
