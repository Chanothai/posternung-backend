"""ตัวอ่าน/ตัวเขียน `bank_transfer` ใน `platform_setting_repository` + migration ของ INF-46 (ADR-0035 A11-D1/D2)

`get_bank_transfer()` คือชื่อที่เส้นอ่านของผู้ซื้อ (รอบถัดไป) ต้องเรียก — `None` ครอบทั้ง "ยังไม่ตั้ง" และ
"รูปเสีย" โดยตั้งใจ (503 เหมือนกัน · A11-D5) · แถวหายทั้งแถว = `PlatformSettingMissing` เดิม
"""

from __future__ import annotations

import importlib.util
import uuid
from pathlib import Path

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import event, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.bank_transfer import (
    BankTransfer,
    BankTransferState,
    normalize_bank_transfer,
)
from app.core.exceptions import PlatformSettingMissing
from app.models.user import User
from app.repositories import platform_setting_repository as repo
from tests.bank_transfer_support import (
    FAKE_A_ACCOUNT_NAME,
    FAKE_A_ACCOUNT_NO,
    FAKE_A_BANK_NAME,
    typed,
)

MIGRATION = (
    Path(__file__).resolve().parents[2]
    / "alembic"
    / "versions"
    / "6cdc6e4b373d_bank_transfer_setting.py"
)


def _value() -> BankTransfer:
    return normalize_bank_transfer(**typed())


async def _set_raw(session: AsyncSession, raw: str) -> None:
    await session.execute(
        text("UPDATE platform_settings SET value = :v WHERE key = :k"),
        {"v": raw, "k": repo.BANK_TRANSFER_KEY},
    )


async def _a_user(session: AsyncSession) -> User:
    user = User(email=f"actor-{uuid.uuid4().hex[:8]}@example.test", is_verified=True)
    session.add(user)
    await session.flush()
    return user


# --------------------------------------------------------------------------
# ตัวอ่าน
# --------------------------------------------------------------------------


async def test_a_fresh_database_reads_as_not_configured(
    db_session: AsyncSession,
) -> None:
    row = await repo.get_bank_transfer_row(db_session)
    assert row.raw == "" and row.reading.state is BankTransferState.UNSET
    assert await repo.get_bank_transfer(db_session) is None


async def test_a_valid_value_is_returned_as_the_parsed_object(
    db_session: AsyncSession,
) -> None:
    await _set_raw(db_session, _value().to_stored())
    value = await repo.get_bank_transfer(db_session)
    assert value == _value()
    assert value.account_no == FAKE_A_ACCOUNT_NO and value.bank_name == FAKE_A_BANK_NAME


@pytest.mark.parametrize("raw", ["x", "{}", "null", " "])
async def test_a_broken_value_reads_like_not_configured_but_the_row_says_unusable(
    db_session: AsyncSession, raw: str
) -> None:
    await _set_raw(db_session, raw)
    assert await repo.get_bank_transfer(db_session) is None
    row = await repo.get_bank_transfer_row(db_session)
    assert row.reading.state is BankTransferState.UNUSABLE


async def test_a_missing_row_raises_the_existing_missing_setting_error(
    db_session: AsyncSession,
) -> None:
    """ไม่มีค่า default — แถวหาย (migration ไม่ได้รัน) ต้องล้มเสียงดัง ไม่ตกเป็น "ยังไม่ตั้ง" """
    await db_session.execute(
        text("DELETE FROM platform_settings WHERE key = :k"),
        {"k": repo.BANK_TRANSFER_KEY},
    )
    with pytest.raises(PlatformSettingMissing) as exc:
        await repo.get_bank_transfer(db_session)
    assert exc.value.error_code == "PLATFORM_SETTING_MISSING"
    with pytest.raises(PlatformSettingMissing):
        await repo.get_bank_transfer_row(db_session, for_update=True)


async def test_reading_follows_the_database_not_a_constant(
    db_session: AsyncSession,
) -> None:
    """A → B โดยไม่แก้โค้ด (AC-7 ครึ่งชั้น repository) · ค่าคงที่แทนการอ่าน DB ต้องแดงที่นี่"""
    first = _value()
    second = normalize_bank_transfer(**typed(account_no="1" * 10))
    await _set_raw(db_session, first.to_stored())
    assert await repo.get_bank_transfer(db_session) == first
    await _set_raw(db_session, second.to_stored())
    assert await repo.get_bank_transfer(db_session) == second != first


async def test_row_repr_never_contains_the_stored_value(
    db_session: AsyncSession,
) -> None:
    await _set_raw(db_session, _value().to_stored())
    row = await repo.get_bank_transfer_row(db_session)
    for rendered in (repr(row), str(row)):
        assert FAKE_A_ACCOUNT_NO not in rendered
        assert FAKE_A_ACCOUNT_NAME not in rendered
        assert FAKE_A_BANK_NAME not in rendered


# --------------------------------------------------------------------------
# ล็อกแถว (ใช้เฉพาะเส้นเขียน)
# --------------------------------------------------------------------------


def _spy_statements(session: AsyncSession) -> tuple[list[str], object, object]:
    statements: list[str] = []
    conn = session.bind.sync_connection

    def _spy(_conn, _cur, statement, *_a):
        normalized = " ".join(statement.upper().split())
        if "PLATFORM_SETTINGS" in normalized:  # ข้าม SAVEPOINT ของ fixture
            statements.append(normalized)

    event.listen(conn, "before_cursor_execute", _spy)
    return statements, conn, _spy


async def test_only_the_writer_path_takes_the_row_lock(
    db_session: AsyncSession,
) -> None:
    statements, conn, spy = _spy_statements(db_session)
    try:
        await repo.get_bank_transfer_row(db_session)
        plain = list(statements)
        statements.clear()
        await repo.get_bank_transfer_row(db_session, for_update=True)
        locked = list(statements)
        statements.clear()
        await repo.get_bank_transfer(db_session)
        reader = list(statements)
    finally:
        event.remove(conn, "before_cursor_execute", spy)
    assert len(plain) == 1 and not plain[0].endswith("FOR UPDATE")
    assert len(locked) == 1 and locked[0].endswith("FOR UPDATE")
    assert "PLATFORM_SETTINGS" in locked[0]
    assert len(reader) == 1 and "FOR UPDATE" not in reader[0]  # เส้นอ่านผู้ซื้อไม่ล็อก


# --------------------------------------------------------------------------
# ตัวเขียน
# --------------------------------------------------------------------------


async def test_the_writer_sets_value_and_updated_by_and_nothing_else(
    db_session: AsyncSession,
) -> None:
    actor = await _a_user(db_session)
    before = (
        await db_session.execute(
            text(
                "SELECT key, description, created_at FROM platform_settings WHERE key = :k"
            ),
            {"k": repo.BANK_TRANSFER_KEY},
        )
    ).one()
    others_before = (
        await db_session.execute(
            text(
                "SELECT key, value, updated_by FROM platform_settings WHERE key <> :k ORDER BY key"
            ),
            {"k": repo.BANK_TRANSFER_KEY},
        )
    ).all()

    await repo.set_bank_transfer_raw(
        db_session, _value().to_stored(), updated_by=actor.id
    )

    after = (
        await db_session.execute(
            text(
                "SELECT key, value, description, created_at, updated_by FROM platform_settings WHERE key = :k"
            ),
            {"k": repo.BANK_TRANSFER_KEY},
        )
    ).one()
    assert after.value == _value().to_stored()
    assert after.updated_by == actor.id  # ข้าม updated_by ไม่ได้ (AC-4)
    assert (after.key, after.description, after.created_at) == tuple(before)
    others_after = (
        await db_session.execute(
            text(
                "SELECT key, value, updated_by FROM platform_settings WHERE key <> :k ORDER BY key"
            ),
            {"k": repo.BANK_TRANSFER_KEY},
        )
    ).all()
    assert others_after == others_before  # ไม่แตะคีย์อื่น (A11-D6)


async def test_the_writer_refuses_when_the_row_is_missing(
    db_session: AsyncSession,
) -> None:
    actor = await _a_user(db_session)
    await db_session.execute(
        text("DELETE FROM platform_settings WHERE key = :k"),
        {"k": repo.BANK_TRANSFER_KEY},
    )
    with pytest.raises(PlatformSettingMissing):
        await repo.set_bank_transfer_raw(db_session, "", updated_by=actor.id)


# --------------------------------------------------------------------------
# migration: up → down → up บนฐานทดสอบ (ในทรานแซกชันของเทส · rollback ท้ายเทส)
# --------------------------------------------------------------------------


def _load_migration():
    spec = importlib.util.spec_from_file_location(
        "inf46_migration_under_test", MIGRATION
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


async def _run_migration(session: AsyncSession, name: str) -> None:
    module = _load_migration()
    connection = await session.connection()

    def _run(sync_connection) -> None:
        context = MigrationContext.configure(sync_connection)
        with Operations.context(context):
            getattr(module, name)()

    await connection.run_sync(_run)


async def _keys(session: AsyncSession) -> dict[str, str]:
    rows = (
        await session.execute(
            text(
                "SELECT key, value FROM platform_settings "
                "WHERE key IN ('bank_transfer', 'platform_promptpay_id')"
            )
        )
    ).all()
    return {r.key: r.value for r in rows}


async def test_migration_is_linear_and_chains_from_the_previous_head() -> None:
    module = _load_migration()
    assert module.revision == "6cdc6e4b373d"
    assert module.down_revision == "07b34457489c"


async def test_migration_down_then_up_round_trips_with_empty_values_only(
    db_session: AsyncSession,
) -> None:
    assert await _keys(db_session) == {"bank_transfer": ""}

    await _run_migration(db_session, "downgrade")
    assert await _keys(db_session) == {"platform_promptpay_id": ""}

    await _run_migration(db_session, "upgrade")
    assert await _keys(db_session) == {"bank_transfer": ""}


async def test_upgrade_drops_the_old_key_without_carrying_or_printing_its_value(
    db_session: AsyncSession, capsys
) -> None:
    await _run_migration(db_session, "downgrade")
    stale = "ค่าเดิมที่ตั้งไว้ผิดที่"
    await db_session.execute(
        text(
            "UPDATE platform_settings SET value = :v WHERE key = 'platform_promptpay_id'"
        ),
        {"v": stale},
    )

    await _run_migration(db_session, "upgrade")

    assert await _keys(db_session) == {"bank_transfer": ""}  # ไม่ยกค่าข้าม
    captured = capsys.readouterr()
    assert "NOTICE" in captured.out  # แจ้งว่ามี
    assert stale not in captured.out + captured.err  # แต่ไม่พิมพ์ค่า


async def test_downgrade_loses_the_configured_value_by_design(
    db_session: AsyncSession,
) -> None:
    await _set_raw(db_session, _value().to_stored())
    await _run_migration(db_session, "downgrade")
    assert await _keys(db_session) == {"platform_promptpay_id": ""}
