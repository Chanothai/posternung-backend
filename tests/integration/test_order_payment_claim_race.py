"""SCR-08 AC-14 · ADR-0035 A12-D2 — การแจ้งโอนที่ชนกันจริงบนสอง connection

🔴 ระดับที่พิสูจน์ได้ (รายงานตรง ๆ): ทดสอบด้วย **สอง connection จริง** (`real_client` +
session ถือล็อกแยก) และ **พิสูจน์ว่าชนจริงด้วย `wait_for_lock_waiter()`** (backend ที่รอ
lock ใน `pg_stat_activity`) ไม่ใช่แค่ "ยิงสองคำขอพร้อมกัน" — ถ้าไม่มี backend รอ lock เทสนี้
`AssertionError` เอง · ไม่ได้พิสูจน์: ลำดับล็อกเทียบกับ `scripts/orders/order_ops.py`
ข้ามโพรเซส (พิสูจน์ที่ระดับ SQL ใน `tests/unit/test_order_service_claim_payment.py`)

โครงสร้างเหมือน `test_release_expired_reservations_job.py` — seed commit จริง เก็บกวาดด้วยป้าย
"""

from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime, timedelta

from httpx import AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core import security
from app.models.enums import OrderStatus, PosterStatus
from app.models.order import Order, OrderStatusHistory
from app.models.payment import Payment
from app.services import order_service
from tests.release_job_support import (
    ADDRESS,
    World,
    seed_poster,
    seed_reservation,
    wait_for_lock_waiter,
)


async def _an_order(engine, world: World) -> uuid.UUID:
    poster_id = await seed_poster(engine, world, status=PosterStatus.reserved)
    expires = datetime.now(UTC) + timedelta(hours=1)
    reservation_id = await seed_reservation(
        engine, poster_id, world.buyer_a_id, expires_at=expires
    )
    async with AsyncSession(engine, expire_on_commit=False) as session:
        order = await order_service.create_order(
            session,
            reservation_id,
            buyer_user_id=world.buyer_a_id,
            shipping_address=ADDRESS,
            terms_version=settings.TERMS_VERSION,
            at=datetime.now(UTC),
        )
        await session.commit()
        return order.id


def _headers(user_id: uuid.UUID) -> dict[str, str]:
    return {"Authorization": f"Bearer {security.create_access_token(str(user_id))}"}


async def _facts(engine, order_id: uuid.UUID) -> tuple[OrderStatus, int, int]:
    async with AsyncSession(engine, expire_on_commit=False) as session:
        status = await session.scalar(select(Order.status).where(Order.id == order_id))
        payments = await session.scalar(
            select(func.count())
            .select_from(Payment)
            .where(Payment.order_id == order_id)
        )
        to_review = await session.scalar(
            select(func.count())
            .select_from(OrderStatusHistory)
            .where(
                OrderStatusHistory.order_id == order_id,
                OrderStatusHistory.to_status == OrderStatus.PAYMENT_REVIEW.value,
            )
        )
        return status, payments, to_review


async def test_two_simultaneous_claims_leave_one_payment_row_and_both_answer_200(
    real_client: AsyncClient, inf61_engine, inf61_world: World
) -> None:
    order_id = await _an_order(inf61_engine, inf61_world)
    url = f"/api/v1/orders/{order_id}/payment/claim"
    headers = _headers(inf61_world.buyer_a_id)

    first, second = await asyncio.gather(
        real_client.post(url, headers=headers), real_client.post(url, headers=headers)
    )

    assert first.status_code == second.status_code == 200, (first.text, second.text)
    assert first.json() == second.json()
    status, payments, to_review = await _facts(inf61_engine, order_id)
    assert status is OrderStatus.PAYMENT_REVIEW
    assert payments == 1
    assert to_review == 1


async def test_a_claim_queued_behind_a_held_claim_waits_then_replays_without_a_second_row(
    real_client: AsyncClient, inf61_engine, inf61_world: World
) -> None:
    """ผู้ถือล็อก (session แยก) แจ้งโอนผ่าน service แต่ยังไม่ commit ⇒ คำขอ HTTP ที่สองต้อง
    *รอ lock จริง* (พิสูจน์ด้วย pg_stat_activity) · พอผู้ถือ commit คำขอที่สองต้องเห็น
    PAYMENT_REVIEW → 200 ผลเดิม ไม่สร้างแถวที่สอง และไม่ได้ 409/500 จาก unique index
    """
    order_id = await _an_order(inf61_engine, inf61_world)
    url = f"/api/v1/orders/{order_id}/payment/claim"

    async with AsyncSession(inf61_engine, expire_on_commit=False) as holder:
        held = await order_service.claim_payment(
            holder, order_id, inf61_world.buyer_a_id, at=datetime.now(UTC)
        )
        # ผู้ถือยังไม่ commit — คนอื่นต้องยังไม่เห็นอะไร
        assert (await _facts(inf61_engine, order_id))[1:] == (0, 0)

        waiter = asyncio.create_task(
            real_client.post(url, headers=_headers(inf61_world.buyer_a_id))
        )
        await wait_for_lock_waiter()
        assert (
            not waiter.done()
        ), "คำขอที่สองต้องติดรอล็อก ไม่ใช่ผ่านไปก่อนผู้ถือ commit"

        await holder.commit()
        res = await asyncio.wait_for(waiter, timeout=10)

    assert res.status_code == 200, res.text
    assert res.json() == held.model_dump(mode="json")
    status, payments, to_review = await _facts(inf61_engine, order_id)
    assert (status, payments, to_review) == (OrderStatus.PAYMENT_REVIEW, 1, 1)


async def test_a_claim_queued_behind_a_cancel_sees_the_cancel_and_is_409(
    real_client: AsyncClient, inf61_engine, inf61_world: World
) -> None:
    """อีกด้านของ race — ระบบ/แอดมินยกเลิกออร์เดอร์ค้างล็อกอยู่ ผู้ซื้อกดแจ้งโอนพอดี:
    ต้องตัดสินจากสถานะ **หลังล็อก** (CANCELLED → 409) ไม่ใช่จากที่อ่านไว้ก่อนรอล็อก"""
    order_id = await _an_order(inf61_engine, inf61_world)
    url = f"/api/v1/orders/{order_id}/payment/claim"

    async with AsyncSession(inf61_engine, expire_on_commit=False) as holder:
        await order_service.apply_order_transition(
            holder,
            order_id,
            to_status=OrderStatus.CANCELLED,
            actor_user_id=None,
            reason="ทดสอบการแข่งกัน",
            at=datetime.now(UTC),
        )
        waiter = asyncio.create_task(
            real_client.post(url, headers=_headers(inf61_world.buyer_a_id))
        )
        await wait_for_lock_waiter()
        assert not waiter.done()
        await holder.commit()
        res = await asyncio.wait_for(waiter, timeout=10)

    assert res.status_code == 409, res.text
    assert res.json()["error_code"] == "ORDER_TRANSITION_NOT_ALLOWED"
    status, payments, _ = await _facts(inf61_engine, order_id)
    assert (status, payments) == (OrderStatus.CANCELLED, 0)
