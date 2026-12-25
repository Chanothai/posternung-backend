"""Integration (HTTP) ของ `POST /orders/{order_id}/payment/claim` — SCR-08 AC-4 · AC-8 ·
AC-14 · AC-15 · AC-17 (ฝั่ง API) · ADR-0035 Amendment 12

ใช้ `client` (ทรานแซกชันเดียวบน connection เดียว) ⇒ พิสูจน์ auth · envelope · ownership ·
สถานะ HTTP ได้ แต่ **พิสูจน์ concurrency ไม่ได้** — ส่วนนั้นอยู่ที่
`test_order_payment_claim_race.py` (สอง connection จริง) และ 429 ที่
`test_order_payment_claim_rate_limit_api.py` (ต้องเปิด limiter จริง)
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.enums import OrderStatus, PaymentStatus
from app.models.payment import Payment
from tests.bank_transfer_support import FAKE_A_ACCOUNT_NAME, FAKE_A_ACCOUNT_NO
from tests.integration.test_order_payment_api import (
    TOP_KEYS,
    _auth,
    _configured,
    _order,
    _url,
)
from tests.unit.test_order_list_service import _a_seller, _a_user, _seed_order


def _claim_url(order_id) -> str:
    return f"/api/v1/orders/{order_id}/payment/claim"


async def _payment_rows(session: AsyncSession, order_id) -> list[Payment]:
    result = await session.execute(select(Payment).where(Payment.order_id == order_id))
    return list(result.scalars().all())


async def test_requires_auth(client: AsyncClient, db_session: AsyncSession) -> None:
    _, order = await _order(db_session)
    await _configured(db_session)

    res = await client.post(_claim_url(order.id))

    assert res.status_code == 401
    assert FAKE_A_ACCOUNT_NO not in res.text
    assert await _payment_rows(db_session, order.id) == []


@pytest.mark.parametrize("bad", ["not-a-uuid", "123"])
async def test_a_malformed_order_id_is_422(
    client: AsyncClient, db_session: AsyncSession, bad: str
) -> None:
    me = await _a_user(db_session, "me")
    res = await client.post(_claim_url(bad), headers=_auth(me))
    assert res.status_code == 422
    assert res.json()["error_code"] == "VALIDATION_ERROR"


async def test_someone_elses_order_and_a_missing_order_answer_with_identical_bytes(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """A7-D4 — 404 ไม่ใช่ 403 · สองกรณีเหมือนกันทุกไบต์ · และเหมือนเส้น GET ด้วย"""
    _, theirs = await _order(db_session)
    stranger = await _a_user(db_session, "stranger")

    other = await client.post(_claim_url(theirs.id), headers=_auth(stranger))
    missing = await client.post(_claim_url(uuid.uuid4()), headers=_auth(stranger))
    get_other = await client.get(_url(theirs.id), headers=_auth(stranger))

    assert other.status_code == missing.status_code == 404
    assert other.content == missing.content == get_other.content
    assert other.json() == {
        "error_code": "ORDER_NOT_FOUND",
        "message": "ไม่พบคำสั่งซื้อนี้",
        "details": None,
    }
    # ของคนอื่นไม่ถูกแตะเลย
    assert await _payment_rows(db_session, theirs.id) == []
    await db_session.refresh(theirs)
    assert theirs.status is OrderStatus.AWAITING_PAYMENT


async def test_claiming_returns_200_with_the_exact_keys_and_no_store(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    await _configured(db_session)
    me, order = await _order(db_session)

    res = await client.post(_claim_url(order.id), headers=_auth(me))

    assert res.status_code == 200, res.text
    assert res.headers["Cache-Control"] == "no-store"
    body = res.json()
    assert set(body) == TOP_KEYS
    assert body["status"] == "PAYMENT_REVIEW"
    assert body["payment_status"] == "CLAIMED"
    assert body["bank_transfer"] is None
    assert body["cancellation_reason"] is None
    assert body["is_payment_overdue"] is False
    assert body["order_id"] == str(order.id)
    assert Decimal(body["total_amount"]) == order.total_amount
    # เลขบัญชีไม่เล็ดลอดออกมากับคำตอบของเส้นนี้ (A11-D4: เห็นเฉพาะ AWAITING_PAYMENT)
    assert FAKE_A_ACCOUNT_NO not in res.text
    assert FAKE_A_ACCOUNT_NAME not in res.text

    rows = await _payment_rows(db_session, order.id)
    assert len(rows) == 1 and rows[0].status is PaymentStatus.CLAIMED


async def test_claiming_twice_returns_the_same_body_and_one_row(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    me, order = await _order(db_session)

    first = await client.post(_claim_url(order.id), headers=_auth(me))
    second = await client.post(_claim_url(order.id), headers=_auth(me))

    assert first.status_code == second.status_code == 200
    assert first.json() == second.json()
    assert len(await _payment_rows(db_session, order.id)) == 1


async def test_a_body_from_the_client_has_no_effect_on_the_row(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """A12-D1 — ผู้ซื้อส่งยอด/เวลา/สลิป/สถานะมาก็ไม่มีผลกับแถวที่เขียน"""
    me, order = await _order(db_session)
    before = datetime.now(UTC)

    res = await client.post(
        _claim_url(order.id),
        headers=_auth(me),
        json={
            "amount_expected": "1.00",
            "amount_claimed": "1.00",
            "claimed_transferred_at": "2000-01-01T00:00:00Z",
            "slip_image_key": "uploads/forged.png",
            "status": "VERIFIED",
            "bank_statement_checked": True,
        },
    )

    assert res.status_code == 200, res.text
    (row,) = await _payment_rows(db_session, order.id)
    assert row.amount_expected == order.total_amount
    assert row.amount_claimed is None
    assert row.slip_image_key is None
    assert row.status is PaymentStatus.CLAIMED
    assert row.bank_statement_checked is False
    # เวลามาจาก server: ใกล้ "ตอนนี้" ไม่ใช่ปี 2000
    assert before - timedelta(seconds=5) <= row.claimed_transferred_at
    assert row.claimed_transferred_at <= datetime.now(UTC) + timedelta(seconds=5)


async def test_claiming_an_overdue_order_still_works(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """A12-D3 — เลยกำหนดแต่ยัง AWAITING_PAYMENT = แจ้งได้"""
    me, order = await _order(db_session, expires_in=-timedelta(hours=2))
    before = await client.get(_url(order.id), headers=_auth(me))
    assert before.json()["is_payment_overdue"] is True  # เทสไม่โมฆะ

    res = await client.post(_claim_url(order.id), headers=_auth(me))

    assert res.status_code == 200, res.text
    assert res.json()["status"] == "PAYMENT_REVIEW"
    assert len(await _payment_rows(db_session, order.id)) == 1


@pytest.mark.parametrize(
    "status",
    [
        OrderStatus.CANCELLED,
        OrderStatus.AWAITING_SHIPMENT,
        OrderStatus.SHIPPED,
        OrderStatus.COMPLETED,
    ],
)
async def test_other_statuses_are_409_with_a_body_that_leaks_no_account(
    client: AsyncClient, db_session: AsyncSession, status: OrderStatus
) -> None:
    await _configured(db_session)
    me, order = await _order(db_session, status=status)

    res = await client.post(_claim_url(order.id), headers=_auth(me))

    assert res.status_code == 409, res.text
    # closed-world ทั้งก้อน — contract ให้ `details: null` (critic M-1)
    assert res.json() == {
        "error_code": "ORDER_TRANSITION_NOT_ALLOWED",
        "message": "เปลี่ยนสถานะคำสั่งซื้อเป็นค่านี้ไม่ได้",
        "details": None,
    }
    # 409 ต้องไม่พกข้อมูลชำระเงินติดไป (BR-P11 — เส้นเดียวที่คืนเลขบัญชีคือ GET)
    assert "bank_transfer" not in res.text
    assert FAKE_A_ACCOUNT_NO not in res.text
    assert FAKE_A_ACCOUNT_NAME not in res.text
    assert await _payment_rows(db_session, order.id) == []


# ══════════════════════════════════════════════════════════════════════════
# `payment_status` · `cancellation_reason` — นิยามเดียวกับ `GET /orders` (A12-D4)
# ══════════════════════════════════════════════════════════════════════════


async def test_the_two_new_fields_agree_with_get_orders_in_every_state(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """สองเส้นอ่านสถานะ payment จากนิยามเดียว — ครอบ: ไม่มีแถว · หลายแถว (ล่าสุดชนะ) ·
    ออร์เดอร์ที่ถูกยกเลิกพร้อมเหตุผล · ที่ยังรอยืนยัน"""
    seller = await _a_seller(db_session)
    me = await _a_user(db_session, "me")
    admin = await _a_user(db_session, "admin")
    base = datetime(2026, 11, 1, tzinfo=UTC)

    bare = await _seed_order(db_session, seller, me, created_at=base)
    multi = await _seed_order(
        db_session, seller, me, created_at=base + timedelta(days=1)
    )
    cancelled = await _seed_order(
        db_session,
        seller,
        me,
        status=OrderStatus.CANCELLED,
        created_at=base + timedelta(days=2),
        cancellation_reason="ไม่พบยอดเข้าบัญชี",
    )
    for order, rows in (
        (
            multi,
            [
                (PaymentStatus.REJECTED, base, {"rejection_reason": "x"}),
                (PaymentStatus.CLAIMED, base + timedelta(hours=1), {}),
            ],
        ),
        (
            cancelled,
            [(PaymentStatus.REJECTED, base, {"rejection_reason": "ไม่พบยอด"})],
        ),
    ):
        for status, when, extra in rows:
            if status is PaymentStatus.REJECTED:
                extra = {**extra, "verified_by": admin.id}
            db_session.add(
                Payment(
                    order_id=order.id,
                    status=status,
                    amount_expected=Decimal("4500.00"),
                    created_at=when,
                    **extra,
                )
            )
    await db_session.flush()

    listing = (await client.get("/api/v1/orders?limit=100", headers=_auth(me))).json()[
        "items"
    ]
    by_id = {item["id"]: item for item in listing}
    seen_payment_statuses = set()
    for order in (bare, multi, cancelled):
        res = await client.get(_url(order.id), headers=_auth(me))
        assert res.status_code == 200, res.text
        body = res.json()
        item = by_id[str(order.id)]
        assert body["payment_status"] == item["payment_status"]
        assert body["cancellation_reason"] == item["cancellation_reason"]
        seen_payment_statuses.add(body["payment_status"])
    # เทสไม่โมฆะ: ครอบ null / CLAIMED (ล่าสุดชนะ) / REJECTED จริง และเหตุผลที่ไม่ว่าง
    assert seen_payment_statuses == {None, "CLAIMED", "REJECTED"}
    assert by_id[str(cancelled.id)]["cancellation_reason"] == "ไม่พบยอดเข้าบัญชี"


async def test_get_after_claim_shows_the_claim(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    me, order = await _order(db_session)
    claimed = await client.post(_claim_url(order.id), headers=_auth(me))

    got = await client.get(_url(order.id), headers=_auth(me))

    assert got.status_code == 200
    assert got.json() == claimed.json()


async def test_the_claim_clock_is_the_server_clock_not_a_header(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """ไม่มี header/พารามิเตอร์ไหนเลื่อนนาฬิกา — ลองยัด `Date` / `X-Client-Time`"""
    me, order = await _order(db_session)
    res = await client.post(
        _claim_url(order.id),
        headers={
            **_auth(me),
            "Date": "Sat, 01 Jan 2000 00:00:00 GMT",
            "X-Client-Time": "2000-01-01T00:00:00Z",
        },
    )
    assert res.status_code == 200
    (row,) = await _payment_rows(db_session, order.id)
    assert row.claimed_transferred_at.year == datetime.now(UTC).year


async def test_after_a_claim_get_orders_shows_review_and_claimed(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """M-2 — claim จริงแล้วหน้ารายการคำสั่งซื้อต้องเห็น PAYMENT_REVIEW + CLAIMED"""
    me, order = await _order(db_session)
    res = await client.post(_claim_url(order.id), headers=_auth(me))
    assert res.status_code == 200

    listing = (await client.get("/api/v1/orders", headers=_auth(me))).json()["items"]

    (item,) = [i for i in listing if i["id"] == str(order.id)]
    assert item["status"] == "PAYMENT_REVIEW"
    assert item["payment_status"] == "CLAIMED"
    assert item["is_payment_overdue"] is False
