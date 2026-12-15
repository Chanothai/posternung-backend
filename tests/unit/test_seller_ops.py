"""`scripts/sellers/seller_ops.py repoint-house` — INF-47 AC-1..AC-6 (ADR-0015 A6)

เรียก `dispatch(session, ...)` ตรง ๆ (ทรงเดียวกับ `test_order_ops.py`) — AC-7 อยู่ที่
`tests/integration/test_house_repoint_buyer_is_seller.py`

🔴 `dispatch()` เรียก `session.rollback()` เมื่อเขียนล้ม — บน `db_session` (savepoint) มัน
ล้างทั้งทรานแซกชันของเซสชันรวม fixture ที่สร้างก่อนหน้า (ดู docstring `test_order_ops.py`)
⇒ เทสเส้นล้มเหลวต้อง query ใหม่หลัง rollback และเทียบเฉพาะแถว house (ซึ่ง migration
commit ไว้แล้ว) ไม่อ่าน attribute ของ object เดิม · อีเมลทุกตัวเป็น `@example.test`
ชื่อร้านเป็น placeholder — ไม่มีค่าจริงของผู้ขาย
"""

from __future__ import annotations

import argparse
import ast
import json
import re
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path

import pytest
from sqlalchemy import event, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.enums import OAuthProvider
from app.models.poster import Poster
from app.models.seller import (
    HOUSE_SELLER_ID,
    HOUSE_USER_ID,
    SellerProfile,
)
from app.models.user import OAuthIdentity, User
from scripts import _audit
from scripts import _production_gate as gate
from scripts.sellers import seller_ops
from scripts.seed._shared import PrecheckError
from tests.unit.test_order_service import _a_listing, _a_seller
from tests.unit.test_production_gate import (
    _make_admin,
    _setup_audit_dir,
    _setup_backup_ref,
    _setup_image_tag,
    _setup_totp,
)

NOW = datetime(2026, 12, 15, 10, 0, tzinfo=timezone.utc)
SHOP = "ร้านทดสอบ INF47"
SHOP_2 = "ร้านทดสอบ INF47 สอง"
TARGET_LABEL = "localhost/poster_nung_test  [--target dev]"

AUDIT_KEYS = {
    "phase", "lane", "command", "target", "seller_id", "user_id_before",
    "user_id_after", "display_name_before", "display_name_after", "actor_user_id",
    "ran_at", "hostname", "plan_hash", "backup_ref", "image_tag",
}  # fmt: skip


async def _an_actor(session: AsyncSession) -> User:
    user = User(email=f"actor-{uuid.uuid4().hex[:8]}@example.test", is_verified=True)
    user.is_admin = True
    session.add(user)
    await session.flush()
    return user


async def _a_target(
    session: AsyncSession,
    *,
    providers: tuple[OAuthProvider, ...] = (OAuthProvider.google,),
    is_admin: bool = False,
    is_verified: bool = True,
) -> User:
    user = User(
        email=f"target-{uuid.uuid4().hex[:8]}@example.test",
        is_verified=is_verified,
        is_admin=is_admin,
    )
    session.add(user)
    await session.flush()
    for provider in providers:
        session.add(
            OAuthIdentity(
                user_id=user.id,
                provider=provider,
                provider_user_id=f"{provider.value}-{user.id}",
                email=user.email,
            )
        )
    await session.flush()
    return user


def _args(
    *,
    actor: User | str,
    target_user: User | str,
    display_name: str = SHOP,
    target: str = "dev",
    commit: bool = False,
    audit_log: Path | None = None,
    plan_hash: str | None = None,
    backup_ref: str | None = None,
) -> argparse.Namespace:
    return argparse.Namespace(
        command="repoint-house",
        user_email=target_user if isinstance(target_user, str) else target_user.email,
        display_name=display_name,
        actor=actor if isinstance(actor, str) else actor.email,
        target=target,
        commit=commit,
        audit_log=str(audit_log) if audit_log is not None else None,
        plan_hash=plan_hash,
        backup_ref=backup_ref,
        allow_overwrite=[],
    )


async def _house_row(session: AsyncSession) -> dict:
    """แถวสดจาก DB (Core select — ไม่ผ่าน identity map ที่ค้างค่าเก่าได้)"""
    row = (
        (
            await session.execute(
                select(SellerProfile.__table__).where(
                    SellerProfile.id == HOUSE_SELLER_ID
                )
            )
        )
        .mappings()
        .one()
    )
    return dict(row)


def _lines(path: Path) -> list[dict]:
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines()]


async def _run(session, args) -> int:
    return await seller_ops.dispatch(session, args, TARGET_LABEL, now=NOW)


# --------------------------------------------------------------------------
# AC-1 — lane "seller"
# --------------------------------------------------------------------------


async def test_seller_lane_passes_gate_door_zero_and_fails_at_actor_check(
    db_session: AsyncSession,
) -> None:
    """ผ่านด่าน 0 (ไม่ใช่ข้อความ "ยังไม่เปิด") แล้วล้มที่ ① — ไม่มี actor ในฐานข้อมูล"""
    with pytest.raises(PrecheckError) as exc:
        await gate.production_gate(
            db_session,
            argparse.Namespace(actor="nobody@example.test", commit=False),
            lane="seller",
            plans_digest="",
            now=NOW,
        )
    assert "ยังไม่เปิดสำหรับ --target production" not in str(exc.value)


@pytest.mark.parametrize("lane", ["order_ops", "reference"])
async def test_lanes_outside_the_closed_set_are_still_rejected_at_door_zero(
    db_session: AsyncSession, lane: str
) -> None:
    with pytest.raises(PrecheckError, match="ยังไม่เปิดสำหรับ --target production"):
        await gate.production_gate(
            db_session,
            argparse.Namespace(actor="x"),
            lane=lane,
            plans_digest="",
            now=NOW,
        )


# --------------------------------------------------------------------------
# AC-2 — gate / dry-run / parser / closed-world
# --------------------------------------------------------------------------


def test_helpers_are_imported_not_redeclared() -> None:
    from scripts.seed import manual_entry

    assert seller_ops.append_audit_line is _audit.append_audit_line
    assert seller_ops.TARGETS is manual_entry.TARGETS
    assert seller_ops.assert_target is manual_entry.assert_target
    assert seller_ops.plan_digest is gate.plan_digest


async def test_dry_run_writes_nothing_to_db_or_audit(
    db_session: AsyncSession, tmp_path: Path, capsys
) -> None:
    actor, target = await _an_actor(db_session), await _a_target(db_session)
    before = await _house_row(db_session)
    audit = tmp_path / "audit.jsonl"

    rc = await _run(db_session, _args(actor=actor, target_user=target, audit_log=audit))

    assert rc == 0
    assert await _house_row(db_session) == before
    assert not audit.exists()
    out = capsys.readouterr().out
    assert "DRY-RUN" in out and str(target.id) in out


async def test_non_admin_actor_is_rejected(
    db_session: AsyncSession, tmp_path: Path, capsys
) -> None:
    """ทุก argument ถูกต้องหมด (audit-log จริง · target ผ่านทุกเงื่อนไข) — มีแค่ด่าน actor
    ที่ล้มได้ · ข้อความต้องเป็นของด่าน actor ไม่ใช่ของด่าน --audit-log"""
    not_admin, target = await _a_target(db_session), await _a_target(db_session)
    before = await _house_row(db_session)
    audit = tmp_path / "a.jsonl"

    rc = await _run(
        db_session,
        _args(actor=not_admin, target_user=target, commit=True, audit_log=audit),
    )

    err = capsys.readouterr().err
    assert rc == 1
    assert "ปฏิเสธ" in err and "--audit-log" not in err
    assert not audit.exists()
    assert await _house_row(db_session) == before


async def test_unknown_actor_is_rejected(
    db_session: AsyncSession, tmp_path: Path, capsys
) -> None:
    target = await _a_target(db_session)
    before = await _house_row(db_session)
    audit = tmp_path / "a.jsonl"

    rc = await _run(
        db_session,
        _args(
            actor="ghost@example.test", target_user=target, commit=True, audit_log=audit
        ),
    )

    err = capsys.readouterr().err
    assert rc == 1
    assert "ไม่พบบัญชีตามอีเมลที่ระบุใน --actor" in err and "ghost" not in err
    assert not audit.exists()
    assert await _house_row(db_session) == before


def test_commit_without_audit_log_is_a_parser_error(monkeypatch) -> None:
    monkeypatch.setattr(
        sys,
        "argv",
        ["seller_ops", "repoint-house", "--user-email", "a@example.test",
         "--display-name", SHOP, "--actor", "b@example.test", "--commit"],
    )  # fmt: skip
    with pytest.raises(SystemExit) as exc:
        seller_ops.main()
    assert exc.value.code == 2


def test_display_name_has_no_default_and_is_required() -> None:
    with pytest.raises(SystemExit):
        seller_ops.build_parser().parse_args(
            [
                "repoint-house",
                "--user-email",
                "a@example.test",
                "--actor",
                "b@example.test",
            ]
        )


def test_no_real_email_or_platform_name_default_anywhere_in_the_lane_files() -> None:
    """closed-world: ทุก "@" ในโค้ด/README ของ lane ต้องเป็นโดเมน placeholder ของเทส/ตัวอย่าง
    และชื่อแพลตฟอร์มห้ามเป็นค่า default ของ --display-name"""
    root = Path(seller_ops.__file__).parent
    for path in (*root.glob("*.py"), root / "README.md"):
        text_ = path.read_text(encoding="utf-8")
        for m in re.finditer(r"[\w.+-]+@[\w-]+\.[\w.]+", text_):
            assert m.group(0).endswith("@example.test"), (path.name, m.group(0))
    tree = ast.parse(Path(seller_ops.__file__).read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "add_argument"
            and node.args
            and isinstance(node.args[0], ast.Constant)
            and node.args[0].value == "--display-name"
        ):
            assert "default" not in {k.arg for k in node.keywords}
    assert "Poster Nung" not in Path(seller_ops.__file__).read_text(encoding="utf-8")


# --- production: gate เรียกจริง ① – ⑧ ----------------------------------------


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
    return admin, audit_dir / "seller.jsonl", backup_ref


async def test_production_dry_run_runs_the_whole_gate_and_prints_a_plan_hash(
    db_session, monkeypatch, tmp_path, capsys
) -> None:
    admin, audit, _ = await _production_env(db_session, monkeypatch, tmp_path)
    target = await _a_target(db_session)
    before = await _house_row(db_session)

    rc = await _run(
        db_session,
        _args(actor=admin, target_user=target, target="production", audit_log=audit),
    )

    assert rc == 0
    assert re.search(r"plan-hash : [0-9a-f]{64}", capsys.readouterr().out)
    assert await _house_row(db_session) == before
    assert not audit.exists()


async def test_production_wrong_totp_is_rejected_and_nothing_about_the_target_is_printed(
    db_session, monkeypatch, tmp_path, capsys
) -> None:
    """ตัดสินใจ: อ่าน state เงียบ ๆ ก่อน gate แต่ **ไม่พิมพ์/ไม่ตอบอะไรเกี่ยวกับ target**
    จนกว่าจะผ่าน TOTP — อีเมลที่ไม่มีอยู่ต้องไม่ต่างจากอีเมลที่มีอยู่ก่อนยืนยันตัวตน"""
    admin, audit, _ = await _production_env(db_session, monkeypatch, tmp_path)
    monkeypatch.setattr(gate.getpass, "getpass", lambda prompt="": "000000")

    with pytest.raises(PrecheckError):
        await _run(
            db_session,
            _args(
                actor=admin,
                target_user="ghost@example.test",
                target="production",
                audit_log=audit,
            ),
        )
    captured = capsys.readouterr()
    assert "ไม่พบบัญชี" not in captured.out + captured.err


async def test_production_commit_needs_the_matching_plan_hash_then_writes_with_full_audit(
    db_session, monkeypatch, tmp_path, capsys
) -> None:
    admin, audit, backup_ref = await _production_env(db_session, monkeypatch, tmp_path)
    target = await _a_target(db_session)
    before = await _house_row(db_session)

    common = dict(
        actor=admin, target_user=target, target="production",
        audit_log=audit, backup_ref=str(backup_ref),
    )  # fmt: skip
    with pytest.raises(PrecheckError, match="plan-hash"):
        await _run(db_session, _args(commit=True, plan_hash="wrong", **common))
    assert await _house_row(db_session) == before
    assert not audit.exists()

    # รอบ dry-run จริงเพื่อเอา plan-hash ที่พิมพ์ออกมา (replay TOTP ต้องรีเซ็ตไฟล์)
    (audit.parent / "totp-last.json").unlink(missing_ok=True)
    assert await _run(db_session, _args(**common)) == 0
    digest = re.search(r"plan-hash : ([0-9a-f]{64})", capsys.readouterr().out).group(1)

    (audit.parent / "totp-last.json").unlink(missing_ok=True)
    rc = await _run(db_session, _args(commit=True, plan_hash=digest, **common))
    assert rc == 0
    after = await _house_row(db_session)
    assert after["user_id"] == target.id
    records = _lines(audit)
    assert [r["phase"] for r in records] == ["intent", "committed"]
    assert records[-1]["image_tag"] == "c" * 40
    assert records[-1]["backup_ref"] == str(backup_ref)
    assert records[-1]["plan_hash"] == digest
    assert records[-1]["actor_user_id"] == str(admin.id)


# --------------------------------------------------------------------------
# AC-3 — เงื่อนไข user เป้าหมาย
# --------------------------------------------------------------------------


async def _make_bad_target(session: AsyncSession, case: str) -> User:
    if case == "admin":
        return await _a_target(session, is_admin=True)
    if case == "unverified":
        return await _a_target(session, is_verified=False)
    if case == "no_google":
        return await _a_target(session, providers=(OAuthProvider.password,))
    if case == "owns_other_profile":
        other = await _a_seller(session)
        return await session.get(User, other.user_id)
    if case == "house_user":
        return await session.get(User, HOUSE_USER_ID)
    raise AssertionError(case)


@pytest.mark.parametrize(
    "case,needle",
    [
        ("admin", "เป็นแอดมิน"),
        ("unverified", "is_verified"),
        ("no_google", "google"),
        ("owns_other_profile", "uq_seller_profiles_user_id"),
        ("house_user", "HOUSE_USER_ID"),
    ],
)
async def test_each_bad_target_is_rejected_for_its_own_reason_without_any_write(
    db_session: AsyncSession, tmp_path: Path, capsys, case: str, needle: str
) -> None:
    actor = await _an_actor(db_session)
    bad = await _make_bad_target(db_session, case)
    # HOUSE_USER_ID ต้องมีอีเมลสังเคราะห์ (migration c2b8d4e0f135) — ถ้าหาย เคส AC-3
    # ข้อนี้ต้องแดง ไม่ใช่ถูกข้ามเงียบ ๆ
    assert bad.email is not None
    before = await _house_row(db_session)
    audit = tmp_path / "a.jsonl"

    rc = await _run(
        db_session, _args(actor=actor, target_user=bad, commit=True, audit_log=audit)
    )

    err = capsys.readouterr().err
    assert rc == 1
    assert needle in err
    assert "@" not in err  # AC-6 · ไม่มีอีเมลใน stderr
    assert await _house_row(db_session) == before
    assert not audit.exists()


async def test_unknown_target_email_is_rejected_without_echoing_it(
    db_session: AsyncSession, capsys
) -> None:
    actor = await _an_actor(db_session)
    before = await _house_row(db_session)
    rc = await _run(
        db_session,
        _args(actor=actor, target_user="ghost-seller@example.test", commit=True),
    )
    err = capsys.readouterr().err
    assert (
        rc == 1 and "ไม่พบบัญชี" in err and "ghost-seller" not in err and "@" not in err
    )
    assert await _house_row(db_session) == before


async def test_every_violation_is_reported_in_one_run(
    db_session: AsyncSession, capsys
) -> None:
    actor = await _an_actor(db_session)
    bad = await _a_target(
        db_session,
        providers=(OAuthProvider.password,),
        is_admin=True,
        is_verified=False,
    )
    assert await _run(db_session, _args(actor=actor, target_user=bad)) == 1
    err = capsys.readouterr().err
    assert err.count("🔴 ปฏิเสธ") == 3


async def test_google_plus_another_provider_is_accepted_google_only_is_not_required(
    db_session: AsyncSession, tmp_path: Path
) -> None:
    """A6-D7 — "มี google" ไม่ใช่ "google เท่านั้น" (ต่างจากด่านแอดมิน)"""
    actor = await _an_actor(db_session)
    target = await _a_target(
        db_session, providers=(OAuthProvider.google, OAuthProvider.password)
    )
    rc = await _run(
        db_session,
        _args(
            actor=actor, target_user=target, commit=True, audit_log=tmp_path / "a.jsonl"
        ),
    )
    assert rc == 0
    assert (await _house_row(db_session))["user_id"] == target.id


async def test_non_house_row_is_rejected(db_session: AsyncSession, capsys) -> None:
    actor, target = await _an_actor(db_session), await _a_target(db_session)
    await db_session.execute(
        text("UPDATE seller_profiles SET is_house_account = false WHERE id = :i"),
        {"i": HOUSE_SELLER_ID},
    )
    assert await _run(db_session, _args(actor=actor, target_user=target)) == 1
    assert "is_house_account" in capsys.readouterr().err


async def test_missing_house_row_is_rejected(
    db_session: AsyncSession, capsys, monkeypatch
) -> None:
    """แถว HOUSE_SELLER_ID หาย — ตัวแปรของ _problems ข้อแรก (ไม่ใช่ is_house_account)"""
    actor, target = await _an_actor(db_session), await _a_target(db_session)
    real_load = seller_ops._load_state

    async def _no_house(session, email):
        state = await real_load(session, email)
        state["house"] = None
        return state

    monkeypatch.setattr(seller_ops, "_load_state", _no_house)
    rc = await _run(db_session, _args(actor=actor, target_user=target))
    err = capsys.readouterr().err
    assert rc == 1 and "ไม่พบแถว HOUSE_SELLER_ID" in err


# --------------------------------------------------------------------------
# AC-4 — เขียนสองคอลัมน์ในทรานแซกชันเดียว ไม่แตะอย่างอื่น
# --------------------------------------------------------------------------


async def test_commit_changes_exactly_user_id_and_display_name(
    db_session: AsyncSession, tmp_path: Path
) -> None:
    actor, target = await _an_actor(db_session), await _a_target(db_session)
    house_row = await db_session.get(SellerProfile, HOUSE_SELLER_ID)
    poster = await _a_listing(db_session, house_row)
    before = await _house_row(db_session)

    rc = await _run(
        db_session,
        _args(
            actor=actor, target_user=target, commit=True, audit_log=tmp_path / "a.jsonl"
        ),
    )

    after = await _house_row(db_session)
    assert rc == 0
    changed = {k for k in before if before[k] != after[k]} - {"updated_at"}
    assert changed == {"user_id", "display_name"}
    assert after["user_id"] == target.id and after["display_name"] == SHOP
    assert after["is_house_account"] is True and after["id"] == HOUSE_SELLER_ID
    seller_of_poster = await db_session.scalar(
        select(Poster.seller_id).where(Poster.id == poster.id)
    )
    assert seller_of_poster == HOUSE_SELLER_ID


async def test_the_write_is_one_update_statement_and_one_commit(
    db_session: AsyncSession, tmp_path: Path, monkeypatch
) -> None:
    """ตัวฆ่า mutation "commit คั่นระหว่างสองคอลัมน์" — ต้องเป็น UPDATE เดียวที่มีทั้งสองคอลัมน์"""
    actor, target = await _an_actor(db_session), await _a_target(db_session)
    statements: list[str] = []
    conn = db_session.bind.sync_connection

    def _spy(_conn, _cur, statement, *_a):
        if statement.lstrip().upper().startswith("UPDATE SELLER_PROFILES"):
            statements.append(statement)

    event.listen(conn, "before_cursor_execute", _spy)
    commits: list[int] = []
    real_commit = db_session.commit

    async def _count_commit():
        commits.append(1)
        await real_commit()

    monkeypatch.setattr(db_session, "commit", _count_commit)
    try:
        rc = await _run(
            db_session,
            _args(
                actor=actor,
                target_user=target,
                commit=True,
                audit_log=tmp_path / "a.jsonl",
            ),
        )
    finally:
        event.remove(conn, "before_cursor_execute", _spy)

    assert rc == 0
    assert len(statements) == 1
    assert "user_id" in statements[0] and "display_name" in statements[0]
    assert len(commits) == 1


@pytest.mark.parametrize("bad", ["", "   ", "\t\n", "x" * 81, "ก" * 81])
async def test_bad_display_name_is_rejected_and_nothing_is_written(
    db_session: AsyncSession, bad: str, capsys
) -> None:
    actor, target = await _an_actor(db_session), await _a_target(db_session)
    before = await _house_row(db_session)
    rc = await _run(
        db_session, _args(actor=actor, target_user=target, display_name=bad)
    )
    assert rc == 1
    assert await _house_row(db_session) == before


async def test_display_name_of_exactly_80_is_accepted_and_is_stripped(
    db_session: AsyncSession, tmp_path: Path
) -> None:
    actor, target = await _an_actor(db_session), await _a_target(db_session)
    name = "ก" * 80
    rc = await _run(
        db_session,
        _args(actor=actor, target_user=target, display_name=f"  {name}  ",
              commit=True, audit_log=tmp_path / "a.jsonl"),
    )  # fmt: skip
    assert rc == 0
    assert (await _house_row(db_session))["display_name"] == name


async def test_a_real_unique_violation_is_a_message_not_a_traceback(
    db_session: AsyncSession, tmp_path: Path, capsys, monkeypatch
) -> None:
    """ข้าม precheck (จำลองแข่งกับคนอื่น) แล้วให้ DB ชน `uq_seller_profiles_user_id` จริง"""
    actor = await _an_actor(db_session)
    owner_of_other = await _make_bad_target(db_session, "owns_other_profile")
    monkeypatch.setattr(seller_ops, "_problems", lambda state: [])
    audit = tmp_path / "a.jsonl"
    before = await _house_row(db_session)

    rc = await _run(
        db_session,
        _args(actor=actor, target_user=owner_of_other, commit=True, audit_log=audit),
    )

    err = capsys.readouterr().err
    assert rc == 1
    assert "Traceback" not in err and "@" not in err and "ชนข้อจำกัด" in err
    records = _lines(audit)
    assert [r["phase"] for r in records] == ["intent", "failed"]
    assert records[-1]["error"] == "IntegrityError"
    assert await _house_row(db_session) == before


# --------------------------------------------------------------------------
# AC-5 — idempotent
# --------------------------------------------------------------------------


async def test_rerun_with_same_values_is_a_noop_with_no_new_audit_line(
    db_session: AsyncSession, tmp_path: Path, capsys
) -> None:
    actor, target = await _an_actor(db_session), await _a_target(db_session)
    audit = tmp_path / "a.jsonl"
    kw = dict(actor=actor, target_user=target, commit=True, audit_log=audit)
    assert await _run(db_session, _args(**kw)) == 0
    assert len(_lines(audit)) == 2
    capsys.readouterr()

    assert await _run(db_session, _args(**kw)) == 0

    assert "ไม่มีอะไรเปลี่ยน" in capsys.readouterr().out
    assert len(_lines(audit)) == 2


async def test_changing_only_the_name_or_only_the_user_writes_again(
    db_session: AsyncSession, tmp_path: Path
) -> None:
    actor = await _an_actor(db_session)
    first, second = await _a_target(db_session), await _a_target(db_session)
    audit = tmp_path / "a.jsonl"
    base = dict(actor=actor, commit=True, audit_log=audit)
    assert await _run(db_session, _args(target_user=first, **base)) == 0
    assert (
        await _run(db_session, _args(target_user=first, display_name=SHOP_2, **base))
        == 0
    )
    row = await _house_row(db_session)
    assert (row["user_id"], row["display_name"]) == (first.id, SHOP_2)
    assert (
        await _run(db_session, _args(target_user=second, display_name=SHOP_2, **base))
        == 0
    )
    row = await _house_row(db_session)
    assert (row["user_id"], row["display_name"]) == (second.id, SHOP_2)
    assert len(_lines(audit)) == 6


# --------------------------------------------------------------------------
# AC-6 — audit
# --------------------------------------------------------------------------


async def test_audit_record_has_exactly_the_agreed_keys_and_no_email(
    db_session: AsyncSession, tmp_path: Path, capsys
) -> None:
    actor, target = await _an_actor(db_session), await _a_target(db_session)
    before = await _house_row(db_session)
    audit = tmp_path / "a.jsonl"
    assert (
        await _run(
            db_session,
            _args(actor=actor, target_user=target, commit=True, audit_log=audit),
        )
        == 0
    )
    records = _lines(audit)
    assert [r["phase"] for r in records] == ["intent", "committed"]
    for r in records:
        assert set(r) == AUDIT_KEYS
        assert r["seller_id"] == str(HOUSE_SELLER_ID)
        assert r["user_id_before"] == str(before["user_id"])
        assert r["user_id_after"] == str(target.id)
        assert r["actor_user_id"] == str(actor.id)
        assert r["display_name_after"] == SHOP
        assert r["lane"] == "seller" and r["command"] == "repoint-house"
        # INF-47 critic รอบ 2 M-3 — ล็อกค่า ไม่ใช่แค่ว่ามีคีย์
        assert r["display_name_before"] == before["display_name"]
        assert r["ran_at"] == NOW.isoformat()
        assert r["target"] == "dev"
    assert "@" not in audit.read_text(encoding="utf-8")
    captured = capsys.readouterr()
    assert "@" not in captured.out + captured.err
    assert target.email not in audit.read_text(encoding="utf-8")


async def test_unwritable_audit_means_no_db_write(
    db_session: AsyncSession, tmp_path: Path, capsys
) -> None:
    """ADR-0031 D6-b — ตัวฆ่า mutation สลับลำดับ (เขียน DB ก่อน intent)"""
    actor, target = await _an_actor(db_session), await _a_target(db_session)
    before = await _house_row(db_session)
    audit_is_a_dir = tmp_path / "dir"
    audit_is_a_dir.mkdir()

    rc = await _run(
        db_session,
        _args(actor=actor, target_user=target, commit=True, audit_log=audit_is_a_dir),
    )

    assert rc == 1
    assert "ไม่แตะ DB" in capsys.readouterr().err
    assert await _house_row(db_session) == before


async def test_order_of_events_is_intent_then_db_commit_then_committed(
    db_session: AsyncSession, tmp_path: Path, monkeypatch
) -> None:
    actor, target = await _an_actor(db_session), await _a_target(db_session)
    events: list[str] = []
    real_append = seller_ops.append_audit_line
    real_commit = db_session.commit

    def _append(path, record):
        events.append(record["phase"])
        real_append(path, record)

    async def _commit():
        events.append("db-commit")
        await real_commit()

    monkeypatch.setattr(seller_ops, "append_audit_line", _append)
    monkeypatch.setattr(db_session, "commit", _commit)
    rc = await _run(
        db_session,
        _args(
            actor=actor, target_user=target, commit=True, audit_log=tmp_path / "a.jsonl"
        ),
    )
    assert rc == 0
    assert events == ["intent", "db-commit", "committed"]


async def test_failed_commit_is_audited_as_failed_without_message_or_email(
    db_session: AsyncSession, tmp_path: Path, monkeypatch, capsys
) -> None:
    actor, target = await _an_actor(db_session), await _a_target(db_session)
    before = await _house_row(db_session)
    audit = tmp_path / "a.jsonl"

    async def _boom():
        raise RuntimeError(f"secret detail {target.email}")

    monkeypatch.setattr(db_session, "commit", _boom)
    rc = await _run(
        db_session, _args(actor=actor, target_user=target, commit=True, audit_log=audit)
    )
    assert rc == 1
    records = _lines(audit)
    assert [r["phase"] for r in records] == ["intent", "failed"]
    assert records[-1]["error"] == "RuntimeError"
    assert set(records[-1]) == AUDIT_KEYS | {"error"}
    assert "secret detail" not in audit.read_text(encoding="utf-8")
    captured = capsys.readouterr()
    assert "@" not in captured.out + captured.err
    assert await _house_row(db_session) == before


async def test_row_changed_between_dry_run_and_commit_is_refused(
    db_session: AsyncSession, tmp_path: Path, monkeypatch, capsys
) -> None:
    """re-check ใต้ FOR UPDATE — จำลองแถวเปลี่ยนหลังอ่านแผน"""
    actor, target = await _an_actor(db_session), await _a_target(db_session)
    other = await _a_target(db_session)
    real_load = seller_ops._load_state

    async def _stale(session, email):
        state = await real_load(session, email)
        await session.execute(
            text("UPDATE seller_profiles SET user_id = :u WHERE id = :i"),
            {"u": other.id, "i": HOUSE_SELLER_ID},
        )
        return state

    monkeypatch.setattr(seller_ops, "_load_state", _stale)
    rc = await _run(
        db_session,
        _args(
            actor=actor, target_user=target, commit=True, audit_log=tmp_path / "a.jsonl"
        ),
    )
    assert rc == 1
    assert "เปลี่ยนไประหว่างรอบนี้" in capsys.readouterr().err


async def test_committed_audit_failure_after_db_write_tells_operator_not_to_rerun(
    db_session: AsyncSession, tmp_path: Path, monkeypatch, capsys
) -> None:
    """DB commit แล้วแต่เขียน 'committed' ไม่ได้ — exit 1 · แถวถูกเขียนจริง · มี intent ·
    ไม่มี committed · ข้อความบอกว่าห้ามรันซ้ำ (ตัวฆ่า mutant `return 0`)"""
    actor, target = await _an_actor(db_session), await _a_target(db_session)
    audit = tmp_path / "a.jsonl"
    real_append = seller_ops.append_audit_line

    def _append(path, record):
        if record["phase"] == "committed":
            raise _audit.AuditWriteFailed("disk full")
        real_append(path, record)

    monkeypatch.setattr(seller_ops, "append_audit_line", _append)
    rc = await _run(
        db_session,
        _args(actor=actor, target_user=target, commit=True, audit_log=audit),
    )

    err = capsys.readouterr().err
    assert rc == 1
    assert "เขียน DB สำเร็จแล้ว" in err and "ห้ามรันซ้ำ" in err and "@" not in err
    # BL-186 L-1 — ข้อความที่คนเห็นตอนเกิดเหตุต้องชี้ไปขั้นตอนที่มีอยู่จริง
    assert "scripts/sellers/README.md" in err
    readme = (
        Path(seller_ops.__file__).with_name("README.md").read_text(encoding="utf-8")
    )
    assert '### ถ้าขึ้น "เขียน DB สำเร็จแล้ว' in readme
    assert [r["phase"] for r in _lines(audit)] == ["intent"]
    row = await _house_row(db_session)
    assert (row["user_id"], row["display_name"]) == (target.id, SHOP)


# --------------------------------------------------------------------------
# H-2 — plan-hash (ด่าน ④) ผูกกับแผนจริงทุกส่วน
# --------------------------------------------------------------------------


async def _dry_hash(session, capsys, **kw) -> str:
    capsys.readouterr()
    assert await _run(session, _args(**kw)) == 0
    m = re.search(r"plan-hash : ([0-9a-f]{64})", capsys.readouterr().out)
    assert m
    return m.group(1)


async def test_plan_hash_changes_with_each_part_of_the_plan(
    db_session: AsyncSession, capsys
) -> None:
    """ตัวฆ่า digest คงที่ / ไม่มี target id / ไม่มี display_name / ไม่มี user_id_before /
    ไม่มี display_name_before — แต่ละมิติต้องเปลี่ยน hash โดยที่มิติอื่นคงที่"""
    actor = await _an_actor(db_session)
    target, other = await _a_target(db_session), await _a_target(db_session)

    base = await _dry_hash(db_session, capsys, actor=actor, target_user=target)
    assert base == await _dry_hash(db_session, capsys, actor=actor, target_user=target)

    other_target = await _dry_hash(db_session, capsys, actor=actor, target_user=other)
    other_name = await _dry_hash(
        db_session, capsys, actor=actor, target_user=target, display_name=SHOP_2
    )

    await db_session.execute(
        text("UPDATE seller_profiles SET display_name = :n WHERE id = :i"),
        {"n": "ชื่อเดิมอื่น", "i": HOUSE_SELLER_ID},
    )
    other_name_before = await _dry_hash(
        db_session, capsys, actor=actor, target_user=target
    )
    await db_session.execute(
        text("UPDATE seller_profiles SET user_id = :u WHERE id = :i"),
        {"u": other.id, "i": HOUSE_SELLER_ID},
    )
    other_user_before = await _dry_hash(
        db_session, capsys, actor=actor, target_user=target
    )

    hashes = [base, other_target, other_name, other_name_before, other_user_before]
    assert len(set(hashes)) == len(hashes)


@pytest.mark.parametrize("change", ["target", "name", "house_state", "name_before"])
async def test_production_commit_with_another_plans_hash_is_rejected(
    db_session, monkeypatch, tmp_path, capsys, change: str
) -> None:
    admin, audit, backup_ref = await _production_env(db_session, monkeypatch, tmp_path)
    target, other = await _a_target(db_session), await _a_target(db_session)
    common = dict(
        actor=admin, target_user=target, target="production",
        audit_log=audit, backup_ref=str(backup_ref),
    )  # fmt: skip
    totp_state = audit.parent / "totp-last.json"

    capsys.readouterr()
    assert await _run(db_session, _args(**common)) == 0
    hash_a = re.search(r"plan-hash : ([0-9a-f]{64})", capsys.readouterr().out).group(1)

    if change == "target":
        common["target_user"] = other
    elif change == "name":
        common["display_name"] = SHOP_2
    elif change == "name_before":
        # BL-186 (ง) — ชื่อเดิมของแถว house เปลี่ยนระหว่าง dry-run กับ commit
        await db_session.execute(
            text("UPDATE seller_profiles SET display_name = :n WHERE id = :i"),
            {"n": "ชื่อเดิมอื่น", "i": HOUSE_SELLER_ID},
        )
    else:
        await db_session.execute(
            text("UPDATE seller_profiles SET user_id = :u WHERE id = :i"),
            {"u": other.id, "i": HOUSE_SELLER_ID},
        )
    before = await _house_row(db_session)

    totp_state.unlink(missing_ok=True)
    with pytest.raises(PrecheckError, match="plan-hash"):
        await _run(db_session, _args(commit=True, plan_hash=hash_a, **common))
    assert await _house_row(db_session) == before
    assert not audit.exists()


async def test_house_row_is_locked_before_it_is_updated(
    db_session: AsyncSession, tmp_path: Path
) -> None:
    """M-1 — พิสูจน์ได้แค่ว่า SELECT ... FOR UPDATE อยู่ก่อน UPDATE บนแถวเดียวกัน ·
    ไม่ได้พิสูจน์พฤติกรรมสองคอนเนกชันจริง (ดู known_gap ของงานนี้)"""
    actor, target = await _an_actor(db_session), await _a_target(db_session)
    statements: list[str] = []
    conn = db_session.bind.sync_connection

    def _spy(_conn, _cur, statement, *_a):
        up = " ".join(statement.upper().split())
        if "SELLER_PROFILES" in up and (
            up.startswith("UPDATE") or up.endswith("FOR UPDATE")
        ):
            statements.append("UPDATE" if up.startswith("UPDATE") else "LOCK")

    event.listen(conn, "before_cursor_execute", _spy)
    try:
        rc = await _run(
            db_session,
            _args(
                actor=actor,
                target_user=target,
                commit=True,
                audit_log=tmp_path / "a.jsonl",
            ),
        )
    finally:
        event.remove(conn, "before_cursor_execute", _spy)
    assert rc == 0
    assert statements == ["LOCK", "UPDATE"]
