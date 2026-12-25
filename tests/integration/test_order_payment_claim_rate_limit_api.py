"""SCR-08 AC-15 · ADR-0035 A12-D5 — `PAYMENT_CLAIM_RATE_LIMITED` คีย์ด้วย `user_id` ไม่ใช่ IP

ต้องเปิด limiter จริง ⇒ `real_client` (`client` ปิด limiter ไว้เสมอ) · ใช้ order_id สุ่ม
(404) ยิงนับโควตา — ตัวนับทำงานก่อน handler จึงไม่ต้อง seed ออร์เดอร์จริง
"""

from __future__ import annotations

import uuid

from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from app.core import security
from app.core.config import settings
from app.main import app
from app.models.user import User
from tests.conftest import TEST_DATABASE_URL

EMAIL_MARKER = "claim-rate-%@example.test"
# 🔴 อ่านจาก `settings` ที่เดียว ห้ามเขียนเลขตรงนี้ (บทเรียนของ SCR-07)
LIMIT = settings.PAYMENT_CLAIM_RATE_LIMIT_PER_MINUTE


async def _cleanup(engine) -> None:
    async with AsyncSession(engine, expire_on_commit=False) as session:
        await session.execute(delete(User).where(User.email.like(EMAIL_MARKER)))
        await session.commit()


async def _seed_users(engine) -> tuple[uuid.UUID, uuid.UUID]:
    async with AsyncSession(engine, expire_on_commit=False) as session:
        a = User(
            email=f"claim-rate-a-{uuid.uuid4().hex[:8]}@example.test", is_verified=True
        )
        b = User(
            email=f"claim-rate-b-{uuid.uuid4().hex[:8]}@example.test", is_verified=True
        )
        session.add_all([a, b])
        await session.flush()
        await session.commit()
        return a.id, b.id


def _headers(user_id: uuid.UUID) -> dict[str, str]:
    return {"Authorization": f"Bearer {security.create_access_token(str(user_id))}"}


def _claim_url() -> str:
    # order_id สุ่มใหม่ทุกครั้ง — พิสูจน์ว่าโควตานับรวมข้ามออร์เดอร์ (scope คงที่)
    return f"/api/v1/orders/{uuid.uuid4()}/payment/claim"


def _client_for_ip(ip: str) -> AsyncClient:
    return AsyncClient(
        transport=ASGITransport(app=app, client=(ip, 12345)), base_url="http://test"
    )


async def test_over_the_ceiling_is_429_with_its_own_code_message_and_retry_after(
    real_client: AsyncClient,
) -> None:
    engine = create_async_engine(TEST_DATABASE_URL)
    try:
        await _cleanup(engine)
        user_id, _ = await _seed_users(engine)
        statuses = []
        last = None
        for _ in range(LIMIT + 1):
            last = await real_client.post(_claim_url(), headers=_headers(user_id))
            statuses.append(last.status_code)

        assert statuses[:LIMIT] == [404] * LIMIT, statuses  # ยังไม่ถูกจำกัดก่อนเพดาน
        assert last.status_code == 429, (statuses, last.text)
        assert last.json() == {
            "error_code": "PAYMENT_CLAIM_RATE_LIMITED",
            "message": "คุณกดถี่เกินไป กรุณารอสักครู่",
            "details": None,
        }
        # 🔴 assertion เชิงลบ — ไม่ใช่รหัสของเส้นอื่น (ADR-0037 D3)
        assert last.json()["error_code"] != "RESERVE_RATE_LIMITED"
        assert int(last.headers["Retry-After"]) >= 0
    finally:
        await _cleanup(engine)
        await engine.dispose()


async def test_two_users_on_the_same_ip_do_not_share_a_quota(
    real_client: AsyncClient,
) -> None:
    engine = create_async_engine(TEST_DATABASE_URL)
    try:
        await _cleanup(engine)
        a, b = await _seed_users(engine)
        for user in (a, b):
            for _ in range(LIMIT):
                res = await real_client.post(_claim_url(), headers=_headers(user))
                assert res.status_code != 429, res.text
    finally:
        await _cleanup(engine)
        await engine.dispose()


async def test_the_same_user_across_ips_still_shares_one_quota(
    real_client: AsyncClient,
) -> None:
    engine = create_async_engine(TEST_DATABASE_URL)
    one, two = _client_for_ip("10.1.0.1"), _client_for_ip("10.1.0.2")
    try:
        await _cleanup(engine)
        user_id, _ = await _seed_users(engine)
        statuses = []
        for _ in range(LIMIT // 2):
            statuses.append(
                (await one.post(_claim_url(), headers=_headers(user_id))).status_code
            )
        for _ in range(LIMIT):
            statuses.append(
                (await two.post(_claim_url(), headers=_headers(user_id))).status_code
            )
        assert 429 in statuses, statuses
    finally:
        await one.aclose()
        await two.aclose()
        await _cleanup(engine)
        await engine.dispose()


async def test_exhausting_the_reserve_quota_does_not_limit_claims(
    real_client: AsyncClient,
) -> None:
    """scope แยกเส้น — ผู้ซื้อที่จองรัวไม่ถูกบล็อกตอนจะกดแจ้งโอนของที่จ่ายแล้ว"""
    engine = create_async_engine(TEST_DATABASE_URL)
    try:
        await _cleanup(engine)
        user_id, _ = await _seed_users(engine)
        reserve_statuses = [
            (
                await real_client.post(
                    f"/api/v1/listings/{uuid.uuid4()}/reserve",
                    headers=_headers(user_id),
                )
            ).status_code
            for _ in range(settings.RESERVE_RATE_LIMIT_PER_MINUTE + 1)
        ]
        assert reserve_statuses[-1] == 429, reserve_statuses  # เทสไม่โมฆะ

        res = await real_client.post(_claim_url(), headers=_headers(user_id))

        assert res.status_code == 404, res.text
    finally:
        await _cleanup(engine)
        await engine.dispose()
