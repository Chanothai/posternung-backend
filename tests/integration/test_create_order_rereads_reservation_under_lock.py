"""INF-61 AC-8 · ADR-0034 A1-D6 — `create_order()` ต้องตัดสินจากแถวจอง **ที่อ่านใต้ล็อก
`posters`** ไม่ใช่จากค่าที่อ่านก่อนรอล็อก

ลำดับเหตุการณ์ (ไม่มี sleep — ใช้ `wait_for_lock_waiter()` poll `pg_stat_activity`):

1. ผู้ปล่อยการจอง (ตัวแทนของตัวรัน INF-61: `get_for_update` + `release_due_reservations`)
   ถือล็อก `posters` ไว้
2. `create_order()` เริ่ม — อ่านแถวจอง (ยัง `active` อยู่ใน DB) แล้วไปรอล็อก
3. ยืนยันว่า `create_order()` **รอล็อกอยู่จริง** (`wait_event_type = 'Lock'`)
4. ผู้ปล่อยพลิกการจองเป็น `expired` + คืนของเป็น `available` แล้ว commit
5. `create_order()` ได้ล็อกต่อ — **ต้องเห็นว่าการจองถูกปล่อยไปแล้ว** แล้วตอบ
   `ReservationNotActive` · ถ้าเดินต่อด้วยค่าเก่า จะได้ออร์เดอร์บนโปสเตอร์ที่เป็น `available`

`at` ของ `create_order()` น้อยกว่า `expires_at` (ผู้ซื้อกดทันเวลา) ส่วน `at` ของผู้ปล่อย
มากกว่า (ผู้ปล่อยเห็นว่าหมดเวลาแล้ว) — นาฬิกาสองฝั่งเหลื่อมกันได้จริงเพราะ `at` ถูก
อ่านก่อนไปรอล็อก
"""

from __future__ import annotations

import asyncio

from sqlalchemy import func, select

from app.core.config import settings
from app.core.exceptions import ReservationNotActive
from app.models.enums import PosterStatus, ReservationStatus
from app.models.order import Order
from app.models.poster import Poster
from app.models.reservation import Reservation
from app.repositories import poster_repository
from app.services import order_service
from tests.release_job_support import (
    ADDRESS,
    AFTER_EXPIRY,
    BEFORE_EXPIRY,
    seed_poster,
    seed_reservation,
    wait_for_lock_waiter,
)


async def test_create_order_does_not_proceed_on_a_reservation_released_while_it_waited(
    inf61_engine, inf61_session_factory, inf61_world
) -> None:
    poster_id = await seed_poster(
        inf61_engine, inf61_world, status=PosterStatus.reserved
    )
    reservation_id = await seed_reservation(
        inf61_engine, poster_id, inf61_world.buyer_a_id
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
            except Exception as exc:  # คืน exception เป็นค่า ให้เทสตัดสินเอง
                await session.rollback()
                return exc

    async with inf61_session_factory() as releaser:
        # 1. ผู้ปล่อยถือล็อก posters
        await poster_repository.get_for_update(releaser, poster_id)

        # 2-3. create_order เริ่มแล้วรอล็อกจริง
        order_task = asyncio.create_task(_create_order())
        await wait_for_lock_waiter()

        # 4. ผู้ปล่อยปล่อยการจองแล้ว commit
        await order_service.release_due_reservations(
            releaser, poster_id=poster_id, at=AFTER_EXPIRY
        )
        await releaser.commit()

    # 5. create_order ได้ล็อกต่อ
    result = await order_task

    assert isinstance(result, ReservationNotActive), result

    async with inf61_session_factory() as session:
        order_count = await session.scalar(
            select(func.count(Order.id)).where(Order.poster_id == poster_id)
        )
        poster = await session.get(Poster, poster_id)
        reservation = await session.get(Reservation, reservation_id)
    assert order_count == 0
    assert poster.status is PosterStatus.available
    assert reservation.status is ReservationStatus.expired
