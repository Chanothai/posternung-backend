"""ยกเลิกออร์เดอร์ที่ไม่ชำระ — ขั้นที่สองของรอบเดียวกับตัวปล่อยการจอง (ADR-0034 A2 · INF-62)

ลูปอยู่ที่ `release_expired_reservations.run_release_loop()` · ที่นี่ถือ "งานหนึ่งรอบ"
**ไม่รู้จัก FastAPI** และ **ไม่ตัดสิน/ไม่เขียนสถานะเอง** — อยู่ใน
`order_service.cancel_unpaid_order()` ทั้งหมด

log มีได้แค่ `order_id` · `poster_id` · ผล · ชื่อคลาส exception · ตัวนับ (A2-D6) —
**ห้ามใส่ข้อความ/traceback ของ exception เหตุผลยกเลิก หรือข้อมูลผู้ซื้อ** · รอบที่ไม่มีอะไรทำต้องเงียบ
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.models.enums import OrderStatus
from app.repositories import order_repository
from app.services import order_service

logger = logging.getLogger(__name__)

SessionFactory = async_sessionmaker[AsyncSession]


@dataclass(frozen=True)
class CancelRoundResult:
    cancelled: int
    failed: int


async def _cancel_one(
    session_factory: SessionFactory,
    order_id: uuid.UUID,
    at: datetime,
    grace: timedelta,
) -> order_service.UnpaidCancelResult:
    """หนึ่งทรานแซกชันต่อหนึ่งใบ — ไม่ได้ยกเลิก = ปิด session โดยไม่ commit (ปลดล็อก)"""
    async with session_factory() as session:
        result = await order_service.cancel_unpaid_order(
            session, order_id, at=at, grace=grace
        )
        if result.outcome is order_service.UnpaidCancelOutcome.CANCELLED:
            await session.commit()
        return result


async def cancel_unpaid_once(
    session_factory: SessionFactory,
    *,
    at: datetime,
    grace_minutes: int,
    reported: set[uuid.UUID] | None = None,
) -> CancelRoundResult:
    """งานหนึ่งรอบ — `grace_minutes <= 0` = ปิด ไม่อ่านอะไรเลย (A2-D2)

    `reported` = ออร์เดอร์ที่มีแถว payment ซึ่งเคยเตือนแล้ว · ลูปส่ง set เดิมทุกรอบ ⇒ ใบผิดปกติ
    ถูกเตือน **ครั้งเดียวต่อการรันของ process** ไม่ใช่ทุกคาบ (restart แล้วเตือนใหม่) ·
    ใบที่พ้น `AWAITING_PAYMENT` ถูกลบออกจาก set
    """
    if grace_minutes <= 0:
        return CancelRoundResult(cancelled=0, failed=0)
    grace = timedelta(minutes=grace_minutes)
    reported = set() if reported is None else reported

    async with session_factory() as session:
        work = await order_repository.list_awaiting_payment_work(session)
    reported &= {order_id for order_id, _ in work}

    cancelled_count = 0
    failed_count = 0
    for order_id, due_at in work:
        try:
            # คัดก่อนล็อกด้วยตัวตัดสินตัวเดียวกับใต้ล็อก — ใบที่ยังไม่ครบเวลาไม่ต้องถูกล็อก
            if not order_service.is_payment_overdue(
                OrderStatus.AWAITING_PAYMENT, due_at, at - grace
            ):
                continue
            result = await _cancel_one(session_factory, order_id, at, grace)
        except Exception as exc:
            failed_count += 1
            logger.error(
                "unpaid order cancel failed order_id=%s error_class=%s",
                order_id,
                type(exc).__name__,
            )
            continue
        if result.outcome is order_service.UnpaidCancelOutcome.CANCELLED:
            cancelled_count += 1
            logger.info(
                "unpaid order cancelled order_id=%s poster_id=%s",
                order_id,
                result.poster_id,
            )
        elif (
            result.outcome is order_service.UnpaidCancelOutcome.HAS_PAYMENT
            and order_id not in reported
        ):
            reported.add(order_id)
            logger.warning(
                "unpaid order not cancelled, payment row exists order_id=%s poster_id=%s",
                order_id,
                result.poster_id,
            )

    if failed_count:
        logger.warning(
            "unpaid cancel round finished cancelled=%d failed=%d",
            cancelled_count,
            failed_count,
        )
    return CancelRoundResult(cancelled=cancelled_count, failed=failed_count)
