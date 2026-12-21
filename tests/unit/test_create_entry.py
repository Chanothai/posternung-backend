"""`scripts/seed/create_entry.py` — เส้นที่ 9 (ADR-0015 A8-D2/D5/D6/D7 · INF-52 slice B)"""

from __future__ import annotations

import argparse
import ast
import csv
import hashlib
import json
import re
import sys
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.size_format import derive_size_format
from app.models.enums import PosterCondition, PosterStatus
from app.models.poster import Poster
from app.models.seller import HOUSE_SELLER_ID
from scripts import _audit
from scripts.seed import create_entry as mod
from scripts.seed._shared import PrecheckError
from tests.unit.test_production_gate import (
    _make_admin,
    _setup_audit_dir,
    _setup_backup_ref,
    _setup_image_tag,
    _setup_totp,
)
from tests.unit.test_split_entry import _SessionCtx

NOW = datetime(2026, 12, 21, 10, 0, tzinfo=UTC)
REVIEWED_AT = datetime(2026, 12, 21, 9, 0, tzinfo=UTC)
LABEL = "localhost/poster_nung_test  [--target dev]"
SRC = Path(mod.__file__)


def _raw(**over: str) -> dict[str, str]:
    row = {
        "title": "Titanic (ดีไซน์ที่สอง INF52)",
        "price": "1500",
        "condition_grade": "very_good",
        "width_in": "27",
        "height_in": "40",
    }
    row.update(over)
    return row


def _write_sheet(path: Path, rows: list[dict[str, str]], columns=None) -> Path:
    cols = list(columns or mod.CREATE_SHEET_COLUMNS)
    with path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=cols)
        writer.writeheader()
        writer.writerows(rows)
    return path


# --------------------------------------------------------------------------
# allowlist ปิด (A8 OD-4)
# --------------------------------------------------------------------------


def test_the_sheet_columns_are_the_closed_allowlist_of_five() -> None:
    assert mod.CREATE_SHEET_COLUMNS == (
        "title",
        "price",
        "condition_grade",
        "width_in",
        "height_in",
    )


@pytest.mark.parametrize(
    "extra", ["id", "seller_id", "status", "is_unique", "size_format"]
)
def test_a_sheet_with_a_column_outside_the_allowlist_is_refused(
    extra: str, tmp_path: Path
) -> None:
    path = _write_sheet(
        tmp_path / "c.csv",
        [{**_raw(), extra: "x"}],
        columns=(*mod.CREATE_SHEET_COLUMNS, extra),
    )
    with pytest.raises(PrecheckError, match=extra):
        mod.parse_rows(_read_raw(path))


def _read_raw(path: Path) -> list[dict[str, str]]:
    with path.open(newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


# --------------------------------------------------------------------------
# parse_rows
# --------------------------------------------------------------------------


def test_a_valid_row_parses_and_a_blank_row_is_counted_not_parsed() -> None:
    rows, blank = mod.parse_rows(
        [
            _raw(),
            {k: "" for k in mod.CREATE_SHEET_COLUMNS},
            _raw(width_in="", height_in=""),
        ]
    )
    assert blank == 1
    assert [r.title for r in rows] == [_raw()["title"], _raw()["title"]]
    assert rows[0].price == Decimal("1500")
    assert rows[0].condition_grade is PosterCondition.very_good
    assert rows[0].width_in == Decimal("27")
    assert rows[1].width_in is None and rows[1].height_in is None
    assert rows[0].lineno == 2 and rows[1].lineno == 4


@pytest.mark.parametrize(
    "over, needle",
    [
        ({"title": ""}, "title ว่าง"),
        ({"price": ""}, "price ว่าง"),
        ({"condition_grade": ""}, "condition_grade ว่าง"),
        ({"price": "abc"}, "price"),
        ({"price": "-5"}, "price"),
        ({"condition_grade": "VERY_GOOD"}, "condition_grade"),
        ({"condition_grade": "pristine"}, "condition_grade"),
        ({"width_in": "", "height_in": "40"}, "คู่กัน"),
        ({"width_in": "27", "height_in": ""}, "คู่กัน"),
        ({"width_in": "0", "height_in": "40"}, "width_in"),
        ({"width_in": "100", "height_in": "40"}, "width_in"),
        ({"title": "x" * 256}, "255"),
    ],
)
def test_each_invalid_row_is_refused_for_its_own_reason(over, needle) -> None:
    with pytest.raises(PrecheckError, match=needle):
        mod.parse_rows([_raw(**over)])


def test_a_title_of_exactly_255_characters_is_accepted() -> None:
    (row,), _ = mod.parse_rows([_raw(title="x" * 255)])
    assert len(row.title) == 255


def test_one_bad_row_refuses_the_whole_file_and_reports_every_error() -> None:
    with pytest.raises(PrecheckError) as exc:
        mod.parse_rows([_raw(), _raw(price="abc"), _raw(condition_grade="zzz")])
    text = str(exc.value)
    assert "บรรทัด 3" in text and "บรรทัด 4" in text
    assert "บรรทัด 2" not in text


def test_a_sheet_that_belongs_to_another_lane_is_named() -> None:
    with pytest.raises(PrecheckError, match="เส้นที่ 6"):
        mod.assert_own_sheet(Path("/x/split-entry.csv"))
    mod.assert_own_sheet(mod.DEFAULT_CREATE_CSV)


# --------------------------------------------------------------------------
# plan + digest
# --------------------------------------------------------------------------


def test_size_format_comes_only_from_derive_size_format() -> None:
    (row,), _ = mod.parse_rows([_raw()])
    (plan,) = mod.plan_creates([row], {})
    assert plan.size_format == derive_size_format(row.width_in, row.height_in)
    (row2,), _ = mod.parse_rows([_raw(width_in="", height_in="")])
    assert mod.plan_creates([row2], {})[0].size_format is None


def test_existing_title_matches_ignore_case_and_outer_whitespace() -> None:
    (row,), _ = mod.parse_rows([_raw(title="  TITANIC  ")])
    (plan,) = mod.plan_creates([row], {"titanic": 2})
    assert plan.existing_title_matches == 2
    assert mod.plan_creates([row], {})[0].existing_title_matches == 0


def test_the_digest_input_changes_with_any_written_value_and_with_db_state() -> None:
    def digest(**over) -> str:
        rows, _ = mod.parse_rows([_raw(**over)])
        return mod._plan_digest_input(mod.plan_creates(rows, {}))

    base = digest()
    assert base == digest()
    for over in (
        {"title": "other"},
        {"price": "1501"},
        {"condition_grade": "near_mint"},
        {"width_in": "28"},
        {"height_in": "41"},
    ):
        assert digest(**over) != base, over
    rows, _ = mod.parse_rows([_raw()])
    assert (
        mod._plan_digest_input(
            mod.plan_creates(rows, {"titanic (ดีไซน์ที่สอง inf52)": 1})
        )
        != base
    )


# --------------------------------------------------------------------------
# replay guard (A8-D7)
# --------------------------------------------------------------------------


def _record(**over) -> dict:
    rec = {
        "phase": "committed",
        "lane": "create",
        "target": "production",
        "file_sha256": "a" * 64,
        "ran_at": "2026-12-21T10:00:00+00:00",
    }
    rec.update(over)
    return rec


def test_a_committed_record_with_the_same_hash_blocks_a_replay() -> None:
    with pytest.raises(PrecheckError, match="ถูก --commit ไปแล้ว"):
        mod.assert_not_already_committed(
            [_record()], target="production", file_sha256="a" * 64
        )


@pytest.mark.parametrize(
    "over",
    [
        {"phase": "intent"},
        {"phase": "failed"},
        {"lane": "split"},
        {"target": "sit"},
        {"file_sha256": "b" * 64},
    ],
)
def test_a_record_that_is_not_the_same_committed_create_on_this_target_does_not_block(
    over,
) -> None:
    mod.assert_not_already_committed(
        [_record(**over)], target="production", file_sha256="a" * 64
    )


# --------------------------------------------------------------------------
# closed-world บนซอร์ส (AST)
# --------------------------------------------------------------------------


def _tree() -> ast.Module:
    return ast.parse(SRC.read_text(encoding="utf-8"))


def test_the_source_never_names_the_columns_this_lane_must_not_write() -> None:
    """ADR-0025 D5 / ADR-0027 — status · is_unique · verified_at · published_at ไม่โผล่เป็นชื่อ
    attribute, keyword, ตัวแปร หรือ string constant ใด ๆ ในโค้ด (docstring ข้าม)"""
    forbidden = {"status", "is_unique", "verified_at", "published_at", "needs_review"}
    tree = _tree()
    docstrings = {
        id(n.body[0].value)
        for n in ast.walk(tree)
        if isinstance(
            n, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
        )
        and n.body
        and isinstance(n.body[0], ast.Expr)
        and isinstance(n.body[0].value, ast.Constant)
    }
    seen: set[str] = set()
    for n in ast.walk(tree):
        if isinstance(n, ast.Attribute):
            seen.add(n.attr)
        elif isinstance(n, ast.Name):
            seen.add(n.id)
        elif isinstance(n, ast.keyword) and n.arg:
            seen.add(n.arg)
        elif isinstance(n, ast.Constant) and isinstance(n.value, str):
            if id(n) not in docstrings:
                seen.add(n.value)
    assert forbidden & seen == set()


def test_the_poster_constructor_receives_exactly_the_intended_kwargs() -> None:
    calls = [
        n
        for n in ast.walk(_tree())
        if isinstance(n, ast.Call)
        and isinstance(n.func, ast.Name)
        and n.func.id == "Poster"
    ]
    assert len(calls) == 1
    assert {k.arg for k in calls[0].keywords} == {
        "id",
        "title",
        "price",
        "condition_grade",
        "width_in",
        "height_in",
        "size_format",
        "seller_id",
        "approved_at",
        "approved_by",
    }


def test_the_lane_writes_no_primitive_other_than_one_insert() -> None:
    attrs = {n.attr for n in ast.walk(_tree()) if isinstance(n, ast.Attribute)}
    assert {"update", "delete", "merge", "bulk_insert_mappings"} & attrs == set()
    imports = {
        a.name
        for n in ast.walk(_tree())
        if isinstance(n, ast.ImportFrom)
        for a in n.names
    }
    assert {"update", "delete", "insert"} & imports == set()
    assert "PosterSplit" not in imports and "PosterImage" not in imports


def test_the_house_seller_is_hardcoded_not_a_sheet_column() -> None:
    assert "seller_id" not in mod.CREATE_SHEET_COLUMNS
    assert "HOUSE_SELLER_ID" in SRC.read_text(encoding="utf-8")


# --------------------------------------------------------------------------
# run() บน DB จริง
# --------------------------------------------------------------------------


def _ns(tmp_path: Path, rows: list[dict[str, str]], **over) -> argparse.Namespace:
    sheet = _write_sheet(tmp_path / "create-entry.csv", rows)
    base = dict(
        file=sheet,
        commit=False,
        target="dev",
        actor=None,
        reviewed_at=REVIEWED_AT,
        plan_hash=None,
        audit_log=None,
        backup_ref=None,
        allow_overwrite=[],
    )
    base.update(over)
    return argparse.Namespace(**base)


def _patch_session(monkeypatch, session) -> None:
    import app.core.database as db_module

    monkeypatch.setattr(db_module, "async_session_maker", lambda: _SessionCtx(session))


async def _count(session) -> int:
    return await session.scalar(select(func.count()).select_from(Poster))


async def test_dry_run_writes_nothing_and_reports_title_matches(
    db_session: AsyncSession, monkeypatch, tmp_path, capsys
) -> None:
    _patch_session(monkeypatch, db_session)
    db_session.add(
        Poster(
            seller_id=HOUSE_SELLER_ID,
            approved_at=REVIEWED_AT,
            title="TITANIC INF52 EXISTING",
            price=Decimal("10"),
            condition_grade=PosterCondition.good,
        )
    )
    await db_session.flush()
    before = await _count(db_session)

    rc = await mod.run(
        _ns(tmp_path, [_raw(title="titanic inf52 existing "), _raw()]), LABEL, now=NOW
    )

    out = capsys.readouterr().out
    assert rc == 0
    assert await _count(db_session) == before
    assert "มีแถวเดิมใน DB ที่ title ตรงกัน 1 แถว" in out
    assert "DRY-RUN" in out
    assert "จะสร้าง 2 แถว" in out


async def test_commit_inserts_rows_with_the_fixed_house_seller_and_server_defaults(
    db_session: AsyncSession, monkeypatch, tmp_path, capsys
) -> None:
    _patch_session(monkeypatch, db_session)
    rows = [_raw(), _raw(title="อีกใบ INF52", width_in="", height_in="")]

    rc = await mod.run(_ns(tmp_path, rows, commit=True), LABEL, now=NOW)
    out = capsys.readouterr().out

    assert rc == 0
    created = (
        (
            await db_session.execute(
                select(Poster)
                .where(Poster.title.like("%INF52%"))
                .order_by(Poster.title)
            )
        )
        .scalars()
        .all()
    )
    assert len(created) == 2
    for poster in created:
        assert poster.seller_id == HOUSE_SELLER_ID
        assert poster.approved_at == REVIEWED_AT
        assert poster.approved_by is None  # dev ไม่มี actor
        assert (
            poster.status is PosterStatus.available
        )  # server_default — ไม่ได้เขียนเอง
        assert poster.is_unique is True  # server_default ของคอลัมน์ (ไม่ได้เขียนเอง)
        assert poster.verified_at is None
        assert poster.published_at is None
        assert str(poster.id) in out
    by_title = {p.title: p for p in created}
    sized = by_title["Titanic (ดีไซน์ที่สอง INF52)"]
    assert sized.width_in == Decimal("27.00")
    assert sized.size_format == derive_size_format(Decimal("27"), Decimal("40"))
    unsized = by_title["อีกใบ INF52"]
    assert unsized.width_in is None and unsized.size_format is None


async def test_two_commits_of_the_same_rows_get_distinct_uuid4_ids(
    db_session: AsyncSession, monkeypatch, tmp_path
) -> None:
    _patch_session(monkeypatch, db_session)
    ns = _ns(tmp_path, [_raw(), _raw()], commit=True)
    assert await mod.run(ns, LABEL, now=NOW) == 0
    ids = (
        (
            await db_session.execute(
                select(Poster.id).where(Poster.title.like("%INF52%"))
            )
        )
        .scalars()
        .all()
    )
    assert len(ids) == len(set(ids)) == 2
    assert all(i.version == 4 for i in ids)


async def test_an_empty_sheet_does_nothing(
    db_session: AsyncSession, monkeypatch, tmp_path, capsys
) -> None:
    _patch_session(monkeypatch, db_session)
    before = await _count(db_session)
    assert await mod.run(_ns(tmp_path, [], commit=True), LABEL, now=NOW) == 0
    assert await _count(db_session) == before


async def test_a_primary_key_collision_at_commit_returns_one_and_records_failed(
    db_session: AsyncSession, monkeypatch, tmp_path, capsys
) -> None:
    """IntegrityError → 1 + rollback + บรรทัด failed (ไม่ใช่ traceback / 500) — บังคับให้
    uuid4 คืนค่าเดียวกันสองแถวเพื่อชน PK ของ DB จริง"""
    import uuid as uuid_mod

    _patch_session(monkeypatch, db_session)
    fixed = uuid_mod.UUID("12345678-1234-4234-8234-123456789abc")
    monkeypatch.setattr(mod.uuid, "uuid4", lambda: fixed)
    audit = tmp_path / "dev-audit.jsonl"
    ns = _ns(tmp_path, [_raw(), _raw()], commit=True, audit_log=str(audit))

    rc = await mod.run(ns, LABEL, now=NOW)

    assert rc == 1
    assert "IntegrityError" in capsys.readouterr().err
    assert [r["phase"] for r in _audit.read_audit_lines(audit)] == ["intent", "failed"]
    assert await db_session.get(Poster, fixed) is None


# --------------------------------------------------------------------------
# production — ด่าน 8 ข้อจริง + audit + replay guard
# --------------------------------------------------------------------------


async def _prod_env(session, monkeypatch, tmp_path):
    admin = await _make_admin(session)
    _setup_totp(monkeypatch, tmp_path, at=NOW, verify_at=NOW)
    audit_dir = _setup_audit_dir(monkeypatch, tmp_path)
    backup_dir = tmp_path / "backups"
    backup_dir.mkdir(exist_ok=True)
    monkeypatch.setenv("OPS_BACKUP_DIR", str(backup_dir))
    backup_ref = _setup_backup_ref(tmp_path, mtime=NOW)
    _setup_image_tag(monkeypatch, tmp_path, sha="e" * 40)
    monkeypatch.setattr("builtins.input", lambda prompt="": "production")
    _patch_session(monkeypatch, session)
    return admin, audit_dir / "create.jsonl", backup_ref


def _fresh(audit: Path) -> None:
    (audit.parent / "totp-last.json").unlink(missing_ok=True)


def _prod(tmp_path, audit, backup_ref, **over):
    rows = over.pop("rows", [_raw()])
    return _ns(
        tmp_path,
        rows,
        target="production",
        actor="owner@example.test",
        audit_log=str(audit),
        backup_ref=str(backup_ref),
        **over,
    )


async def _hash(audit, args, capsys) -> str:
    _fresh(audit)
    capsys.readouterr()
    assert await mod.run(args, LABEL, now=NOW) == 0
    m = re.search(r"plan-hash[^\n]*: ([0-9a-f]{64})", capsys.readouterr().out)
    assert m
    return m.group(1)


async def test_production_commit_with_the_right_hash_writes_audit_with_ids_and_actor(
    db_session: AsyncSession, monkeypatch, tmp_path, capsys
) -> None:
    admin, audit, backup_ref = await _prod_env(db_session, monkeypatch, tmp_path)
    digest = await _hash(audit, _prod(tmp_path, audit, backup_ref), capsys)
    assert not audit.exists()

    _fresh(audit)
    args = _prod(tmp_path, audit, backup_ref, commit=True, plan_hash=digest)
    assert await mod.run(args, LABEL, now=NOW) == 0
    out = capsys.readouterr().out

    poster = (
        (await db_session.execute(select(Poster).where(Poster.title.like("%INF52%"))))
        .scalars()
        .one()
    )
    assert poster.approved_by == admin.id
    assert poster.approved_at == REVIEWED_AT
    assert poster.seller_id == HOUSE_SELLER_ID
    assert str(poster.id) in out
    records = [json.loads(x) for x in audit.read_text(encoding="utf-8").splitlines()]
    assert [r["phase"] for r in records] == ["intent", "committed"]
    assert records[-1]["lane"] == "create"
    assert records[-1]["created_poster_ids"] == [str(poster.id)]
    assert (
        records[-1]["file_sha256"] == hashlib.sha256(args.file.read_bytes()).hexdigest()
    )
    assert records[-1]["actor_user_id"] == str(admin.id)
    assert "created_poster_ids" not in records[0]


async def test_production_replay_guard_fires_even_with_a_matching_plan_hash(
    db_session: AsyncSession, monkeypatch, tmp_path, capsys
) -> None:
    """guard ต้องเป็นด่านของตัวเอง ไม่ได้อาศัย plan-hash ที่เปลี่ยนไปเองโดยบังเอิญ —
    ปลอม record committed ของไฟล์นี้ลง audit แล้วรัน dry-run: ต้องถูกปฏิเสธทั้งที่ hash ถูกต้อง
    """
    admin, audit, backup_ref = await _prod_env(db_session, monkeypatch, tmp_path)
    args = _prod(tmp_path, audit, backup_ref)
    digest = await _hash(audit, args, capsys)
    sha = hashlib.sha256(args.file.read_bytes()).hexdigest()
    audit.write_text(
        json.dumps(
            {
                "phase": "committed",
                "lane": "create",
                "target": "production",
                "file_sha256": sha,
            }
        )
        + "\n",
        encoding="utf-8",
    )
    before = await _count(db_session)

    _fresh(audit)
    commit = _prod(tmp_path, audit, backup_ref, commit=True, plan_hash=digest)
    with pytest.raises(PrecheckError, match="ถูก --commit ไปแล้ว"):
        await mod.run(commit, LABEL, now=NOW)
    assert await _count(db_session) == before


async def test_a_sit_rehearsal_record_does_not_block_production(
    db_session: AsyncSession, monkeypatch, tmp_path, capsys
) -> None:
    admin, audit, backup_ref = await _prod_env(db_session, monkeypatch, tmp_path)
    args = _prod(tmp_path, audit, backup_ref)
    digest = await _hash(audit, args, capsys)
    sha = hashlib.sha256(args.file.read_bytes()).hexdigest()
    audit.write_text(
        json.dumps(
            {
                "phase": "committed",
                "lane": "create",
                "target": "sit",
                "file_sha256": sha,
            }
        )
        + "\n",
        encoding="utf-8",
    )
    _fresh(audit)
    commit = _prod(tmp_path, audit, backup_ref, commit=True, plan_hash=digest)
    assert await mod.run(commit, LABEL, now=NOW) == 0


async def test_production_commit_with_a_wrong_hash_writes_nothing(
    db_session: AsyncSession, monkeypatch, tmp_path
) -> None:
    admin, audit, backup_ref = await _prod_env(db_session, monkeypatch, tmp_path)
    before = await _count(db_session)
    _fresh(audit)
    args = _prod(tmp_path, audit, backup_ref, commit=True, plan_hash="f" * 64)
    with pytest.raises(PrecheckError, match="plan-hash"):
        await mod.run(args, LABEL, now=NOW)
    assert await _count(db_session) == before
    assert not audit.exists()


async def test_an_unreadable_audit_log_refuses_instead_of_skipping_the_guard(
    db_session: AsyncSession, monkeypatch, tmp_path, capsys
) -> None:
    _patch_session(monkeypatch, db_session)
    bad = tmp_path / "bad.jsonl"
    bad.write_text("not json\n", encoding="utf-8")
    before = await _count(db_session)
    ns = _ns(tmp_path, [_raw()], commit=True, audit_log=str(bad))
    with pytest.raises(PrecheckError, match="อ่าน --audit-log ไม่ได้"):
        await mod.run(ns, LABEL, now=NOW)
    assert await _count(db_session) == before


# --------------------------------------------------------------------------
# main() — จุดต่อ
# --------------------------------------------------------------------------


def test_main_requires_actor_on_production(monkeypatch, capsys) -> None:
    monkeypatch.setattr(sys, "argv", ["create_entry.py", "--target", "production"])
    with pytest.raises(SystemExit) as exc:
        mod.main()
    assert exc.value.code == 2
    assert "--actor" in capsys.readouterr().err


def test_main_commit_requires_reviewed_at_and_refuses_a_future_one(
    monkeypatch, capsys
) -> None:
    monkeypatch.setattr(sys, "argv", ["create_entry.py", "--commit"])
    with pytest.raises(SystemExit) as exc:
        mod.main()
    assert exc.value.code == 2
    monkeypatch.setattr(
        sys,
        "argv",
        ["create_entry.py", "--commit", "--reviewed-at", "3000-01-01T00:00:00+07:00"],
    )
    with pytest.raises(SystemExit) as exc2:
        mod.main()
    assert exc2.value.code == 2
    assert re.search(r"อนาคต\s+\d", capsys.readouterr().err)


def test_main_declares_no_reviewed_by_flag() -> None:
    flags = {
        n.args[0].value
        for n in ast.walk(_tree())
        if isinstance(n, ast.Call)
        and isinstance(n.func, ast.Attribute)
        and n.func.attr == "add_argument"
        and n.args
        and isinstance(n.args[0], ast.Constant)
    }
    assert "--reviewed-by" not in flags
    assert {"--commit", "--file", "--target", "--reviewed-at", "--actor"} <= flags


# --------------------------------------------------------------------------
# INF-52 รอบ 2 — M-3 · M-4 · L-1
# --------------------------------------------------------------------------

from app.models.enums import OAuthProvider  # noqa: E402
from app.models.user import OAuthIdentity, User  # noqa: E402
from scripts import _production_gate as gate  # noqa: E402


async def test_m3_a_dry_run_with_a_wrong_totp_is_refused_before_any_plan_hash(
    db_session: AsyncSession, monkeypatch, tmp_path, capsys
) -> None:
    admin, audit, backup_ref = await _prod_env(db_session, monkeypatch, tmp_path)
    monkeypatch.setattr(gate.getpass, "getpass", lambda prompt="": "000000")
    capsys.readouterr()

    with pytest.raises(PrecheckError):
        await mod.run(_prod(tmp_path, audit, backup_ref), LABEL, now=NOW)

    assert not re.search(r"[0-9a-f]{64}", capsys.readouterr().out)


async def test_m3_a_dry_run_by_a_non_admin_actor_is_refused_before_any_plan_hash(
    db_session: AsyncSession, monkeypatch, tmp_path, capsys
) -> None:
    admin, audit, backup_ref = await _prod_env(db_session, monkeypatch, tmp_path)
    plain = User(email="plain@example.test", is_verified=True, is_admin=False)
    db_session.add(plain)
    await db_session.flush()
    db_session.add(
        OAuthIdentity(
            user_id=plain.id,
            provider=OAuthProvider.google,
            provider_user_id=f"g-{plain.id}",
            email=plain.email,
        )
    )
    await db_session.flush()
    args = _prod(tmp_path, audit, backup_ref)
    args.actor = plain.email
    capsys.readouterr()

    with pytest.raises(PrecheckError):
        await mod.run(args, LABEL, now=NOW)

    assert not re.search(r"[0-9a-f]{64}", capsys.readouterr().out)


def _fail_audit_on(monkeypatch, phases: set[str]) -> None:
    real = _audit.append_audit_line

    def fake(path, record):
        if record["phase"] in phases:
            raise _audit.AuditWriteFailed("disk full")
        return real(path, record)

    monkeypatch.setattr(_audit, "append_audit_line", fake)


async def _ready(db_session, monkeypatch, tmp_path, capsys):
    admin, audit, backup_ref = await _prod_env(db_session, monkeypatch, tmp_path)
    digest = await _hash(audit, _prod(tmp_path, audit, backup_ref), capsys)
    _fresh(audit)
    args = _prod(tmp_path, audit, backup_ref, commit=True, plan_hash=digest)
    return audit, args


async def test_m4_intent_write_failure_returns_one_and_never_touches_the_db(
    db_session: AsyncSession, monkeypatch, tmp_path, capsys
) -> None:
    audit, args = await _ready(db_session, monkeypatch, tmp_path, capsys)
    before = await _count(db_session)
    _fail_audit_on(monkeypatch, {"intent"})

    assert await mod.run(args, LABEL, now=NOW) == 1

    assert await _count(db_session) == before
    assert not audit.exists()


async def test_m4_committed_write_failure_returns_one_after_the_rows_exist(
    db_session: AsyncSession, monkeypatch, tmp_path, capsys
) -> None:
    audit, args = await _ready(db_session, monkeypatch, tmp_path, capsys)
    before = await _count(db_session)
    _fail_audit_on(monkeypatch, {"committed"})
    capsys.readouterr()

    assert await mod.run(args, LABEL, now=NOW) == 1

    captured = capsys.readouterr()
    assert await _count(db_session) == before + 1
    created_id = (
        await db_session.execute(select(Poster.id).where(Poster.title.like("%INF52%")))
    ).scalar_one()
    assert str(created_id) in captured.out
    assert "ห้ามรันซ้ำ" in captured.err
    assert [r["phase"] for r in _audit.read_audit_lines(audit)] == ["intent"]


def test_l1_an_intent_without_committed_or_failed_is_reported_as_unfinished() -> None:
    sha = "a" * 64
    base = {"lane": "create", "target": "production", "file_sha256": sha}
    intent = {**base, "phase": "intent", "ran_at": "t1"}
    find = lambda recs: mod.find_unfinished_intent(  # noqa: E731
        recs, target="production", file_sha256=sha
    )
    assert find([intent]) == intent
    assert find([intent, {**base, "phase": "failed"}]) is None
    assert find([intent, {**base, "phase": "committed"}]) is None
    # intent ใหม่หลัง failed ถือว่าค้างอีกครั้ง
    again = {**base, "phase": "intent", "ran_at": "t2"}
    assert find([intent, {**base, "phase": "failed"}, again]) == again
    # ไฟล์อื่น / target อื่น / lane อื่น ไม่นับ
    assert find([{**intent, "file_sha256": "b" * 64}]) is None
    assert find([{**intent, "target": "sit"}]) is None
    assert find([{**intent, "lane": "split"}]) is None


async def test_l1_run_prints_the_warning_when_an_intent_is_left_dangling(
    db_session: AsyncSession, monkeypatch, tmp_path, capsys
) -> None:
    admin, audit, backup_ref = await _prod_env(db_session, monkeypatch, tmp_path)
    args = _prod(tmp_path, audit, backup_ref)
    sha = hashlib.sha256(args.file.read_bytes()).hexdigest()
    audit.write_text(
        json.dumps(
            {
                "phase": "intent",
                "lane": "create",
                "target": "production",
                "file_sha256": sha,
                "ran_at": "2026-12-20T00:00:00+00:00",
            }
        )
        + "\n",
        encoding="utf-8",
    )
    _fresh(audit)
    capsys.readouterr()

    assert await mod.run(args, LABEL, now=NOW) == 0

    assert "ไม่มี 'committed'/'failed'" in capsys.readouterr().err
