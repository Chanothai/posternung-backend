"""INF-47 AC-7 — หลัง `repoint-house` ผู้ขายซื้อ house poster ไม่ได้ เจ้าของซื้อได้

ผ่าน `assert_buyer_is_not_seller()` **จริง ไม่ mock** และ repoint จริงผ่าน
`seller_ops.dispatch(--commit)` (ไม่ UPDATE เอง) ⇒ mutation ที่ถอดการเขียน `user_id`
หรือเขียน id ผิดคนทำให้เทสนี้แดง · อีเมลเป็น `@example.test` · ชื่อร้านเป็น placeholder
"""

from __future__ import annotations

import argparse
import uuid
from datetime import datetime, timezone
from pathlib import Path

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core import security
from app.core.exceptions import BuyerIsSeller
from app.models.enums import OAuthProvider
from app.models.seller import HOUSE_SELLER_ID, SellerProfile
from app.models.user import OAuthIdentity, User
from app.services import order_service
from scripts.sellers import seller_ops
from tests.unit.test_order_service import NOW, _a_listing, _an_address

SHOP = "ร้านทดสอบ AC7"
RUN_AT = datetime(2026, 12, 15, 10, 0, tzinfo=timezone.utc)


async def _user(session: AsyncSession, label: str, *, admin: bool = False) -> User:
    user = User(
        email=f"{label}-{uuid.uuid4().hex[:8]}@example.test",
        is_verified=True,
        is_admin=admin,
    )
    session.add(user)
    await session.flush()
    session.add(
        OAuthIdentity(
            user_id=user.id,
            provider=OAuthProvider.google,
            provider_user_id=f"g-{user.id}",
            email=user.email,
        )
    )
    await session.flush()
    return user


def _bearer(user: User) -> dict[str, str]:
    return {"Authorization": f"Bearer {security.create_access_token(str(user.id))}"}


async def _repoint(
    session: AsyncSession, actor: User, target: User, audit: Path
) -> int:
    return await seller_ops.dispatch(
        session,
        argparse.Namespace(
            command="repoint-house",
            user_email=target.email,
            display_name=SHOP,
            actor=actor.email,
            target="dev",
            commit=True,
            audit_log=str(audit),
            plan_hash=None,
            backup_ref=None,
        ),
        "test",
        now=RUN_AT,
    )


async def test_after_repoint_the_seller_cannot_buy_house_posters_but_the_owner_can(
    client: AsyncClient, db_session: AsyncSession, tmp_path: Path
) -> None:
    owner = await _user(db_session, "owner", admin=True)
    seller_user = await _user(db_session, "seller")
    house = await db_session.get(SellerProfile, HOUSE_SELLER_ID)
    baseline_poster = await _a_listing(db_session, house)
    after_poster = await _a_listing(db_session, house)
    owner_poster = await _a_listing(db_session, house)
    owner_http_poster = await _a_listing(db_session, house)

    # baseline — ก่อน repoint ผู้ขาย (ที่ยังไม่ใช่เจ้าของแถว house) จองได้ · ถือการจองไว้
    # เพื่อลองสั่งซื้อหลัง repoint (ชั้น create_order)
    reservation, _ = await order_service.reserve_listing(
        db_session, baseline_poster.id, buyer_user_id=seller_user.id, at=NOW
    )

    assert await _repoint(db_session, owner, seller_user, tmp_path / "a.jsonl") == 0

    # (ก) ผู้ขาย — ชั้น service จริง (ไม่ mock) และชั้น HTTP
    with pytest.raises(BuyerIsSeller):
        await order_service.reserve_listing(
            db_session, after_poster.id, buyer_user_id=seller_user.id, at=NOW
        )
    res = await client.post(
        f"/api/v1/listings/{after_poster.id}/reserve", headers=_bearer(seller_user)
    )
    assert res.status_code == 403, res.text
    assert res.json()["error_code"] == "BUYER_IS_SELLER"
    # ชั้น create_order — การจองเก่าที่ถืออยู่ก่อน repoint ก็สั่งซื้อไม่ได้
    with pytest.raises(BuyerIsSeller):
        await order_service.create_order(
            db_session,
            reservation.id,
            buyer_user_id=seller_user.id,
            shipping_address=_an_address(),
            terms_version=settings.TERMS_VERSION,
            at=NOW,
        )

    # (ข) เจ้าของ (คนละ id) — ผ่านด่านนี้ทั้งจองและสั่งซื้อ
    owner_reservation, _ = await order_service.reserve_listing(
        db_session, owner_poster.id, buyer_user_id=owner.id, at=NOW
    )
    order = await order_service.create_order(
        db_session,
        owner_reservation.id,
        buyer_user_id=owner.id,
        shipping_address=_an_address(),
        terms_version=settings.TERMS_VERSION,
        at=NOW,
    )
    assert order.buyer_id == owner.id
    res = await client.post(
        f"/api/v1/listings/{owner_http_poster.id}/reserve", headers=_bearer(owner)
    )
    assert res.status_code == 201, res.text
