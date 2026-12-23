"""ของที่เทสของ INF-61 (ปล่อยการจองที่หมดเวลา) ใช้ร่วมกัน — seed/cleanup/ตัวรอล็อก

🔴 **commit จริงลง `poster_nung_test`** (ไม่ใช่ทรานแซกชันที่ rollback) เพราะเทส race ต้อง
มองเห็นข้อมูลข้าม connection · เก็บกวาดด้วย "ป้าย" (ชื่อ/อีเมล) ไม่ใช่ id ทรงเดียวกับ
`test_real_client_concurrent_locking.py` เพื่อให้รอบที่ล้มกลางทางไม่ทิ้งขยะ

🔴 **ตัวรอล็อกไม่ใช่ `sleep`** — `wait_for_lock_waiter()` poll `pg_stat_activity` จนเจอ
backend ที่กำลังรอ lock จริง แล้วคืนทันที (เวลา 5 วินาทีคือเพดานตอนล้มเท่านั้น
ไม่ใช่เวลาที่เทสรอตามปกติ) ⇒ เทสที่ใช้มันไม่เดาเวลา
"""

from __future__ import annotations

import asyncio
import time
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import asyncpg
from sqlalchemy import delete, select
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.enums import PosterCondition, PosterStatus, ReservationStatus
from app.models.order import Order
from app.models.poster import Poster
from app.models.reservation import Reservation
from app.models.seller import SellerProfile
from app.models.user import User
from app.schemas.order import ShippingAddressInput
from tests.conftest import TEST_DATABASE_URL

_TEST_DB_URL = make_url(TEST_DATABASE_URL)

# เวลาอ้างอิงของเทส — ค่าคงที่ ไม่ใช่ now() เพื่อไม่ให้แกว่งตามเวลาที่รัน
EXPIRES_AT = datetime(2026, 3, 3, 4, 0, tzinfo=UTC)
BEFORE_EXPIRY = EXPIRES_AT - timedelta(minutes=1)
AFTER_EXPIRY = EXPIRES_AT + timedelta(minutes=1)

APPROVED_AT = datetime(2026, 1, 2, tzinfo=UTC)
PUBLISHED_AT = datetime(2026, 1, 1, tzinfo=UTC)
VERIFIED_AT = datetime(2026, 1, 1, 6, 0, tzinfo=UTC)

EMAIL_MARKER = "inf61-%@example.test"
POSTER_MARKER = "INF-61 Target"
SELLER_MARKER = "ร้าน INF-61"

ADDRESS = ShippingAddressInput(
    recipient_name="ทดสอบ ระบบ",
    recipient_phone="0812345678",
    address_line="123 ถนนทดสอบ",
    sub_district="แขวงทดสอบ",
    district="เขตทดสอบ",
    province="กรุงเทพมหานคร",
    postal_code="10110",
)


@dataclass(frozen=True)
class World:
    seller_id: uuid.UUID
    buyer_a_id: uuid.UUID
    buyer_b_id: uuid.UUID


async def cleanup(engine) -> None:
    async with AsyncSession(engine, expire_on_commit=False) as session:
        poster_ids = select(Poster.id).where(Poster.title.like(f"{POSTER_MARKER}%"))
        # orders ก่อน (FK RESTRICT ไป reservations/posters) — payments/shipping/history
        # หายตาม CASCADE ของ orders · ร่องรอยของ poster หายตาม CASCADE ของ posters
        await session.execute(delete(Order).where(Order.poster_id.in_(poster_ids)))
        await session.execute(
            delete(Reservation).where(Reservation.poster_id.in_(poster_ids))
        )
        await session.execute(
            delete(Poster).where(Poster.title.like(f"{POSTER_MARKER}%"))
        )
        await session.execute(
            delete(SellerProfile).where(SellerProfile.display_name == SELLER_MARKER)
        )
        await session.execute(delete(User).where(User.email.like(EMAIL_MARKER)))
        await session.commit()


async def seed_world(engine) -> World:
    async with AsyncSession(engine, expire_on_commit=False) as session:
        tag = uuid.uuid4().hex[:8]
        seller_user = User(email=f"inf61-seller-{tag}@example.test", is_verified=True)
        buyer_a = User(email=f"inf61-buyer-a-{tag}@example.test", is_verified=True)
        buyer_b = User(email=f"inf61-buyer-b-{tag}@example.test", is_verified=True)
        session.add_all([seller_user, buyer_a, buyer_b])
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
        await session.commit()
        return World(seller.id, buyer_a.id, buyer_b.id)


async def seed_poster(
    engine, world: World, *, status: PosterStatus, label: str = ""
) -> uuid.UUID:
    async with AsyncSession(engine, expire_on_commit=False) as session:
        poster = Poster(
            seller_id=world.seller_id,
            approved_at=APPROVED_AT,
            title=f"{POSTER_MARKER} {label}".strip(),
            price=Decimal("4500.00"),
            shipping_fee=Decimal("0.00"),
            condition_grade=PosterCondition.very_fine,
            status=status,
            published_at=PUBLISHED_AT,
            verified_at=VERIFIED_AT,
        )
        session.add(poster)
        await session.flush()
        await session.commit()
        return poster.id


async def seed_reservation(
    engine,
    poster_id: uuid.UUID,
    user_id: uuid.UUID,
    *,
    expires_at: datetime = EXPIRES_AT,
    status: ReservationStatus = ReservationStatus.active,
) -> uuid.UUID:
    async with AsyncSession(engine, expire_on_commit=False) as session:
        reservation = Reservation(
            poster_id=poster_id, user_id=user_id, status=status, expires_at=expires_at
        )
        session.add(reservation)
        await session.flush()
        await session.commit()
        return reservation.id


async def wait_for_lock_waiter(timeout: float = 5.0) -> None:
    """รอจน **มี backend ใน `poster_nung_test` กำลังรอ lock จริง** — ไม่เจอภายใน
    `timeout` = `AssertionError` (แปลว่าสองฝั่งไม่ได้ชนกัน เทส race นั้นเป็นโมฆะ)"""
    conn = await asyncpg.connect(
        user=_TEST_DB_URL.username,
        password=_TEST_DB_URL.password,
        host=_TEST_DB_URL.host,
        port=_TEST_DB_URL.port,
        database=_TEST_DB_URL.database,
    )
    try:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            waiting = await conn.fetchval(
                "SELECT count(*) FROM pg_stat_activity "
                "WHERE wait_event_type = 'Lock' AND datname = current_database()"
            )
            if waiting:
                return
            await asyncio.sleep(0.01)
    finally:
        await conn.close()
    raise AssertionError(
        "ไม่เจอ backend ที่รอ lock ภายในเวลาที่กำหนด — สองฝั่งไม่ได้ชนกันจริง "
        "(เทส race นี้พิสูจน์อะไรไม่ได้)"
    )
