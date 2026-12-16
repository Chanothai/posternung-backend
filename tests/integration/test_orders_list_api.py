"""Integration (HTTP) ของ `GET /orders` — SCR-09 สไลซ์ A (ADR-0035 Amendment 7)"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from httpx import AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import security
from app.models.enums import OrderStatus, PosterStatus, ReservationStatus
from app.models.order import OrderStatusHistory
from app.models.poster import Poster
from app.models.reservation import Reservation
from app.models.user import User
from tests.unit.test_order_list_service import _a_seller, _a_user, _seed_order

URL = "/api/v1/orders"

# ชุด key ตาม `OrderListItem.required` ใน contract — เขียนมือ ไม่ได้อ่านจาก response
CONTRACT_ITEM_KEYS = {
    "id",
    "order_no",
    "poster_id",
    "status",
    "total_amount",
    "item_title",
    "item_thumbnail_url",
    "created_at",
    "payment_due_at",
    "is_payment_overdue",
    "payment_status",
    "cancellation_reason",
    "carrier",
    "tracking_no",
    "shipped_at",
}


def _auth(user: User) -> dict[str, str]:
    return {"Authorization": f"Bearer {security.create_access_token(str(user.id))}"}


async def test_requires_auth(client: AsyncClient) -> None:
    res = await client.get(URL)
    assert res.status_code == 401


async def test_returns_only_my_orders_with_the_exact_contract_keys(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    seller = await _a_seller(db_session)
    me = await _a_user(db_session, "me")
    other = await _a_user(db_session, "other")
    mine = await _seed_order(
        db_session, seller, me, images={"urls": ["https://m.test/a.jpg"]}
    )
    theirs = await _seed_order(db_session, seller, other)

    res = await client.get(URL, headers=_auth(me))

    assert res.status_code == 200, res.text
    body = res.json()
    assert set(body) == {"items", "total", "limit", "offset"}
    assert (body["total"], body["limit"], body["offset"]) == (1, 20, 0)
    ids = {i["id"] for i in body["items"]}
    assert ids == {str(mine.id)}
    assert str(theirs.id) not in res.text
    (item,) = body["items"]
    # closed-world — ที่อยู่/commission/payout/ผู้ตัดสินสลิป ต้องไม่โผล่เลย
    assert set(item) == CONTRACT_ITEM_KEYS
    assert item["total_amount"] == "4500.00"  # string ไม่ใช่ number
    assert item["item_thumbnail_url"] == "https://m.test/a.jpg"
    assert item["payment_status"] is None
    assert item["status"] == "AWAITING_PAYMENT"


async def test_empty_list_is_200_with_zero_total(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    me = await _a_user(db_session, "me")
    res = await client.get(URL, headers=_auth(me))
    assert res.status_code == 200
    assert res.json() == {"items": [], "total": 0, "limit": 20, "offset": 0}


async def test_query_bounds_are_422(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    me = await _a_user(db_session, "me")
    for query in ("limit=0", "limit=101", "offset=-1"):
        res = await client.get(f"{URL}?{query}", headers=_auth(me))
        assert res.status_code == 422, query
        assert res.json()["error_code"] == "VALIDATION_ERROR", query
    ok = await client.get(f"{URL}?limit=100&offset=0", headers=_auth(me))
    assert ok.status_code == 200
    assert ok.json()["limit"] == 100


async def test_get_writes_nothing_even_when_the_payment_window_has_lapsed(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """A7-D3 — ออร์เดอร์หมดเวลาชำระแต่ยังไม่ถูกปล่อย: GET ต้องไม่ไปปล่อยเอง"""
    seller = await _a_seller(db_session)
    me = await _a_user(db_session, "me")
    past = datetime.now(UTC) - timedelta(hours=3)
    order = await _seed_order(db_session, seller, me, expires_at=past)
    poster = await db_session.get(Poster, order.poster_id)
    poster.status = PosterStatus.reserved
    reservation = await db_session.get(Reservation, order.reservation_id)
    reservation.status = ReservationStatus.active
    await db_session.flush()

    async def snapshot() -> tuple:
        history = await db_session.scalar(
            select(func.count()).select_from(OrderStatusHistory)
        )
        await db_session.refresh(poster)
        await db_session.refresh(reservation)
        await db_session.refresh(order)
        return history, poster.status, reservation.status, order.status

    before = await snapshot()
    res = await client.get(URL, headers=_auth(me))
    after = await snapshot()

    assert res.status_code == 200
    assert res.json()["items"][0]["is_payment_overdue"] is True
    assert before == after
    assert after[1:] == (
        PosterStatus.reserved,
        ReservationStatus.active,
        OrderStatus.AWAITING_PAYMENT,
    )


async def test_identity_query_params_cannot_widen_the_scope(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """L-1 — `buyer_id` / `user_id` ใน query ต้องถูกเมิน (OWASP API1/BOLA)"""
    seller = await _a_seller(db_session)
    me = await _a_user(db_session, "me")
    other = await _a_user(db_session, "other")
    mine = await _seed_order(db_session, seller, me)
    theirs = await _seed_order(db_session, seller, other)

    res = await client.get(
        f"{URL}?buyer_id={other.id}&user_id={other.id}", headers=_auth(me)
    )

    assert res.status_code == 200, res.text
    assert {i["id"] for i in res.json()["items"]} == {str(mine.id)}
    assert str(theirs.id) not in res.text
