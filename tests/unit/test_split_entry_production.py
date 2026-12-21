"""`scripts/seed/split_entry.py --target production` — INF-52 slice A (ADR-0015 A8-D1/D3/D4)

เรียก `run()` ตรงบน `db_session` (ทรงเดียวกับ `test_seller_ops.py`) — ด่าน 8 ข้อของจริง
(`production_gate()`) ไม่ถูก mock · env ทั้งหมด (TOTP · audit dir · backup · image tag)
ตั้งผ่าน helper ของ `test_production_gate.py`
"""

from __future__ import annotations

import argparse
import ast
import json
import re
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.enums import PosterCondition, PosterStatus
from app.models.poster import Poster
from app.models.poster_split import PosterSplit
from scripts.seed import split_entry as mod
from scripts.seed._shared import PrecheckError
from tests.support import HOUSE_APPROVED_AT, HOUSE_SELLER_ID
from tests.unit.test_production_gate import (
    _make_admin,
    _setup_audit_dir,
    _setup_backup_ref,
    _setup_image_tag,
    _setup_totp,
)
from tests.unit.test_split_entry import (
    _raw,
    _SessionCtx,
    _write_manual_csv,
    _write_sheet,
)

NOW = datetime(2026, 12, 21, 10, 0, tzinfo=UTC)
REVIEWED_AT = datetime(2026, 12, 21, 9, 0, tzinfo=UTC)
LABEL = "localhost/poster_nung_test  [--target production]"


async def _parent(session: AsyncSession, **over) -> Poster:
    fields = dict(
        seller_id=HOUSE_SELLER_ID,
        approved_at=HOUSE_APPROVED_AT,
        title="The Matrix (INF52)",
        price=Decimal("999.00"),
        condition_grade=PosterCondition.very_fine,
        is_unique=False,
        status=PosterStatus.reserved,
        published_at=datetime(2026, 8, 1, tzinfo=UTC),
        verified_at=datetime(2026, 7, 20, tzinfo=UTC),
        needs_review=False,
    )
    fields.update(over)
    parent = Poster(**fields)
    session.add(parent)
    await session.flush()
    return parent


async def _parent_columns(session: AsyncSession, parent_id) -> tuple:
    """ทุกคอลัมน์ของแถวพ่อ (Core select — ไม่ผ่าน identity map)"""
    row = (
        await session.execute(select(Poster.__table__).where(Poster.id == parent_id))
    ).one()
    return tuple(row)


async def _env(session, monkeypatch, tmp_path):
    admin = await _make_admin(session)
    _setup_totp(monkeypatch, tmp_path, at=NOW, verify_at=NOW)
    audit_dir = _setup_audit_dir(monkeypatch, tmp_path)
    backup_dir = tmp_path / "backups"
    backup_dir.mkdir(exist_ok=True)
    monkeypatch.setenv("OPS_BACKUP_DIR", str(backup_dir))
    backup_ref = _setup_backup_ref(tmp_path, mtime=NOW)
    _setup_image_tag(monkeypatch, tmp_path, sha="d" * 40)
    monkeypatch.setattr("builtins.input", lambda prompt="": "production")
    import app.core.database as db_module

    monkeypatch.setattr(db_module, "async_session_maker", lambda: _SessionCtx(session))
    return admin, audit_dir / "split.jsonl", backup_ref


def _args(tmp_path, parent_id, *, counts_value="5", **over) -> argparse.Namespace:
    sheet = tmp_path / "split-entry.csv"
    counts = tmp_path / "manual-entry.csv"
    _write_sheet(
        sheet,
        [_raw(parent_poster_uuid=str(parent_id), price="1200", piece_no="2")],
    )
    _write_manual_csv(
        counts, [{"poster_uuid": str(parent_id), "count_actual": counts_value}]
    )
    base = dict(
        file=sheet,
        counts=counts,
        commit=False,
        target="production",
        actor="owner@example.test",
        reviewed_by=None,
        reviewed_at=REVIEWED_AT,
        plan_hash=None,
        audit_log=None,
        backup_ref=None,
        allow_overwrite=[],
    )
    base.update(over)
    return argparse.Namespace(**base)


def _fresh_totp(audit: Path) -> None:
    (audit.parent / "totp-last.json").unlink(missing_ok=True)


def _plan_hash(out: str) -> str:
    match = re.search(r"plan-hash[^\n]*: ([0-9a-f]{64})", out)
    assert match, out
    return match.group(1)


async def _dry_run_hash(session, audit, args, capsys) -> str:
    _fresh_totp(audit)
    capsys.readouterr()
    assert await mod.run(args, LABEL, now=NOW) == 0
    return _plan_hash(capsys.readouterr().out)


async def test_production_dry_run_prints_a_plan_hash_and_writes_nothing(
    db_session: AsyncSession, monkeypatch, tmp_path, capsys
) -> None:
    admin, audit, backup_ref = await _env(db_session, monkeypatch, tmp_path)
    parent = await _parent(db_session)
    args = _args(tmp_path, parent.id, audit_log=str(audit))

    digest = await _dry_run_hash(db_session, audit, args, capsys)

    assert len(digest) == 64
    assert not audit.exists()
    assert await db_session.scalar(select(func.count()).select_from(PosterSplit)) == 0


async def test_commit_on_production_needs_the_matching_plan_hash(
    db_session: AsyncSession, monkeypatch, tmp_path, capsys
) -> None:
    admin, audit, backup_ref = await _env(db_session, monkeypatch, tmp_path)
    parent = await _parent(db_session)
    args = _args(
        tmp_path,
        parent.id,
        commit=True,
        plan_hash="0" * 64,
        audit_log=str(audit),
        backup_ref=str(backup_ref),
    )

    _fresh_totp(audit)
    with pytest.raises(PrecheckError, match="plan-hash"):
        await mod.run(args, LABEL, now=NOW)

    assert not audit.exists()
    assert await db_session.scalar(select(func.count()).select_from(PosterSplit)) == 0


async def test_commit_writes_the_child_prints_its_id_and_records_three_beat_audit(
    db_session: AsyncSession, monkeypatch, tmp_path, capsys
) -> None:
    """A8-D3 + A8-D6 — reviewed_by = actor · audit intent → committed · id ลูกพิมพ์ออกจอ
    และอยู่ในบรรทัด committed · แถวพ่อไม่ขยับสักคอลัมน์ (assertion เชิงลบทั้งแถว)"""
    admin, audit, backup_ref = await _env(db_session, monkeypatch, tmp_path)
    parent = await _parent(db_session)
    parent_id = parent.id
    before = await _parent_columns(db_session, parent_id)
    dry = _args(tmp_path, parent_id, audit_log=str(audit))
    digest = await _dry_run_hash(db_session, audit, dry, capsys)

    args = _args(
        tmp_path,
        parent_id,
        commit=True,
        plan_hash=digest,
        audit_log=str(audit),
        backup_ref=str(backup_ref),
    )
    _fresh_totp(audit)
    assert await mod.run(args, LABEL, now=NOW) == 0
    out = capsys.readouterr().out

    split = (await db_session.execute(select(PosterSplit))).scalars().one()
    child = await db_session.get(Poster, split.child_poster_id)
    assert split.reviewed_by == "owner@example.test"
    assert split.parent_poster_id == parent_id
    assert child.id != parent_id
    assert child.title == "The Matrix (INF52)"
    assert str(child.id) in out

    records = [json.loads(x) for x in audit.read_text(encoding="utf-8").splitlines()]
    assert [r["phase"] for r in records] == ["intent", "committed"]
    assert records[-1]["lane"] == "split"
    assert records[-1]["plan_hash"] == digest
    assert records[-1]["actor_user_id"] == str(admin.id)
    assert records[-1]["created_poster_ids"] == [str(child.id)]
    assert "created_poster_ids" not in records[0]
    assert records[-1]["rows_written"] == 1

    # 🔴 negative: พ่อทั้งแถวเหมือนเดิมทุกคอลัมน์ (ไม่ใช่แค่ is_unique/status)
    assert await _parent_columns(db_session, parent_id) == before


async def test_a_parent_already_signed_unique_is_still_skipped_on_production(
    db_session: AsyncSession, monkeypatch, tmp_path, capsys
) -> None:
    """A8 OD-1 → b — ADR-0024 D3 ไม่ถูกแก้: พ่อ is_unique=true ยังถูกข้าม (ชิ้นเพิ่มไปเส้น create)"""
    admin, audit, backup_ref = await _env(db_session, monkeypatch, tmp_path)
    parent = await _parent(db_session, is_unique=True)
    parent_id = parent.id
    before = await _parent_columns(db_session, parent_id)
    dry = _args(tmp_path, parent_id, audit_log=str(audit))
    digest = await _dry_run_hash(db_session, audit, dry, capsys)

    args = _args(
        tmp_path,
        parent_id,
        commit=True,
        plan_hash=digest,
        audit_log=str(audit),
        backup_ref=str(backup_ref),
    )
    _fresh_totp(audit)
    assert await mod.run(args, LABEL, now=NOW) == 0

    assert await db_session.scalar(select(func.count()).select_from(PosterSplit)) == 0
    assert await _parent_columns(db_session, parent_id) == before
    records = [json.loads(x) for x in audit.read_text(encoding="utf-8").splitlines()]
    assert records[-1]["rows_written"] == 0
    assert records[-1]["created_poster_ids"] == []


async def test_the_plan_hash_binds_the_counts_file_bytes_not_just_the_plan(
    db_session: AsyncSession, monkeypatch, tmp_path, capsys
) -> None:
    """A5 — แก้ผลนับของ **พ่ออีกใบที่ไม่อยู่ในใบงาน** (แผนเดิมเป๊ะ · ไฟล์ใบงานเดิมเป๊ะ มีแต่
    ไบต์ของ --counts ที่ต่าง) ต้องทำให้ plan-hash เปลี่ยน — ถ้าเทสแค่เปลี่ยนผลนับของพ่อใน
    ใบงาน hash จะเปลี่ยนเพราะแผนอยู่แล้ว mutation "ไม่ผูก --counts" จึงรอดเงียบ ๆ"""
    admin, audit, backup_ref = await _env(db_session, monkeypatch, tmp_path)
    parent = await _parent(db_session)
    other = await _parent(db_session, title="Another (INF52)")
    args = _args(tmp_path, parent.id, audit_log=str(audit))

    def counts(other_value: str) -> None:
        _write_manual_csv(
            args.counts,
            [
                {"poster_uuid": str(parent.id), "count_actual": "5"},
                {"poster_uuid": str(other.id), "count_actual": other_value},
            ],
        )

    counts("3")
    first = await _dry_run_hash(db_session, audit, args, capsys)
    counts("4")
    second = await _dry_run_hash(db_session, audit, args, capsys)
    counts("3")
    again = await _dry_run_hash(db_session, audit, args, capsys)

    assert first != second
    assert first == again  # ไม่ผูก id ลูก/เวลา — รันซ้ำได้ค่าเดิม


async def test_production_requires_counts_when_rows_are_filled(
    db_session: AsyncSession, monkeypatch, tmp_path, capsys
) -> None:
    admin, audit, backup_ref = await _env(db_session, monkeypatch, tmp_path)
    parent = await _parent(db_session)
    args = _args(tmp_path, parent.id, audit_log=str(audit), counts=None)

    _fresh_totp(audit)
    with pytest.raises(PrecheckError, match="--counts"):
        await mod.run(args, LABEL, now=NOW)


def test_run_never_references_the_default_counts_path() -> None:
    """A8-D4 — `run()` ห้ามอ้าง `DEFAULT_MANUAL_CSV` (ผลนับต้องมาจาก --counts เท่านั้น)"""
    tree = ast.parse(Path(mod.__file__).read_text(encoding="utf-8"))
    (run_fn,) = [
        n
        for n in ast.walk(tree)
        if isinstance(n, ast.AsyncFunctionDef) and n.name == "run"
    ]
    names = {n.id for n in ast.walk(run_fn) if isinstance(n, ast.Name)}
    assert "DEFAULT_MANUAL_CSV" not in names
    assert "UNREACHABLE_NOW" not in names
    keywords = {
        k.arg: k.value
        for n in ast.walk(run_fn)
        if isinstance(n, ast.Call)
        for k in n.keywords
        if k.arg == "plans_digest"
    }
    assert not any(
        isinstance(v, ast.Constant) and v.value == "" for v in keywords.values()
    )


# --------------------------------------------------------------------------
# INF-52 รอบ 2 — M-1 · M-3 · M-4 · L-2 · L-4 · L-5
# --------------------------------------------------------------------------

import dataclasses  # noqa: E402
import sys  # noqa: E402
import uuid  # noqa: E402

from app.models.enums import OAuthProvider  # noqa: E402
from app.models.user import OAuthIdentity, User  # noqa: E402
from scripts import _audit  # noqa: E402
from scripts import _production_gate as gate  # noqa: E402


async def _count_children(session) -> tuple[int, int]:
    posters = await session.scalar(select(func.count()).select_from(Poster))
    splits = await session.scalar(select(func.count()).select_from(PosterSplit))
    return posters, splits


async def test_m1_a_counts_row_whose_poster_is_not_in_posters_refuses_the_whole_file(
    db_session: AsyncSession, monkeypatch, tmp_path, capsys
) -> None:
    """M-1 (provenance) — `--counts` ของ target อื่นมี poster_uuid ที่ไม่อยู่ใน posters ของ
    target นี้ → ปฏิเสธทั้งไฟล์ก่อนเขียนอะไร แม้แถวใบงานเองจะใช้พ่อที่มีจริง (dev ก็ต้องกัน)
    """
    parent = await _parent(db_session)
    import app.core.database as db_module

    monkeypatch.setattr(
        db_module, "async_session_maker", lambda: _SessionCtx(db_session)
    )
    ghost = uuid.UUID("99999999-9999-4999-8999-999999999999")
    args = _args(tmp_path, parent.id, target="dev", commit=True, actor=None)
    args.reviewed_by = "chanothai"
    _write_manual_csv(
        args.counts,
        [
            {"poster_uuid": str(parent.id), "count_actual": "5"},
            {"poster_uuid": str(ghost), "count_actual": "3"},
        ],
    )
    before = await _count_children(db_session)

    with pytest.raises(PrecheckError) as exc:
        await mod.run(args, "x", now=NOW)

    assert str(ghost) in str(exc.value)
    assert await _count_children(db_session) == before


async def _plain_user(session: AsyncSession) -> User:
    user = User(email="plain@example.test", is_verified=True, is_admin=False)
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


async def test_m3_a_dry_run_goes_through_totp_before_any_plan_hash_is_printed(
    db_session: AsyncSession, monkeypatch, tmp_path, capsys
) -> None:
    admin, audit, backup_ref = await _env(db_session, monkeypatch, tmp_path)
    parent = await _parent(db_session)
    monkeypatch.setattr(gate.getpass, "getpass", lambda prompt="": "000000")
    capsys.readouterr()

    with pytest.raises(PrecheckError):
        await mod.run(_args(tmp_path, parent.id, audit_log=str(audit)), LABEL, now=NOW)

    assert not re.search(r"[0-9a-f]{64}", capsys.readouterr().out)


async def test_m3_a_dry_run_by_a_non_admin_actor_is_refused_without_a_plan_hash(
    db_session: AsyncSession, monkeypatch, tmp_path, capsys
) -> None:
    admin, audit, backup_ref = await _env(db_session, monkeypatch, tmp_path)
    parent = await _parent(db_session)
    plain = await _plain_user(db_session)
    capsys.readouterr()

    with pytest.raises(PrecheckError):
        await mod.run(
            _args(tmp_path, parent.id, actor=plain.email, audit_log=str(audit)),
            LABEL,
            now=NOW,
        )

    assert not re.search(r"[0-9a-f]{64}", capsys.readouterr().out)


async def _ready_commit(db_session, monkeypatch, tmp_path, capsys):
    admin, audit, backup_ref = await _env(db_session, monkeypatch, tmp_path)
    parent = await _parent(db_session)
    dry = _args(tmp_path, parent.id, audit_log=str(audit))
    digest = await _dry_run_hash(db_session, audit, dry, capsys)
    args = _args(
        tmp_path,
        parent.id,
        commit=True,
        plan_hash=digest,
        audit_log=str(audit),
        backup_ref=str(backup_ref),
    )
    _fresh_totp(audit)
    return admin, audit, parent, args


def _fail_audit_on(monkeypatch, phases: set[str]) -> list[str]:
    real = _audit.append_audit_line
    seen: list[str] = []

    def fake(path, record):
        seen.append(record["phase"])
        if record["phase"] in phases:
            raise _audit.AuditWriteFailed("disk full")
        return real(path, record)

    monkeypatch.setattr(_audit, "append_audit_line", fake)
    return seen


async def test_m4_intent_write_failure_returns_one_and_never_touches_the_db(
    db_session: AsyncSession, monkeypatch, tmp_path, capsys
) -> None:
    admin, audit, parent, args = await _ready_commit(
        db_session, monkeypatch, tmp_path, capsys
    )
    before = await _count_children(db_session)
    _fail_audit_on(monkeypatch, {"intent"})

    assert await mod.run(args, LABEL, now=NOW) == 1

    assert await _count_children(db_session) == before
    assert not audit.exists()


async def test_m4_integrity_error_rolls_back_writes_the_failed_beat_and_hides_detail(
    db_session: AsyncSession, monkeypatch, tmp_path, capsys
) -> None:
    """child id = id ของพ่อ → PK ชน · L-2: stderr ต้องไม่มีอีเมลแอดมิน/DETAIL"""
    admin, audit, parent, args = await _ready_commit(
        db_session, monkeypatch, tmp_path, capsys
    )
    before = await _count_children(db_session)
    parent_id = parent.id
    monkeypatch.setattr(mod.uuid, "uuid4", lambda: parent_id)
    capsys.readouterr()

    assert await mod.run(args, LABEL, now=NOW) == 1

    err = capsys.readouterr().err
    assert "IntegrityError" in err
    assert "owner@example.test" not in err
    assert "DETAIL" not in err and "Key (" not in err
    # rollback บน db_session (savepoint) ล้างพ่อที่เทสสร้างด้วย — เทียบแค่ poster_splits
    assert (await _count_children(db_session))[1] == before[1]
    phases = [r["phase"] for r in _audit.read_audit_lines(audit)]
    assert phases == ["intent", "failed"]


async def test_m4_committed_write_failure_returns_one_but_the_rows_exist_and_ids_printed(
    db_session: AsyncSession, monkeypatch, tmp_path, capsys
) -> None:
    admin, audit, parent, args = await _ready_commit(
        db_session, monkeypatch, tmp_path, capsys
    )
    before = await _count_children(db_session)
    _fail_audit_on(monkeypatch, {"committed"})
    capsys.readouterr()

    assert await mod.run(args, LABEL, now=NOW) == 1

    captured = capsys.readouterr()
    assert await _count_children(db_session) == (before[0] + 1, before[1] + 1)
    child_id = (
        await db_session.execute(select(PosterSplit.child_poster_id))
    ).scalar_one()
    assert str(child_id) in captured.out
    assert "ห้ามรันซ้ำ" in captured.err


def test_l4_the_digest_binds_the_plan_action() -> None:
    row = mod.SplitRow(
        lineno=2,
        parent_poster_uuid=PARENT_ID_FOR_DIGEST,
        payload=None,
    )
    a = mod.PlannedSplit(
        row=row, action=mod.RowAction.SKIP_NOT_FOUND, parent_title=None
    )
    b = dataclasses.replace(a, action=mod.RowAction.SKIP_NOT_ELIGIBLE)
    assert mod._plan_digest_input([a]) != mod._plan_digest_input([b])
    assert mod._plan_digest_input([a]) == mod._plan_digest_input(
        [dataclasses.replace(a)]
    )


PARENT_ID_FOR_DIGEST = uuid.UUID("11111111-1111-1111-1111-111111111111")


def test_l5_main_rejects_reviewed_by_on_production(monkeypatch, capsys) -> None:
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "split_entry.py",
            "--target",
            "production",
            "--actor",
            "owner@example.test",
            "--reviewed-by",
            "someone",
        ],
    )
    with pytest.raises(SystemExit) as exc:
        mod.main()
    assert exc.value.code == 2
    assert "--reviewed-by" in capsys.readouterr().err
