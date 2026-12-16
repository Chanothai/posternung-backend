"""`scripts/admins/admin_ops.py revoke` — INF-55 AC-1..AC-6 (ADR-0031 A2 · ADR-0015 A7)

เรียก `dispatch(session, ...)` ตรง ๆ (ทรงเดียวกับ `test_seller_ops.py`) — AC-7 อยู่ที่
`tests/integration/test_admin_revoke_takes_effect.py`

🔴 `dispatch()` เรียก `session.rollback()` เมื่อเขียนล้ม — บน `db_session` (savepoint) มันล้าง
ทั้งทรานแซกชันของเซสชันรวม fixture ที่สร้างก่อนหน้า ⇒ เทสเส้นล้มเหลว `commit()` fixture ก่อน
(`_persist`) แล้วจึงเรียก `dispatch()` เพื่อให้ rollback ล้างเฉพาะงานหลังจุดนั้น และอ่านสถานะ
ที่ query ใหม่ได้ · ทุกเทสปฏิเสธต้อง assert ข้อความเฉพาะของด่านที่ทดสอบ โดย argument อื่นถูกหมด
(INF-47 critic: `rc == 1` เฉย ๆ โมฆะ) · อีเมลทุกตัวเป็น `@example.test`
"""

from __future__ import annotations

import argparse
import ast
import json
import re
import socket
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path

import pytest
from sqlalchemy import event, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.enums import OAuthProvider
from app.models.seller import SellerProfile
from app.models.user import OAuthIdentity, User
from scripts import _audit
from scripts import _production_gate as gate
from scripts.admins import admin_ops
from scripts.seed._shared import PrecheckError
from tests.unit.test_production_gate import (
    _make_admin,
    _setup_audit_dir,
    _setup_backup_ref,
    _setup_image_tag,
    _setup_totp,
)

NOW = datetime(2026, 12, 16, 10, 0, tzinfo=timezone.utc)
TARGET_LABEL = "localhost/poster_nung_test  [--target dev]"
G = OAuthProvider.google
P = OAuthProvider.password

MSG_NO_SUBJECT = "ไม่พบบัญชีตามอีเมลที่ระบุใน --user-email"
MSG_SELF = "คือ --actor เอง"
MSG_LAST_GOOGLE = "ไม่เหลือแอดมินที่เข้าได้ทางเดียวคือ google"
MSG_NOOP = "ไม่มีอะไรเปลี่ยน"

AUDIT_KEYS = {
    "phase", "lane", "command", "target", "subject_user_id", "is_admin_before",
    "is_admin_after", "google_only_admins_after", "actor_user_id", "ran_at",
    "hostname", "plan_hash", "backup_ref", "image_tag",
}  # fmt: skip


async def _user(
    session: AsyncSession,
    *,
    admin: bool,
    providers: tuple[OAuthProvider, ...] = (G,),
    label: str = "u",
) -> User:
    user = User(
        email=f"{label}-{uuid.uuid4().hex[:8]}@example.test",
        is_verified=True,
        is_admin=admin,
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


async def _persist(session: AsyncSession) -> None:
    """commit fixture (ปล่อย savepoint) — rollback ของ dispatch จะได้ล้างเฉพาะงานหลังจากนี้"""
    await session.commit()


def _args(
    *,
    actor: User | str,
    subject: User | str,
    target: str = "dev",
    commit: bool = False,
    audit_log: Path | None = None,
    plan_hash: str | None = None,
    backup_ref: str | None = None,
) -> argparse.Namespace:
    return argparse.Namespace(
        command="revoke",
        user_email=subject if isinstance(subject, str) else subject.email,
        actor=actor if isinstance(actor, str) else actor.email,
        target=target,
        commit=commit,
        audit_log=str(audit_log) if audit_log is not None else None,
        plan_hash=plan_hash,
        backup_ref=backup_ref,
        allow_overwrite=[],
    )


async def _run(session, args) -> int:
    return await admin_ops.dispatch(session, args, TARGET_LABEL, now=NOW)


def _lines(path: Path) -> list[dict]:
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines()]


async def _tables(session: AsyncSession) -> dict[str, dict]:
    """สถานะสดจาก DB (Core select — ไม่ผ่าน identity map) ของสามตารางที่ AC-4 พูดถึง"""
    from app.models.user import OAuthIdentity as OI

    out: dict[str, dict] = {}
    for name, model in (
        ("users", User),
        ("oauth_identities", OI),
        ("seller_profiles", SellerProfile),
    ):
        rows = (await session.execute(select(model.__table__))).mappings().all()
        out[name] = {str(r["id"]): dict(r) for r in rows}
    return out


async def _is_admin(session: AsyncSession, user) -> bool:
    """`user` คือ `User` หรือ id ที่จดไว้ก่อน rollback (attribute ของ object หลัง rollback expired)"""
    uid = user.id if isinstance(user, User) else user
    return bool(await session.scalar(select(User.is_admin).where(User.id == uid)))


def _assert_only_is_admin_of(before: dict, after: dict, *subjects: User) -> None:
    ids = {str(s.id) for s in subjects}
    assert after["oauth_identities"] == before["oauth_identities"]
    assert after["seller_profiles"] == before["seller_profiles"]
    assert set(after["users"]) == set(before["users"])
    for uid, row in before["users"].items():
        if uid in ids:
            changed = {k for k in row if row[k] != after["users"][uid][k]}
            assert changed - {"updated_at"} == {"is_admin"}, uid
            assert after["users"][uid]["is_admin"] is False
        else:
            assert after["users"][uid] == row, uid


def _printed_hash(out: str) -> str:
    m = re.search(r"plan-hash : ([0-9a-f]{64})", out)
    assert m, out
    return m.group(1)


# --------------------------------------------------------------------------
# AC-1 — lane "admin"
# --------------------------------------------------------------------------


async def test_admin_lane_passes_gate_door_zero_and_fails_at_actor_check(
    db_session: AsyncSession,
) -> None:
    """ผ่านด่าน 0 (ไม่ใช่ข้อความ "ยังไม่เปิด") แล้วล้มที่ ① — ไม่มี actor ในฐานข้อมูล"""
    with pytest.raises(PrecheckError) as exc:
        await gate.production_gate(
            db_session,
            argparse.Namespace(actor="nobody@example.test", commit=False),
            lane="admin",
            plans_digest="",
            now=NOW,
        )
    assert "ยังไม่เปิดสำหรับ --target production" not in str(exc.value)
    assert "ไม่พบบัญชี" in str(exc.value)


@pytest.mark.parametrize("lane", ["order_ops", "reference", "users"])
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


def test_helpers_are_imported_not_redeclared() -> None:
    from scripts.seed import manual_entry

    assert admin_ops.append_audit_line is _audit.append_audit_line
    assert admin_ops.TARGETS is manual_entry.TARGETS
    assert admin_ops.assert_target is manual_entry.assert_target
    assert admin_ops.plan_digest is gate.plan_digest
    assert admin_ops.LANE == "admin" and admin_ops.LANE in gate.PRODUCTION_LANES


def test_dispatch_calls_production_gate_with_the_lane_constant() -> None:
    """AST — สายไฟของด่านจริง (ถอดการเรียก gate ออก = แดง) · พฤติกรรมของ gate ครอบโดยเทส production ข้างล่าง"""
    tree = ast.parse(Path(admin_ops.__file__).read_text(encoding="utf-8"))
    calls = [
        n
        for n in ast.walk(tree)
        if isinstance(n, ast.Call)
        and isinstance(n.func, ast.Attribute)
        and n.func.attr == "production_gate"
    ]
    assert len(calls) == 1
    lane_kw = {k.arg: k.value for k in calls[0].keywords}["lane"]
    assert isinstance(lane_kw, ast.Name) and lane_kw.id == "LANE"


# --------------------------------------------------------------------------
# AC-2 — gate / dry-run / parser
# --------------------------------------------------------------------------


async def test_dry_run_writes_nothing_to_db_or_audit(
    db_session: AsyncSession, tmp_path: Path, capsys
) -> None:
    actor = await _user(db_session, admin=True, label="actor")
    subject = await _user(db_session, admin=True, label="subj")
    before = await _tables(db_session)
    audit = tmp_path / "audit.jsonl"

    rc = await _run(db_session, _args(actor=actor, subject=subject, audit_log=audit))

    assert rc == 0
    assert await _tables(db_session) == before
    assert not audit.exists()
    out = capsys.readouterr().out
    assert "DRY-RUN" in out and str(subject.id) in out
    assert "@" not in out


async def test_non_admin_actor_is_rejected_by_the_actor_gate(
    db_session: AsyncSession, tmp_path: Path, capsys
) -> None:
    """argument อื่นถูกหมด (subject เป็นแอดมินที่ถอนได้ · มีแอดมิน google-only เหลือ · audit-log จริง)
    — ล้มได้ที่ด่าน actor ด่านเดียว"""
    not_admin = await _user(db_session, admin=False, label="plain")
    subject = await _user(db_session, admin=True, label="subj")
    await _user(db_session, admin=True, label="keeper")
    before = await _tables(db_session)
    audit = tmp_path / "a.jsonl"

    rc = await _run(
        db_session,
        _args(actor=not_admin, subject=subject, commit=True, audit_log=audit),
    )

    err = capsys.readouterr().err
    assert rc == 1
    assert f"user {not_admin.id} ไม่มีสิทธิ์แอดมิน — ปฏิเสธ" in err
    assert MSG_SELF not in err and MSG_LAST_GOOGLE not in err and "@" not in err
    assert not audit.exists()
    assert await _tables(db_session) == before


async def test_unknown_actor_is_rejected_by_the_actor_gate(
    db_session: AsyncSession, tmp_path: Path, capsys
) -> None:
    subject = await _user(db_session, admin=True, label="subj")
    await _user(db_session, admin=True, label="keeper")
    before = await _tables(db_session)
    audit = tmp_path / "a.jsonl"

    rc = await _run(
        db_session,
        _args(
            actor="ghost@example.test", subject=subject, commit=True, audit_log=audit
        ),
    )

    err = capsys.readouterr().err
    assert rc == 1
    assert "ไม่พบบัญชีตามอีเมลที่ระบุใน --actor" in err and "ghost" not in err
    assert MSG_NO_SUBJECT not in err
    assert not audit.exists()
    assert await _tables(db_session) == before


async def test_commit_without_audit_log_is_refused_with_its_own_message(
    db_session: AsyncSession, capsys
) -> None:
    actor = await _user(db_session, admin=True, label="actor")
    subject = await _user(db_session, admin=True, label="subj")
    before = await _tables(db_session)

    rc = await _run(db_session, _args(actor=actor, subject=subject, commit=True))

    assert rc == 1
    assert "--commit ต้องระบุ --audit-log" in capsys.readouterr().err
    assert await _tables(db_session) == before


def test_commit_without_audit_log_is_a_parser_error(monkeypatch) -> None:
    monkeypatch.setattr(
        sys,
        "argv",
        ["admin_ops", "revoke", "--user-email", "a@example.test",
         "--actor", "b@example.test", "--commit"],
    )  # fmt: skip
    with pytest.raises(SystemExit) as exc:
        admin_ops.main()
    assert exc.value.code == 2


def test_user_email_and_actor_are_required() -> None:
    parser = admin_ops.build_parser()
    for argv in (
        ["revoke", "--actor", "b@example.test"],
        ["revoke", "--user-email", "a@example.test"],
    ):
        with pytest.raises(SystemExit) as exc:
            parser.parse_args(argv)
        assert exc.value.code == 2


def test_no_real_email_anywhere_in_the_lane_files() -> None:
    """closed-world: ทุก "@" ในโค้ด/README ของ lane ต้องเป็นโดเมน placeholder (A2-D6)"""
    root = Path(admin_ops.__file__).parent
    paths = (*root.glob("*.py"), root / "README.md")
    assert {p.name for p in paths} >= {"admin_ops.py", "README.md", "__init__.py"}
    for path in paths:
        for m in re.finditer(r"[\w.+-]+@[\w-]+\.[\w.]+", path.read_text("utf-8")):
            assert m.group(0).endswith("@example.test"), (path.name, m.group(0))


# --- production: gate เรียกจริง ① – ⑧ ----------------------------------------


async def _production_env(db_session, monkeypatch, tmp_path):
    admin = await _make_admin(db_session)
    _setup_totp(monkeypatch, tmp_path, at=NOW, verify_at=NOW)
    audit_dir = _setup_audit_dir(monkeypatch, tmp_path)
    backup_dir = tmp_path / "backups"
    backup_dir.mkdir()
    monkeypatch.setenv("OPS_BACKUP_DIR", str(backup_dir))
    backup_ref = _setup_backup_ref(tmp_path, mtime=NOW)
    _setup_image_tag(monkeypatch, tmp_path, sha="d" * 40)
    monkeypatch.setattr("builtins.input", lambda prompt="": "production")
    return admin, audit_dir / "admin.jsonl", backup_ref


async def test_production_dry_run_runs_the_whole_gate_and_prints_a_plan_hash(
    db_session, monkeypatch, tmp_path, capsys
) -> None:
    admin, audit, _ = await _production_env(db_session, monkeypatch, tmp_path)
    subject = await _user(db_session, admin=True, label="subj")
    before = await _tables(db_session)

    rc = await _run(
        db_session,
        _args(actor=admin, subject=subject, target="production", audit_log=audit),
    )

    assert rc == 0
    assert re.search(r"plan-hash : [0-9a-f]{64}", capsys.readouterr().out)
    assert await _tables(db_session) == before
    assert not audit.exists()


async def test_production_wrong_totp_and_unknown_subject_prints_nothing_about_the_subject(
    db_session, monkeypatch, tmp_path, capsys
) -> None:
    """อ่าน state เงียบ ๆ ก่อน gate แต่ไม่ตอบอะไรเกี่ยวกับ subject จนกว่าจะผ่าน TOTP —
    อีเมลที่ไม่มีอยู่ต้องไม่ต่างจากอีเมลที่มีอยู่ก่อนยืนยันตัวตน"""
    admin, audit, _ = await _production_env(db_session, monkeypatch, tmp_path)
    monkeypatch.setattr(gate.getpass, "getpass", lambda prompt="": "000000")

    with pytest.raises(PrecheckError):
        await _run(
            db_session,
            _args(
                actor=admin,
                subject="ghost@example.test",
                target="production",
                audit_log=audit,
            ),
        )
    captured = capsys.readouterr()
    assert "ไม่พบบัญชี" not in captured.out + captured.err
    assert MSG_NO_SUBJECT not in captured.out + captured.err


async def test_production_refusals_come_only_after_the_gate_passes(
    db_session, monkeypatch, tmp_path, capsys
) -> None:
    """ผ่านด่านจริงแล้ว actor == subject ถูกปฏิเสธด้วยข้อความของด่านนั้น (เทียบ user id)"""
    admin, audit, _ = await _production_env(db_session, monkeypatch, tmp_path)
    before = await _tables(db_session)

    rc = await _run(
        db_session,
        _args(actor=admin, subject=admin, target="production", audit_log=audit),
    )

    err = capsys.readouterr().err
    assert rc == 1 and MSG_SELF in err and f"user {admin.id}" in err and "@" not in err
    assert await _tables(db_session) == before
    assert not audit.exists()


async def test_production_commit_needs_the_matching_plan_hash_then_writes_with_full_audit(
    db_session, monkeypatch, tmp_path, capsys
) -> None:
    admin, audit, backup_ref = await _production_env(db_session, monkeypatch, tmp_path)
    subject = await _user(db_session, admin=True, label="subj")
    before = await _tables(db_session)
    common = dict(
        actor=admin, subject=subject, target="production",
        audit_log=audit, backup_ref=str(backup_ref),
    )  # fmt: skip
    with pytest.raises(PrecheckError, match="plan-hash"):
        await _run(db_session, _args(commit=True, plan_hash="wrong", **common))
    assert await _tables(db_session) == before
    assert not audit.exists()

    (audit.parent / "totp-last.json").unlink(missing_ok=True)
    capsys.readouterr()
    assert await _run(db_session, _args(**common)) == 0
    digest = _printed_hash(capsys.readouterr().out)

    (audit.parent / "totp-last.json").unlink(missing_ok=True)
    rc = await _run(db_session, _args(commit=True, plan_hash=digest, **common))

    assert rc == 0
    _assert_only_is_admin_of(before, await _tables(db_session), subject)
    records = _lines(audit)
    assert [r["phase"] for r in records] == ["intent", "committed"]
    for r in records:
        assert r["image_tag"] == "d" * 40
        assert r["backup_ref"] == str(backup_ref)
        assert r["plan_hash"] == digest
        assert r["actor_user_id"] == str(admin.id)
        assert r["subject_user_id"] == str(subject.id)
        assert r["target"] == "production"


# --------------------------------------------------------------------------
# AC-3 — เงื่อนไขปฏิเสธ (ADR-0031 A2-D4) · บังคับทุก target — เทสบน dev
# --------------------------------------------------------------------------


async def _scenario(session: AsyncSession, case: str) -> tuple:
    """คืน (actor, subject-ที่ส่งเข้าไป, ข้อความของด่านที่ต้องล้ม, ข้อความที่ต้องไม่ปรากฏ)"""
    if case == "unknown_subject":
        actor = await _user(session, admin=True, label="actor")
        await _user(session, admin=True, label="keeper")
        return actor, "ghost-subject@example.test", MSG_NO_SUBJECT, (MSG_SELF,)
    if case == "revoke_self":
        # มีแอดมิน google-only อีกคน ⇒ กฎ "คนสุดท้าย" ผ่าน — มีแต่ self-check ที่ล้มได้
        actor = await _user(session, admin=True, label="actor")
        await _user(session, admin=True, label="keeper")
        return actor, actor, MSG_SELF, (MSG_LAST_GOOGLE, MSG_NO_SUBJECT)
    if case == "remaining_admin_has_google_and_password":
        actor = await _user(session, admin=True, providers=(G, P), label="actor")
        subject = await _user(session, admin=True, label="subj")
        return actor, subject, MSG_LAST_GOOGLE, (MSG_SELF, MSG_NO_SUBJECT)
    if case == "remaining_admin_is_password_only":
        actor = await _user(session, admin=True, providers=(P,), label="actor")
        subject = await _user(session, admin=True, label="subj")
        return actor, subject, MSG_LAST_GOOGLE, (MSG_SELF, MSG_NO_SUBJECT)
    raise AssertionError(case)


@pytest.mark.parametrize(
    "case",
    [
        "unknown_subject",
        "revoke_self",
        "remaining_admin_has_google_and_password",
        "remaining_admin_is_password_only",
    ],
)
async def test_each_refusal_has_its_own_message_and_changes_nothing(
    db_session: AsyncSession, tmp_path: Path, capsys, case: str
) -> None:
    actor, subject, needle, absent = await _scenario(db_session, case)
    before = await _tables(db_session)
    audit = tmp_path / "a.jsonl"

    rc = await _run(
        db_session,
        _args(actor=actor, subject=subject, commit=True, audit_log=audit),
    )

    captured = capsys.readouterr()
    assert rc == 1
    assert needle in captured.err
    for other in absent:
        assert other not in captured.err
    assert "--audit-log" not in captured.err
    assert "@" not in captured.out + captured.err
    assert not audit.exists()
    assert await _tables(db_session) == before


async def test_three_admins_to_two_passes_when_one_google_only_remains(
    db_session: AsyncSession, tmp_path: Path
) -> None:
    """นับจากแต่ละแถว ไม่ใช่จำนวนตายตัว (A1-D6.3) · ถอนคนที่ไม่ใช่ actor"""
    actor = await _user(db_session, admin=True, providers=(G, P), label="actor")
    subject = await _user(db_session, admin=True, label="subj")
    keeper = await _user(db_session, admin=True, label="keeper")
    before = await _tables(db_session)

    rc = await _run(
        db_session,
        _args(
            actor=actor, subject=subject, commit=True, audit_log=tmp_path / "a.jsonl"
        ),
    )

    assert rc == 0
    _assert_only_is_admin_of(before, await _tables(db_session), subject)
    assert await _is_admin(db_session, keeper) and await _is_admin(db_session, actor)


async def test_revoking_a_non_google_only_admin_passes_while_a_google_only_one_remains(
    db_session: AsyncSession, tmp_path: Path
) -> None:
    actor = await _user(db_session, admin=True, label="actor")
    subject = await _user(db_session, admin=True, providers=(G, P), label="subj")
    before = await _tables(db_session)

    rc = await _run(
        db_session,
        _args(
            actor=actor, subject=subject, commit=True, audit_log=tmp_path / "a.jsonl"
        ),
    )

    assert rc == 0
    _assert_only_is_admin_of(before, await _tables(db_session), subject)


# --------------------------------------------------------------------------
# AC-4 — เขียนแถวเดียว ไม่แตะอย่างอื่น · lock ก่อน update · ตรวจซ้ำใต้ lock
# --------------------------------------------------------------------------


async def test_commit_changes_exactly_one_users_row_and_exactly_is_admin(
    db_session: AsyncSession, tmp_path: Path
) -> None:
    actor = await _user(db_session, admin=True, label="actor")
    subject = await _user(db_session, admin=True, providers=(G, P), label="subj")
    other = await _user(db_session, admin=True, label="other")
    bystander = await _user(db_session, admin=False, label="bystander")
    before = await _tables(db_session)

    rc = await _run(
        db_session,
        _args(
            actor=actor, subject=subject, commit=True, audit_log=tmp_path / "a.jsonl"
        ),
    )

    after = await _tables(db_session)
    assert rc == 0
    _assert_only_is_admin_of(before, after, subject)
    assert [await _is_admin(db_session, u) for u in (actor, other, bystander)] == [
        True,
        True,
        False,
    ]


LOCK_SQL: list[str] = []


async def _spy_users_statements(session: AsyncSession) -> tuple[list[str], object]:
    statements: list[str] = []
    LOCK_SQL.clear()
    conn = session.bind.sync_connection

    def _spy(_conn, _cur, statement, *_a):
        up = " ".join(statement.upper().split())
        if up.startswith("UPDATE USERS"):
            statements.append("UPDATE")
        elif "FROM USERS" in up and up.endswith("FOR UPDATE"):
            statements.append("LOCK")
            LOCK_SQL.append(up)

    event.listen(conn, "before_cursor_execute", _spy)
    return statements, lambda: event.remove(conn, "before_cursor_execute", _spy)


async def test_admin_rows_are_locked_before_the_single_update_and_there_is_one_commit(
    db_session: AsyncSession, tmp_path: Path, monkeypatch
) -> None:
    """พิสูจน์ได้แค่ลำดับคำสั่ง SQL (LOCK ก่อน UPDATE) ไม่ใช่พฤติกรรมสองคอนเนกชันจริง
    (known_gap Low เดียวกับ INF-47)"""
    actor = await _user(db_session, admin=True, label="actor")
    subject = await _user(db_session, admin=True, label="subj")
    statements, stop = await _spy_users_statements(db_session)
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
                subject=subject,
                commit=True,
                audit_log=tmp_path / "a.jsonl",
            ),
        )
    finally:
        stop()

    assert rc == 0
    assert statements == ["LOCK", "UPDATE"]
    assert len(commits) == 1
    # A2-D4 — lock ทุกแถวแอดมิน (กรองด้วย is_admin ไม่ใช่ id) เรียงตาม id (กัน deadlock)
    (lock_sql,) = LOCK_SQL
    assert "WHERE USERS.IS_ADMIN" in lock_sql
    assert "USERS.ID =" not in lock_sql and "USERS.ID IN" not in lock_sql
    assert "ORDER BY USERS.ID" in lock_sql


async def test_the_admin_set_changing_after_the_plan_is_refused_under_the_lock(
    db_session: AsyncSession, tmp_path: Path, monkeypatch, capsys
) -> None:
    """จำลองแอดมินอีกคนถูกผูก provider เพิ่มหลังอ่านแผน — recheck ใต้ lock ต้องจับได้"""
    actor = await _user(db_session, admin=True, label="actor")
    subject = await _user(db_session, admin=True, label="subj")
    keeper = await _user(db_session, admin=True, label="keeper")
    await _persist(db_session)
    before = await _tables(db_session)
    audit = tmp_path / "a.jsonl"
    real_load = admin_ops._load_state
    subject_id, keeper_id, keeper_email = subject.id, keeper.id, keeper.email

    async def _stale(session, email):
        state = await real_load(session, email)
        session.add(
            OAuthIdentity(
                user_id=keeper_id,
                provider=P,
                provider_user_id=f"password-{keeper_id}",
                email=keeper_email,
            )
        )
        await session.flush()
        return state

    monkeypatch.setattr(admin_ops, "_load_state", _stale)
    rc = await _run(
        db_session,
        _args(actor=actor, subject=subject, commit=True, audit_log=audit),
    )

    err = capsys.readouterr().err
    assert rc == 1
    assert "เซตแอดมิน/provider เปลี่ยนไประหว่างรอบนี้" in err and "@" not in err
    records = _lines(audit)
    assert [r["phase"] for r in records] == ["intent", "failed"]
    assert records[-1]["error"] == "PrecheckError"
    assert await _tables(db_session) == before
    assert await _is_admin(db_session, subject_id)


async def test_update_matching_no_row_is_a_failure_not_a_success(
    db_session: AsyncSession, tmp_path: Path, monkeypatch, capsys
) -> None:
    """ปิด recheck (คืนเซตที่อ่านครั้งแรกเสมอ) แล้วทำให้ subject หมดสิทธิ์ก่อน UPDATE —
    rowcount ต้องเป็น 1 พอดี ไม่งั้น rollback + failed (ตัวฆ่า mutant ถอดเช็ค rowcount)
    """
    actor = await _user(db_session, admin=True, label="actor")
    subject = await _user(db_session, admin=True, label="subj")
    await _persist(db_session)
    before = await _tables(db_session)
    audit = tmp_path / "a.jsonl"
    real_load_admins, real_load_state = admin_ops._load_admins, admin_ops._load_state
    cache: list = []

    async def _frozen(session):
        if not cache:
            cache.append(await real_load_admins(session))
        return cache[0]

    async def _flip_after_read(session, email):
        state = await real_load_state(session, email)
        await session.execute(
            text("UPDATE users SET is_admin = false WHERE id = :i"), {"i": subject.id}
        )
        return state

    monkeypatch.setattr(admin_ops, "_load_admins", _frozen)
    monkeypatch.setattr(admin_ops, "_load_state", _flip_after_read)
    rc = await _run(
        db_session,
        _args(actor=actor, subject=subject, commit=True, audit_log=audit),
    )

    assert rc == 1
    assert "rowcount != 1" in capsys.readouterr().err
    assert [r["phase"] for r in _lines(audit)] == ["intent", "failed"]
    assert await _tables(db_session) == before


# --------------------------------------------------------------------------
# AC-5 — idempotent
# --------------------------------------------------------------------------


async def test_subject_who_is_not_an_admin_is_a_noop_with_no_audit(
    db_session: AsyncSession, tmp_path: Path, capsys
) -> None:
    actor = await _user(db_session, admin=True, label="actor")
    plain = await _user(db_session, admin=False, label="plain")
    before = await _tables(db_session)
    audit = tmp_path / "a.jsonl"

    rc = await _run(
        db_session, _args(actor=actor, subject=plain, commit=True, audit_log=audit)
    )

    captured = capsys.readouterr()
    assert rc == 0
    assert MSG_NOOP in captured.out
    assert "ปฏิเสธ" not in captured.err
    assert not audit.exists()
    assert await _tables(db_session) == before


async def test_rerun_after_a_real_revoke_is_a_noop_and_audit_stays_two_lines(
    db_session: AsyncSession, tmp_path: Path, capsys
) -> None:
    actor = await _user(db_session, admin=True, label="actor")
    subject = await _user(db_session, admin=True, label="subj")
    audit = tmp_path / "a.jsonl"
    kw = dict(actor=actor, subject=subject, commit=True, audit_log=audit)
    assert await _run(db_session, _args(**kw)) == 0
    assert len(_lines(audit)) == 2
    capsys.readouterr()

    assert await _run(db_session, _args(**kw)) == 0

    assert MSG_NOOP in capsys.readouterr().out
    assert len(_lines(audit)) == 2
    assert not await _is_admin(db_session, subject)


async def test_non_admin_subject_is_a_noop_even_when_no_google_only_admin_would_remain(
    db_session: AsyncSession, tmp_path: Path, capsys
) -> None:
    """กฎ "ไม่เหลือ google-only" ตรวจหลัง no-op — ไม่มีอะไรจะถอนก็ไม่มีอะไรต้องกัน"""
    actor = await _user(db_session, admin=True, providers=(G, P), label="actor")
    plain = await _user(db_session, admin=False, label="plain")
    before = await _tables(db_session)
    audit = tmp_path / "a.jsonl"

    rc = await _run(
        db_session, _args(actor=actor, subject=plain, commit=True, audit_log=audit)
    )

    captured = capsys.readouterr()
    assert rc == 0
    assert MSG_NOOP in captured.out and MSG_LAST_GOOGLE not in captured.err
    assert not audit.exists()
    assert await _tables(db_session) == before


# --------------------------------------------------------------------------
# AC-6 — audit
# --------------------------------------------------------------------------


def _expected_audit(actor: User, subject: User, plan_hash: str, **over) -> dict:
    base = {
        "lane": "admin",
        "command": "revoke",
        "target": "dev",
        "subject_user_id": str(subject.id),
        "is_admin_before": True,
        "is_admin_after": False,
        "google_only_admins_after": 1,
        "actor_user_id": str(actor.id),
        "ran_at": NOW.isoformat(),
        "hostname": socket.gethostname(),
        "plan_hash": plan_hash,
        "backup_ref": None,
        "image_tag": None,
    }
    base.update(over)
    return base


async def test_audit_records_lock_every_value_and_contain_no_email(
    db_session: AsyncSession, tmp_path: Path, capsys
) -> None:
    actor = await _user(db_session, admin=True, providers=(G, P), label="actor")
    subject = await _user(db_session, admin=True, label="subj")
    await _user(db_session, admin=True, label="keeper")  # google-only หนึ่งแถวที่เหลือ
    audit = tmp_path / "a.jsonl"

    rc = await _run(
        db_session, _args(actor=actor, subject=subject, commit=True, audit_log=audit)
    )

    captured = capsys.readouterr()
    assert rc == 0
    digest = _printed_hash(captured.out)
    records = _lines(audit)
    assert [r["phase"] for r in records] == ["intent", "committed"]
    for r in records:
        assert set(r) == AUDIT_KEYS
        assert {k: v for k, v in r.items() if k != "phase"} == _expected_audit(
            actor, subject, digest
        )
    text_ = audit.read_text(encoding="utf-8")
    assert "@" not in text_ and "@" not in captured.out + captured.err
    assert subject.email not in text_ and actor.email not in text_


async def test_unwritable_audit_means_no_db_write(
    db_session: AsyncSession, tmp_path: Path, capsys
) -> None:
    """ADR-0031 D6-b — ตัวฆ่า mutation สลับลำดับ (เขียน DB ก่อน intent)"""
    actor = await _user(db_session, admin=True, label="actor")
    subject = await _user(db_session, admin=True, label="subj")
    await _persist(db_session)
    before = await _tables(db_session)
    audit_is_a_dir = tmp_path / "dir"
    audit_is_a_dir.mkdir()

    rc = await _run(
        db_session,
        _args(actor=actor, subject=subject, commit=True, audit_log=audit_is_a_dir),
    )

    assert rc == 1
    assert "ไม่แตะ DB" in capsys.readouterr().err
    assert await _tables(db_session) == before
    assert await _is_admin(db_session, subject)


async def test_order_of_events_is_intent_then_db_commit_then_committed(
    db_session: AsyncSession, tmp_path: Path, monkeypatch
) -> None:
    actor = await _user(db_session, admin=True, label="actor")
    subject = await _user(db_session, admin=True, label="subj")
    events: list[str] = []
    real_append = admin_ops.append_audit_line
    real_commit = db_session.commit

    def _append(path, record):
        events.append(record["phase"])
        real_append(path, record)

    async def _commit():
        events.append("db-commit")
        await real_commit()

    monkeypatch.setattr(admin_ops, "append_audit_line", _append)
    monkeypatch.setattr(db_session, "commit", _commit)
    rc = await _run(
        db_session,
        _args(
            actor=actor, subject=subject, commit=True, audit_log=tmp_path / "a.jsonl"
        ),
    )
    assert rc == 0
    assert events == ["intent", "db-commit", "committed"]


async def test_failed_commit_is_audited_as_failed_with_only_the_exception_type(
    db_session: AsyncSession, tmp_path: Path, monkeypatch, capsys
) -> None:
    actor = await _user(db_session, admin=True, label="actor")
    subject = await _user(db_session, admin=True, label="subj")
    await _persist(db_session)
    before = await _tables(db_session)
    audit = tmp_path / "a.jsonl"
    expected = _expected_audit(actor, subject, "")  # อ่านก่อน rollback ทำให้ expired
    secret = f"secret detail {subject.email}"

    async def _boom():
        raise RuntimeError(secret)

    monkeypatch.setattr(db_session, "commit", _boom)
    rc = await _run(
        db_session, _args(actor=actor, subject=subject, commit=True, audit_log=audit)
    )

    assert rc == 1
    records = _lines(audit)
    assert [r["phase"] for r in records] == ["intent", "failed"]
    failed = records[-1]
    assert set(failed) == AUDIT_KEYS | {"error"}
    assert failed["error"] == "RuntimeError"
    assert {
        k: v for k, v in failed.items() if k not in ("phase", "error", "plan_hash")
    } == {k: v for k, v in expected.items() if k != "plan_hash"}
    assert "secret detail" not in audit.read_text(encoding="utf-8")
    captured = capsys.readouterr()
    assert "@" not in captured.out + captured.err and "RuntimeError" in captured.err
    assert await _tables(db_session) == before


async def test_committed_audit_failure_after_db_write_points_at_the_readme_section(
    db_session: AsyncSession, tmp_path: Path, monkeypatch, capsys
) -> None:
    """DB commit แล้วแต่เขียน 'committed' ไม่ได้ — exit 1 · แถวถูกเขียนจริง · มีแต่ intent ·
    ข้อความห้ามรันซ้ำและชี้ README หัวข้อที่มีอยู่จริง (ตัวฆ่า mutant `return 0`)"""
    actor = await _user(db_session, admin=True, label="actor")
    subject = await _user(db_session, admin=True, label="subj")
    audit = tmp_path / "a.jsonl"
    real_append = admin_ops.append_audit_line

    def _append(path, record):
        if record["phase"] == "committed":
            raise _audit.AuditWriteFailed("disk full")
        real_append(path, record)

    monkeypatch.setattr(admin_ops, "append_audit_line", _append)
    rc = await _run(
        db_session, _args(actor=actor, subject=subject, commit=True, audit_log=audit)
    )

    err = capsys.readouterr().err
    assert rc == 1
    assert "เขียน DB สำเร็จแล้ว" in err and "ห้ามรันซ้ำ" in err and "@" not in err
    assert "scripts/admins/README.md" in err
    readme = Path(admin_ops.__file__).with_name("README.md").read_text("utf-8")
    assert '### ถ้าขึ้น "เขียน DB สำเร็จแล้ว' in readme
    assert [r["phase"] for r in _lines(audit)] == ["intent"]
    assert not await _is_admin(db_session, subject)


def test_readme_production_block_has_the_steps_in_order_including_the_dump_deletion() -> (
    None
):
    """A7-D7 — dump ของ `users` มี PII ต้องมีขั้นลบ · ลำดับ: dump → dry-run → commit → audit →
    check_admin_providers → ลบ dump"""
    readme = Path(admin_ops.__file__).with_name("README.md").read_text("utf-8")
    markers = [
        "-t users",
        "admin_ops revoke \\\n  --user-email",
        "admin_ops revoke --commit",
        "tail -2 /opt/posternung-ops/audit/admin.jsonl",
        "check_admin_providers.py posternung-production-app",
        "rm /opt/posternung-ops/backups/",
    ]
    positions = [readme.index(m) for m in markers]
    assert positions == sorted(positions)
    # สคริปต์นี้รันบน host และรับชื่อคอนเทนเนอร์เป็น argument — ห้ามห่อด้วย docker exec
    # (image ไม่มี docker CLI · เดิมเขียนผิดทั้งสองข้อ)
    (check_line,) = [
        ln for ln in readme.splitlines() if "check_admin_providers.py " in ln
        and not ln.lstrip().startswith("#")
    ]  # fmt: skip
    assert check_line.startswith("python3 ")
    assert check_line.endswith("check_admin_providers.py posternung-production-app")
    assert "docker exec" not in check_line
    assert "ลบไฟล์ dump" in readme and "เลิกกลางคัน" in readme
    assert "ห้ามเขียนบรรทัด `committed`" in readme
    assert "docs/status/lots/" in readme and "INF-55" in readme
    assert "SET default_transaction_read_only = on;" in readme


# --------------------------------------------------------------------------
# plan-hash (ด่าน ④) ผูกกับแผนจริงทุกมิติ
# --------------------------------------------------------------------------


def _state(**over) -> dict:
    base = {
        "subject_id": uuid.UUID(int=1),
        "subject_is_admin": True,
        "admins": (
            (str(uuid.UUID(int=1)), ("google",)),
            (str(uuid.UUID(int=2)), ("google",)),
        ),
    }
    base.update(over)
    return base


def _digest(state: dict) -> str:
    return gate.plan_digest(b"", repr(admin_ops._plan_of(state)))


def test_plan_binds_lane_and_command() -> None:
    """A7-D3 — ตัวฆ่า mutant ที่ตัด lane/command ออกจากแผน (hash ข้าม lane ใช้แทนกันได้)"""
    assert admin_ops._plan_of(_state())[:2] == ("admin", "revoke")


def test_plan_digest_changes_one_dimension_at_a_time() -> None:
    two = str(uuid.UUID(int=2))
    variants = {
        "base": _state(),
        "subject": _state(subject_id=uuid.UUID(int=2)),
        "subject_is_admin": _state(subject_is_admin=False),
        "admin_added": _state(
            admins=_state()["admins"] + ((str(uuid.UUID(int=3)), ("google",)),)
        ),
        "admin_removed": _state(admins=_state()["admins"][:1]),
        "provider_changed": _state(
            admins=(_state()["admins"][0], (two, ("google", "password")))
        ),
    }
    digests = {name: _digest(s) for name, s in variants.items()}
    assert _digest(_state()) == digests["base"]  # deterministic
    assert len(set(digests.values())) == len(digests), digests


async def test_real_dry_runs_print_different_hashes_when_the_world_differs(
    db_session: AsyncSession, capsys
) -> None:
    actor = await _user(db_session, admin=True, label="actor")
    subject = await _user(db_session, admin=True, label="subj")
    other = await _user(db_session, admin=True, label="other")

    async def _hash(who: User) -> str:
        capsys.readouterr()
        assert await _run(db_session, _args(actor=actor, subject=who)) == 0
        return _printed_hash(capsys.readouterr().out)

    base = await _hash(subject)
    assert base == await _hash(subject)
    other_subject = await _hash(other)
    db_session.add(
        OAuthIdentity(
            user_id=other.id,
            provider=P,
            provider_user_id=f"p-{other.id}",
            email=other.email,
        )
    )
    await db_session.flush()
    provider_changed = await _hash(subject)
    await _user(db_session, admin=True, label="newadmin")
    admin_added = await _hash(subject)
    hashes = [base, other_subject, provider_changed, admin_added]
    assert len(set(hashes)) == len(hashes)


@pytest.mark.parametrize(
    "change",
    ["subject", "admin_added", "admin_removed", "provider_changed", "subject_demoted"],
)
async def test_production_commit_with_another_plans_hash_is_rejected(
    db_session, monkeypatch, tmp_path, capsys, change: str
) -> None:
    admin, audit, backup_ref = await _production_env(db_session, monkeypatch, tmp_path)
    subject = await _user(db_session, admin=True, label="subj")
    other_admin = await _user(db_session, admin=True, label="otheradmin")
    plain = await _user(db_session, admin=False, label="plain")
    common = dict(
        actor=admin, subject=subject, target="production",
        audit_log=audit, backup_ref=str(backup_ref),
    )  # fmt: skip
    totp_state = audit.parent / "totp-last.json"

    capsys.readouterr()
    assert await _run(db_session, _args(**common)) == 0
    hash_a = _printed_hash(capsys.readouterr().out)

    if change == "subject":
        common["subject"] = other_admin
    elif change == "admin_added":
        await _user(db_session, admin=True, label="late")
    elif change == "admin_removed":
        await db_session.execute(
            text("UPDATE users SET is_admin = false WHERE id = :i"), {"i": plain.id}
        )
        await db_session.execute(
            text("UPDATE users SET is_admin = false WHERE id = :i"),
            {"i": other_admin.id},
        )
    elif change == "provider_changed":
        db_session.add(
            OAuthIdentity(
                user_id=other_admin.id, provider=P,
                provider_user_id=f"p-{other_admin.id}", email=other_admin.email,
            )
        )  # fmt: skip
        await db_session.flush()
    else:  # subject_demoted — ถูกถอดไปแล้วโดยทางอื่น
        await db_session.execute(
            text("UPDATE users SET is_admin = false WHERE id = :i"), {"i": subject.id}
        )
    before = await _tables(db_session)

    totp_state.unlink(missing_ok=True)
    with pytest.raises(PrecheckError, match="plan-hash"):
        await _run(db_session, _args(commit=True, plan_hash=hash_a, **common))
    assert await _tables(db_session) == before
    assert not audit.exists()
