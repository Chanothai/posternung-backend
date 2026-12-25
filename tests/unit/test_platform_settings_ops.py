"""`scripts/platform_settings/platform_settings_ops.py` — lane `bank_transfer` (INF-46 AC-1 · AC-4 · AC-5 · AC-7 · ADR-0015 A11)

เรียก `dispatch(session, ..., prompter=...)` ตรง ๆ (ทรงเดียวกับ `test_seller_ops.py`) — prompter ปลอมแทน TTY
(ตัว TTY จริง `TtyPrompter` มีเทสของตัวเองด้านล่าง) · ค่าปลอมทุกตัวมาจาก `tests/bank_transfer_support.py` ที่เดียว

🔴 `dispatch()` เรียก `session.rollback()` เมื่อเขียนล้ม — บน `db_session` (savepoint) มันล้างทั้งทรานแซกชันของ
เซสชัน รวม fixture ที่สร้างก่อนหน้า ⇒ เทสเส้นล้มเหลวอ่านแถวใหม่หลัง rollback และไม่อ่าน attribute ของ object เดิม

🔴 ห้ามค้นเลขสั้น ๆ ในข้อความดิบที่มี hash/uuid (project-gotchas §3) — ที่นี่ค้นเลขบัญชีปลอม 10 หลักตัวเดียวซ้ำ
(ความน่าจะเป็นที่ hash 64 ตัวอักษรมีมันติดกัน ≈ 6×10⁻¹¹) และ parse audit เป็น JSON ตรวจรายฟิลด์ทุกที่ที่ทำได้
"""

from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import re
import stat
import sys
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from sqlalchemy import event, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import bank_transfer as bt
from app.core.bank_transfer import mask_digits
from app.models.enums import OrderStatus
from app.models.user import User
from app.repositories import platform_setting_repository as repo
from app.services import order_service
from scripts import _audit
from scripts import _production_gate as gate
from scripts.platform_settings import platform_settings_ops as ops
from scripts.seed._shared import PrecheckError
from tests.bank_transfer_support import (
    FAKE_A_ACCOUNT_NAME,
    FAKE_A_ACCOUNT_NO,
    FAKE_A_BANK_NAME,
    FAKE_A_PROMPTPAY_REFERENCE,
    FAKE_B_ACCOUNT_NAME,
    FAKE_B_ACCOUNT_NO,
    FAKE_B_BANK_NAME,
    FAKE_B_PROMPTPAY_PHONE,
    NATIONAL_ID_SHAPED,
    NOT_A_PLACEHOLDER_ACCOUNT_NO,
    NOT_A_PLACEHOLDER_PROMPTPAY_PHONE,
    NOT_A_PLACEHOLDER_PROMPTPAY_REFERENCE,
    typed,
    typed_b,
)
from tests.unit.test_order_list_service import _a_seller, _seed_order
from tests.unit.test_order_list_service import _a_user as _a_buyer
from tests.unit.test_production_gate import (
    _make_admin,
    _setup_audit_dir,
    _setup_backup_ref,
    _setup_image_tag,
    _setup_totp,
)

NOW = datetime(2026, 12, 24, 10, 0, tzinfo=timezone.utc)
TARGET_LABEL = "localhost/poster_nung_test  [--target dev]"
SET = ops.COMMAND_SET
CLEAR = ops.COMMAND_CLEAR

AUDIT_KEYS = {
    "phase", "lane", "command", "target", "before", "after", "account_name_changed",
    "orders_showing_destination", "actor_user_id", "ran_at", "hostname", "plan_hash",
    "backup_ref", "image_tag",
}  # fmt: skip

A_AFTER = {
    "state": "valid",
    "bank_name": FAKE_A_BANK_NAME,
    "account_no_last4": "0000",
    "account_no_digits": 10,
    "promptpay_last4": "0000",
    "promptpay_digits": 15,
}


# --------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------


class ScriptedPrompter:
    """แทน TTY — เก็บว่าแต่ละช่องถูกถามด้วยวิธีสะท้อนจอ (`text`) หรือไม่สะท้อน (`hidden`)"""

    _PREFIXES = (
        ("ชื่อธนาคาร", "bank_name"),
        ("ชื่อบัญชี", "account_name"),
        ("เลขบัญชี", "account_no"),
        ("PromptPay", "promptpay_id"),
    )

    def __init__(self, values: dict[str, str]) -> None:
        self.values = values
        self.calls: list[tuple[str, str]] = []

    def _key(self, label: str) -> str:
        for prefix, key in self._PREFIXES:
            if label.startswith(prefix):
                return key
        raise AssertionError(f"ถามช่องที่ไม่รู้จัก: {label!r}")

    def ask_text(self, label: str) -> str:
        key = self._key(label)
        self.calls.append(("text", key))
        return self.values[key]

    def ask_hidden(self, label: str) -> str:
        key = self._key(label)
        self.calls.append(("hidden", key))
        return self.values[key]


class ForbiddenPrompter:
    def ask_text(self, label: str) -> str:
        raise AssertionError("ไม่ควรถามค่าใด ๆ")

    ask_hidden = ask_text


async def _an_actor(session: AsyncSession) -> User:
    user = User(email=f"actor-{uuid.uuid4().hex[:8]}@example.test", is_verified=True)
    user.is_admin = True
    session.add(user)
    await session.flush()
    return user


def _args(
    *,
    actor: User | str,
    command: str = SET,
    target: str = "dev",
    commit: bool = False,
    audit_log: Path | None = None,
    plan_hash: str | None = None,
    backup_ref: str | None = None,
) -> argparse.Namespace:
    return argparse.Namespace(
        command=command,
        actor=actor if isinstance(actor, str) else actor.email,
        target=target,
        commit=commit,
        audit_log=str(audit_log) if audit_log is not None else None,
        plan_hash=plan_hash,
        backup_ref=backup_ref,
        allow_overwrite=[],
    )


async def _run(session, args, prompter=None, *, now: datetime = NOW) -> int:
    if prompter is None and args.command == SET:
        prompter = ScriptedPrompter(typed())
    return await ops.dispatch(session, args, TARGET_LABEL, now=now, prompter=prompter)


async def _row(session: AsyncSession) -> dict:
    row = (
        (
            await session.execute(
                text(
                    "SELECT value, updated_by, updated_at FROM platform_settings "
                    "WHERE key = :k"
                ),
                {"k": repo.BANK_TRANSFER_KEY},
            )
        )
        .mappings()
        .one()
    )
    return dict(row)


def _lines(path: Path) -> list[dict]:
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines()]


def _stored(values: dict[str, str]) -> str:
    return bt.normalize_bank_transfer(**values).to_stored()


async def _set_raw(session: AsyncSession, raw: str) -> None:
    await session.execute(
        text("UPDATE platform_settings SET value = :v WHERE key = :k"),
        {"v": raw, "k": repo.BANK_TRANSFER_KEY},
    )


async def _dry_hash(session, capsys, *, prompter=None, **kw) -> str:
    capsys.readouterr()
    assert await _run(session, _args(**kw), prompter) == 0
    out = capsys.readouterr().out
    match = re.search(r"plan-hash : ([0-9a-f]{64})", out)
    assert match, out
    return match.group(1)


def _assert_no_full_numbers(*texts: str) -> None:
    for blob in texts:
        for secret in (
            FAKE_A_ACCOUNT_NO,
            FAKE_A_PROMPTPAY_REFERENCE,
            FAKE_B_ACCOUNT_NO,
            NOT_A_PLACEHOLDER_ACCOUNT_NO,
            NOT_A_PLACEHOLDER_PROMPTPAY_REFERENCE,
            NOT_A_PLACEHOLDER_PROMPTPAY_PHONE,
            NATIONAL_ID_SHAPED,
        ):
            assert secret not in blob


def _platform_settings_statements(session: AsyncSession):
    """spy: คืน (list, conn, listener) — เก็บ SELECT/LOCK/UPDATE ของ platform_settings ตามลำดับ"""
    seen: list[str] = []
    conn = session.bind.sync_connection

    def _spy(_c, _cur, statement, *_a):
        up = " ".join(statement.upper().split())
        if "PLATFORM_SETTINGS" not in up:
            return
        if up.startswith("UPDATE"):
            seen.append("UPDATE")
        elif up.endswith("FOR UPDATE"):
            seen.append("LOCK")
        elif up.startswith("SELECT"):
            seen.append("SELECT")

    event.listen(conn, "before_cursor_execute", _spy)
    return seen, conn, _spy


# --------------------------------------------------------------------------
# โครงสร้างของ lane
# --------------------------------------------------------------------------


def test_helpers_are_imported_not_redeclared() -> None:
    from scripts.seed import apply_suggestions, manual_entry

    assert ops.append_audit_line is _audit.append_audit_line
    assert ops.TARGETS is manual_entry.TARGETS
    assert ops.assert_target is manual_entry.assert_target
    assert ops._load_env is apply_suggestions._load_env
    assert ops.plan_digest is gate.plan_digest
    assert ops.LANE == "bank_transfer" and ops.LANE in gate.PRODUCTION_LANES


async def test_reader_and_lane_use_the_one_shared_validator(
    db_session: AsyncSession, monkeypatch
) -> None:
    """ตัวตรวจรูปที่เดียว — ถ้าฝั่งใดฝั่งหนึ่งมีตัวตรวจของตัวเอง ตัวนับนี้จะนับพลาด"""
    calls: list[int] = []
    real = bt.normalize_bank_transfer

    def _counting(**kwargs):
        calls.append(1)
        return real(**kwargs)

    monkeypatch.setattr(bt, "normalize_bank_transfer", _counting)

    await _set_raw(db_session, _stored(typed()))
    calls.clear()
    assert await repo.get_bank_transfer(db_session) is not None
    reader_calls = len(calls)

    calls.clear()
    actor = await _an_actor(db_session)
    assert await _run(db_session, _args(actor=actor)) == 0
    lane_calls = len(calls)

    assert reader_calls >= 1 and lane_calls >= 1


# --------------------------------------------------------------------------
# dry-run · mask · prompt
# --------------------------------------------------------------------------


async def test_dry_run_writes_nothing_asks_four_fields_the_right_way_and_prints_masks_only(
    db_session: AsyncSession, tmp_path: Path, capsys
) -> None:
    actor = await _an_actor(db_session)
    before = await _row(db_session)
    audit = tmp_path / "a.jsonl"
    prompter = ScriptedPrompter(typed())

    rc = await _run(db_session, _args(actor=actor, audit_log=audit), prompter)

    assert rc == 0
    assert prompter.calls == [
        ("text", "bank_name"),
        ("text", "account_name"),
        ("hidden", "account_no"),  # เลขต้องไม่สะท้อนจอ (A11-D3)
        ("hidden", "promptpay_id"),
    ]
    assert await _row(db_session) == before and before["value"] == ""
    assert not audit.exists()
    captured = capsys.readouterr()
    out = captured.out
    assert "DRY-RUN" in out
    assert re.search(r"plan-hash : [0-9a-f]{64}", out)
    assert mask_digits(FAKE_A_ACCOUNT_NO) in out
    assert mask_digits(FAKE_A_PROMPTPAY_REFERENCE) in out
    assert "(ยังไม่ตั้ง)" in out  # ค่าเดิม
    _assert_no_full_numbers(out, captured.err)


async def test_blank_promptpay_means_null_and_is_shown_as_such(
    db_session: AsyncSession, tmp_path: Path, capsys
) -> None:
    actor = await _an_actor(db_session)
    blank = ""
    rc = await _run(
        db_session,
        _args(actor=actor, commit=True, audit_log=tmp_path / "a.jsonl"),
        ScriptedPrompter(typed(promptpay_id=blank)),
    )
    assert rc == 0
    stored = json.loads((await _row(db_session))["value"])
    assert stored["promptpay_id"] is None
    after = _lines(tmp_path / "a.jsonl")[-1]["after"]
    assert after["promptpay_last4"] is None and after["promptpay_digits"] is None
    assert "(ไม่มี)" in capsys.readouterr().out


# --------------------------------------------------------------------------
# commit · updated_by · audit
# --------------------------------------------------------------------------


async def test_commit_writes_the_canonical_value_updated_by_and_a_full_audit_pair(
    db_session: AsyncSession, tmp_path: Path, capsys
) -> None:
    actor = await _an_actor(db_session)
    audit = tmp_path / "a.jsonl"
    seller = await _a_seller(db_session)
    buyer = await _a_buyer(db_session, "buyer")
    baseline_seeing = await order_service.count_orders_showing_payment_destination(
        db_session, at=NOW
    )
    await _seed_order(db_session, seller, buyer, expires_at=NOW + timedelta(minutes=5))
    await _seed_order(db_session, seller, buyer, expires_at=NOW - timedelta(minutes=5))

    rc = await _run(db_session, _args(actor=actor, commit=True, audit_log=audit))

    assert rc == 0
    row = await _row(db_session)
    assert row["value"] == _stored(typed())
    assert row["updated_by"] == actor.id  # ข้าม updated_by ไม่ได้
    out = capsys.readouterr()
    digest = re.search(r"plan-hash : ([0-9a-f]{64})", out.out).group(1)
    records = _lines(audit)
    assert [r["phase"] for r in records] == ["intent", "committed"]
    for record in records:
        assert set(record) == AUDIT_KEYS
        assert record["lane"] == "bank_transfer" and record["command"] == SET
        assert record["target"] == "dev"
        assert record["before"] == {"state": "unset"}
        assert record["after"] == A_AFTER
        assert record["account_name_changed"] is True
        assert record["orders_showing_destination"] == baseline_seeing + 1
        assert record["actor_user_id"] == str(actor.id)
        assert record["ran_at"] == NOW.isoformat()
        assert record["plan_hash"] == digest
        assert record["backup_ref"] is None and record["image_tag"] is None
    raw_audit = audit.read_text(encoding="utf-8")
    assert FAKE_A_ACCOUNT_NAME not in raw_audit  # ไม่มีชื่อบัญชี (A11-D4)
    _assert_no_full_numbers(raw_audit, out.out, out.err)


async def test_commit_without_audit_log_is_refused_and_writes_nothing(
    db_session: AsyncSession, capsys
) -> None:
    actor = await _an_actor(db_session)
    before = await _row(db_session)
    rc = await _run(db_session, _args(actor=actor, commit=True))
    assert rc == 1
    assert "--audit-log" in capsys.readouterr().err
    assert await _row(db_session) == before


def test_commit_without_audit_log_is_a_parser_error(monkeypatch) -> None:
    monkeypatch.setattr(
        sys,
        "argv",
        ["platform_settings_ops", SET, "--actor", "a@example.test", "--commit"],
    )
    with pytest.raises(SystemExit) as exc:
        ops.main()
    assert exc.value.code == 2


async def test_second_run_with_the_same_values_is_a_noop_that_neither_writes_nor_audits(
    db_session: AsyncSession, tmp_path: Path, capsys
) -> None:
    actor = await _an_actor(db_session)
    audit = tmp_path / "a.jsonl"
    assert await _run(db_session, _args(actor=actor, commit=True, audit_log=audit)) == 0
    assert len(_lines(audit)) == 2
    first = await _row(db_session)
    capsys.readouterr()

    seen, conn, spy = _platform_settings_statements(db_session)
    try:
        rc = await _run(db_session, _args(actor=actor, commit=True, audit_log=audit))
    finally:
        event.remove(conn, "before_cursor_execute", spy)

    assert rc == 0
    assert "ไม่มีอะไรเปลี่ยน" in capsys.readouterr().out
    assert len(_lines(audit)) == 2  # ไม่เพิ่มบรรทัดที่ดูเหมือนเปลี่ยน
    assert "UPDATE" not in seen and "LOCK" not in seen
    assert await _row(db_session) == first


async def test_changing_from_set_a_to_set_b_changes_the_stored_value_and_who_changed_it(
    db_session: AsyncSession, tmp_path: Path
) -> None:
    """AC-7 ครึ่ง lane — A → B โดยไม่แก้โค้ด · ชื่อบัญชีมาจากค่าที่พิมพ์ ไม่ใช่ชื่อแพลตฟอร์ม"""
    first_actor, second_actor = await _an_actor(db_session), await _an_actor(db_session)
    audit = tmp_path / "a.jsonl"
    assert (
        await _run(
            db_session,
            _args(actor=first_actor, commit=True, audit_log=audit),
            ScriptedPrompter(typed()),
        )
        == 0
    )
    assert (
        await _run(
            db_session,
            _args(actor=second_actor, commit=True, audit_log=audit),
            ScriptedPrompter(typed_b()),
        )
        == 0
    )

    row = await _row(db_session)
    stored = json.loads(row["value"])
    assert stored == {
        "bank_name": FAKE_B_BANK_NAME,
        "account_name": FAKE_B_ACCOUNT_NAME,
        "account_no": FAKE_B_ACCOUNT_NO,
        "promptpay_id": FAKE_B_PROMPTPAY_PHONE,
    }
    assert row["updated_by"] == second_actor.id  # ไม่ค้างของแอดมินคนก่อน
    committed = [r for r in _lines(audit) if r["phase"] == "committed"]
    assert committed[0]["after"] == A_AFTER
    assert committed[1]["before"] == A_AFTER
    assert committed[1]["after"] == {
        "state": "valid",
        "bank_name": FAKE_B_BANK_NAME,
        "account_no_last4": "1111",
        "account_no_digits": 10,
        "promptpay_last4": "0000",
        "promptpay_digits": 10,
    }
    assert committed[1]["account_name_changed"] is True
    assert committed[1]["actor_user_id"] == str(second_actor.id)


async def test_changing_only_the_bank_name_records_that_the_account_name_did_not_change(
    db_session: AsyncSession, tmp_path: Path
) -> None:
    actor = await _an_actor(db_session)
    audit = tmp_path / "a.jsonl"
    await _run(db_session, _args(actor=actor, commit=True, audit_log=audit))
    other_bank = "ธนาคารทดสอบอีกแห่ง"
    await _run(
        db_session,
        _args(actor=actor, commit=True, audit_log=audit),
        ScriptedPrompter(typed(bank_name=other_bank)),
    )
    last = _lines(audit)[-1]
    assert last["phase"] == "committed"
    assert last["account_name_changed"] is False
    assert last["after"]["bank_name"] == other_bank


# --------------------------------------------------------------------------
# clear-bank-transfer
# --------------------------------------------------------------------------


async def test_clear_empties_the_value_with_no_prompt_and_audits_the_old_masks(
    db_session: AsyncSession, tmp_path: Path, capsys, monkeypatch
) -> None:
    actor = await _an_actor(db_session)
    audit = tmp_path / "a.jsonl"
    await _run(db_session, _args(actor=actor, commit=True, audit_log=audit))
    capsys.readouterr()
    # clear ไม่มี prompt จึงไม่ต้องมี TTY และต้องไม่ถามอะไรเลย
    monkeypatch.setattr(ops.sys, "stdin", object())

    rc = await ops.dispatch(
        db_session,
        _args(actor=actor, command=CLEAR, commit=True, audit_log=audit),
        TARGET_LABEL,
        now=NOW,
        prompter=ForbiddenPrompter(),
    )

    assert rc == 0
    row = await _row(db_session)
    assert row["value"] == "" and row["updated_by"] == actor.id
    last = _lines(audit)[-1]
    assert last["phase"] == "committed" and last["command"] == CLEAR
    assert last["before"] == A_AFTER and last["after"] == {"state": "unset"}
    assert last["account_name_changed"] is True
    out = capsys.readouterr()
    _assert_no_full_numbers(out.out, out.err, audit.read_text(encoding="utf-8"))


async def test_clear_on_an_already_empty_value_is_a_noop(
    db_session: AsyncSession, tmp_path: Path, capsys
) -> None:
    actor = await _an_actor(db_session)
    audit = tmp_path / "a.jsonl"
    rc = await _run(
        db_session, _args(actor=actor, command=CLEAR, commit=True, audit_log=audit)
    )
    assert rc == 0 and not audit.exists()
    assert "ไม่มีอะไรเปลี่ยน" in capsys.readouterr().out


async def test_clear_and_set_have_different_plan_hashes(
    db_session: AsyncSession, capsys
) -> None:
    actor = await _an_actor(db_session)
    await _set_raw(db_session, _stored(typed_b()))
    set_hash = await _dry_hash(db_session, capsys, actor=actor)
    clear_hash = await _dry_hash(db_session, capsys, actor=actor, command=CLEAR)
    assert set_hash != clear_hash


# --------------------------------------------------------------------------
# ตัวตรวจค่า + ค่าปลอม/ค่าจริงตาม target (A11-D9)
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "field,value",
    [
        ("account_no", NOT_A_PLACEHOLDER_ACCOUNT_NO),
        ("promptpay_id", NOT_A_PLACEHOLDER_PROMPTPAY_REFERENCE),
        ("promptpay_id", NOT_A_PLACEHOLDER_PROMPTPAY_PHONE),
    ],
)
@pytest.mark.parametrize("target", ["dev", "sit"])
async def test_dev_and_sit_refuse_a_number_that_is_not_a_repeated_digit(
    db_session: AsyncSession,
    tmp_path: Path,
    capsys,
    field: str,
    value: str,
    target: str,
) -> None:
    actor = await _an_actor(db_session)
    before = await _row(db_session)
    audit = tmp_path / "a.jsonl"

    rc = await _run(
        db_session,
        _args(actor=actor, target=target, commit=True, audit_log=audit),
        ScriptedPrompter(typed(**{field: value})),
    )

    out = capsys.readouterr()
    assert rc == 1
    assert f"{field}:" in out.err and "ค่าปลอม" in out.err
    _assert_no_full_numbers(out.out, out.err)
    assert await _row(db_session) == before and not audit.exists()


@pytest.mark.parametrize(
    "raw",
    [NATIONAL_ID_SHAPED, "1-1111-11111-11-1"],
)
async def test_a_13_digit_promptpay_is_refused_as_a_national_id_without_echoing_it(
    db_session: AsyncSession, tmp_path: Path, capsys, raw: str
) -> None:
    actor = await _an_actor(db_session)
    before = await _row(db_session)
    audit = tmp_path / "a.jsonl"

    rc = await _run(
        db_session,
        _args(actor=actor, commit=True, audit_log=audit),
        ScriptedPrompter(typed(promptpay_id=raw)),
    )

    out = capsys.readouterr()
    assert rc == 1
    assert "เลขประจำตัวประชาชน" in out.err
    assert raw not in out.out + out.err and NATIONAL_ID_SHAPED not in out.out + out.err
    assert await _row(db_session) == before and not audit.exists()


async def test_every_problem_is_reported_once_and_no_typed_value_is_echoed(
    db_session: AsyncSession, capsys
) -> None:
    actor = await _an_actor(db_session)
    blank = ""
    bad_name = "ชื่อ\nบัญชี"
    short_number = "7" * 9
    rc = await _run(
        db_session,
        _args(actor=actor),
        ScriptedPrompter(
            typed(
                bank_name=blank,
                account_name=bad_name,
                account_no=short_number,
                promptpay_id=NATIONAL_ID_SHAPED,
            )
        ),
    )
    err = capsys.readouterr().err
    assert rc == 1
    for field in ("bank_name", "account_name", "account_no", "promptpay_id"):
        assert err.count(f"{field}:") == 1
    assert short_number not in err and "ชื่อ" not in err


# --------------------------------------------------------------------------
# TTY (A11-D3)
# --------------------------------------------------------------------------


class _Stdin:
    def __init__(self, tty: bool) -> None:
        self._tty = tty

    def isatty(self) -> bool:
        return self._tty


def test_the_tty_prompter_cannot_be_built_without_a_tty(monkeypatch) -> None:
    monkeypatch.setattr(ops.sys, "stdin", _Stdin(False))
    with pytest.raises(PrecheckError, match="TTY"):
        ops.TtyPrompter()


def test_the_tty_prompter_echoes_names_and_hides_numbers(monkeypatch) -> None:
    monkeypatch.setattr(ops.sys, "stdin", _Stdin(True))
    echoed: list[str] = []
    hidden: list[str] = []
    monkeypatch.setattr(
        "builtins.input", lambda prompt="": echoed.append(prompt) or "x"
    )
    monkeypatch.setattr(
        ops.getpass, "getpass", lambda prompt="": hidden.append(prompt) or "y"
    )
    prompter = ops.TtyPrompter()
    assert prompter.ask_text("ชื่อธนาคาร") == "x"
    assert prompter.ask_hidden("เลขบัญชี") == "y"
    assert echoed == ["ชื่อธนาคาร: "] and len(hidden) == 1 and "ไม่แสดง" in hidden[0]


@pytest.mark.parametrize("method", ["ask_text", "ask_hidden"])
def test_end_of_input_is_a_precheck_error_not_a_traceback(
    monkeypatch, method: str
) -> None:
    monkeypatch.setattr(ops.sys, "stdin", _Stdin(True))

    def _eof(prompt=""):
        raise EOFError

    monkeypatch.setattr("builtins.input", _eof)
    monkeypatch.setattr(ops.getpass, "getpass", _eof)
    with pytest.raises(PrecheckError, match="stdin ปิด"):
        getattr(ops.TtyPrompter(), method)("x")


async def test_without_a_tty_the_set_command_refuses_before_touching_anything(
    db_session: AsyncSession, tmp_path: Path, monkeypatch
) -> None:
    actor = await _an_actor(db_session)
    before = await _row(db_session)
    audit = tmp_path / "a.jsonl"
    monkeypatch.setattr(ops.sys, "stdin", _Stdin(False))
    with pytest.raises(PrecheckError, match="TTY"):
        await ops.dispatch(
            db_session,
            _args(actor=actor, commit=True, audit_log=audit),
            TARGET_LABEL,
            now=NOW,
        )
    assert await _row(db_session) == before and not audit.exists()


async def test_the_real_tty_path_end_to_end_accepts_thai_names(
    db_session: AsyncSession, tmp_path: Path, monkeypatch
) -> None:
    """dispatch ที่ไม่ส่ง prompter ใช้ `TtyPrompter` จริง — ชื่อไทยต้องผ่านเข้าไปถึง DB ครบตัวอักษร"""
    actor = await _an_actor(db_session)
    monkeypatch.setattr(ops.sys, "stdin", _Stdin(True))
    answers = iter([FAKE_B_BANK_NAME, FAKE_B_ACCOUNT_NAME])
    secret_answers = iter([FAKE_B_ACCOUNT_NO, FAKE_A_PROMPTPAY_REFERENCE])
    monkeypatch.setattr("builtins.input", lambda prompt="": next(answers))
    monkeypatch.setattr(ops.getpass, "getpass", lambda prompt="": next(secret_answers))

    rc = await ops.dispatch(
        db_session,
        _args(actor=actor, commit=True, audit_log=tmp_path / "a.jsonl"),
        TARGET_LABEL,
        now=NOW,
    )

    assert rc == 0
    stored = json.loads((await _row(db_session))["value"])
    assert stored["bank_name"] == FAKE_B_BANK_NAME
    assert stored["account_name"] == FAKE_B_ACCOUNT_NAME
    assert stored["account_no"] == FAKE_B_ACCOUNT_NO


# --------------------------------------------------------------------------
# actor · แถวหาย · ค่าเดิมรูปเสีย · ออร์เดอร์ที่เห็นบัญชี
# --------------------------------------------------------------------------


async def test_non_admin_actor_is_refused_for_the_actor_reason_and_writes_nothing(
    db_session: AsyncSession, tmp_path: Path, capsys
) -> None:
    """ทุก argument อื่นถูกต้องหมด (audit-log จริง · ค่าผ่านตัวตรวจ) — ล้มได้แค่ด่าน actor"""
    not_admin = User(email=f"n-{uuid.uuid4().hex[:8]}@example.test", is_verified=True)
    db_session.add(not_admin)
    await db_session.flush()
    before = await _row(db_session)
    audit = tmp_path / "a.jsonl"

    rc = await _run(db_session, _args(actor=not_admin, commit=True, audit_log=audit))

    err = capsys.readouterr().err
    assert rc == 1
    assert "ปฏิเสธ" in err and "--audit-log" not in err
    assert await _row(db_session) == before and not audit.exists()


async def test_unknown_actor_is_refused_without_echoing_the_address(
    db_session: AsyncSession, tmp_path: Path, capsys
) -> None:
    before = await _row(db_session)
    rc = await _run(
        db_session,
        _args(actor="ghost@example.test", commit=True, audit_log=tmp_path / "a.jsonl"),
    )
    err = capsys.readouterr().err
    assert (
        rc == 1 and "ไม่พบบัญชีตามอีเมลที่ระบุใน --actor" in err and "ghost" not in err
    )
    assert await _row(db_session) == before


async def test_a_missing_row_tells_the_operator_to_migrate(
    db_session: AsyncSession, capsys
) -> None:
    actor = await _an_actor(db_session)
    await db_session.execute(
        text("DELETE FROM platform_settings WHERE key = :k"),
        {"k": repo.BANK_TRANSFER_KEY},
    )
    assert await _run(db_session, _args(actor=actor)) == 1
    assert "alembic upgrade head" in capsys.readouterr().err


@pytest.mark.parametrize(
    "broken",
    [
        "garbage",
        json.dumps({"bank_name": "x"}),
        json.dumps(
            {
                "bank_name": FAKE_A_BANK_NAME,
                "account_name": FAKE_A_ACCOUNT_NAME,
                "account_no": FAKE_A_ACCOUNT_NO,
                "promptpay_id": NATIONAL_ID_SHAPED,
            }
        ),
    ],
)
@pytest.mark.parametrize("command", [SET, CLEAR])
async def test_a_stored_value_with_a_broken_shape_does_not_stop_the_lane_and_is_never_echoed(
    db_session: AsyncSession, tmp_path: Path, capsys, broken: str, command: str
) -> None:
    actor = await _an_actor(db_session)
    await _set_raw(db_session, broken)
    audit = tmp_path / "a.jsonl"

    dry = await _run(db_session, _args(actor=actor, command=command))
    out = capsys.readouterr()
    assert dry == 0 and "ใช้ไม่ได้" in out.out
    assert (
        "garbage" not in out.out + out.err
        and NATIONAL_ID_SHAPED not in out.out + out.err
    )

    rc = await _run(
        db_session, _args(actor=actor, command=command, commit=True, audit_log=audit)
    )
    assert rc == 0
    expected = "" if command == CLEAR else _stored(typed())
    assert (await _row(db_session))["value"] == expected
    records = _lines(audit)
    assert records[-1]["before"] == {"state": "unusable"}
    assert "garbage" not in audit.read_text(encoding="utf-8")


async def test_the_dry_run_reports_how_many_orders_are_looking_at_the_account(
    db_session: AsyncSession, capsys
) -> None:
    actor = await _an_actor(db_session)
    baseline = await order_service.count_orders_showing_payment_destination(
        db_session, at=NOW
    )
    seller = await _a_seller(db_session)
    buyer = await _a_buyer(db_session, "buyer")
    for offset in (timedelta(minutes=1), timedelta(hours=1)):
        await _seed_order(db_session, seller, buyer, expires_at=NOW + offset)
    await _seed_order(
        db_session, seller, buyer, expires_at=NOW
    )  # ขอบ = เลยกำหนดแล้ว ไม่นับ
    await _seed_order(
        db_session,
        seller,
        buyer,
        status=OrderStatus.PAYMENT_REVIEW,
        expires_at=NOW + timedelta(hours=1),
    )

    assert await _run(db_session, _args(actor=actor)) == 0
    assert (
        f"ออร์เดอร์ที่กำลังเห็นบัญชี ณ {NOW.isoformat()} : {baseline + 2}"
        in capsys.readouterr().out
    )


# --------------------------------------------------------------------------
# ลายนิ้วมือ HMAC + plan-hash (A11-D5)
# --------------------------------------------------------------------------


def test_fingerprint_is_an_hmac_not_a_plain_hash_and_depends_on_the_key() -> None:
    key_one, key_two = b"k" * 32, b"j" * 32
    raw = _stored(typed())
    expected = hmac.new(key_one, raw.encode("utf-8"), hashlib.sha256).hexdigest()
    assert ops.fingerprint(key_one, raw) == expected
    assert ops.fingerprint(key_one, raw) != hashlib.sha256(raw.encode()).hexdigest()
    assert ops.fingerprint(key_one, raw) != ops.fingerprint(key_two, raw)
    assert ops.fingerprint(key_one, "") != ops.fingerprint(key_one, raw)


def test_dev_and_sit_use_one_fixed_key_that_is_not_the_seed_itself() -> None:
    dev = ops.derive_fingerprint_key("dev")
    assert dev == ops.derive_fingerprint_key("sit") and len(dev) == 32
    assert dev != ops._DEV_SIT_KEY_SEED
    assert (
        dev
        == hmac.new(
            ops._DEV_SIT_KEY_SEED, ops.FINGERPRINT_LABEL, hashlib.sha256
        ).digest()
    )


def _secret_file(
    tmp_path: Path, content: str, *, mode: int = 0o400, name: str = "totp"
) -> Path:
    path = tmp_path / name
    path.write_text(content, encoding="utf-8")
    path.chmod(mode)
    return path


def test_production_key_is_derived_from_the_totp_file_with_a_purpose_label(
    tmp_path: Path, monkeypatch
) -> None:
    secret = "JBSWY3DPEHPK3PXP"
    monkeypatch.setenv("OPS_TOTP_SECRET_PATH", str(_secret_file(tmp_path, secret)))

    key = ops.derive_fingerprint_key("production")

    assert (
        key == hmac.new(secret.encode(), ops.FINGERPRINT_LABEL, hashlib.sha256).digest()
    )
    assert key != secret.encode() and secret.encode() not in key  # ไม่ใช้ secret ตรง ๆ
    assert key != hmac.new(secret.encode(), b"another purpose", hashlib.sha256).digest()
    assert key != ops.derive_fingerprint_key("dev")

    other = _secret_file(tmp_path, "MFRGGZDFMZTWQ2LK", name="other")
    monkeypatch.setenv("OPS_TOTP_SECRET_PATH", str(other))
    assert (
        ops.derive_fingerprint_key("production") != key
    )  # หมุนกุญแจ TOTP = ลายนิ้วมือเปลี่ยน


@pytest.mark.parametrize("case", ["no_env", "missing_file", "group_readable", "empty"])
def test_production_refuses_when_the_key_file_cannot_be_used(
    tmp_path: Path, monkeypatch, case: str
) -> None:
    if case == "no_env":
        monkeypatch.delenv("OPS_TOTP_SECRET_PATH", raising=False)
    elif case == "missing_file":
        monkeypatch.setenv("OPS_TOTP_SECRET_PATH", str(tmp_path / "nope"))
    elif case == "group_readable":
        monkeypatch.setenv(
            "OPS_TOTP_SECRET_PATH",
            str(_secret_file(tmp_path, "JBSWY3DPEHPK3PXP", mode=0o644)),
        )
    else:
        monkeypatch.setenv("OPS_TOTP_SECRET_PATH", str(_secret_file(tmp_path, "  ")))
    expected = {
        "no_env": "OPS_TOTP_SECRET_PATH ไม่ได้ตั้ง",
        "missing_file": "ไม่พบไฟล์ secret ของ TOTP",
        "group_readable": "group/other",
        "empty": "ไฟล์ secret ของ TOTP ว่าง",
    }[case]
    with pytest.raises(PrecheckError, match=expected) as exc:
        ops.derive_fingerprint_key("production")
    assert "JBSWY3DPEHPK3PXP" not in str(exc.value)


@pytest.mark.parametrize(
    "field", ["bank_name", "account_name", "account_no", "promptpay_id"]
)
async def test_plan_hash_changes_when_any_typed_field_changes(
    db_session: AsyncSession, capsys, field: str
) -> None:
    """🔴 mutation: ถอดลายนิ้วมือของค่าใหม่ออกจากแผน → ทั้งสี่เคสนี้ต้องแดง"""
    actor = await _an_actor(db_session)
    base = await _dry_hash(
        db_session, capsys, actor=actor, prompter=ScriptedPrompter(typed())
    )
    again = await _dry_hash(
        db_session, capsys, actor=actor, prompter=ScriptedPrompter(typed())
    )
    assert base == again  # deterministic

    changed = typed_b()[field]
    other = await _dry_hash(
        db_session,
        capsys,
        actor=actor,
        prompter=ScriptedPrompter(typed(**{field: changed})),
    )
    assert other != base


async def test_plan_hash_changes_with_the_old_value_the_row_clock_and_the_order_count(
    db_session: AsyncSession, capsys
) -> None:
    actor = await _an_actor(db_session)
    base = await _dry_hash(db_session, capsys, actor=actor)

    # ค่าเดิมต่าง
    await _set_raw(db_session, _stored(typed_b()))
    other_old = await _dry_hash(db_session, capsys, actor=actor)
    await _set_raw(db_session, "")

    # นาฬิกาของแถวต่าง
    await db_session.execute(
        text(
            "UPDATE platform_settings SET updated_at = updated_at + interval '1 second' "
            "WHERE key = :k"
        ),
        {"k": repo.BANK_TRANSFER_KEY},
    )
    other_clock = await _dry_hash(db_session, capsys, actor=actor)

    # จำนวนออร์เดอร์ที่เห็นบัญชีต่าง
    seller = await _a_seller(db_session)
    buyer = await _a_buyer(db_session, "buyer")
    await _seed_order(db_session, seller, buyer, expires_at=NOW + timedelta(hours=1))
    other_count = await _dry_hash(db_session, capsys, actor=actor)

    hashes = [base, other_old, other_clock, other_count]
    assert len(set(hashes)) == len(hashes)


async def test_plan_hash_is_not_derivable_from_a_plain_hash_of_the_values(
    db_session: AsyncSession, capsys
) -> None:
    """mutation: เปลี่ยน HMAC เป็น sha256 ธรรมดา → เลขบัญชีที่เดาได้ครบถอดกลับจาก hash ที่ไปอยู่ใน audit/จอ"""
    actor = await _an_actor(db_session)
    row = await _row(db_session)
    seeing = await order_service.count_orders_showing_payment_destination(
        db_session, at=NOW
    )
    digest = await _dry_hash(db_session, capsys, actor=actor)

    def plain(raw: str) -> str:
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()

    plain_plan = (
        ops.LANE,
        SET,
        plain(row["value"]),
        plain(_stored(typed())),
        row["updated_at"].isoformat(),
        seeing,
    )
    assert digest != gate.plan_digest(b"", repr(plain_plan))


# --------------------------------------------------------------------------
# ลำดับเหตุการณ์ · ล็อก · ตรวจซ้ำ · audit เสีย
# --------------------------------------------------------------------------


async def test_the_row_is_locked_before_it_is_written_and_written_once(
    db_session: AsyncSession, tmp_path: Path, monkeypatch
) -> None:
    actor = await _an_actor(db_session)
    commits: list[int] = []
    real_commit = db_session.commit

    async def _count_commit():
        commits.append(1)
        await real_commit()

    monkeypatch.setattr(db_session, "commit", _count_commit)
    seen, conn, spy = _platform_settings_statements(db_session)
    try:
        rc = await _run(
            db_session, _args(actor=actor, commit=True, audit_log=tmp_path / "a.jsonl")
        )
    finally:
        event.remove(conn, "before_cursor_execute", spy)

    assert rc == 0
    assert seen[-2:] == ["LOCK", "UPDATE"]  # ล็อกก่อนเขียน
    assert seen.count("UPDATE") == 1 and seen.count("LOCK") == 1
    assert len(commits) == 1


async def test_a_row_that_changed_after_planning_is_refused_after_the_lock(
    db_session: AsyncSession, tmp_path: Path, monkeypatch, capsys
) -> None:
    """🔴 mutation: ข้ามการตรวจซ้ำหลังล็อก — แถวเปลี่ยนหลังอ่านแผนต้องไม่ถูกทับ"""
    actor = await _an_actor(db_session)
    audit = tmp_path / "a.jsonl"
    real_read = repo.get_bank_transfer_row
    sneaked = _stored(typed_b())

    async def _stale(session, *, for_update: bool = False):
        row = await real_read(session, for_update=for_update)
        if not for_update:
            await _set_raw(session, sneaked)  # คนอื่นแก้หลังเราอ่านแผน
        return row

    monkeypatch.setattr(repo, "get_bank_transfer_row", _stale)

    seen, conn, spy = _platform_settings_statements(db_session)
    try:
        rc = await _run(db_session, _args(actor=actor, commit=True, audit_log=audit))
    finally:
        event.remove(conn, "before_cursor_execute", spy)

    assert rc == 1
    assert "เปลี่ยนไประหว่างรอบนี้" in capsys.readouterr().err
    # rollback ของ dispatch ล้างทรานแซกชันของ fixture ด้วย — พิสูจน์ผ่านว่า lane ไม่ส่ง UPDATE เลย
    assert "LOCK" in seen
    assert (
        "UPDATE" not in seen[seen.index("LOCK") :]
    )  # ล็อกแล้วเจอว่าเปลี่ยน → ไม่เขียนทับ
    assert [r["phase"] for r in _lines(audit)] == ["intent", "failed"]
    assert _lines(audit)[-1]["error"] == "PrecheckError"


async def test_unwritable_audit_means_no_db_write(
    db_session: AsyncSession, tmp_path: Path, capsys
) -> None:
    """ADR-0031 D6-b — ตัวฆ่า mutation สลับลำดับ (เขียน DB ก่อน intent)"""
    actor = await _an_actor(db_session)
    before = await _row(db_session)
    audit_is_a_dir = tmp_path / "dir"
    audit_is_a_dir.mkdir()

    rc = await _run(
        db_session, _args(actor=actor, commit=True, audit_log=audit_is_a_dir)
    )

    assert rc == 1 and "ไม่แตะ DB" in capsys.readouterr().err
    assert await _row(db_session) == before


async def test_order_of_events_is_intent_then_db_commit_then_committed(
    db_session: AsyncSession, tmp_path: Path, monkeypatch
) -> None:
    actor = await _an_actor(db_session)
    events: list[str] = []
    real_append = ops.append_audit_line
    real_commit = db_session.commit

    def _append(path, record):
        events.append(record["phase"])
        real_append(path, record)

    async def _commit():
        events.append("db-commit")
        await real_commit()

    monkeypatch.setattr(ops, "append_audit_line", _append)
    monkeypatch.setattr(db_session, "commit", _commit)
    rc = await _run(
        db_session, _args(actor=actor, commit=True, audit_log=tmp_path / "a.jsonl")
    )
    assert rc == 0 and events == ["intent", "db-commit", "committed"]


async def test_a_failed_commit_is_audited_by_exception_type_only(
    db_session: AsyncSession, tmp_path: Path, monkeypatch, capsys
) -> None:
    actor = await _an_actor(db_session)
    before = await _row(db_session)
    audit = tmp_path / "a.jsonl"

    async def _boom():
        raise RuntimeError(f"secret detail {FAKE_A_ACCOUNT_NO} {FAKE_A_ACCOUNT_NAME}")

    monkeypatch.setattr(db_session, "commit", _boom)
    rc = await _run(db_session, _args(actor=actor, commit=True, audit_log=audit))

    assert rc == 1
    records = _lines(audit)
    # error จากตัว commit = ไม่ทราบสถานะ DB → phase แยกจาก `failed`
    assert [r["phase"] for r in records] == ["intent", "commit_unknown"]
    assert records[-1]["error"] == "RuntimeError"
    assert set(records[-1]) == AUDIT_KEYS | {"error"}
    out = capsys.readouterr()
    assert "ไม่ทราบผล" in out.err and "dry-run" in out.err
    assert "ล้มเหลว" not in out.err  # ห้ามบอกว่าล้มเหลวเฉย ๆ
    for blob in (audit.read_text(encoding="utf-8"), out.out, out.err):
        assert "secret detail" not in blob and FAKE_A_ACCOUNT_NAME not in blob
    _assert_no_full_numbers(audit.read_text(encoding="utf-8"), out.out, out.err)
    assert await _row(db_session) == before


async def test_committed_audit_failure_after_the_db_write_tells_the_operator_not_to_rerun(
    db_session: AsyncSession, tmp_path: Path, monkeypatch, capsys
) -> None:
    actor = await _an_actor(db_session)
    audit = tmp_path / "a.jsonl"
    real_append = ops.append_audit_line

    def _append(path, record):
        if record["phase"] == "committed":
            raise _audit.AuditWriteFailed("disk full")
        real_append(path, record)

    monkeypatch.setattr(ops, "append_audit_line", _append)
    rc = await _run(db_session, _args(actor=actor, commit=True, audit_log=audit))

    err = capsys.readouterr().err
    assert rc == 1
    assert "เขียน DB สำเร็จแล้ว" in err and "ห้ามรันซ้ำ" in err
    assert "scripts/platform_settings/README.md" in err
    readme = Path(ops.__file__).with_name("README.md").read_text(encoding="utf-8")
    assert '### ถ้าขึ้น "เขียน DB สำเร็จแล้ว' in readme
    assert [r["phase"] for r in _lines(audit)] == ["intent"]
    assert (await _row(db_session))["value"] == _stored(typed())


# --------------------------------------------------------------------------
# 🔴 เลขเต็มห้ามหลุดแม้ DB error จริง (ข้อความของ driver ฝัง "Failing row contains (...)")
# --------------------------------------------------------------------------

_LEAKY_CHECK = (
    "ALTER TABLE platform_settings ADD CONSTRAINT ck_inf46_temp_leak_probe "
    "CHECK (key <> 'bank_transfer' OR value = '')"
)


async def test_control_the_driver_error_really_carries_the_value(
    db_session: AsyncSession,
) -> None:
    """control ของเทสถัดไป — ถ้าข้อความ error ของ driver ไม่มีเลขเต็ม เทสถัดไปจะพิสูจน์ไม่ได้อะไร"""
    actor = await _an_actor(db_session)
    await db_session.execute(text(_LEAKY_CHECK))
    with pytest.raises(IntegrityError) as exc:
        async with db_session.begin_nested():
            await repo.set_bank_transfer_raw(
                db_session, _stored(typed()), updated_by=actor.id
            )
    # Postgres ตัดค่าที่ยาวเกิน 64 ไบต์ใน DETAIL — JSON เรียงคีย์ จึงเห็นต้นชื่อบัญชีก่อนเลขบัญชี
    # (ชื่อไทย 3 ไบต์/ตัว) · hide_parameters ไม่แตะ str(exc.orig) ข้อความนี้จึงลอดขึ้นมาได้
    assert "Failing row contains" in str(exc.value.orig)
    assert '"account_name"' in str(exc.value.orig)


async def test_a_real_database_error_never_prints_the_full_number_or_the_account_name(
    db_session: AsyncSession, tmp_path: Path, capsys
) -> None:
    actor = await _an_actor(db_session)
    audit = tmp_path / "a.jsonl"
    await db_session.execute(text(_LEAKY_CHECK))

    rc = await _run(db_session, _args(actor=actor, commit=True, audit_log=audit))

    out = capsys.readouterr()
    assert rc == 1
    assert "🔴 ล้มเหลว (ยังไม่ได้เขียน DB): IntegrityError" in out.err
    raw_audit = audit.read_text(encoding="utf-8")
    records = _lines(audit)
    assert [r["phase"] for r in records] == ["intent", "failed"]
    assert records[-1]["error"] == "IntegrityError"
    for blob in (out.out, out.err, raw_audit):
        assert FAKE_A_ACCOUNT_NAME not in blob
        assert "Failing row" not in blob and '"account_name"' not in blob
    _assert_no_full_numbers(out.out, out.err, raw_audit)
    assert (await _row(db_session))["value"] == ""  # rollback แล้ว


# --------------------------------------------------------------------------
# production — ด่าน ①–⑧ ของจริง
# --------------------------------------------------------------------------

PROD_VALUES = {
    "bank_name": FAKE_A_BANK_NAME,
    "account_name": FAKE_A_ACCOUNT_NAME,
    "account_no": NOT_A_PLACEHOLDER_ACCOUNT_NO,
    "promptpay_id": NOT_A_PLACEHOLDER_PROMPTPAY_REFERENCE,
}


async def _production_env(db_session, monkeypatch, tmp_path):
    admin = await _make_admin(db_session)
    _setup_totp(monkeypatch, tmp_path, at=NOW, verify_at=NOW)
    audit_dir = _setup_audit_dir(monkeypatch, tmp_path)
    backup_dir = tmp_path / "backups"
    backup_dir.mkdir()
    monkeypatch.setenv("OPS_BACKUP_DIR", str(backup_dir))
    backup_ref = _setup_backup_ref(tmp_path, mtime=NOW)
    _setup_image_tag(monkeypatch, tmp_path, sha="c" * 40)
    monkeypatch.setattr("builtins.input", lambda prompt="": "production")
    return admin, audit_dir / "platform-settings.jsonl", backup_ref, audit_dir


def _fresh_totp(audit_dir: Path) -> None:
    """รหัส TOTP เผาแล้วใช้ซ้ำไม่ได้ — จำลองรอรหัสใหม่จากแอป"""
    (audit_dir / "totp-last.json").unlink(missing_ok=True)


async def test_lane_passes_gate_door_zero_for_production(
    db_session: AsyncSession,
) -> None:
    with pytest.raises(
        PrecheckError, match="ไม่พบบัญชีตามอีเมลที่ระบุใน --actor"
    ) as exc:
        await gate.production_gate(
            db_session,
            argparse.Namespace(actor="nobody@example.test", commit=False),
            lane="bank_transfer",
            plans_digest="",
            now=NOW,
        )
    assert "ยังไม่เปิดสำหรับ --target production" not in str(exc.value)


async def test_production_dry_run_runs_the_whole_gate_and_prints_a_plan_hash(
    db_session, monkeypatch, tmp_path, capsys
) -> None:
    admin, audit, _, _ = await _production_env(db_session, monkeypatch, tmp_path)
    before = await _row(db_session)

    rc = await _run(
        db_session,
        _args(actor=admin, target="production", audit_log=audit),
        ScriptedPrompter(PROD_VALUES),
    )

    out = capsys.readouterr()
    assert rc == 0
    assert re.search(r"plan-hash : [0-9a-f]{64}", out.out)
    assert mask_digits(NOT_A_PLACEHOLDER_ACCOUNT_NO) in out.out
    _assert_no_full_numbers(out.out, out.err)
    assert await _row(db_session) == before and not audit.exists()


@pytest.mark.parametrize("field", ["account_no", "promptpay_id"])
async def test_production_refuses_the_placeholder_numbers_of_dev_and_sit(
    db_session, monkeypatch, tmp_path, capsys, field: str
) -> None:
    admin, audit, _, _ = await _production_env(db_session, monkeypatch, tmp_path)
    before = await _row(db_session)
    placeholder = (
        FAKE_A_ACCOUNT_NO if field == "account_no" else FAKE_A_PROMPTPAY_REFERENCE
    )

    rc = await _run(
        db_session,
        _args(actor=admin, target="production", commit=True, audit_log=audit),
        ScriptedPrompter({**PROD_VALUES, field: placeholder}),
    )

    err = capsys.readouterr().err
    assert rc == 1 and f"{field}:" in err and "production ปฏิเสธ" in err
    assert await _row(db_session) == before and not audit.exists()


async def test_production_commit_needs_the_matching_plan_hash_then_writes_with_full_audit(
    db_session, monkeypatch, tmp_path, capsys
) -> None:
    admin, audit, backup_ref, audit_dir = await _production_env(
        db_session, monkeypatch, tmp_path
    )
    common = dict(
        actor=admin, target="production", audit_log=audit, backup_ref=str(backup_ref)
    )
    before = await _row(db_session)

    with pytest.raises(PrecheckError, match="plan-hash"):
        await _run(
            db_session,
            _args(commit=True, plan_hash="wrong", **common),
            ScriptedPrompter(PROD_VALUES),
        )
    assert await _row(db_session) == before and not audit.exists()

    _fresh_totp(audit_dir)
    digest = await _dry_hash(
        db_session, capsys, prompter=ScriptedPrompter(PROD_VALUES), **common
    )
    _fresh_totp(audit_dir)
    rc = await _run(
        db_session,
        _args(commit=True, plan_hash=digest, **common),
        ScriptedPrompter(PROD_VALUES),
    )

    assert rc == 0
    row = await _row(db_session)
    assert row["value"] == _stored(PROD_VALUES) and row["updated_by"] == admin.id
    records = _lines(audit)
    assert [r["phase"] for r in records] == ["intent", "committed"]
    assert records[-1]["target"] == "production"
    assert records[-1]["image_tag"] == "c" * 40
    assert records[-1]["backup_ref"] == str(backup_ref)
    assert records[-1]["plan_hash"] == digest
    assert records[-1]["actor_user_id"] == str(admin.id)
    assert records[-1]["after"]["account_no_last4"] == NOT_A_PLACEHOLDER_ACCOUNT_NO[-4:]
    out = capsys.readouterr()
    _assert_no_full_numbers(audit.read_text(encoding="utf-8"), out.out, out.err)


@pytest.mark.parametrize(
    "field", ["bank_name", "account_name", "account_no", "promptpay_id"]
)
async def test_production_commit_with_a_value_typed_differently_from_the_dry_run_is_refused(
    db_session, monkeypatch, tmp_path, capsys, field: str
) -> None:
    """การพิมพ์สองรอบคือด่านกันพิมพ์ผิด (A11-D5) — รอบ commit พิมพ์ต่างจาก dry-run แม้ช่องเดียว = hash ไม่ตรง"""
    admin, audit, backup_ref, audit_dir = await _production_env(
        db_session, monkeypatch, tmp_path
    )
    common = dict(
        actor=admin, target="production", audit_log=audit, backup_ref=str(backup_ref)
    )
    before = await _row(db_session)
    digest = await _dry_hash(
        db_session, capsys, prompter=ScriptedPrompter(PROD_VALUES), **common
    )

    typo = {
        "bank_name": FAKE_B_BANK_NAME,
        "account_name": FAKE_B_ACCOUNT_NAME,
        "account_no": "1" * 8 + "23",
        "promptpay_id": NOT_A_PLACEHOLDER_PROMPTPAY_PHONE,
    }[field]
    _fresh_totp(audit_dir)
    with pytest.raises(PrecheckError, match="plan-hash"):
        await _run(
            db_session,
            _args(commit=True, plan_hash=digest, **common),
            ScriptedPrompter({**PROD_VALUES, field: typo}),
        )
    assert await _row(db_session) == before and not audit.exists()


async def test_production_refuses_a_plan_hash_when_the_old_value_changed_between_rounds(
    db_session, monkeypatch, tmp_path, capsys
) -> None:
    admin, audit, backup_ref, audit_dir = await _production_env(
        db_session, monkeypatch, tmp_path
    )
    common = dict(
        actor=admin, target="production", audit_log=audit, backup_ref=str(backup_ref)
    )
    digest = await _dry_hash(
        db_session, capsys, prompter=ScriptedPrompter(PROD_VALUES), **common
    )
    await _set_raw(db_session, _stored(typed_b()))  # คนอื่นเปลี่ยนค่าระหว่างสองรอบ
    _fresh_totp(audit_dir)
    with pytest.raises(PrecheckError, match="plan-hash"):
        await _run(
            db_session,
            _args(commit=True, plan_hash=digest, **common),
            ScriptedPrompter(PROD_VALUES),
        )


async def test_production_rerun_after_commit_is_a_noop(
    db_session, monkeypatch, tmp_path, capsys
) -> None:
    admin, audit, backup_ref, audit_dir = await _production_env(
        db_session, monkeypatch, tmp_path
    )
    common = dict(
        actor=admin, target="production", audit_log=audit, backup_ref=str(backup_ref)
    )
    digest = await _dry_hash(
        db_session, capsys, prompter=ScriptedPrompter(PROD_VALUES), **common
    )
    _fresh_totp(audit_dir)
    assert (
        await _run(
            db_session,
            _args(commit=True, plan_hash=digest, **common),
            ScriptedPrompter(PROD_VALUES),
        )
        == 0
    )
    lines_after_commit = len(_lines(audit))
    _fresh_totp(audit_dir)
    capsys.readouterr()

    rc = await _run(db_session, _args(**common), ScriptedPrompter(PROD_VALUES))

    assert rc == 0 and "ไม่มีอะไรเปลี่ยน" in capsys.readouterr().out
    assert len(_lines(audit)) == lines_after_commit


async def test_production_wrong_totp_is_refused_after_the_values_were_typed_and_writes_nothing(
    db_session, monkeypatch, tmp_path, capsys
) -> None:
    admin, audit, _, _ = await _production_env(db_session, monkeypatch, tmp_path)
    before = await _row(db_session)
    monkeypatch.setattr(gate.getpass, "getpass", lambda prompt="": "000000")

    with pytest.raises(PrecheckError, match="รหัส TOTP ไม่ถูกต้อง"):
        await _run(
            db_session,
            _args(actor=admin, target="production", audit_log=audit),
            ScriptedPrompter(PROD_VALUES),
        )
    out = capsys.readouterr()
    assert "DRY-RUN" not in out.out  # ยังไม่ได้เห็นสรุปใด ๆ ก่อนผ่าน TOTP
    assert await _row(db_session) == before


async def test_production_clear_goes_through_the_same_gate(
    db_session, monkeypatch, tmp_path, capsys
) -> None:
    admin, audit, backup_ref, audit_dir = await _production_env(
        db_session, monkeypatch, tmp_path
    )
    await _set_raw(db_session, _stored(PROD_VALUES))
    common = dict(
        actor=admin,
        command=CLEAR,
        target="production",
        audit_log=audit,
        backup_ref=str(backup_ref),
    )
    with pytest.raises(PrecheckError, match="plan-hash"):
        await _run(db_session, _args(commit=True, plan_hash="wrong", **common))
    _fresh_totp(audit_dir)
    digest = await _dry_hash(db_session, capsys, **common)
    _fresh_totp(audit_dir)

    rc = await _run(db_session, _args(commit=True, plan_hash=digest, **common))

    assert rc == 0 and (await _row(db_session))["value"] == ""
    assert _lines(audit)[-1]["command"] == CLEAR


@pytest.mark.parametrize("case", ["no_env", "missing_file", "group_readable"])
async def test_production_refuses_before_any_write_when_the_fingerprint_key_cannot_be_read(
    db_session, monkeypatch, tmp_path, capsys, case: str
) -> None:
    admin, audit, backup_ref, _ = await _production_env(
        db_session, monkeypatch, tmp_path
    )
    before = await _row(db_session)
    secret = Path(__import__("os").environ["OPS_TOTP_SECRET_PATH"])
    if case == "no_env":
        monkeypatch.delenv("OPS_TOTP_SECRET_PATH")
    elif case == "missing_file":
        secret.unlink()
    else:
        secret.chmod(stat.S_IRUSR | stat.S_IRGRP | stat.S_IROTH)

    expected = {
        "no_env": "OPS_TOTP_SECRET_PATH ไม่ได้ตั้ง",
        "missing_file": "ไม่พบไฟล์ secret ของ TOTP",
        "group_readable": "group/other",
    }[case]
    with pytest.raises(PrecheckError, match=expected):
        await _run(
            db_session,
            _args(
                actor=admin,
                target="production",
                commit=True,
                plan_hash="x",
                audit_log=audit,
                backup_ref=str(backup_ref),
            ),
            ScriptedPrompter(PROD_VALUES),
        )
    out = capsys.readouterr()
    assert "DRY-RUN" not in out.out
    assert await _row(db_session) == before and not audit.exists()


# --------------------------------------------------------------------------
# 🔴 เลขเต็มอยู่ใน str(exc) จริง — ทั้งขั้นอ่าน ขั้น commit และ exception ที่หลุดออกจาก main() (INF-46 รอบ 2)
#
# เทสก่อนหน้าใช้ CHECK ที่ Postgres ตัดค่าเกิน 64 ไบต์ จึงเห็นแค่ต้น JSON — เทสชุดนี้ใช้ trigger ที่
# `RAISE EXCEPTION ... NEW.value` ให้ข้อความของ DB มีค่าเต็มทั้งก้อน (ไม่ถูกตัด) + parameter ที่ SQLAlchemy
# พิมพ์ใน str(exc) · control assertion พิสูจน์ก่อนว่าเลขเต็มอยู่ในข้อความจริง
# --------------------------------------------------------------------------

_LEAKY_TRIGGER = [
    """
    CREATE FUNCTION inf46_leak_probe() RETURNS trigger AS $$
    BEGIN
        IF NEW.key = 'bank_transfer' AND NEW.value <> '' THEN
            RAISE EXCEPTION 'probe rejected value %', NEW.value;
        END IF;
        RETURN NEW;
    END $$ LANGUAGE plpgsql
    """,
    "CREATE TRIGGER inf46_leak_probe BEFORE UPDATE ON platform_settings "
    "FOR EACH ROW EXECUTE FUNCTION inf46_leak_probe()",
]


async def _install_leaky_trigger(session: AsyncSession) -> None:
    for statement in _LEAKY_TRIGGER:
        await session.execute(text(statement))


async def test_control_the_untruncated_driver_message_and_the_parameters_carry_the_full_number(
    db_session: AsyncSession,
) -> None:
    from sqlalchemy.exc import DBAPIError

    actor = await _an_actor(db_session)
    await _install_leaky_trigger(db_session)
    with pytest.raises(DBAPIError) as exc:
        async with db_session.begin_nested():
            await repo.set_bank_transfer_raw(
                db_session, _stored(typed()), updated_by=actor.id
            )
    assert _stored(typed()) in str(exc.value.orig)  # ค่าเต็มทั้งก้อน ไม่ถูกตัด
    assert FAKE_A_ACCOUNT_NO in str(exc.value.orig)
    assert FAKE_A_ACCOUNT_NO in str(
        exc.value
    )  # str(exc) ที่ผู้รันจะเห็นถ้า print ตรง ๆ
    assert "[parameters:" in str(exc.value)


async def test_commit_stage_with_the_full_number_inside_the_error_leaks_nothing(
    db_session: AsyncSession, tmp_path: Path, capsys
) -> None:
    """🔴 mutation: พิมพ์ `{exc}` แทนชื่อชนิดที่ `except Exception` ของขั้น commit → ต้องแดงเพราะเจอเลขเต็ม"""
    actor = await _an_actor(db_session)
    audit = tmp_path / "a.jsonl"
    await _install_leaky_trigger(db_session)

    rc = await _run(db_session, _args(actor=actor, commit=True, audit_log=audit))

    out = capsys.readouterr()
    assert rc == 1 and "🔴 ล้มเหลว (ยังไม่ได้เขียน DB):" in out.err
    raw_audit = audit.read_text(encoding="utf-8")
    assert [r["phase"] for r in _lines(audit)] == ["intent", "failed"]
    for blob in (out.out, out.err, raw_audit):
        assert FAKE_A_ACCOUNT_NO not in blob and "probe rejected" not in blob
        assert FAKE_A_ACCOUNT_NAME not in blob and _stored(typed()) not in blob
        assert "[parameters" not in blob and "[SQL" not in blob


async def test_a_rollback_that_also_fails_does_not_let_the_original_message_escape(
    db_session: AsyncSession, tmp_path: Path, monkeypatch, capsys
) -> None:
    """rollback ล้มซ้ำ → exception ใหม่จะ chain ข้อความเดิมเข้า traceback · ต้องกลืนไว้ที่นี่"""
    actor = await _an_actor(db_session)
    audit = tmp_path / "a.jsonl"

    async def _boom_commit():
        raise RuntimeError(f"commit detail {FAKE_A_ACCOUNT_NO}")

    async def _boom_rollback():
        raise RuntimeError(f"rollback detail {FAKE_A_ACCOUNT_NO}")

    monkeypatch.setattr(db_session, "commit", _boom_commit)
    monkeypatch.setattr(db_session, "rollback", _boom_rollback)

    rc = await _run(db_session, _args(actor=actor, commit=True, audit_log=audit))

    out = capsys.readouterr()
    assert rc == 1
    assert _lines(audit)[-1]["error"] == "RuntimeError"
    _assert_no_full_numbers(out.out, out.err, audit.read_text(encoding="utf-8"))


def _real_driver_error():
    """DBAPIError จริงของ SQLAlchemy ที่ statement/parameters/orig มีเลขเต็มทั้งหมด"""
    from sqlalchemy.exc import DBAPIError

    return DBAPIError(
        "UPDATE platform_settings SET value=:value",
        {"value": _stored(typed())},
        Exception(f"Failing row contains ({_stored(typed())})"),
    )


def _asyncpg_error():
    from asyncpg.exceptions import PostgresError

    return PostgresError(f"detail {FAKE_A_ACCOUNT_NO}")


@pytest.mark.parametrize(
    "factory",
    [
        _real_driver_error,
        _asyncpg_error,
        lambda: RuntimeError(f"unexpected {FAKE_A_ACCOUNT_NO}"),
        lambda: OSError(f"{FAKE_A_ACCOUNT_NO}"),
    ],
    ids=["sqlalchemy-dbapi", "asyncpg", "runtime", "oserror"],
)
def test_nothing_that_escapes_main_carries_the_full_number(
    monkeypatch, capfd, factory
) -> None:
    """exception ใดก็ตามที่โผล่ออกจาก `run()` (ขั้นอ่านโผล่ออกมาแบบนี้ เพราะอยู่ก่อน try ของ commit)
    ต้องจบด้วย exit 1 และข้อความที่ผู้รันเห็นไม่มีเลข · ไม่มี traceback หลุดออกมาจาก `main()`
    """
    monkeypatch.setattr(
        sys, "argv", ["x", SET, "--actor", "a@example.test", "--target", "dev"]
    )
    monkeypatch.setattr(ops, "_load_env", lambda target: None)
    monkeypatch.setattr(ops, "assert_target", lambda url, target: TARGET_LABEL)
    monkeypatch.setenv(
        "DATABASE_URL", "postgresql+asyncpg://u:p@localhost/poster_nung_test"
    )

    async def _fail(args, target_label, *, now):
        raise factory()

    monkeypatch.setattr(ops, "run", _fail)

    rc = ops.main()

    captured = capfd.readouterr()
    assert rc == 1
    _assert_no_full_numbers(captured.out, captured.err)
    assert "Traceback" not in captured.err and "[parameters" not in captured.err
    assert "Failing row" not in captured.err and "[SQL" not in captured.err


async def test_read_stage_failure_propagates_unprinted_and_unaudited_to_main(
    db_session: AsyncSession, tmp_path: Path, monkeypatch, capsys
) -> None:
    """ขั้นอ่านล้ม (หลังพิมพ์ค่าแล้ว ก่อนแตะ audit) — dispatch ไม่พิมพ์/ไม่เขียน audit เอง ปล่อยให้ `main()` จัดการ
    (ครอบด้วยเทส `test_nothing_that_escapes_main…`)"""
    actor = await _an_actor(db_session)
    audit = tmp_path / "a.jsonl"

    async def _read_fails(session, *, for_update=False):
        raise _real_driver_error()

    monkeypatch.setattr(repo, "get_bank_transfer_row", _read_fails)
    with pytest.raises(Exception) as exc:
        await _run(db_session, _args(actor=actor, commit=True, audit_log=audit))
    assert FAKE_A_ACCOUNT_NO in str(exc.value)  # control: ข้อความของมันมีเลขจริง
    out = capsys.readouterr()
    _assert_no_full_numbers(out.out, out.err)
    assert not audit.exists()


# --------------------------------------------------------------------------
# M-2 — error ที่จังหวะ commit อาจเกิดหลัง DB commit แล้ว
# --------------------------------------------------------------------------


async def test_a_raise_after_a_real_commit_is_unknown_not_failed_and_the_dry_run_check_works(
    db_session: AsyncSession, tmp_path: Path, monkeypatch, capsys
) -> None:
    """commit จริงสำเร็จแล้วค่อย raise (การเชื่อมต่อหลุดก่อนตอบ) — ต้องไม่บอกว่า "ล้มเหลว"
    และคำแนะนำ "รัน dry-run ด้วยค่าเดิม" ต้องได้ผล "ไม่มีอะไรเปลี่ยน" จริง"""
    actor = await _an_actor(db_session)
    audit = tmp_path / "a.jsonl"
    real_commit = db_session.commit

    async def _commit_then_drop():
        await real_commit()
        raise ConnectionResetError("connection lost after commit")

    monkeypatch.setattr(db_session, "commit", _commit_then_drop)
    rc = await _run(db_session, _args(actor=actor, commit=True, audit_log=audit))
    monkeypatch.undo()

    assert rc == 1
    out = capsys.readouterr()
    assert "ไม่ทราบผล" in out.err and "ConnectionResetError" in out.err
    assert "ล้มเหลว" not in out.err and "ยังไม่ได้เขียน DB" not in out.err
    assert [r["phase"] for r in _lines(audit)] == ["intent", "commit_unknown"]
    assert _lines(audit)[-1]["error"] == "ConnectionResetError"
    assert (await _row(db_session))["value"] == _stored(typed())  # เขียนแล้วจริง

    capsys.readouterr()
    assert (
        await _run(db_session, _args(actor=actor)) == 0
    )  # ตามคำแนะนำ: dry-run ด้วยค่าเดิม
    assert "ไม่มีอะไรเปลี่ยน" in capsys.readouterr().out


async def test_an_error_before_the_commit_call_is_failed_and_says_nothing_was_written(
    db_session: AsyncSession, tmp_path: Path, monkeypatch, capsys
) -> None:
    actor = await _an_actor(db_session)
    audit = tmp_path / "a.jsonl"
    before = await _row(db_session)

    async def _boom(*_a, **_k):
        raise RuntimeError("write failed")

    monkeypatch.setattr(repo, "set_bank_transfer_raw", _boom)
    rc = await _run(db_session, _args(actor=actor, commit=True, audit_log=audit))

    assert rc == 1
    assert [r["phase"] for r in _lines(audit)] == ["intent", "failed"]
    err = capsys.readouterr().err
    assert "ยังไม่ได้เขียน DB" in err and "ไม่ทราบผล" not in err
    assert await _row(db_session) == before


def test_readme_has_the_section_the_unknown_commit_message_points_to() -> None:
    readme = Path(ops.__file__).with_name("README.md").read_text(encoding="utf-8")
    assert '### ถ้าขึ้น "commit ไม่ทราบผล"' in readme


# --------------------------------------------------------------------------
# M-4 · M-6 · L-2 · L-3 · L-6
# --------------------------------------------------------------------------


async def test_production_plan_hash_changes_when_the_secret_file_content_changes(
    db_session, monkeypatch, tmp_path, capsys
) -> None:
    """🔴 mutant: `derive_fingerprint_key("dev")` ใน dispatch → hash ไม่ขึ้นกับ secret → เทสนี้ต้องแดง"""
    admin, audit, backup_ref, audit_dir = await _production_env(
        db_session, monkeypatch, tmp_path
    )
    common = dict(
        actor=admin, target="production", audit_log=audit, backup_ref=str(backup_ref)
    )
    first = await _dry_hash(
        db_session, capsys, prompter=ScriptedPrompter(PROD_VALUES), **common
    )

    secret = Path(__import__("os").environ["OPS_TOTP_SECRET_PATH"])
    new_secret = "MFRGGZDFMZTWQ2LKNNWG23TPOBYXE43UOV3HHZLO"
    secret.chmod(0o600)
    secret.write_text(new_secret, encoding="utf-8")
    secret.chmod(0o400)
    from scripts import _totp

    monkeypatch.setattr(
        gate.getpass, "getpass", lambda prompt="": _totp.totp(new_secret, at=NOW)
    )
    _fresh_totp(audit_dir)
    second = await _dry_hash(
        db_session, capsys, prompter=ScriptedPrompter(PROD_VALUES), **common
    )

    assert first != second


async def test_production_hash_is_not_the_dev_key_hash(
    db_session, monkeypatch, tmp_path, capsys
) -> None:
    """การคำนวณ production ต้องใช้กุญแจ production — ไม่ใช่กุญแจคงที่ของ dev/sit"""
    admin, audit, backup_ref, _ = await _production_env(
        db_session, monkeypatch, tmp_path
    )
    prod = await _dry_hash(
        db_session,
        capsys,
        prompter=ScriptedPrompter(PROD_VALUES),
        actor=admin,
        target="production",
        audit_log=audit,
        backup_ref=str(backup_ref),
    )
    row = await _row(db_session)
    seeing = await order_service.count_orders_showing_payment_destination(
        db_session, at=NOW
    )
    dev_key = ops.derive_fingerprint_key("dev")
    plan = (
        ops.LANE,
        SET,
        ops.fingerprint(dev_key, row["value"]),
        ops.fingerprint(dev_key, _stored(PROD_VALUES)),
        row["updated_at"].isoformat(),
        seeing,
    )
    assert prod != gate.plan_digest(b"", repr(plan))


@pytest.mark.parametrize("commit", [False, True])
async def test_the_order_count_and_clock_are_printed_before_the_gate_without_fingerprints(
    db_session, monkeypatch, tmp_path, capsys, commit: bool
) -> None:
    """M-6 — ทั้ง dry-run และ commit · hash ผูกจำนวนนี้ ผู้รันต้องเทียบสองรอบได้ก่อนด่านถามอะไร"""
    admin, audit, backup_ref, audit_dir = await _production_env(
        db_session, monkeypatch, tmp_path
    )
    common = dict(
        actor=admin, target="production", audit_log=audit, backup_ref=str(backup_ref)
    )
    digest = await _dry_hash(
        db_session, capsys, prompter=ScriptedPrompter(PROD_VALUES), **common
    )
    seeing = await order_service.count_orders_showing_payment_destination(
        db_session, at=NOW
    )
    seen_before_gate: list[str] = []
    real_gate = gate.production_gate

    async def _spy(*a, **k):
        seen_before_gate.append(capsys.readouterr().out)
        return await real_gate(*a, **k)

    monkeypatch.setattr(gate, "production_gate", _spy)
    _fresh_totp(audit_dir)
    args = _args(commit=True, plan_hash=digest, **common) if commit else _args(**common)
    assert await _run(db_session, args, ScriptedPrompter(PROD_VALUES)) == 0

    (before,) = seen_before_gate
    assert f"ออร์เดอร์ที่กำลังเห็นบัญชี ณ {NOW.isoformat()} : {seeing}" in before
    assert not re.search(r"[0-9a-f]{32,}", before)  # ไม่มี hash/ลายนิ้วมือก่อนด่าน
    _assert_no_full_numbers(before)


async def test_a_row_whose_clock_moved_but_whose_value_did_not_is_refused_after_the_lock(
    db_session: AsyncSession, tmp_path: Path, monkeypatch, capsys
) -> None:
    """L-2 — ครึ่ง `updated_at` ของการตรวจซ้ำ (ค่าเท่าเดิม แต่มีคนแตะแถวหลังเราอ่านแผน)"""
    actor = await _an_actor(db_session)
    audit = tmp_path / "a.jsonl"
    real_read = repo.get_bank_transfer_row

    async def _touch_after_plan(session, *, for_update: bool = False):
        row = await real_read(session, for_update=for_update)
        if not for_update:
            await session.execute(
                text(
                    "UPDATE platform_settings SET updated_at = updated_at + interval '1 minute' "
                    "WHERE key = :k"
                ),
                {"k": repo.BANK_TRANSFER_KEY},
            )
        return row

    monkeypatch.setattr(repo, "get_bank_transfer_row", _touch_after_plan)
    seen, conn, spy = _platform_settings_statements(db_session)
    try:
        rc = await _run(db_session, _args(actor=actor, commit=True, audit_log=audit))
    finally:
        event.remove(conn, "before_cursor_execute", spy)

    assert rc == 1
    assert "เปลี่ยนไประหว่างรอบนี้" in capsys.readouterr().err
    assert "LOCK" in seen and "UPDATE" not in seen[seen.index("LOCK") :]
    assert [r["phase"] for r in _lines(audit)] == ["intent", "failed"]


@pytest.mark.parametrize("target", ["dev", "sit"])
async def test_actor_checks_apply_to_a_dry_run_on_dev_and_sit(
    db_session: AsyncSession, capsys, target: str
) -> None:
    """L-3 — dry-run ก็ต้องผ่านด่าน actor (ไม่ใช่เฉพาะ --commit)"""
    not_admin = User(email=f"n-{uuid.uuid4().hex[:8]}@example.test", is_verified=True)
    db_session.add(not_admin)
    await db_session.flush()
    before = await _row(db_session)

    rc = await _run(db_session, _args(actor=not_admin, target=target))
    err = capsys.readouterr()
    assert rc == 1 and "ปฏิเสธ" in err.err and "plan-hash" not in err.out

    rc = await _run(db_session, _args(actor="ghost@example.test", target=target))
    assert rc == 1 and "ไม่พบบัญชี" in capsys.readouterr().err

    admin = await _an_actor(db_session)
    assert await _run(db_session, _args(actor=admin, target=target)) == 0
    assert await _row(db_session) == before


def _run_main(monkeypatch, capfd, exc: BaseException) -> tuple[int, str]:
    monkeypatch.setattr(
        sys, "argv", ["x", SET, "--actor", "a@example.test", "--target", "dev"]
    )
    monkeypatch.setattr(ops, "_load_env", lambda target: None)
    monkeypatch.setattr(ops, "assert_target", lambda url, target: TARGET_LABEL)
    monkeypatch.setenv(
        "DATABASE_URL", "postgresql+asyncpg://u:p@localhost/poster_nung_test"
    )

    async def _fail(args, target_label, *, now):
        raise exc

    monkeypatch.setattr(ops, "run", _fail)
    rc = ops.main()
    return rc, capfd.readouterr().err


def test_main_does_not_call_a_file_permission_error_a_database_connection_error(
    monkeypatch, capfd
) -> None:
    rc, err = _run_main(monkeypatch, capfd, PermissionError("audit dir"))
    assert rc == 1
    assert (
        "PermissionError" in err and "ไฟล์" in err and "ต่อ database ไม่ได้" not in err
    )


def test_main_reports_a_database_error_without_claiming_the_connection_failed(
    monkeypatch, capfd
) -> None:
    from sqlalchemy.exc import OperationalError

    rc, err = _run_main(
        monkeypatch, capfd, OperationalError("stmt", {}, Exception("x"))
    )
    assert rc == 1
    assert "OperationalError" in err and "ต่อ database ไม่ได้" not in err
    assert "intent" in err and "README" in err  # บอกให้ดู audit หลังพิมพ์ค่าสำเร็จ


def test_main_labels_an_unexpected_error_as_unexpected(monkeypatch, capfd) -> None:
    rc, err = _run_main(monkeypatch, capfd, KeyError("k"))
    assert rc == 1 and "ไม่คาดคิด" in err and "KeyError" in err
