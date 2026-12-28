"""`scripts/orders/order_ops.py` บน production — SCR-08 · ADR-0015 Amendment 12 (A12-D1..D6)

ด่านของ `production_gate()` ①–⑧ ถูกทดสอบที่ `test_production_gate.py` แล้ว — ไฟล์นี้พิสูจน์ว่า
**lane นี้ป้อนด่านเหล่านั้นถูก**: แผนและ plan-hash (④) · `--backup-ref` (⑦) · actor จากผล gate ·
ตรวจแผนซ้ำหลังล็อก (A12-D4) · audit ปิดด้วย committed/failed/commit_unknown (A12-D5) ·
`main()` โหลด env และตรวจ target ของ production ถูกจริง (ไม่ต่อ production)

🔴 กฎของไฟล์นี้ (`test-quality`): เทสเชิงลบ match **ข้อความของด่านที่เป็นเป้า** ไม่ใช่แค่ exit code หรือ
ชนิด exception · ค่าของ audit assert ทีละฟิลด์ ไม่ใช่แค่รูปทรง · ข้อมูลผู้ซื้อ (ชื่อ ที่อยู่ เบอร์) ต้องไม่โผล่
stdout/stderr/audit
"""

from __future__ import annotations

import argparse
import os
import re
import sys
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import event, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.enums import OrderStatus, PaymentStatus
from app.repositories import payment_repository
from app.services import order_service
from scripts import _audit
from scripts import _production_gate as gate
from scripts.orders import order_ops
from scripts.seed import apply_suggestions
from scripts.seed._shared import PrecheckError
from tests.unit.test_order_ops import TARGET_LABEL, _args, _lines
from tests.unit.test_order_service import (
    _a_listing,
    _a_seller,
    _a_user,
    _an_address,
    _reserve_and_order,
)
from tests.unit.test_order_service_admin_lanes import (
    _a_claimed_payment,
    _advance_order,
    _an_admin,
)
from tests.unit.test_production_gate import (
    _make_admin,
    _setup_audit_dir,
    _setup_backup_ref,
    _setup_image_tag,
    _setup_totp,
)

RUN_NOW = datetime(2026, 12, 25, 10, 0, tzinfo=timezone.utc)
AT = datetime(2026, 12, 25, 9, 30, tzinfo=timezone.utc)
IMAGE_SHA = "c" * 40

# ข้อมูลผู้ซื้อที่ fixture `_an_address()` ใส่ไว้ — ห้ามโผล่ที่ไหนเลย
_BUYER_PII = tuple(str(v) for v in _an_address().model_dump().values())

# เส้น → (สถานะเริ่ม · มี payment CLAIMED ไหม · option เฉพาะเส้น · สถานะปลายทาง)
SCENARIOS = {
    "verify-payment": (
        OrderStatus.PAYMENT_REVIEW,
        True,
        {"bank_statement_checked": True},
        "AWAITING_SHIPMENT",
    ),
    "reject-payment": (
        OrderStatus.PAYMENT_REVIEW,
        True,
        {"reason": "ยอดโอนไม่ตรงกับออร์เดอร์ กรุณาจองและสั่งใหม่"},
        "CANCELLED",
    ),
    "ship": (
        OrderStatus.AWAITING_SHIPMENT,
        False,
        {"tracking_no": "TH0000000001", "carrier": "TestExpress"},
        "SHIPPED",
    ),
    "complete": (OrderStatus.SHIPPED, False, {}, "COMPLETED"),
}


async def _prod_env(db_session, monkeypatch, tmp_path) -> SimpleNamespace:
    admin = await _make_admin(db_session)
    _setup_totp(monkeypatch, tmp_path, at=RUN_NOW, verify_at=RUN_NOW)
    audit_dir = _setup_audit_dir(monkeypatch, tmp_path)
    backup_dir = tmp_path / "backups"
    backup_dir.mkdir(exist_ok=True)
    monkeypatch.setenv("OPS_BACKUP_DIR", str(backup_dir))
    backup_ref = _setup_backup_ref(tmp_path, mtime=RUN_NOW)
    _setup_image_tag(monkeypatch, tmp_path, sha=IMAGE_SHA)
    monkeypatch.setattr("builtins.input", lambda prompt="": "production")
    return SimpleNamespace(
        admin=admin,
        audit=audit_dir / "order-ops.jsonl",
        audit_dir=audit_dir,
        backup_ref=backup_ref,
    )


def _fresh_totp(env: SimpleNamespace) -> None:
    """รหัส TOTP เผาแล้วใช้ซ้ำไม่ได้ — จำลองรอรหัสใหม่จากแอป"""
    (env.audit_dir / "totp-last.json").unlink(missing_ok=True)


async def _order_in(db_session: AsyncSession, state: OrderStatus, with_payment: bool):
    seller = await _a_seller(db_session)
    poster = await _a_listing(db_session, seller)
    buyer = await _a_user(db_session, "buyer")
    order = await _reserve_and_order(db_session, poster, buyer)
    await _advance_order(db_session, order, actor=buyer, to=state)
    payment = await _a_claimed_payment(db_session, order) if with_payment else None
    return order, poster, payment


def _pargs(env, order, lane, *, commit=False, plan_hash=None, backup=None, **kw):
    ns = _args(
        lane=lane,
        order_no=order.order_no,
        actor=env.admin.email,
        at=kw.pop("at", AT),
        target="production",
        commit=commit,
        audit_log=kw.pop("audit_log", env.audit),
        **kw,
    )
    ns.plan_hash = plan_hash
    ns.backup_ref = str(backup) if backup is not None else None
    ns.allow_overwrite = []
    return ns


async def _run(db_session, ns) -> int:
    return await order_ops.dispatch(db_session, ns, "prod-label", now=RUN_NOW)


async def _dry_hash(db_session, env, capsys, order, lane, **kw) -> str:
    capsys.readouterr()
    assert await _run(db_session, _pargs(env, order, lane, **kw)) == 0
    out = capsys.readouterr().out
    found = re.search(r"plan-hash : ([0-9a-f]{64})", out)
    assert found, out
    return found.group(1)


def _assert_no_buyer_pii(*blobs: str) -> None:
    for blob in blobs:
        for value in _BUYER_PII:
            assert value not in blob, value
        assert "@" not in blob


# --------------------------------------------------------------------------
# A12-D1/D2 — ทั้งสี่เส้นผ่าน gate ครบ แล้วเขียนจริง
# --------------------------------------------------------------------------


@pytest.mark.parametrize("lane", list(SCENARIOS))
async def test_every_subcommand_runs_dry_run_then_commit_through_the_whole_gate(
    db_session, monkeypatch, tmp_path, capsys, lane: str
) -> None:
    start, with_payment, kw, expected = SCENARIOS[lane]
    env = await _prod_env(db_session, monkeypatch, tmp_path)
    order, _poster, payment = await _order_in(db_session, start, with_payment)
    common = dict(audit_log=env.audit, **kw)

    digest = await _dry_hash(db_session, env, capsys, order, lane, **common)
    assert order.status is start and not env.audit.exists()  # dry-run ไม่เขียนอะไร
    if payment is not None:
        assert payment.status is PaymentStatus.CLAIMED

    _fresh_totp(env)
    capsys.readouterr()
    rc = await _run(
        db_session,
        _pargs(
            env,
            order,
            lane,
            commit=True,
            plan_hash=digest,
            backup=env.backup_ref,
            **common,
        ),
    )
    out = capsys.readouterr()

    assert rc == 0
    assert order.status.value == expected
    records = _lines(env.audit)
    assert [r["phase"] for r in records] == ["intent", "committed"]
    for record in records:
        assert record["lane"] == lane
        assert record["order_no"] == order.order_no
        assert record["order_id"] == str(order.id)
        assert record["from_status"] == start.value
        assert record["to_status"] == expected
        assert record["target"] == "production"
        assert record["plan_hash"] == digest
        assert record["backup_ref"] == str(env.backup_ref)
        assert record["image_tag"] == IMAGE_SHA
        assert record["actor_user_id"] == str(env.admin.id)  # จากผลของ gate
        assert record["at"] == AT.isoformat()
        assert record["ran_at"] == RUN_NOW.isoformat()
    _assert_no_buyer_pii(env.audit.read_text(encoding="utf-8"), out.out, out.err)
    # ข้อความถึงผู้ซื้อ (--reason) ไม่ลง audit/จอ — มันคือข้อมูลของผู้ซื้อ ไม่ใช่ของ operator
    if "reason" in kw:
        assert kw["reason"] not in env.audit.read_text(encoding="utf-8") + out.out


async def test_dry_run_on_production_prints_the_plan_hash_and_touches_nothing(
    db_session, monkeypatch, tmp_path, capsys
) -> None:
    env = await _prod_env(db_session, monkeypatch, tmp_path)
    order, _, payment = await _order_in(db_session, OrderStatus.PAYMENT_REVIEW, True)

    await _dry_hash(
        db_session,
        env,
        capsys,
        order,
        "verify-payment",
        bank_statement_checked=True,
    )
    out = capsys.readouterr()
    assert order.status is OrderStatus.PAYMENT_REVIEW
    assert payment.status is PaymentStatus.CLAIMED
    assert not env.audit.exists()
    assert out.err == ""


async def test_dev_and_sit_never_call_the_production_gate(
    db_session, monkeypatch, tmp_path
) -> None:
    """A12-D6 — ด่านเดิมของ lane: actor `is_admin` เท่านั้น ไม่มี TOTP/plan-hash/backup-ref"""

    async def _boom(*_a, **_k):
        raise AssertionError("dev/sit ต้องไม่เข้า production_gate()")

    monkeypatch.setattr(gate, "production_gate", _boom)
    admin = await _an_admin(db_session)
    order, _, _ = await _order_in(db_session, OrderStatus.SHIPPED, False)
    ns = _args(
        lane="complete",
        order_no=order.order_no,
        actor=admin.email,
        commit=True,
        audit_log=tmp_path / "a.jsonl",
    )
    assert await order_ops.dispatch(db_session, ns, TARGET_LABEL, now=RUN_NOW) == 0
    record = _lines(tmp_path / "a.jsonl")[-1]
    assert record["target"] == "dev"
    assert record["image_tag"] is None and record["backup_ref"] is None
    assert re.fullmatch(r"[0-9a-f]{64}", record["plan_hash"])


# --------------------------------------------------------------------------
# ด่าน ④ · ⑦ — ปฏิเสธด้วยข้อความของด่านนั้น (ไม่ใช่แค่ exit code) และไม่เขียนอะไร
# --------------------------------------------------------------------------


async def _assert_untouched(db_session, env, order, payment) -> None:
    assert order.status is OrderStatus.PAYMENT_REVIEW
    assert payment.status is PaymentStatus.CLAIMED
    assert not env.audit.exists()


@pytest.mark.parametrize("given", [None, "", "0" * 64])
async def test_commit_without_a_matching_plan_hash_is_refused_at_gate_4(
    db_session, monkeypatch, tmp_path, given
) -> None:
    env = await _prod_env(db_session, monkeypatch, tmp_path)
    order, _, payment = await _order_in(db_session, OrderStatus.PAYMENT_REVIEW, True)
    with pytest.raises(PrecheckError, match="--plan-hash ไม่ตรงกับผลคำนวณของรอบนี้"):
        await _run(
            db_session,
            _pargs(
                env,
                order,
                "verify-payment",
                commit=True,
                plan_hash=given,
                backup=env.backup_ref,
                bank_statement_checked=True,
            ),
        )
    await _assert_untouched(db_session, env, order, payment)


async def test_commit_without_a_backup_ref_is_refused_at_gate_7_even_with_a_valid_plan_hash(
    db_session, monkeypatch, tmp_path, capsys
) -> None:
    env = await _prod_env(db_session, monkeypatch, tmp_path)
    order, _, payment = await _order_in(db_session, OrderStatus.PAYMENT_REVIEW, True)
    kw = dict(bank_statement_checked=True)
    digest = await _dry_hash(db_session, env, capsys, order, "verify-payment", **kw)
    _fresh_totp(env)

    with pytest.raises(
        PrecheckError, match="--commit บน production ต้องระบุ --backup-ref"
    ):
        await _run(
            db_session,
            _pargs(env, order, "verify-payment", commit=True, plan_hash=digest, **kw),
        )
    await _assert_untouched(db_session, env, order, payment)


async def test_commit_with_a_stale_backup_is_refused_at_gate_7(
    db_session, monkeypatch, tmp_path, capsys
) -> None:
    env = await _prod_env(db_session, monkeypatch, tmp_path)
    old = (RUN_NOW - timedelta(hours=3)).timestamp()
    os.utime(env.backup_ref, (old, old))
    order, _, payment = await _order_in(db_session, OrderStatus.PAYMENT_REVIEW, True)
    kw = dict(bank_statement_checked=True)
    digest = await _dry_hash(db_session, env, capsys, order, "verify-payment", **kw)
    _fresh_totp(env)

    with pytest.raises(PrecheckError, match="เก่าเกิน"):
        await _run(
            db_session,
            _pargs(
                env,
                order,
                "verify-payment",
                commit=True,
                plan_hash=digest,
                backup=env.backup_ref,
                **kw,
            ),
        )
    await _assert_untouched(db_session, env, order, payment)


async def test_production_without_an_audit_log_is_refused_even_on_dry_run(
    db_session, monkeypatch, tmp_path
) -> None:
    env = await _prod_env(db_session, monkeypatch, tmp_path)
    order, _, payment = await _order_in(db_session, OrderStatus.PAYMENT_REVIEW, True)
    ns = _pargs(env, order, "verify-payment", bank_statement_checked=True)
    ns.audit_log = None
    with pytest.raises(PrecheckError, match="production ต้องระบุ --audit-log"):
        await _run(db_session, ns)
    await _assert_untouched(db_session, env, order, payment)


# ค่าที่ผู้รันพิมพ์เปลี่ยนหลัง dry-run ⇒ plan-hash ไม่ตรง — ทุกตัวที่ A12-D3 ระบุ
_TYPED_CHANGES = [
    ("reject-payment", "reason", "ข้อความอื่นถึงผู้ซื้อ"),
    ("ship", "tracking_no", "TH0000000002"),
    ("ship", "carrier", "OtherExpress"),
    ("ship", "at", AT + timedelta(minutes=1)),
    ("verify-payment", "at", AT + timedelta(minutes=1)),
]


@pytest.mark.parametrize(("lane", "field", "changed"), _TYPED_CHANGES)
async def test_a_typed_value_changed_after_the_dry_run_is_refused_at_gate_4(
    db_session, monkeypatch, tmp_path, capsys, lane: str, field: str, changed
) -> None:
    start, with_payment, kw, _ = SCENARIOS[lane]
    env = await _prod_env(db_session, monkeypatch, tmp_path)
    order, _, _ = await _order_in(db_session, start, with_payment)
    digest = await _dry_hash(db_session, env, capsys, order, lane, **kw)
    _fresh_totp(env)

    with pytest.raises(PrecheckError, match="--plan-hash ไม่ตรงกับผลคำนวณของรอบนี้"):
        await _run(
            db_session,
            _pargs(
                env,
                order,
                lane,
                commit=True,
                plan_hash=digest,
                backup=env.backup_ref,
                **{**kw, field: changed},
            ),
        )
    assert order.status is start and not env.audit.exists()


async def test_a_payment_row_changed_between_the_rounds_is_refused_at_gate_4(
    db_session, monkeypatch, tmp_path, capsys
) -> None:
    env = await _prod_env(db_session, monkeypatch, tmp_path)
    order, _, payment = await _order_in(db_session, OrderStatus.PAYMENT_REVIEW, True)
    kw = dict(bank_statement_checked=True)
    digest = await _dry_hash(db_session, env, capsys, order, "verify-payment", **kw)
    await db_session.execute(
        text("UPDATE payments SET updated_at = :ts WHERE id = :id"),
        {"ts": RUN_NOW + timedelta(minutes=5), "id": payment.id},
    )
    _fresh_totp(env)

    with pytest.raises(PrecheckError, match="--plan-hash ไม่ตรงกับผลคำนวณของรอบนี้"):
        await _run(
            db_session,
            _pargs(
                env,
                order,
                "verify-payment",
                commit=True,
                plan_hash=digest,
                backup=env.backup_ref,
                **kw,
            ),
        )
    assert not env.audit.exists()


async def test_an_order_that_moved_between_the_rounds_is_refused_before_the_gate(
    db_session, monkeypatch, tmp_path, capsys
) -> None:
    """ออร์เดอร์ขยับไปแล้ว (เช่นรอบแรกสำเร็จจริง) — ตารางกฎปฏิเสธก่อนถึง gate ไม่ต้องกรอก TOTP"""
    env = await _prod_env(db_session, monkeypatch, tmp_path)
    order, _, _ = await _order_in(db_session, OrderStatus.PAYMENT_REVIEW, True)
    kw = dict(bank_statement_checked=True)
    digest = await _dry_hash(db_session, env, capsys, order, "verify-payment", **kw)
    await order_service.apply_order_transition(
        db_session,
        order.id,
        to_status=OrderStatus.AWAITING_SHIPMENT,
        actor_user_id=env.admin.id,
        reason=None,
        at=RUN_NOW,
    )
    capsys.readouterr()

    rc = await _run(
        db_session,
        _pargs(
            env,
            order,
            "verify-payment",
            commit=True,
            plan_hash=digest,
            backup=env.backup_ref,
            **kw,
        ),
    )
    assert rc == 1
    assert "เส้นนี้จะถูกปฏิเสธ: AWAITING_SHIPMENT → AWAITING_SHIPMENT" in (
        capsys.readouterr().err
    )
    assert not env.audit.exists()


async def test_a_non_google_admin_is_refused_by_the_gate_not_by_the_lane(
    db_session, monkeypatch, tmp_path
) -> None:
    """actor มาจาก gate (A12-D5) — ด่าน ① ปฏิเสธแอดมินที่ไม่ใช่ google-only ทั้งที่ dev/sit รับได้"""
    from app.models.enums import OAuthProvider

    env = await _prod_env(db_session, monkeypatch, tmp_path)
    mixed = await _make_admin(
        db_session,
        "mixed@example.test",
        providers=(OAuthProvider.google, OAuthProvider.password),
    )
    order, _, payment = await _order_in(db_session, OrderStatus.PAYMENT_REVIEW, True)
    ns = _pargs(env, order, "verify-payment", bank_statement_checked=True)
    ns.actor = mixed.email
    with pytest.raises(PrecheckError, match="google"):
        await _run(db_session, ns)
    await _assert_untouched(db_session, env, order, payment)


# --------------------------------------------------------------------------
# A12-D3 — plan-hash เปลี่ยนเมื่อ **แต่ละส่วน** ของแผนเปลี่ยน
# --------------------------------------------------------------------------

_P1 = (
    "00000000-0000-0000-0000-0000000000a1",
    "CLAIMED",
    "2026-12-25T09:00:00+00:00",
    "1500.00",
)


def _plan_args(**over) -> argparse.Namespace:
    base = dict(
        lane="reject-payment",
        order_no="PN-261225-0001",
        reason="เหตุผลตั้งต้น",
        carrier="Carrier",
        tracking_no="TH1",
        at=AT,
        bank_statement_checked=False,
    )
    base.update(over)
    return argparse.Namespace(**base)


_ORDER_ID = uuid.UUID("00000000-0000-0000-0000-00000000b001")


def _hash(args=None, **over) -> str:
    plan_kw = dict(
        order_id=_ORDER_ID,
        from_status="PAYMENT_REVIEW",
        to_status="CANCELLED",
        total_amount="1500.00",
        payments_state=(_P1,),
        auto_confirm_due_at=None,
    )
    plan_kw.update(over)
    plan = order_ops.build_plan(args or _plan_args(), **plan_kw)
    return order_ops.plan_hash_of(plan)


_PLAN_CHANGES = {
    "subcommand": dict(args=_plan_args(lane="verify-payment")),
    "order_no": dict(args=_plan_args(order_no="PN-261225-0002")),
    "order_id": dict(order_id=uuid.UUID("00000000-0000-0000-0000-00000000b002")),
    "from_status": dict(from_status="AWAITING_SHIPMENT"),
    "to_status": dict(to_status="COMPLETED"),
    "payment_id": dict(payments_state=(("x" + _P1[0], *_P1[1:]),)),
    "payment_status": dict(payments_state=((_P1[0], "REJECTED", *_P1[2:]),)),
    "payment_updated_at": dict(
        payments_state=((_P1[0], _P1[1], "2026-12-25T09:00:01+00:00", _P1[3]),)
    ),
    "payment_amount_expected": dict(payments_state=((*_P1[:3], "1500.01"),)),
    "order_total_amount": dict(total_amount="1500.01"),
    "auto_confirm_due_at": dict(auto_confirm_due_at="2027-01-01T09:30:00+00:00"),
    "extra_payment_row": dict(
        payments_state=(
            _P1,
            ("00000000-0000-0000-0000-0000000000a2", "VERIFIED", "t", "1"),
        )
    ),
    "no_payment_rows": dict(payments_state=()),
    "reason": dict(args=_plan_args(reason="เหตุผลอื่น")),
    "carrier": dict(args=_plan_args(carrier="Other")),
    "tracking_no": dict(args=_plan_args(tracking_no="TH2")),
    "at": dict(args=_plan_args(at=AT + timedelta(seconds=1))),
    "bank_statement_checked": dict(args=_plan_args(bank_statement_checked=True)),
}


@pytest.mark.parametrize("part", list(_PLAN_CHANGES))
def test_the_plan_hash_changes_when_each_part_of_the_plan_changes(part: str) -> None:
    assert _hash(**_PLAN_CHANGES[part]) != _hash()


def test_the_plan_hash_is_deterministic_and_is_the_shared_digest_of_an_empty_file() -> (
    None
):
    plan = order_ops.build_plan(
        _plan_args(),
        order_id=_ORDER_ID,
        from_status="PAYMENT_REVIEW",
        to_status="CANCELLED",
        total_amount="1500.00",
        payments_state=(_P1,),
    )
    assert _hash() == _hash() == gate.plan_digest(b"", repr(plan))
    assert re.fullmatch(r"[0-9a-f]{64}", _hash())


def test_the_payment_state_does_not_depend_on_row_order() -> None:
    a = SimpleNamespace(
        id="a", status=PaymentStatus.CLAIMED, updated_at=AT, amount_expected="1"
    )
    b = SimpleNamespace(
        id="b", status=PaymentStatus.REJECTED, updated_at=AT, amount_expected="2"
    )
    assert order_ops._payments_state([a, b]) == order_ops._payments_state([b, a])
    assert order_ops._payments_state([]) == ()


# --------------------------------------------------------------------------
# A12-D4 — ล็อก posters → orders แล้วตรวจแผนซ้ำ · ไม่ตรง = ปฏิเสธก่อนเขียน
# --------------------------------------------------------------------------


def _spy(session: AsyncSession) -> tuple[list[str], object, object]:
    seen: list[str] = []
    conn = session.bind.sync_connection

    def _record(_c, _cur, statement, *_a):
        seen.append(" ".join(statement.split()).upper())

    event.listen(conn, "before_cursor_execute", _record)
    return seen, conn, _record


@pytest.mark.parametrize("sneak", ["payment_row", "order_status"])
async def test_a_plan_that_changed_after_the_lock_is_refused_before_any_write(
    db_session, tmp_path, monkeypatch, capsys, sneak: str
) -> None:
    """🔴 mutation: ข้ามการตรวจหลังล็อก

    `payment_row` — payment ขยับแต่ออร์เดอร์ยัง PAYMENT_REVIEW ⇒ ถ้าไม่ตรวจซ้ำ service จะ **สำเร็จ**
    (rc 0 · ยืนยันเงินตามแผนที่ผู้รันไม่ได้เห็น) · `order_status` — ถ้าไม่ตรวจซ้ำจะไปล้มที่
    `OrderTransitionNotAllowed` (error คนละชื่อ) ⇒ assert ชื่อ error + ข้อความ ไม่ใช่แค่ rc
    """
    admin = await _an_admin(db_session)
    order, _, payment = await _order_in(db_session, OrderStatus.PAYMENT_REVIEW, True)
    audit = tmp_path / "audit.jsonl"
    seen, conn, spy = _spy(db_session)
    marker: list[int] = []
    real = payment_repository.list_for_order

    async def _sneaky(session, order_id, *, for_update=False):
        rows = await real(session, order_id, for_update=for_update)
        if not for_update:  # อ่านเพื่อสร้างแผน — คนอื่นแก้ทันทีหลังจากนั้น
            if sneak == "payment_row":
                await session.execute(
                    text("UPDATE payments SET updated_at = :ts WHERE id = :id"),
                    {"ts": RUN_NOW + timedelta(hours=1), "id": payment.id},
                )
            else:
                await session.execute(
                    text(
                        "UPDATE orders SET status = 'AWAITING_SHIPMENT' WHERE id = :id"
                    ),
                    {"id": order.id},
                )
            marker.append(len(seen))
        return rows

    monkeypatch.setattr(payment_repository, "list_for_order", _sneaky)
    ns = _args(
        lane="verify-payment",
        order_no=order.order_no,
        actor=admin.email,
        commit=True,
        audit_log=audit,
        bank_statement_checked=True,
    )
    try:
        rc = await order_ops.dispatch(db_session, ns, TARGET_LABEL, now=RUN_NOW)
    finally:
        event.remove(conn, "before_cursor_execute", spy)

    err = capsys.readouterr().err
    assert rc == 1 and marker
    expected_text = (
        "แถวการชำระเงินของออร์เดอร์เปลี่ยนระหว่างรอบนี้"
        if sneak == "payment_row"
        else "ออร์เดอร์เปลี่ยนสถานะระหว่างรอบนี้"
    )
    assert expected_text in err
    records = _lines(audit)
    assert [r["phase"] for r in records] == ["intent", "failed"]
    assert records[-1]["error"] == "PrecheckError"
    after = seen[marker[0] :]
    assert any(s.endswith("FOR UPDATE") for s in after)  # ล็อกแล้วเจอว่าเปลี่ยน
    assert not [s for s in after if s.startswith(("UPDATE", "INSERT", "DELETE"))]


async def test_the_recheck_locks_posters_then_orders_before_anything_else(
    db_session, tmp_path
) -> None:
    admin = await _an_admin(db_session)
    order, _, _ = await _order_in(db_session, OrderStatus.SHIPPED, False)
    seen, conn, spy = _spy(db_session)
    try:
        rc = await order_ops.dispatch(
            db_session,
            _args(
                lane="complete",
                order_no=order.order_no,
                actor=admin.email,
                commit=True,
                audit_log=tmp_path / "a.jsonl",
            ),
            TARGET_LABEL,
            now=RUN_NOW,
        )
    finally:
        event.remove(conn, "before_cursor_execute", spy)
    assert rc == 0
    locks = [
        re.search(r"FROM (\w+)", s).group(1) for s in seen if s.endswith("FOR UPDATE")
    ]
    # ลำดับ posters → orders (ADR-0033 D3) ก่อนอย่างอื่น แล้วจึง payments ของการตรวจแผน
    assert locks[:3] == ["POSTERS", "ORDERS", "PAYMENTS"]
    first_write = next(i for i, s in enumerate(seen) if s.startswith("UPDATE"))
    assert seen.index(
        next(s for s in seen if s.endswith("FOR UPDATE"))
    ) < first_write  # fmt: skip


async def test_the_lane_adds_no_status_writer_of_its_own() -> None:
    """ไม่มีผู้เขียนสถานะใหม่ — สคริปต์ไม่แตะ `.status =` ของตารางใดเลย (ประตูอยู่ที่ service)"""
    source = Path(order_ops.__file__).read_text(encoding="utf-8")
    code = "\n".join(
        line for line in source.splitlines() if not line.lstrip().startswith("#")
    )
    assert not re.search(r"\.status\s*=[^=]", code)
    assert "UPDATE " not in code.upper().replace("FOR UPDATE", "")


# --------------------------------------------------------------------------
# A12-D5 — audit: intent → committed / failed / commit_unknown
# --------------------------------------------------------------------------


async def test_a_service_failure_closes_the_audit_with_failed_and_the_gate_values(
    db_session, monkeypatch, tmp_path, capsys
) -> None:
    env = await _prod_env(db_session, monkeypatch, tmp_path)
    order, _, _ = await _order_in(db_session, OrderStatus.SHIPPED, False)
    digest = await _dry_hash(db_session, env, capsys, order, "complete")
    _fresh_totp(env)

    async def _boom(*_a, **_k):
        raise RuntimeError(f"รายละเอียดภายใน {_BUYER_PII[0]}")

    monkeypatch.setattr(order_service, "complete_order", _boom)
    capsys.readouterr()
    rc = await _run(
        db_session,
        _pargs(
            env, order, "complete", commit=True, plan_hash=digest, backup=env.backup_ref
        ),
    )
    out = capsys.readouterr()

    assert rc == 1
    records = _lines(env.audit)
    assert [r["phase"] for r in records] == ["intent", "failed"]
    closing = records[-1]
    assert closing["error"] == "RuntimeError"
    assert closing["plan_hash"] == digest
    assert closing["backup_ref"] == str(env.backup_ref)
    assert closing["image_tag"] == IMAGE_SHA
    assert "ล้มเหลว" in out.err and "ไม่ทราบผล" not in out.err
    _assert_no_buyer_pii(env.audit.read_text(encoding="utf-8"), out.out, out.err)


async def test_a_commit_that_raises_closes_the_audit_with_commit_unknown(
    db_session, monkeypatch, tmp_path, capsys
) -> None:
    """🔴 mutation: ถอด `commit_unknown` (ทุก error ลงเป็น `failed`) — ต้องแดงที่ phase และข้อความ"""
    env = await _prod_env(db_session, monkeypatch, tmp_path)
    order, _, _ = await _order_in(db_session, OrderStatus.SHIPPED, False)
    digest = await _dry_hash(db_session, env, capsys, order, "complete")
    _fresh_totp(env)

    async def _boom_commit() -> None:
        raise ConnectionResetError(f"หลุด {_BUYER_PII[0]}")

    monkeypatch.setattr(db_session, "commit", _boom_commit)
    capsys.readouterr()
    rc = await _run(
        db_session,
        _pargs(
            env, order, "complete", commit=True, plan_hash=digest, backup=env.backup_ref
        ),
    )
    out = capsys.readouterr()
    monkeypatch.undo()

    assert rc == 1
    records = _lines(env.audit)
    assert [r["phase"] for r in records] == ["intent", "commit_unknown"]
    closing = records[-1]
    assert closing["error"] == "ConnectionResetError"
    assert closing["plan_hash"] == digest
    assert closing["backup_ref"] == str(env.backup_ref)
    assert closing["image_tag"] == IMAGE_SHA
    assert closing["actor_user_id"] == str(env.admin.id)
    assert "ไม่ทราบผล" in out.err and order_ops.README_HEADING_COMMIT_UNKNOWN in out.err
    assert "ล้มเหลว" not in out.err  # ห้ามบอกว่าล้มเหลวเฉย ๆ
    assert "หลุด" not in env.audit.read_text(encoding="utf-8") + out.err
    _assert_no_buyer_pii(env.audit.read_text(encoding="utf-8"), out.out, out.err)


async def test_the_audit_events_come_in_the_order_intent_recheck_service_commit_committed(
    db_session, tmp_path, monkeypatch
) -> None:
    admin = await _an_admin(db_session)
    order, _, _ = await _order_in(db_session, OrderStatus.SHIPPED, False)
    events: list[str] = []
    real_append = order_ops.append_audit_line
    real_commit = db_session.commit
    real_complete = order_service.complete_order

    def _append(path, record):
        events.append(record["phase"])
        real_append(path, record)

    async def _commit():
        events.append("db-commit")
        await real_commit()

    async def _complete(*a, **k):
        events.append("service")
        return await real_complete(*a, **k)

    monkeypatch.setattr(order_ops, "append_audit_line", _append)
    monkeypatch.setattr(db_session, "commit", _commit)
    monkeypatch.setattr(order_service, "complete_order", _complete)
    rc = await order_ops.dispatch(
        db_session,
        _args(
            lane="complete",
            order_no=order.order_no,
            actor=admin.email,
            commit=True,
            audit_log=tmp_path / "a.jsonl",
        ),
        TARGET_LABEL,
        now=RUN_NOW,
    )
    assert rc == 0
    assert events == ["intent", "service", "db-commit", "committed"]


async def test_a_committed_line_that_cannot_be_written_tells_the_operator_not_to_rerun(
    db_session, tmp_path, monkeypatch, capsys
) -> None:
    admin = await _an_admin(db_session)
    order, _, _ = await _order_in(db_session, OrderStatus.SHIPPED, False)
    audit = tmp_path / "a.jsonl"
    real_append = order_ops.append_audit_line

    def _append(path, record):
        if record["phase"] == "committed":
            raise _audit.AuditWriteFailed("disk full")
        real_append(path, record)

    monkeypatch.setattr(order_ops, "append_audit_line", _append)
    rc = await order_ops.dispatch(
        db_session,
        _args(
            lane="complete",
            order_no=order.order_no,
            actor=admin.email,
            commit=True,
            audit_log=audit,
        ),
        TARGET_LABEL,
        now=RUN_NOW,
    )
    err = capsys.readouterr().err
    assert rc == 1
    assert "เขียน DB สำเร็จแล้ว" in err and "ห้ามรันซ้ำ" in err
    assert order_ops.README_HEADING_COMMITTED_AUDIT_FAILED in err
    assert order.status is OrderStatus.COMPLETED  # DB เขียนแล้วจริง
    assert [r["phase"] for r in _lines(audit)] == ["intent"]


async def test_audit_and_stdout_carry_no_buyer_data_on_a_dev_run_either(
    db_session, tmp_path, capsys
) -> None:
    admin = await _an_admin(db_session)
    order, _, _ = await _order_in(db_session, OrderStatus.AWAITING_SHIPMENT, False)
    audit = tmp_path / "a.jsonl"
    rc = await order_ops.dispatch(
        db_session,
        _args(
            lane="ship",
            order_no=order.order_no,
            actor=admin.email,
            commit=True,
            audit_log=audit,
            tracking_no="TH0000000009",
            carrier="TestExpress",
        ),
        TARGET_LABEL,
        now=RUN_NOW,
    )
    out = capsys.readouterr()
    assert rc == 0
    _assert_no_buyer_pii(audit.read_text(encoding="utf-8"), out.out, out.err)


# --------------------------------------------------------------------------
# parser · ขอบเขต (ไม่เพิ่ม subcommand) · docstring ไม่โกหกว่าปิดอยู่
# --------------------------------------------------------------------------


def test_the_four_subcommands_are_unchanged_and_all_take_plan_hash_and_backup_ref() -> (
    None
):
    assert order_ops.LANES == ("verify-payment", "reject-payment", "ship", "complete")
    parser = order_ops.build_parser()
    sub = next(a for a in parser._actions if isinstance(a, argparse._SubParsersAction))
    assert tuple(sub.choices) == order_ops.LANES  # ไม่มี cancel
    for lane, (_s, _p, kw, _e) in SCENARIOS.items():
        argv = [
            lane,
            "--order-no",
            "PN-261225-0001",
            "--actor",
            "x",
            "--at",
            "t",
            "--target",
            "production",
            "--plan-hash",
            "h",
            "--backup-ref",
            "/b",
        ]
        if lane == "reject-payment":
            argv += ["--reason", "r"]
        if lane == "ship":
            argv += ["--tracking-no", "t"]
        ns = parser.parse_args(argv)
        assert ns.plan_hash == "h" and ns.backup_ref == "/b"


def test_the_lane_is_in_the_production_set_and_no_doc_still_says_it_is_closed() -> None:
    assert "order_ops" in gate.PRODUCTION_LANES
    root = Path(order_ops.__file__).parents[2]
    stale = (
        "ยังไม่อยู่ใน PRODUCTION_LANES",
        "ยังถูกปฏิเสธที่ gate",
        "ไม่มี `production` โดยตั้งใจ",
        "production ยังไม่เปิดสำหรับเส้นนี้",
        'แม้วันนี้ target=="production" จะไม่มีวันไปถึง',
    )
    for rel in (
        "scripts/orders/order_ops.py",
        "scripts/orders/README.md",
        "scripts/_actor.py",
        "scripts/seed/README.md",
    ):
        body = (root / rel).read_text(encoding="utf-8")
        for phrase in stale:
            assert phrase not in body, (rel, phrase)
    assert "`order_ops` → `SCR-08`" not in (root / "scripts/seed/README.md").read_text(
        encoding="utf-8"
    )


# --------------------------------------------------------------------------
# main() — `--target production` โหลด env/ตรวจ target ถูกจริง (ไม่ต่อ production)
# --------------------------------------------------------------------------

_PROD_URL = (
    "postgresql+asyncpg://fake_user:fake_pw@prod-db.internal.test:5432/fake_prod"
)
_DEV_URL = "postgresql+asyncpg://fake_user:fake_pw@localhost:5432/dev_only"


def _forget_env(monkeypatch, *names: str) -> None:
    """ให้ตัวแปรหายไปจาก os.environ ระหว่างเทส และ**คืนสภาพ/ลบทิ้งตอนจบ**
    (`_load_env()` เติมด้วย `setdefault` — ไม่ทำแบบนี้ค่าจะรั่วไปเทสอื่น)"""
    for name in names:
        monkeypatch.setenv(name, "placeholder")
        del os.environ[name]


def _main_env(monkeypatch, tmp_path, *, with_prod_file: bool = True):
    monkeypatch.setattr(apply_suggestions, "REPO_ROOT", tmp_path)
    (tmp_path / ".env").write_text(
        f"DATABASE_URL={_DEV_URL}\nORDER_OPS_PROBE=from-dotenv\n", encoding="utf-8"
    )
    if with_prod_file:
        (tmp_path / ".env.production").write_text(
            f"DATABASE_URL={_PROD_URL}\nENVIRONMENT=production\n"
            "ORDER_OPS_PROBE=from-env-production\n",
            encoding="utf-8",
        )
    _forget_env(monkeypatch, "DATABASE_URL", "ENVIRONMENT", "ORDER_OPS_PROBE")
    calls: list[tuple] = []

    async def _fake_run(args, target_label, *, now):
        calls.append((args, target_label))
        return 0

    monkeypatch.setattr(order_ops, "run", _fake_run)  # ไม่มี session ไม่ต่อ DB ใด ๆ
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "order_ops.py",
            "complete",
            "--order-no",
            "PN-261225-0001",
            "--actor",
            "admin@example.test",
            "--at",
            "2020-01-01T00:00:00+07:00",
            "--target",
            "production",
            "--plan-hash",
            "h" * 64,
            "--backup-ref",
            "/app/var/ops/backups/x.dump",
            "--audit-log",
            "/app/var/ops/audit/order-ops.jsonl",
            "--commit",
        ],
    )
    return calls


def test_main_loads_env_production_and_accepts_a_matching_production_target(
    monkeypatch, tmp_path
) -> None:
    calls = _main_env(monkeypatch, tmp_path)

    assert order_ops.main() == 0

    ((args, label),) = calls
    assert args.target == "production"
    assert args.plan_hash == "h" * 64
    assert args.backup_ref == "/app/var/ops/backups/x.dump"
    assert label == "prod-db.internal.test/fake_prod"
    # ค่ามาจาก `.env.production` ไม่ใช่ `.env`
    assert os.environ["ORDER_OPS_PROBE"] == "from-env-production"
    assert os.environ["DATABASE_URL"] == _PROD_URL


def test_main_refuses_production_when_the_environment_is_not_production(
    monkeypatch, tmp_path, capsys
) -> None:
    calls = _main_env(monkeypatch, tmp_path)
    monkeypatch.setenv("ENVIRONMENT", "development")

    assert order_ops.main() == 1

    err = capsys.readouterr().err
    assert "--target production แต่ ENVIRONMENT" in err and not calls


def test_main_refuses_production_when_database_url_is_not_the_production_one(
    monkeypatch, tmp_path, capsys
) -> None:
    calls = _main_env(monkeypatch, tmp_path)
    monkeypatch.setenv("DATABASE_URL", _DEV_URL)

    assert order_ops.main() == 1

    err = capsys.readouterr().err
    assert "ไม่ตรงกับค่าใน .env.production" in err and not calls
    assert "fake_pw" not in err  # ไม่พิมพ์รหัสผ่านของ URL


def test_main_refuses_production_without_an_env_production_file_and_never_falls_back_to_dotenv(
    monkeypatch, tmp_path, capsys
) -> None:
    calls = _main_env(monkeypatch, tmp_path, with_prod_file=False)

    assert order_ops.main() == 1  # `.env` มี DATABASE_URL แต่ production ต้องไม่อ่านมัน

    assert "ไม่พบ DATABASE_URL" in capsys.readouterr().err and not calls
    assert "DATABASE_URL" not in os.environ


def test_main_requires_an_audit_log_for_commit_on_production(
    monkeypatch, tmp_path
) -> None:
    _main_env(monkeypatch, tmp_path)
    monkeypatch.setattr(
        sys, "argv", [a for a in sys.argv if not a.startswith("/app/var/ops/audit")]
    )
    # argv ยังมี `--audit-log` โดดเดี่ยว → ถอดทั้งคู่
    idx = sys.argv.index("--audit-log")
    monkeypatch.setattr(sys, "argv", sys.argv[:idx] + sys.argv[idx + 1 :])
    with pytest.raises(SystemExit) as exc:
        order_ops.main()
    assert exc.value.code == 2


# --------------------------------------------------------------------------
# critic รอบ 1 — ยอด · auto_confirm_due_at · ไม่มี CLAIMED · ป้าย attribution · main() ชั้นสุดท้าย
# --------------------------------------------------------------------------


async def _set_inspection_days(session: AsyncSession, days: int) -> None:
    await session.execute(
        text("UPDATE platform_settings SET value = :v WHERE key = :k"),
        {"v": str(days), "k": order_service.SETTING_INSPECTION_PERIOD_DAYS},
    )


async def _current_days(session: AsyncSession) -> int:
    return int(
        await session.scalar(
            text("SELECT value FROM platform_settings WHERE key = :k"),
            {"k": order_service.SETTING_INSPECTION_PERIOD_DAYS},
        )
    )


_SHIP_KW = {"tracking_no": "TH0000000001", "carrier": "TestExpress"}


async def test_ship_prints_the_due_date_and_writes_exactly_that_value(
    db_session, tmp_path, capsys
) -> None:
    admin = await _an_admin(db_session)
    order, _, _ = await _order_in(db_session, OrderStatus.AWAITING_SHIPMENT, False)
    days = await _current_days(db_session)
    expected = AT + timedelta(days=days)
    common = dict(
        lane="ship", order_no=order.order_no, actor=admin.email, at=AT, **_SHIP_KW
    )

    assert (
        await order_ops.dispatch(db_session, _args(**common), TARGET_LABEL, now=RUN_NOW)
        == 0
    )
    dry = capsys.readouterr().out
    assert f"auto_confirm_due_at (ที่จะเขียน) : {expected.isoformat()}" in dry

    rc = await order_ops.dispatch(
        db_session,
        _args(commit=True, audit_log=tmp_path / "a.jsonl", **common),
        TARGET_LABEL,
        now=RUN_NOW,
    )
    assert rc == 0 and order.auto_confirm_due_at == expected  # ค่าที่เห็น = ค่าที่เขียน
    assert await order_service.compute_auto_confirm_due_at(db_session, AT) == expected


async def test_the_inspection_period_changed_between_the_rounds_is_refused_at_gate_4(
    db_session, monkeypatch, tmp_path, capsys
) -> None:
    """🔴 mutation: ไม่ผูก `auto_confirm_due_at` เข้าแผน — critic probe: dry-run ตอน 7 → แก้เป็น 1 → commit ผ่าน"""
    env = await _prod_env(db_session, monkeypatch, tmp_path)
    order, _, _ = await _order_in(db_session, OrderStatus.AWAITING_SHIPMENT, False)
    await _set_inspection_days(db_session, 7)
    digest = await _dry_hash(db_session, env, capsys, order, "ship", **_SHIP_KW)
    await _set_inspection_days(db_session, 1)
    _fresh_totp(env)

    with pytest.raises(PrecheckError, match="--plan-hash ไม่ตรงกับผลคำนวณของรอบนี้"):
        await _run(
            db_session,
            _pargs(
                env,
                order,
                "ship",
                commit=True,
                plan_hash=digest,
                backup=env.backup_ref,
                **_SHIP_KW,
            ),
        )
    assert order.status is OrderStatus.AWAITING_SHIPMENT and not env.audit.exists()


async def test_the_inspection_period_changed_after_planning_is_refused_after_the_lock(
    db_session, tmp_path, monkeypatch, capsys
) -> None:
    """🔴 mutation: ถอดการตรวจ due ซ้ำหลังล็อก — ถ้าถอด ship จะสำเร็จด้วยวันที่ที่ผู้รันไม่เคยเห็น"""
    admin = await _an_admin(db_session)
    order, _, _ = await _order_in(db_session, OrderStatus.AWAITING_SHIPMENT, False)
    await _set_inspection_days(db_session, 7)
    audit = tmp_path / "a.jsonl"
    seen, conn, spy = _spy(db_session)
    marker: list[int] = []
    real = order_service.compute_auto_confirm_due_at
    calls: list[int] = []

    async def _sneaky(session, at):
        value = await real(session, at)
        calls.append(1)
        if len(calls) == 1:  # ครั้งแรก = ตอนสร้างแผน — คนอื่นแก้ค่าทันทีหลังจากนั้น
            await _set_inspection_days(session, 1)
            marker.append(len(seen))
        return value

    monkeypatch.setattr(order_service, "compute_auto_confirm_due_at", _sneaky)
    try:
        rc = await order_ops.dispatch(
            db_session,
            _args(
                lane="ship",
                order_no=order.order_no,
                actor=admin.email,
                commit=True,
                audit_log=audit,
                at=AT,
                **_SHIP_KW,
            ),
            TARGET_LABEL,
            now=RUN_NOW,
        )
    finally:
        event.remove(conn, "before_cursor_execute", spy)

    assert rc == 1 and marker
    assert "inspection_period_days" in capsys.readouterr().err
    records = _lines(audit)
    assert [r["phase"] for r in records] == ["intent", "failed"]
    assert records[-1]["error"] == "PrecheckError"
    assert not [
        s for s in seen[marker[0] :] if s.startswith(("UPDATE", "INSERT", "DELETE"))
    ]


async def test_the_dry_run_shows_the_amounts_and_verify_says_which_amount_to_find(
    db_session, monkeypatch, tmp_path, capsys
) -> None:
    env = await _prod_env(db_session, monkeypatch, tmp_path)
    order, _, payment = await _order_in(db_session, OrderStatus.PAYMENT_REVIEW, True)
    capsys.readouterr()
    rc = await _run(
        db_session,
        _pargs(env, order, "verify-payment", bank_statement_checked=True),
    )
    out = capsys.readouterr().out
    assert rc == 0
    assert f"ยอดออร์เดอร์ (total_amount) : {order.total_amount} บาท" in out
    assert f"(amount_expected) {payment.amount_expected} บาท" in out
    assert (
        f"ยอดที่ต้องเห็นใน bank statement ก่อนยืนยัน : {payment.amount_expected} บาท"
        in out
    )
    assert "attribution" not in out  # production: ผ่านด่าน ①② ไม่ใช่ attribution
    assert "google-only + TOTP" in out


async def test_dev_keeps_the_attribution_label_and_other_lanes_do_not_print_the_statement_line(
    db_session, capsys
) -> None:
    admin = await _an_admin(db_session)
    order, _, _ = await _order_in(db_session, OrderStatus.SHIPPED, False)
    rc = await order_ops.dispatch(
        db_session,
        _args(lane="complete", order_no=order.order_no, actor=admin.email),
        TARGET_LABEL,
        now=RUN_NOW,
    )
    out = capsys.readouterr().out
    assert rc == 0
    assert "attribution ไม่ใช่ authentication" in out
    assert "bank statement" not in out and "auto_confirm_due_at" not in out


@pytest.mark.parametrize("field", ["amount_expected", "total_amount"])
async def test_an_amount_changed_between_the_rounds_is_refused_at_gate_4(
    db_session, monkeypatch, tmp_path, capsys, field: str
) -> None:
    """🔴 mutation: ถอดยอดออกจากแผน — ผู้รันเทียบ statement กับยอดหนึ่งแล้วยืนยันอีกยอดหนึ่งได้"""
    env = await _prod_env(db_session, monkeypatch, tmp_path)
    order, _, payment = await _order_in(db_session, OrderStatus.PAYMENT_REVIEW, True)
    # reject-payment: verify-payment ถูกปฏิเสธก่อน gate เมื่อยอดไม่เท่ากัน (N-2) จึงใช้เส้นที่ไปถึง gate ④ ได้
    kw = dict(reason="ยอดไม่ตรง")
    digest = await _dry_hash(db_session, env, capsys, order, "reject-payment", **kw)
    if field == "amount_expected":
        await db_session.execute(
            text(
                "UPDATE payments SET amount_expected = amount_expected + 1 WHERE id = :i"
            ),
            {"i": payment.id},
        )
    else:
        await db_session.execute(
            text(
                "UPDATE orders SET total_amount = total_amount + 1, "
                "shipping_fee = shipping_fee + 1, "
                "seller_payout_amount = seller_payout_amount + 1 WHERE id = :i"
            ),
            {"i": order.id},
        )
    await db_session.refresh(
        order
    )  # รอบ commit จริงเป็นคนละโปรเซส — ไม่มี identity map ค้างค่าเก่า
    _fresh_totp(env)

    with pytest.raises(PrecheckError, match="--plan-hash ไม่ตรงกับผลคำนวณของรอบนี้"):
        await _run(
            db_session,
            _pargs(
                env,
                order,
                "reject-payment",
                commit=True,
                plan_hash=digest,
                backup=env.backup_ref,
                **kw,
            ),
        )
    assert not env.audit.exists()


async def test_an_order_total_changed_after_planning_is_refused_after_the_lock(
    db_session, tmp_path, monkeypatch, capsys
) -> None:
    admin = await _an_admin(db_session)
    order, _, _ = await _order_in(db_session, OrderStatus.PAYMENT_REVIEW, True)
    audit = tmp_path / "a.jsonl"
    real = payment_repository.list_for_order

    async def _sneaky(session, order_id, *, for_update=False):
        rows = await real(session, order_id, for_update=for_update)
        if not for_update:
            await session.execute(
                text(
                    "UPDATE orders SET total_amount = total_amount + 1, "
                    "shipping_fee = shipping_fee + 1, "
                    "seller_payout_amount = seller_payout_amount + 1 WHERE id = :i"
                ),
                {"i": order.id},
            )
        return rows

    monkeypatch.setattr(payment_repository, "list_for_order", _sneaky)
    rc = await order_ops.dispatch(
        db_session,
        _args(
            lane="verify-payment",
            order_no=order.order_no,
            actor=admin.email,
            commit=True,
            audit_log=audit,
            bank_statement_checked=True,
        ),
        TARGET_LABEL,
        now=RUN_NOW,
    )
    assert rc == 1 and "ยอดออร์เดอร์เปลี่ยนระหว่างรอบนี้" in capsys.readouterr().err
    assert _lines(audit)[-1]["error"] == "PrecheckError"


@pytest.mark.parametrize("lane", ["verify-payment", "reject-payment"])
async def test_a_lane_with_no_claimed_payment_is_refused_before_the_gate(
    db_session, monkeypatch, tmp_path, capsys, lane: str
) -> None:
    """🔴 mutation: ถอดด่าน CLAIMED — ถ้าถอด จะไปถึง gate (ซึ่งเทสนี้ทำให้ระเบิด) หรือได้ข้อความอื่น"""

    async def _boom(*_a, **_k):
        raise AssertionError("ต้องปฏิเสธก่อนเข้า production_gate()")

    monkeypatch.setattr(gate, "production_gate", _boom)
    admin = await _make_admin(db_session)
    order, _, _ = await _order_in(db_session, OrderStatus.PAYMENT_REVIEW, False)
    kw = SCENARIOS[lane][2]
    ns = _args(
        lane=lane,
        order_no=order.order_no,
        actor=admin.email,
        target="production",
        commit=True,
        audit_log=tmp_path / "a.jsonl",
        **kw,
    )
    ns.plan_hash, ns.backup_ref, ns.allow_overwrite = None, None, []
    rc = await _run(db_session, ns)
    assert rc == 1
    assert "ไม่มีแถวการชำระเงินสถานะ CLAIMED" in capsys.readouterr().err
    assert not (tmp_path / "a.jsonl").exists()
    assert order.status is OrderStatus.PAYMENT_REVIEW


async def test_a_decided_payment_is_not_claimed_either(
    db_session, tmp_path, capsys
) -> None:
    """ตัดสินไปแล้ว (VERIFIED) ก็ไม่ใช่ CLAIMED — ปฏิเสธด้วยข้อความเดียวกัน"""
    admin = await _an_admin(db_session)
    order, _, payment = await _order_in(db_session, OrderStatus.PAYMENT_REVIEW, True)
    await db_session.execute(
        text(
            "UPDATE payments SET status = 'VERIFIED', bank_statement_checked = true, "
            "verified_by = :u WHERE id = :i"
        ),
        {"u": admin.id, "i": payment.id},
    )
    rc = await order_ops.dispatch(
        db_session,
        _args(
            lane="verify-payment",
            order_no=order.order_no,
            actor=admin.email,
            bank_statement_checked=True,
        ),
        TARGET_LABEL,
        now=RUN_NOW,
    )
    assert rc == 1
    assert "ไม่มีแถวการชำระเงินสถานะ CLAIMED" in capsys.readouterr().err


def test_main_has_a_last_resort_catch_that_prints_only_the_exception_type(
    monkeypatch, capsys
) -> None:
    async def _boom(_args, _label, *, now) -> int:
        raise ValueError("ข้อความลับที่ห้ามหลุด 0812345678")

    monkeypatch.setattr(order_ops, "_load_env", lambda _t: None)
    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://u:p@localhost/db")
    monkeypatch.setattr(order_ops, "run", _boom)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "order_ops.py",
            "complete",
            "--order-no",
            "PN-261225-0001",
            "--actor",
            "admin@example.test",
            "--at",
            "2020-01-01T00:00:00+07:00",
        ],
    )
    assert order_ops.main() == 1
    err = capsys.readouterr().err
    assert "ValueError" in err and "ข้อความลับ" not in err and "0812345678" not in err


def test_at_has_no_default_so_two_rounds_cannot_drift_silently() -> None:
    """`--at` required และไม่มี default เป็นเวลาปัจจุบัน (ADR-0010 D5) ⇒ `at` ที่เข้าแผน = ค่าที่คนพิมพ์"""
    parser = order_ops.build_parser()
    with pytest.raises(SystemExit):
        parser.parse_args(["complete", "--order-no", "PN-261225-0001", "--actor", "x"])


def test_the_docstring_states_that_a_commit_failure_is_commit_unknown() -> None:
    doc = order_ops.__doc__ or ""
    assert '`phase="commit_unknown"`' in doc
    assert "service raise หรือ `commit()` ล้ม)" not in doc
    assert "เฉพาะ `--target dev|sit`" in doc  # OD-3 จำกัดที่ dev/sit


# --------------------------------------------------------------------------
# critic รอบ 2 — N-1 ship เขียนค่าที่ไม่ตรงจอ · N-2 ยอดไม่เท่ากัน · N-3 บรรทัด statement · N-4 main()
# --------------------------------------------------------------------------


async def test_ship_that_wrote_a_different_due_date_than_the_screen_is_not_committed(
    db_session, tmp_path, monkeypatch, capsys
) -> None:
    """🔴 mutation: ถอดการเทียบ `shipped.auto_confirm_due_at` — ถ้าถอด commit ผ่านด้วยค่าที่ผู้รันไม่เคยเห็น

    `ship_order()` อ่าน inspection_period_days เองอีกรอบ *หลัง* recheck ของสคริปต์ — แทรกการแก้ค่าตรงนั้น
    """
    admin = await _an_admin(db_session)
    order, _, _ = await _order_in(db_session, OrderStatus.AWAITING_SHIPMENT, False)
    await _set_inspection_days(db_session, 7)
    real_ship = order_service.ship_order

    async def _ship_after_the_setting_changed(session, order_id, **kw):
        await _set_inspection_days(
            session, 1
        )  # หลัง recheck ผ่านแล้ว ก่อน ship_order อ่านค่า
        return await real_ship(session, order_id, **kw)

    monkeypatch.setattr(order_service, "ship_order", _ship_after_the_setting_changed)
    audit = tmp_path / "a.jsonl"
    commits: list[int] = []
    real_commit = db_session.commit

    async def _count_commit():
        commits.append(1)
        await real_commit()

    monkeypatch.setattr(db_session, "commit", _count_commit)

    rc = await order_ops.dispatch(
        db_session,
        _args(
            lane="ship",
            order_no=order.order_no,
            actor=admin.email,
            commit=True,
            audit_log=audit,
            at=AT,
            **_SHIP_KW,
        ),
        TARGET_LABEL,
        now=RUN_NOW,
    )

    assert rc == 1 and not commits  # ไม่ถึง commit()
    assert "ไม่ตรงกับที่เห็นบนจอ" in capsys.readouterr().err
    records = _lines(audit)
    assert [r["phase"] for r in records] == ["intent", "failed"]
    assert records[-1]["error"] == "PrecheckError"


async def _make_amounts_differ(db_session, payment) -> None:
    await db_session.execute(
        text("UPDATE payments SET amount_expected = amount_expected + 1 WHERE id = :i"),
        {"i": payment.id},
    )
    await db_session.refresh(payment)


async def test_verify_with_a_claimed_amount_unlike_the_order_total_is_refused_before_the_gate(
    db_session, monkeypatch, tmp_path, capsys
) -> None:
    """🔴 mutation: ถอดด่านยอดไม่เท่ากัน — ถ้าถอด จะเข้าไปถึง gate (เทสนี้ทำให้ gate ระเบิด)"""

    async def _boom(*_a, **_k):
        raise AssertionError("ต้องปฏิเสธก่อนเข้า production_gate()")

    monkeypatch.setattr(gate, "production_gate", _boom)
    admin = await _make_admin(db_session)
    order, _, payment = await _order_in(db_session, OrderStatus.PAYMENT_REVIEW, True)
    await _make_amounts_differ(db_session, payment)
    ns = _args(
        lane="verify-payment",
        order_no=order.order_no,
        actor=admin.email,
        target="production",
        commit=True,
        audit_log=tmp_path / "a.jsonl",
        bank_statement_checked=True,
    )
    ns.plan_hash, ns.backup_ref, ns.allow_overwrite = None, None, []
    rc = await _run(db_session, ns)
    err = capsys.readouterr().err
    assert rc == 1
    assert str(order.total_amount) in err and str(payment.amount_expected) in err
    assert "ADR-0033 A3-D1" in err
    assert not (tmp_path / "a.jsonl").exists()


async def test_reject_with_unlike_amounts_only_warns_on_screen(
    db_session, capsys
) -> None:
    admin = await _an_admin(db_session)
    order, _, payment = await _order_in(db_session, OrderStatus.PAYMENT_REVIEW, True)
    await _make_amounts_differ(db_session, payment)
    rc = await order_ops.dispatch(
        db_session,
        _args(
            lane="reject-payment",
            order_no=order.order_no,
            actor=admin.email,
            reason="ยอดไม่ตรง",
        ),
        TARGET_LABEL,
        now=RUN_NOW,
    )
    out = capsys.readouterr().out
    assert rc == 0  # reject ไม่ถูกปฏิเสธ
    assert "ยอดที่ต้องได้รับของแถว CLAIMED ไม่เท่ากับยอดออร์เดอร์" in out


async def test_matching_amounts_print_no_warning(db_session, capsys) -> None:
    admin = await _an_admin(db_session)
    order, _, _ = await _order_in(db_session, OrderStatus.PAYMENT_REVIEW, True)
    await order_ops.dispatch(
        db_session,
        _args(
            lane="reject-payment",
            order_no=order.order_no,
            actor=admin.email,
            reason="ยอดไม่ตรง",
        ),
        TARGET_LABEL,
        now=RUN_NOW,
    )
    assert "ไม่เท่ากับยอดออร์เดอร์" not in capsys.readouterr().out


def _report_for(payments_state, total_amount="999.00", lane="verify-payment"):
    order_ops._report(
        lane=lane,
        order_no="PN-261225-0001",
        from_status="PAYMENT_REVIEW",
        to_status="AWAITING_SHIPMENT",
        actor_user_id=uuid.UUID(int=1),
        at=AT,
        target_label="x",
        plan_hash="h",
        committed=False,
        target="production",
        total_amount=total_amount,
        payments_state=payments_state,
        auto_confirm_due_at=None,
    )


def test_the_statement_line_names_only_the_claimed_row_amount(capsys) -> None:
    """🔴 mutation: รวมทุกแถว (เห็น 100.00) · ใช้ total_amount แทนยอดแถว CLAIMED (เห็น 999.00)

    ทดสอบที่ระดับ `_report` เพราะเส้นเต็มไปไม่ถึง: N-2 ปฏิเสธออร์เดอร์ที่ยอด CLAIMED ≠ total ก่อนถึงตรงนี้
    """
    state = (
        ("00000000-0000-0000-0000-0000000000a1", "REJECTED", "t", "100.00"),
        ("00000000-0000-0000-0000-0000000000a2", "CLAIMED", "t", "1500.00"),
    )
    _report_for(state)
    out = capsys.readouterr().out
    line = next(
        ln for ln in out.splitlines() if "ยอดที่ต้องเห็นใน bank statement" in ln
    )
    assert "1500.00 บาท" in line
    assert "100.00" not in line.replace("1500.00", "") and "999.00" not in line


def test_the_statement_line_is_absent_for_other_lanes(capsys) -> None:
    _report_for(
        (("00000000-0000-0000-0000-0000000000a2", "CLAIMED", "t", "1500.00"),),
        lane="reject-payment",
    )
    assert "bank statement" not in capsys.readouterr().out


@pytest.mark.parametrize(
    "exc",
    [
        PermissionError("/secret/path/.env.production token=abc123"),
        FileNotFoundError("/secret/path/audit.jsonl owner=Somchai"),
    ],
)
def test_a_file_error_prints_only_the_type_not_the_message(
    monkeypatch, capsys, exc
) -> None:
    async def _raise(_args, _label, *, now) -> int:
        raise exc

    monkeypatch.setattr(order_ops, "_load_env", lambda _t: None)
    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://u:p@localhost/db")
    monkeypatch.setattr(order_ops, "run", _raise)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "order_ops.py",
            "complete",
            "--order-no",
            "PN-261225-0001",
            "--actor",
            "admin@example.test",
            "--at",
            "2020-01-01T00:00:00+07:00",
        ],
    )
    assert order_ops.main() == 1
    err = capsys.readouterr().err
    assert type(exc).__name__ in err and "เข้าถึงไฟล์" in err
    assert "abc123" not in err and "Somchai" not in err and "/secret" not in err


def test_the_last_resort_message_points_at_the_audit_file(monkeypatch, capsys) -> None:
    async def _boom(_args, _label, *, now) -> int:
        raise ValueError("x")

    monkeypatch.setattr(order_ops, "_load_env", lambda _t: None)
    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://u:p@localhost/db")
    monkeypatch.setattr(order_ops, "run", _boom)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "order_ops.py",
            "complete",
            "--order-no",
            "PN-261225-0001",
            "--actor",
            "admin@example.test",
            "--at",
            "2020-01-01T00:00:00+07:00",
        ],
    )
    assert order_ops.main() == 1
    err = capsys.readouterr().err
    assert "ตรวจไฟล์ audit ก่อนรันซ้ำ" in err and "commit_unknown" in err


async def test_verify_with_both_amounts_shifted_equally_between_rounds_is_refused_at_gate_4(
    db_session, monkeypatch, tmp_path, capsys
) -> None:
    """L-7 — สองยอด (`orders.total_amount` กับ `payments.amount_expected`) เปลี่ยนเท่ากันพร้อมกัน
    ⇒ ด่าน "ยอดไม่เท่ากัน" ไม่ทำงาน (ยังเท่ากันอยู่) · สิ่งเดียวที่กันคือยอดที่ผูกในแผนของด่าน ④
    — ผู้รันเทียบ statement กับยอดเดิมแล้วยืนยันยอดใหม่ไม่ได้"""
    env = await _prod_env(db_session, monkeypatch, tmp_path)
    order, _, payment = await _order_in(db_session, OrderStatus.PAYMENT_REVIEW, True)
    kw = dict(bank_statement_checked=True)
    digest = await _dry_hash(db_session, env, capsys, order, "verify-payment", **kw)
    await db_session.execute(
        text("UPDATE payments SET amount_expected = amount_expected + 1 WHERE id = :i"),
        {"i": payment.id},
    )
    await db_session.execute(
        text(
            "UPDATE orders SET total_amount = total_amount + 1, "
            "shipping_fee = shipping_fee + 1, "
            "seller_payout_amount = seller_payout_amount + 1 WHERE id = :i"
        ),
        {"i": order.id},
    )
    await db_session.refresh(order)
    await db_session.refresh(payment)
    assert order.total_amount == payment.amount_expected  # เทสไม่โมฆะ: ยังเท่ากัน
    _fresh_totp(env)

    with pytest.raises(PrecheckError, match="--plan-hash ไม่ตรงกับผลคำนวณของรอบนี้"):
        await _run(
            db_session,
            _pargs(
                env,
                order,
                "verify-payment",
                commit=True,
                plan_hash=digest,
                backup=env.backup_ref,
                **kw,
            ),
        )
    assert not env.audit.exists()
