"""Integration (HTTP) ของ `GET /orders/{order_id}/payment` — INF-46 AC-2 · AC-7 (ADR-0035 A11-D3/D4/D5)"""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from httpx import AsyncClient
from sqlalchemy import event, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import bank_transfer as bt
from app.core import security
from app.models.enums import OrderStatus
from app.models.user import User
from app.repositories import platform_setting_repository as repo
from tests.bank_transfer_support import (
    FAKE_A_ACCOUNT_NAME,
    FAKE_A_ACCOUNT_NO,
    FAKE_A_BANK_NAME,
    FAKE_A_PROMPTPAY_REFERENCE,
    FAKE_B_ACCOUNT_NAME,
    FAKE_B_ACCOUNT_NO,
    FAKE_B_BANK_NAME,
    FAKE_B_PROMPTPAY_PHONE,
    typed,
    typed_b,
)
from tests.unit.test_order_list_service import _a_seller, _a_user, _seed_order

TOP_KEYS = {
    "order_id",
    "order_no",
    "status",
    "total_amount",
    "payment_due_at",
    "is_payment_overdue",
    "payment_status",
    "cancellation_reason",
    "bank_transfer",
}
BANK_KEYS = {"bank_name", "account_name", "account_no", "promptpay_id"}
NOT_CONFIGURED = {
    "error_code": "PAYMENT_DESTINATION_NOT_CONFIGURED",
    "message": "ยังไม่พร้อมรับชำระเงิน กรุณาติดต่อร้าน",
    "details": None,
}
NOW = datetime.now(UTC)


def _url(order_id) -> str:
    return f"/api/v1/orders/{order_id}/payment"


def _auth(user: User) -> dict[str, str]:
    return {"Authorization": f"Bearer {security.create_access_token(str(user.id))}"}


def _stored(values: dict[str, str]) -> str:
    return bt.normalize_bank_transfer(**values).to_stored()


async def _set_raw(session: AsyncSession, raw: str) -> None:
    await session.execute(
        text("UPDATE platform_settings SET value = :v WHERE key = :k"),
        {"v": raw, "k": repo.BANK_TRANSFER_KEY},
    )


async def _configured(session: AsyncSession, values=None) -> None:
    await _set_raw(session, _stored(values or typed()))


async def _order(
    session, *, status=OrderStatus.AWAITING_PAYMENT, expires_in=timedelta(minutes=30)
):
    seller = await _a_seller(session)
    me = await _a_user(session, "me")
    expires = None if expires_in is None else NOW + expires_in
    order = await _seed_order(session, seller, me, status=status, expires_at=expires)
    return me, order


def _settings_selects(session: AsyncSession):
    seen: list[str] = []
    conn = session.bind.sync_connection

    def _spy(_c, _cur, statement, *_a):
        if "platform_settings" in statement.lower():
            seen.append(statement)

    event.listen(conn, "before_cursor_execute", _spy)
    return seen, conn, _spy


A_BANK = {
    "bank_name": FAKE_A_BANK_NAME,
    "account_name": FAKE_A_ACCOUNT_NAME,
    "account_no": FAKE_A_ACCOUNT_NO,
    "promptpay_id": FAKE_A_PROMPTPAY_REFERENCE,
}
B_BANK = {
    "bank_name": FAKE_B_BANK_NAME,
    "account_name": FAKE_B_ACCOUNT_NAME,
    "account_no": FAKE_B_ACCOUNT_NO,
    "promptpay_id": FAKE_B_PROMPTPAY_PHONE,
}


# --------------------------------------------------------------------------
# auth · validation · ownership
# --------------------------------------------------------------------------


async def test_requires_auth(client: AsyncClient, db_session: AsyncSession) -> None:
    _, order = await _order(db_session)
    await _configured(db_session)
    res = await client.get(_url(order.id))
    assert res.status_code == 401
    assert FAKE_A_ACCOUNT_NO not in res.text


@pytest.mark.parametrize(
    "bad", ["not-a-uuid", "123", "00000000-0000-0000-0000-00000000000"]
)
async def test_a_malformed_order_id_is_422(
    client: AsyncClient, db_session: AsyncSession, bad: str
) -> None:
    me = await _a_user(db_session, "me")
    res = await client.get(_url(bad), headers=_auth(me))
    assert res.status_code == 422
    assert res.json()["error_code"] == "VALIDATION_ERROR"


async def test_someone_elses_order_and_a_missing_order_answer_with_identical_bytes(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """A7-D4 — 404 ไม่ใช่ 403 และสองกรณีต้องเหมือนกันทุกไบต์ (ไม่ยืนยันว่า id นี้มีอยู่)"""
    await _configured(db_session)
    _, theirs = await _order(db_session)
    stranger = await _a_user(db_session, "stranger")

    other = await client.get(_url(theirs.id), headers=_auth(stranger))
    missing = await client.get(_url(uuid.uuid4()), headers=_auth(stranger))

    assert other.status_code == missing.status_code == 404
    assert other.content == missing.content
    assert other.json() == {
        "error_code": "ORDER_NOT_FOUND",
        "message": "ไม่พบคำสั่งซื้อนี้",
        "details": None,
    }
    assert FAKE_A_ACCOUNT_NO not in other.text
    assert str(theirs.id) not in other.text


# --------------------------------------------------------------------------
# ตาราง A11-D4
# --------------------------------------------------------------------------


async def test_awaiting_and_not_overdue_returns_the_account_with_the_exact_keys(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    await _configured(db_session)
    me, order = await _order(db_session)

    res = await client.get(_url(order.id), headers=_auth(me))

    assert res.status_code == 200, res.text
    body = res.json()
    assert set(body) == TOP_KEYS
    assert set(body["bank_transfer"]) == BANK_KEYS  # closed-world ทั้งสองชั้น
    assert body["bank_transfer"] == A_BANK
    assert body["order_id"] == str(order.id) and body["order_no"] == order.order_no
    assert body["status"] == "AWAITING_PAYMENT"
    assert body["total_amount"] == "4500.00"  # string ไม่ใช่ number
    assert body["is_payment_overdue"] is False
    assert body["payment_due_at"] is not None
    assert res.headers["cache-control"] == "no-store"


async def test_awaiting_without_a_reservation_still_shows_the_account(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    await _configured(db_session)
    me, order = await _order(db_session, expires_in=None)
    res = await client.get(_url(order.id), headers=_auth(me))
    assert res.status_code == 200
    body = res.json()
    assert body["payment_due_at"] is None and body["is_payment_overdue"] is False
    assert body["bank_transfer"] == A_BANK


async def test_overdue_returns_null_account_and_does_not_read_platform_settings(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    await _configured(db_session)
    me, order = await _order(db_session, expires_in=-timedelta(minutes=1))
    seen, conn, spy = _settings_selects(db_session)
    try:
        res = await client.get(_url(order.id), headers=_auth(me))
    finally:
        event.remove(conn, "before_cursor_execute", spy)

    assert res.status_code == 200
    body = res.json()
    assert set(body) == TOP_KEYS
    assert body["bank_transfer"] is None and body["is_payment_overdue"] is True
    assert seen == []  # กรณี null ต้องไม่อ่าน platform_settings เลย
    assert FAKE_A_ACCOUNT_NO not in res.text


@pytest.mark.parametrize(
    "status", [s for s in OrderStatus if s is not OrderStatus.AWAITING_PAYMENT]
)
async def test_every_other_status_returns_null_even_with_a_live_reservation_and_a_broken_setting(
    client: AsyncClient, db_session: AsyncSession, status: OrderStatus
) -> None:
    """ตั้งค่าเป็นรูปเสียไว้ — ถ้าเส้นนี้ไปอ่านจะได้ 503; ได้ 200 null = ไม่ได้อ่าน"""
    await _set_raw(db_session, "garbage")
    me, order = await _order(db_session, status=status)
    seen, conn, spy = _settings_selects(db_session)
    try:
        res = await client.get(_url(order.id), headers=_auth(me))
    finally:
        event.remove(conn, "before_cursor_execute", spy)
    assert res.status_code == 200, res.text
    assert res.json()["bank_transfer"] is None and res.json()["status"] == status.value
    assert seen == []


async def test_the_overdue_edge_matches_the_list_definition(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """ขอบ `<=` ใช้ตัวเดียวกับ `GET /orders` — ออร์เดอร์ที่ list บอกว่า overdue ต้องไม่ได้บัญชี"""
    await _configured(db_session)
    me, order = await _order(db_session, expires_in=-timedelta(seconds=1))
    listed = await client.get("/api/v1/orders", headers=_auth(me))
    paid = await client.get(_url(order.id), headers=_auth(me))
    assert listed.json()["items"][0]["is_payment_overdue"] is True
    assert paid.json()["is_payment_overdue"] is True
    assert paid.json()["bank_transfer"] is None


# --------------------------------------------------------------------------
# 503 · 500
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "raw",
    ["", "garbage", "{}", '{"bank_name": "x"}'],
    ids=["unset", "garbage", "empty-object", "partial"],
)
async def test_a_waiting_order_with_an_unset_or_unusable_setting_is_503_not_an_empty_account(
    client: AsyncClient, db_session: AsyncSession, raw: str
) -> None:
    await _set_raw(db_session, raw)
    me, order = await _order(db_session)
    res = await client.get(_url(order.id), headers=_auth(me))
    assert res.status_code == 503
    assert res.json() == NOT_CONFIGURED
    assert "bank_transfer" not in res.text


async def test_the_503_body_never_echoes_the_stored_value(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    broken = _stored(typed()).replace(
        FAKE_A_ACCOUNT_NO, FAKE_A_ACCOUNT_NO + "9"
    )  # ไม่ canonical
    await _set_raw(db_session, broken)
    me, order = await _order(db_session)
    res = await client.get(_url(order.id), headers=_auth(me))
    assert res.status_code == 503 and res.json() == NOT_CONFIGURED
    for secret in (FAKE_A_ACCOUNT_NO, FAKE_A_ACCOUNT_NAME, FAKE_A_BANK_NAME):
        assert secret not in res.text


async def test_a_missing_row_is_500_for_a_waiting_order_but_not_for_a_lapsed_one(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    await db_session.execute(
        text("DELETE FROM platform_settings WHERE key = :k"),
        {"k": repo.BANK_TRANSFER_KEY},
    )
    me, waiting = await _order(db_session)
    res = await client.get(_url(waiting.id), headers=_auth(me))
    assert res.status_code == 500
    assert res.json()["error_code"] == "PLATFORM_SETTING_MISSING"

    seller = await _a_seller(db_session)
    order = await _seed_order(
        db_session, seller, me, expires_at=NOW - timedelta(minutes=5)
    )
    lapsed = await client.get(_url(order.id), headers=_auth(me))
    assert lapsed.status_code == 200 and lapsed.json()["bank_transfer"] is None


# --------------------------------------------------------------------------
# AC-7 · อ่านตาม DB · อ่านอย่างเดียว · log
# --------------------------------------------------------------------------


async def test_changing_the_setting_changes_the_response_without_a_code_change(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """🔴 mutation: ค่าคงที่แทนการอ่าน DB — A แล้ว B ต้องได้ B จริงทุกฟิลด์"""
    me, order = await _order(db_session)
    await _configured(db_session, A_BANK)
    first = await client.get(_url(order.id), headers=_auth(me))
    await _configured(db_session, typed_b())
    second = await client.get(_url(order.id), headers=_auth(me))
    assert first.json()["bank_transfer"] == A_BANK
    assert second.json()["bank_transfer"] == B_BANK != A_BANK


async def test_the_endpoint_writes_nothing_and_takes_no_lock(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    await _configured(db_session)
    me, order = await _order(db_session)
    statements: list[str] = []
    conn = db_session.bind.sync_connection

    def _spy(_c, _cur, statement, *_a):
        statements.append(" ".join(statement.upper().split()))

    event.listen(conn, "before_cursor_execute", _spy)
    try:
        res = await client.get(_url(order.id), headers=_auth(me))
    finally:
        event.remove(conn, "before_cursor_execute", _spy)
    assert res.status_code == 200
    relevant = [s for s in statements if not s.startswith(("SAVEPOINT", "RELEASE"))]
    assert relevant and all(s.startswith("SELECT") for s in relevant)
    assert not [s for s in relevant if "FOR UPDATE" in s or "FOR SHARE" in s]


async def test_no_account_number_reaches_any_log_record_at_debug(
    client: AsyncClient, db_session: AsyncSession, caplog: pytest.LogCaptureFixture
) -> None:
    await _configured(db_session)
    me, order = await _order(db_session)
    with caplog.at_level(logging.DEBUG):
        ok = await client.get(_url(order.id), headers=_auth(me))
        await _set_raw(db_session, "garbage")
        bad = await client.get(_url(order.id), headers=_auth(me))
    assert ok.status_code == 200 and bad.status_code == 503
    assert caplog.records  # ตัวดักทำงานจริง ไม่ใช่ว่างเปล่า
    rendered = "\n".join(r.getMessage() for r in caplog.records)
    assert FAKE_A_ACCOUNT_NO not in rendered
    assert FAKE_A_ACCOUNT_NAME not in rendered
    assert FAKE_A_BANK_NAME not in rendered


async def test_total_amount_is_the_grand_total_including_shipping_not_the_item_price(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """M-5 — ยอดที่ผู้ซื้อต้องโอนคือ `total_amount` (ของ + ค่าส่ง) · fixture เดิมค่าส่ง 0 จึงแยกสองค่าไม่ออก"""
    from decimal import Decimal

    await _configured(db_session)
    me, order = await _order(db_session)
    order.shipping_fee = Decimal("120.00")
    order.total_amount = order.item_price + order.shipping_fee
    order.seller_payout_amount = order.total_amount - order.commission_amount
    await db_session.flush()
    assert order.item_price != order.total_amount  # control: สองค่าต่างกันจริง

    res = await client.get(_url(order.id), headers=_auth(me))

    assert res.status_code == 200
    assert res.json()["total_amount"] == "4620.00"
    assert res.json()["total_amount"] != f"{order.item_price:.2f}"
