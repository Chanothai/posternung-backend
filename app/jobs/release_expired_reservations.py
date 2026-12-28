"""ปล่อยการจองที่หมดเวลา — เรือนที่ 1 ของ ADR-0034 (**Amendment 1** · INF-61)

ไฟล์นี้ถือ "งานหนึ่งรอบ" ของการปล่อยการจอง กับ "ลูป" ซึ่งมีขั้นที่สองคือยกเลิกออร์เดอร์ที่ไม่ชำระ
(`cancel_unpaid_orders.py` · ADR-0034 A2) **ไม่รู้จัก FastAPI** (ไม่ import · ไม่พึ่ง `request` /
`app.state`) ⇒ วันที่มี worker container ให้เรียก `run_release_loop()` ตัวเดียวกันจาก
entrypoint ของ container นั้นได้โดยไม่แก้ที่นี่ (A1-D2) · ทิศ: `jobs → services →
repositories → models`

🔴 **ไฟล์นี้ไม่ตัดสินและไม่เขียนสถานะอะไรเลย** — ใครหมดเวลา · ใครแจ้งโอนแล้ว (BR-P9)
· คืนของขึ้นชั้นอย่างไร ทั้งหมดอยู่ใน `order_service.release_due_reservations()` ตัวเดียวกับ
ที่ `reserve_listing()` เรียก (ADR-0033 D4) · ที่นี่แค่ล็อกโปสเตอร์ → เรียกมัน → commit
ทีละใบ · ล็อกแล้ว **ต้องอ่านแถวจองซ้ำใต้ล็อก** ซึ่งฟังก์ชันนั้นทำอยู่แล้ว

log มีได้แค่ `poster_id` · `reservation_id` · ผล · ชื่อคลาส exception · ตัวนับ
(A1-D4 ข้อ 4) — **ห้ามใส่ข้อความหรือ traceback ของ exception** (มี SQL/พารามิเตอร์ปน)
รอบที่ไม่มีอะไรทำต้องเงียบ
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.jobs.cancel_unpaid_orders import cancel_unpaid_once
from app.repositories import poster_repository, reservation_repository
from app.services import order_service

logger = logging.getLogger(__name__)

SessionFactory = async_sessionmaker[AsyncSession]


@dataclass(frozen=True)
class RoundResult:
    released: int
    failed: int


async def _release_one(
    session_factory: SessionFactory, poster_id: uuid.UUID, at: datetime
) -> list[uuid.UUID]:
    """หนึ่งทรานแซกชันต่อหนึ่งใบ — ล็อก `posters` ก่อน แล้วค่อยให้ตัวตัดสินอ่านแถวจอง"""
    async with session_factory() as session:
        poster = await poster_repository.get_for_update(session, poster_id)
        if poster is None:
            return []
        released = await order_service.release_due_reservations(
            session, poster_id=poster_id, at=at
        )
        await session.commit()
        return released


async def release_expired_once(
    session_factory: SessionFactory, *, at: datetime
) -> RoundResult:
    """งานหนึ่งรอบ — `at` ถูกอ่านครั้งเดียวโดยผู้เรียก (A1-D4 ข้อ 1)

    ใบที่ล้ม = rollback เฉพาะใบนั้น (session ปิดโดยไม่ commit) แล้วไปใบถัดไป ·
    `except Exception` ไม่จับ `CancelledError` (เป็น `BaseException`) ⇒ ยกเลิกลูปได้
    """
    async with session_factory() as session:
        poster_ids = (
            await reservation_repository.list_poster_ids_with_active_reservation(
                session
            )
        )

    released_count = 0
    failed_count = 0
    for poster_id in poster_ids:
        try:
            released = await _release_one(session_factory, poster_id, at)
        except Exception as exc:
            failed_count += 1
            logger.error(
                "release failed poster_id=%s error_class=%s",
                poster_id,
                type(exc).__name__,
            )
            continue
        for reservation_id in released:
            released_count += 1
            logger.info(
                "released poster_id=%s reservation_id=%s", poster_id, reservation_id
            )

    if failed_count:
        logger.warning(
            "release round finished released=%d failed=%d", released_count, failed_count
        )
    return RoundResult(released=released_count, failed=failed_count)


async def run_release_loop(
    session_factory: SessionFactory,
    *,
    interval_seconds: float,
    cancel_grace_minutes: int = 0,
) -> None:
    """วนทำงานทีละรอบทุก `interval_seconds` จนถูก cancel

    หนึ่งรอบมีสองขั้นที่ใช้ `at` ตัวเดียวกันและ **ล้มแยกกัน** (ADR-0034 A2-D1):
    ปล่อยการจองที่หมดเวลา → ยกเลิกออร์เดอร์ที่ไม่ชำระ (`cancel_grace_minutes` = `0` คือปิด)

    รอบที่ล้มทั้งรอบ (เช่น DB หลุดตอนอ่านใบงาน) ถูกจับ ลง log แล้ววนต่อ — ไม่กระทบ API ·
    ยอมรับว่าถ้าลูปค้างเฉย ๆ ไม่มีอะไรแจ้ง (ADR-0034 A1-D1)
    """
    logger.info(
        "reservation release loop started interval_seconds=%s", interval_seconds
    )
    if cancel_grace_minutes > 0:
        logger.info(
            "unpaid order cancel step enabled grace_minutes=%s", cancel_grace_minutes
        )
    reported: set[uuid.UUID] = set()
    while True:
        at = datetime.now(UTC)
        try:
            await release_expired_once(session_factory, at=at)
        except Exception as exc:
            logger.error("release round failed error_class=%s", type(exc).__name__)
        if cancel_grace_minutes > 0:
            try:
                await cancel_unpaid_once(
                    session_factory,
                    at=at,
                    grace_minutes=cancel_grace_minutes,
                    reported=reported,
                )
            except Exception as exc:
                logger.error(
                    "unpaid cancel round failed error_class=%s", type(exc).__name__
                )
        await asyncio.sleep(interval_seconds)
