"""เส้นที่ 8 ขั้นเขียนแถว — `photo_entry.py` (ADR-0015 A10-D2..D6 · INF-59 AC-1 · 3 · 4 · 7 · 8)

ใบรายการมาจาก**ขั้นอัปตัวจริง** (`published_manifest()`) · bucket/URL สาธารณะเป็นของปลอมในเครื่อง ·
DB เป็น `poster_nung_test` จริง (savepoint ต่อเทส) · สถานะที่ใช้ตัดสินอ่านจาก DB ทุกครั้ง —
**ไม่มีเทสไหนป้อนแฮชหรือ state เข้าแผนเอง** ยกเว้นกลุ่ม pure `plan_poster()` ที่ประกาศตัวชัด

🔴 เทสที่พิสูจน์การล็อกข้าม connection จริง (race กับ reserve · ผู้อ่านคู่ขนาน) อยู่ที่
`tests/integration/test_photo_entry_race.py` — `db_session` ตัวเดียวพิสูจน์ไม่ได้ (conftest `client`)
"""

from __future__ import annotations

import argparse
import hashlib
import json
import uuid
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.models.enums import PosterImageKind, PosterStatus
from app.models.poster import Poster, PosterImage
from scripts import _production_gate as gate
from scripts.seed import photo_entry as mod
from scripts.seed._photo_manifest import ManifestEntry
from scripts.seed._shared import PrecheckError
from scripts.seed.photo_entry import PlanChangedUnderLock, run
from tests.photo_support import FakeObjectServer, make_image, published_manifest
from tests.unit.test_correction_entry_price_lane import HOLDS
from tests.unit.test_correction_entry_run_harness import (
    PAST_SIGNED_AT,
    PRODUCTION_ACTOR_EMAIL,
    REVIEWED_AT,
    _advance_totp,
    _extract_plan_hash,
    _make_poster,
    _make_production_admin,
    _SessionHandle,
    _setup_production_environment,
)

NOW = REVIEWED_AT


@pytest.fixture(autouse=True)
def _no_proxy(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    monkeypatch.setenv("no_proxy", "127.0.0.1")


@pytest.fixture
def server(monkeypatch: pytest.MonkeyPatch):
    """bucket ปลอม · `MEDIA_BASE_URL` ของ target ชี้ที่นี่ (ที่เดียวที่ขั้นเขียนแถวใช้ตรวจ object)"""
    with FakeObjectServer() as srv:
        monkeypatch.setattr(settings, "MEDIA_BASE_URL", srv.base_url)
        yield srv


@pytest.fixture
def use_test_session(monkeypatch: pytest.MonkeyPatch, db_session: AsyncSession) -> None:
    import app.core.database as db_mod

    monkeypatch.setattr(
        db_mod, "async_session_maker", lambda: _SessionHandle(db_session)
    )


def _args(manifest: Path, *, commit: bool = False, **over: Any) -> argparse.Namespace:
    base: dict[str, Any] = dict(
        manifest=manifest,
        commit=commit,
        target="dev",
        actor=None,
        plan_hash=None,
        audit_log=None,
        backup_ref=None,
    )
    base.update(over)
    return argparse.Namespace(**base)


async def _poster(session: AsyncSession, **kw: Any) -> uuid.UUID:
    poster = await _make_poster(session, image_kind=None, **kw)
    return poster.id


async def _images(session: AsyncSession, poster_id: uuid.UUID) -> list[tuple]:
    rows = (
        await session.execute(
            select(
                PosterImage.storage_key,
                PosterImage.kind,
                PosterImage.sort_order,
                PosterImage.is_primary,
                PosterImage.width_px,
                PosterImage.height_px,
            )
            .where(PosterImage.poster_id == poster_id)
            .order_by(PosterImage.sort_order)
        )
    ).all()
    return [(r[0], r[1].value, r[2], r[3], r[4], r[5]) for r in rows]


async def _image_ids(session: AsyncSession, poster_id: uuid.UUID) -> set[uuid.UUID]:
    return set(
        (
            await session.execute(
                select(PosterImage.id).where(PosterImage.poster_id == poster_id)
            )
        ).scalars()
    )


async def _put_old_image(
    session: AsyncSession,
    poster_id: uuid.UUID,
    name: str,
    kind: PosterImageKind = PosterImageKind.FRONT,
    sort_order: int = 0,
    primary: bool | None = None,
    **kw: Any,
) -> str:
    key = f"posters/public/{poster_id}/{name}"
    session.add(
        PosterImage(
            poster_id=poster_id,
            storage_key=key,
            kind=kind,
            sort_order=sort_order,
            is_primary=(
                (kind is PosterImageKind.FRONT and sort_order == 0)
                if primary is None
                else primary
            ),
            **kw,
        )
    )
    await session.flush()
    return key


def _spec(*posters: tuple[uuid.UUID, dict[str, bytes]]) -> dict:
    return dict(posters)


async def _poster_row(session: AsyncSession, poster_id: uuid.UUID) -> dict[str, Any]:
    session.expire_all()
    row = (
        await session.execute(select(Poster).where(Poster.id == poster_id))
    ).scalar_one()
    return {c.name: getattr(row, c.name) for c in Poster.__table__.columns}


# ═══════════════════════════════════════════════════════════════════════════
# plan_poster() — ล้วน ๆ · ประกาศตัวว่าป้อน state เอง (กลุ่มเดียวในไฟล์นี้)
# ═══════════════════════════════════════════════════════════════════════════

PID = uuid.UUID("3f2a8c91-1111-2222-3333-444455556666")


def _entry(
    sort_order: int = 0, kind: str = "FRONT", sha: str = "a", **over: Any
) -> ManifestEntry:
    sha = sha * 64
    base: dict[str, Any] = dict(
        poster_id=PID,
        kind=kind,
        sort_order=sort_order,
        is_primary=kind == "FRONT" and sort_order == 0,
        storage_key=f"posters/public/{PID}/{sort_order:02d}-{sha[:32]}.jpg",
        sha256=sha,
        size_bytes=10,
        width_px=40,
        height_px=30,
    )
    base.update(over)
    return ManifestEntry(**base)


def _existing(entry: ManifestEntry, **over: Any) -> mod.ExistingImage:
    base: dict[str, Any] = dict(
        id=uuid.uuid4(),
        storage_key=entry.storage_key,
        kind=entry.kind,
        sort_order=entry.sort_order,
        is_primary=entry.is_primary,
        width_px=entry.width_px,
        height_px=entry.height_px,
    )
    base.update(over)
    return mod.ExistingImage(**base)


def _state(*images: mod.ExistingImage, **over: Any) -> mod.PosterState:
    base: dict[str, Any] = dict(
        exists=True,
        title="t",
        status=PosterStatus.available,
        on_shop=False,
        has_active_reservation=False,
        has_live_order=False,
        images=tuple(images),
    )
    base.update(over)
    return mod.PosterState(**base)


def test_plan_removes_adds_and_keeps_by_storage_key() -> None:
    keep, gone, new = _entry(0, sha="a"), _entry(1, sha="b"), _entry(2, sha="c")
    old_only = mod.ExistingImage(
        uuid.uuid4(), f"posters/public/{PID}/00-old.jpg", "FRONT", 5, False, None, None
    )
    plan = mod.plan_poster(PID, [keep, new], _state(_existing(keep), old_only))
    assert plan.keep == (keep.storage_key,)
    assert [r.storage_key for r in plan.remove] == [old_only.storage_key]
    assert [a.storage_key for a in plan.add] == [new.storage_key]
    assert gone.storage_key not in plan.keep


@pytest.mark.parametrize(
    "drift",
    [
        {"kind": "BACK"},
        {"sort_order": 7},
        {"is_primary": True},
        {"width_px": 41},
        {"height_px": None},
        {"width_px": None, "height_px": None},
    ],
    ids=["kind", "sort_order", "is_primary", "width", "height", "dims_missing"],
)
def test_a_row_whose_key_matches_but_whose_values_differ_is_replaced_never_kept_silently(
    drift: dict,
) -> None:
    entry = _entry(1, sha="b", is_primary=False)
    stale = _existing(entry, **drift)
    plan = mod.plan_poster(PID, [_entry(0, sha="a"), entry], _state(stale))
    assert entry.storage_key not in plan.keep
    assert [r.id for r in plan.remove] == [stale.id]
    assert entry.storage_key in [a.storage_key for a in plan.add]
    assert plan.replaced == (entry.storage_key,)


def test_a_poster_that_does_not_exist_is_rejected() -> None:
    with pytest.raises(PrecheckError, match="ไม่มีใบนี้"):
        mod.plan_poster(PID, [_entry()], _state(exists=False))


def test_an_identical_state_plans_nothing() -> None:
    entries = [_entry(0, sha="a"), _entry(1, sha="b", is_primary=False)]
    plan = mod.plan_poster(PID, entries, _state(*(_existing(e) for e in entries)))
    assert plan.changes == 0 and len(plan.keep) == 2


def test_the_plan_digest_changes_with_each_thing_the_plan_binds() -> None:
    entries = [_entry(0, sha="a")]
    base = mod.plan_poster(PID, entries, _state())
    seen = {mod._plan_digest_input([base])}
    variants = [
        mod.plan_poster(
            PID, entries, _state(_existing(entries[0]))
        ),  # คง แทนที่จะเพิ่ม
        mod.plan_poster(PID, [_entry(0, sha="b")], _state()),  # key ต่าง
        mod.plan_poster(
            PID, [_entry(0, sha="a", width_px=41)], _state()
        ),  # ค่าที่เขียนต่าง
        mod.plan_poster(PID, entries, _state(status=PosterStatus.reserved)),
        mod.plan_poster(PID, entries, _state(has_active_reservation=True)),
        mod.plan_poster(PID, entries, _state(has_live_order=True)),
        mod.plan_poster(PID, entries, _state(on_shop=True)),
        mod.plan_poster(
            PID,
            entries,
            _state(mod.ExistingImage(uuid.UUID(int=1), "k", "BACK", 100, False, 1, 1)),
        ),  # แถวที่จะถอด (id+key)
    ]
    for plan in variants:
        seen.add(mod._plan_digest_input([plan]))
    assert len(seen) == 1 + len(variants)


# ═══════════════════════════════════════════════════════════════════════════
# verify_objects() — GET ทุก key ทาง MEDIA_BASE_URL · หาย/ไม่ตรง = ไม่เขียนสักแถว (AC-3)
# ═══════════════════════════════════════════════════════════════════════════


async def test_verify_passes_when_every_object_is_there_with_the_recorded_bytes(
    tmp_path: Path, server: FakeObjectServer, db_session: AsyncSession
) -> None:
    pid = await _poster(db_session)
    _, entries = published_manifest(
        tmp_path, server, _spec((pid, {"front.jpg": make_image()}))
    )
    server.requests.clear()
    mod.verify_objects(entries)
    assert server.requests == [e.storage_key for e in entries]


async def test_verify_reports_every_problem_at_once(
    tmp_path: Path, server: FakeObjectServer, db_session: AsyncSession
) -> None:
    pid = await _poster(db_session)
    _, entries = published_manifest(
        tmp_path,
        server,
        _spec(
            (
                pid,
                {
                    "front.jpg": make_image(),
                    "back.jpg": make_image(seed=2),
                    "defect-01.jpg": make_image(seed=3),
                },
            )
        ),
    )
    by_kind = {e.kind: e for e in entries}
    del server.objects[by_kind["BACK"].storage_key]  # หาย
    server.objects[by_kind["DEFECT"].storage_key] = (
        b"x" * by_kind["DEFECT"].size_bytes
    )  # ขนาดเท่า ไบต์ต่าง
    with pytest.raises(PrecheckError) as exc:
        mod.verify_objects(entries)
    text = str(exc.value)
    assert by_kind["BACK"].storage_key in text and "404" in text
    assert by_kind["DEFECT"].storage_key in text and "sha256" in text
    assert by_kind["FRONT"].storage_key not in text


async def test_an_object_in_the_wrong_bucket_is_not_found_through_this_targets_base_url(
    tmp_path: Path, server: FakeObjectServer, db_session: AsyncSession, monkeypatch
) -> None:
    pid = await _poster(db_session)
    _, entries = published_manifest(
        tmp_path, server, _spec((pid, {"front.jpg": make_image()}))
    )
    with FakeObjectServer() as other:  # target ที่ MEDIA_BASE_URL ชี้ bucket คนละใบ
        monkeypatch.setattr(settings, "MEDIA_BASE_URL", other.base_url)
        with pytest.raises(PrecheckError, match="ไม่ตรงกับใบรายการ"):
            mod.verify_objects(entries)


async def test_a_longer_object_is_a_mismatch_even_when_its_first_bytes_are_right(
    tmp_path: Path, server: FakeObjectServer, db_session: AsyncSession
) -> None:
    pid = await _poster(db_session)
    _, entries = published_manifest(
        tmp_path, server, _spec((pid, {"front.jpg": make_image()}))
    )
    server.objects[entries[0].storage_key] += b"tail"
    with pytest.raises(PrecheckError):
        mod.verify_objects(entries)


# ═══════════════════════════════════════════════════════════════════════════
# run() บน dev — DB จริง
# ═══════════════════════════════════════════════════════════════════════════


async def test_dry_run_prints_the_per_poster_plan_and_writes_nothing(
    tmp_path: Path,
    server: FakeObjectServer,
    db_session: AsyncSession,
    use_test_session: None,
    capsys: pytest.CaptureFixture[str],
) -> None:
    pid = await _poster(
        db_session, verified_at=PAST_SIGNED_AT, published_at=PAST_SIGNED_AT
    )
    old = await _put_old_image(db_session, pid, "00-wrong-design.jpg")
    await _put_old_image(db_session, pid, "01-back-as-front.jpg", sort_order=1)
    manifest, entries = published_manifest(
        tmp_path,
        server,
        _spec((pid, {"front.jpg": make_image(), "back.jpg": make_image(seed=2)})),
    )
    before = await _images(db_session, pid)
    server.requests.clear()

    assert await run(_args(manifest), "test", now=NOW) == 0

    assert await _images(db_session, pid) == before  # dry-run ไม่เขียน
    assert sorted(server.requests) == sorted(
        e.storage_key for e in entries
    )  # GET ทุก key แม้ dry-run
    out = capsys.readouterr().out
    title = (await _poster_row(db_session, pid))["title"]
    assert title in out and "status=available" in out and "อยู่บนร้าน" in out
    assert "- ลบ" in out and old in out  # รายการถอด
    assert all(
        "+ เพิ่ม" in out and e.storage_key in out for e in entries
    )  # รายการเพิ่ม
    assert (
        "FRONT 2→1" in out and "BACK 0→1" in out and "DEFECT 0→0" in out
    )  # ก่อน→หลังแยกชนิด
    assert "plan-hash" in out and "ไม่ลบ object" in out


async def test_commit_makes_the_poster_hold_exactly_the_folder_and_touches_nothing_else(
    tmp_path: Path,
    server: FakeObjectServer,
    db_session: AsyncSession,
    use_test_session: None,
) -> None:
    pid = await _poster(
        db_session, verified_at=PAST_SIGNED_AT, published_at=PAST_SIGNED_AT
    )
    await _put_old_image(
        db_session, pid, "00-wrong-design.jpg", width_px=1, height_px=1
    )
    await _put_old_image(db_session, pid, "01-wrong.jpg", sort_order=1)
    await _put_old_image(db_session, pid, "100-back.jpg", PosterImageKind.BACK, 100)
    manifest, entries = published_manifest(
        tmp_path,
        server,
        _spec(
            (
                pid,
                {
                    "front.jpg": make_image(),
                    "back.jpg": make_image(seed=2),
                    "defect-01.jpg": make_image(seed=3),
                },
            )
        ),
    )
    await db_session.commit()
    poster_before = await _poster_row(db_session, pid)

    assert await run(_args(manifest, commit=True), "test", now=NOW) == 0

    got = await _images(db_session, pid)
    assert got == sorted(
        [
            (e.storage_key, e.kind, e.sort_order, e.is_primary, e.width_px, e.height_px)
            for e in entries
        ],
        key=lambda r: r[2],
    )
    assert [r[3] for r in got].count(True) == 1 and got[0][3] is True
    # ไม่เขียน `posters` สักคอลัมน์ (A10-D7): สถานะ · ลายเซ็น · published_at · updated_at เท่าเดิม
    assert await _poster_row(db_session, pid) == poster_before


async def test_posters_that_are_not_in_the_manifest_keep_their_images(
    tmp_path: Path,
    server: FakeObjectServer,
    db_session: AsyncSession,
    use_test_session: None,
) -> None:
    target, bystander = await _poster(db_session), await _poster(db_session)
    await _put_old_image(db_session, bystander, "00-mine.jpg")
    manifest, _ = published_manifest(
        tmp_path, server, _spec((target, {"front.jpg": make_image()}))
    )
    before = await _images(db_session, bystander)
    await run(_args(manifest, commit=True), "test", now=NOW)
    assert await _images(db_session, bystander) == before


async def test_a_second_run_reads_the_state_from_the_database_and_writes_nothing(
    tmp_path: Path,
    server: FakeObjectServer,
    db_session: AsyncSession,
    use_test_session: None,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """AC-7 — ไม่ป้อนแฮชเอง: รันรอบที่สองผ่าน `run()` ตัวจริง แล้วดู **id ของแถวใน DB** ไม่ขยับ
    (บั๊กเดิม: เทียบแฮช 32 ตัวกับ 64 ตัว ⇒ ไม่มีวันเท่ากัน ⇒ รูปซ้ำต่อท้าย)"""
    pid = await _poster(db_session)
    await _put_old_image(db_session, pid, "00-old.jpg")
    manifest, _ = published_manifest(
        tmp_path,
        server,
        _spec((pid, {"front.jpg": make_image(), "back.jpg": make_image(seed=2)})),
    )
    await run(_args(manifest, commit=True), "test", now=NOW)
    ids_after_first = await _image_ids(db_session, pid)
    snapshot = await _images(db_session, pid)
    capsys.readouterr()

    assert await run(_args(manifest, commit=True), "test", now=NOW) == 0

    assert (
        await _image_ids(db_session, pid) == ids_after_first
    )  # ไม่มีแถวถูกลบ/สร้างใหม่
    assert await _images(db_session, pid) == snapshot
    out = capsys.readouterr().out
    assert "ไม่มีอะไรเปลี่ยน" in out and "ลบ 0 แถว · เพิ่ม 0 แถว" in out


async def test_a_row_with_the_right_key_but_stale_values_is_rewritten_not_left_as_is(
    tmp_path: Path,
    server: FakeObjectServer,
    db_session: AsyncSession,
    use_test_session: None,
) -> None:
    pid = await _poster(db_session)
    manifest, entries = published_manifest(
        tmp_path, server, _spec((pid, {"front.jpg": make_image()}))
    )
    stale = await _put_old_image(
        db_session,
        pid,
        entries[0].storage_key.split("/")[-1],
        width_px=None,
        height_px=None,
    )
    assert stale == entries[0].storage_key
    old_ids = await _image_ids(db_session, pid)
    await run(_args(manifest, commit=True), "test", now=NOW)
    (row,) = await _images(db_session, pid)
    assert row[4:] == (entries[0].width_px, entries[0].height_px)
    assert await _image_ids(db_session, pid) != old_ids


async def test_replacing_the_primary_with_a_new_one_works_because_deletes_come_first(
    tmp_path: Path,
    server: FakeObjectServer,
    db_session: AsyncSession,
    use_test_session: None,
) -> None:
    """`uq_poster_images_primary` ไม่ deferrable — เพิ่มรูปนำใหม่ก่อนถอดรูปนำเก่า = IntegrityError"""
    pid = await _poster(db_session)
    await _put_old_image(db_session, pid, "00-old-front.jpg")
    manifest, entries = published_manifest(
        tmp_path, server, _spec((pid, {"front.jpg": make_image(seed=8)}))
    )
    await run(_args(manifest, commit=True), "test", now=NOW)
    assert [r[0] for r in await _images(db_session, pid)] == [entries[0].storage_key]


async def test_an_unknown_poster_in_the_manifest_refuses_the_whole_file(
    tmp_path: Path,
    server: FakeObjectServer,
    db_session: AsyncSession,
    use_test_session: None,
) -> None:
    real, ghost = await _poster(db_session), uuid.uuid4()
    manifest, _ = published_manifest(
        tmp_path,
        server,
        _spec(
            (real, {"front.jpg": make_image()}),
            (ghost, {"front.jpg": make_image(seed=3)}),
        ),
    )
    with pytest.raises(PrecheckError, match="ไม่มีใบนี้"):
        await run(_args(manifest, commit=True), "test", now=NOW)
    assert await _images(db_session, real) == []


async def test_a_bad_manifest_is_refused_before_any_object_or_database_access(
    tmp_path: Path,
    server: FakeObjectServer,
    db_session: AsyncSession,
    use_test_session: None,
) -> None:
    bad = tmp_path / "bad.csv"
    bad.write_text("poster_uuid,kind\n", encoding="utf-8")
    with pytest.raises(PrecheckError, match="header"):
        await run(_args(bad, commit=True), "test", now=NOW)
    assert server.requests == []
    with pytest.raises(PrecheckError, match="อ่านใบรายการไม่ได้"):
        await run(_args(tmp_path / "missing.csv"), "test", now=NOW)


@pytest.mark.parametrize("commit", [False, True], ids=["dry_run", "commit"])
async def test_a_missing_or_altered_object_writes_zero_rows_in_both_modes(
    commit: bool,
    tmp_path: Path,
    server: FakeObjectServer,
    db_session: AsyncSession,
    use_test_session: None,
) -> None:
    pid = await _poster(db_session)
    await _put_old_image(db_session, pid, "00-old.jpg")
    manifest, entries = published_manifest(
        tmp_path,
        server,
        _spec((pid, {"front.jpg": make_image(), "back.jpg": make_image(seed=2)})),
    )
    # ไบต์เปลี่ยนแต่ขนาดเท่าเดิม — เทียบแค่ความยาวไม่พอ ต้องเทียบ sha256
    back = next(e for e in entries if e.kind == "BACK")
    server.objects[back.storage_key] = bytes(len(server.objects[back.storage_key]))
    before = await _images(db_session, pid)
    with pytest.raises(PrecheckError, match="sha256"):
        await run(_args(manifest, commit=commit), "test", now=NOW)
    assert await _images(db_session, pid) == before


# ═══════════════════════════════════════════════════════════════════════════
# ด่านสถานะ (A10-D5) — ปฏิเสธทั้งไฟล์ · AC-8
# ═══════════════════════════════════════════════════════════════════════════


@pytest.mark.parametrize("commit", [False, True], ids=["dry_run", "commit"])
@pytest.mark.parametrize("hold", HOLDS)
async def test_one_held_poster_refuses_the_whole_file_and_writes_nothing(
    hold: str,
    commit: bool,
    tmp_path: Path,
    server: FakeObjectServer,
    db_session: AsyncSession,
    use_test_session: None,
) -> None:
    free = await _poster(db_session)
    held_poster = await _make_poster(db_session, image_kind=None)
    await HOLDS[hold](db_session, held_poster)
    held = held_poster.id
    await _put_old_image(db_session, free, "00-old.jpg")
    manifest, _ = published_manifest(
        tmp_path,
        server,
        _spec(
            (free, {"front.jpg": make_image()}),
            (held, {"front.jpg": make_image(seed=2)}),
        ),
    )
    before = (await _images(db_session, free), await _images(db_session, held))

    with pytest.raises(PrecheckError, match="A10-D5") as exc:
        await run(_args(manifest, commit=commit), "test", now=NOW)

    assert (
        str(held) in str(exc.value) and str(free) not in str(exc.value).split("\n\n")[0]
    )
    assert (await _images(db_session, free), await _images(db_session, held)) == before


async def test_the_gate_never_flips_a_status_or_expires_a_reservation(
    tmp_path: Path,
    server: FakeObjectServer,
    db_session: AsyncSession,
    use_test_session: None,
) -> None:
    held_poster = await _make_poster(db_session, image_kind=None)
    await HOLDS["active_reservation_past_its_expiry"](db_session, held_poster)
    held = held_poster.id
    manifest, _ = published_manifest(
        tmp_path, server, _spec((held, {"front.jpg": make_image()}))
    )
    with pytest.raises(PrecheckError):
        await run(_args(manifest, commit=True), "test", now=NOW)
    from app.models.reservation import Reservation

    status = (
        await db_session.execute(
            select(Reservation.status).where(Reservation.poster_id == held)
        )
    ).scalar_one()
    assert status.value == "active"
    assert (await _poster_row(db_session, held))["status"] is PosterStatus.available


# ═══════════════════════════════════════════════════════════════════════════
# ล็อก + ตรวจแผนซ้ำใต้ล็อก (A10-D5) — ใน session เดียว · race ข้าม connection อยู่ไฟล์ integration
# ═══════════════════════════════════════════════════════════════════════════


def _record_locks(monkeypatch: pytest.MonkeyPatch) -> list[uuid.UUID]:
    from app.repositories import poster_repository

    calls: list[uuid.UUID] = []
    original = poster_repository.get_for_update

    async def spy(session, poster_id):
        calls.append(poster_id)
        return await original(session, poster_id)

    monkeypatch.setattr(poster_repository, "get_for_update", spy)
    return calls


def _after_the_lock(monkeypatch: pytest.MonkeyPatch, change) -> None:
    """ให้ `change(session, poster_id)` เกิดทันทีหลังได้ล็อก (ก่อนที่ขั้นเขียนจะอ่านสถานะซ้ำ)"""
    from app.repositories import poster_repository

    original = poster_repository.get_for_update

    async def lock_then_change(session, poster_id):
        locked = await original(session, poster_id)
        await change(session, poster_id)
        return locked

    monkeypatch.setattr(poster_repository, "get_for_update", lock_then_change)


async def test_every_poster_in_the_manifest_is_locked_in_id_order_and_dry_run_locks_nothing(
    tmp_path: Path,
    server: FakeObjectServer,
    db_session: AsyncSession,
    use_test_session: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ids = [await _poster(db_session) for _ in range(3)]
    manifest, _ = published_manifest(
        tmp_path,
        server,
        _spec(
            *(
                (pid, {"front.jpg": make_image(seed=i)})
                for i, pid in enumerate(reversed(ids))
            )
        ),
    )
    locks = _record_locks(monkeypatch)
    await run(_args(manifest, commit=False), "test", now=NOW)
    assert locks == []
    await run(_args(manifest, commit=True), "test", now=NOW)
    assert locks == sorted(ids, key=str)


async def test_a_picture_added_by_someone_else_after_the_lock_stops_the_write(
    tmp_path: Path,
    server: FakeObjectServer,
    db_session: AsyncSession,
    use_test_session: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pid, bystander = await _poster(db_session), await _poster(db_session)
    manifest, _ = published_manifest(
        tmp_path,
        server,
        _spec(
            (pid, {"front.jpg": make_image()}),
            (bystander, {"front.jpg": make_image(seed=4)}),
        ),
    )
    await db_session.commit()

    async def someone_adds_an_image(session, poster_id):
        if poster_id == pid:
            await _put_old_image(session, poster_id, "00-sneaked.jpg")

    _after_the_lock(monkeypatch, someone_adds_an_image)
    with pytest.raises(PlanChangedUnderLock, match="dry-run ใหม่"):
        await run(_args(manifest, commit=True), "test", now=NOW)
    assert await _images(db_session, bystander) == []  # ไม่เขียนแม้ใบที่ไม่เปลี่ยน


@pytest.mark.parametrize("hold", HOLDS)
async def test_a_poster_held_between_the_gate_and_the_lock_is_refused_under_the_lock(
    hold: str,
    tmp_path: Path,
    server: FakeObjectServer,
    db_session: AsyncSession,
    use_test_session: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    poster = await _make_poster(db_session, image_kind=None)
    pid = poster.id
    manifest, _ = published_manifest(
        tmp_path, server, _spec((pid, {"front.jpg": make_image()}))
    )
    await db_session.commit()

    async def someone_holds_it(session, poster_id):
        await HOLDS[hold](session, await session.get(Poster, poster_id))

    _after_the_lock(monkeypatch, someone_holds_it)
    with pytest.raises(PlanChangedUnderLock):
        await run(_args(manifest, commit=True), "test", now=NOW)
    assert await _images(db_session, pid) == []


async def test_a_poster_deleted_between_the_gate_and_the_lock_is_refused(
    tmp_path: Path,
    server: FakeObjectServer,
    db_session: AsyncSession,
    use_test_session: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.repositories import poster_repository

    pid = await _poster(db_session)
    manifest, _ = published_manifest(
        tmp_path, server, _spec((pid, {"front.jpg": make_image()}))
    )

    async def gone(session, poster_id):
        return None

    monkeypatch.setattr(poster_repository, "get_for_update", gone)
    with pytest.raises(PlanChangedUnderLock, match="หายไป"):
        await run(_args(manifest, commit=True), "test", now=NOW)


async def test_a_failed_commit_leaves_the_session_usable_and_the_images_untouched(
    tmp_path: Path,
    server: FakeObjectServer,
    db_session: AsyncSession,
    use_test_session: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """ล้มกลางทางหลังลบไปแล้ว → rollback ทั้งก้อน (ลบก็กลับมา — ทรานแซกชันเดียว)"""
    pid = await _poster(db_session)
    await _put_old_image(db_session, pid, "00-old.jpg")
    manifest, _ = published_manifest(
        tmp_path, server, _spec((pid, {"front.jpg": make_image()}))
    )
    await db_session.commit()
    before = await _images(db_session, pid)

    real_flush = db_session.flush
    calls = {"n": 0}

    async def second_flush_blows_up(*a, **k):
        calls["n"] += 1
        if calls["n"] == 2:  # หลังลบ (flush ที่ 1) ก่อนเพิ่มจะเสร็จ
            raise RuntimeError("boom")
        return await real_flush(*a, **k)

    monkeypatch.setattr(db_session, "flush", second_flush_blows_up)
    with pytest.raises(RuntimeError):
        await run(_args(manifest, commit=True), "test", now=NOW)
    monkeypatch.undo()
    assert await _images(db_session, pid) == before


# ═══════════════════════════════════════════════════════════════════════════
# production — ด่าน ①–⑧ · intent → ล็อก → committed · audit เก็บ key ที่ถอด (A10-D1 · D6)
# ═══════════════════════════════════════════════════════════════════════════


def _prod_args(manifest: Path, tmp_path: Path, **over: Any) -> argparse.Namespace:
    base: dict[str, Any] = dict(
        target="production",
        actor=PRODUCTION_ACTOR_EMAIL,
        audit_log=str(tmp_path / "audit" / "photo.jsonl"),
    )
    base.update(over)
    return _args(manifest, **base)


def _lines(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


async def _production_round(
    tmp_path, server, db_session, monkeypatch, capsys, *, old_images: int = 2
):
    await _make_production_admin(db_session)
    _setup_production_environment(monkeypatch, tmp_path, at=NOW)
    pid = await _poster(db_session)
    old_keys = [
        await _put_old_image(db_session, pid, f"0{i}-old.jpg", sort_order=i)
        for i in range(old_images)
    ]
    manifest, entries = published_manifest(
        tmp_path,
        server,
        _spec((pid, {"front.jpg": make_image(), "back.jpg": make_image(seed=2)})),
    )
    await db_session.commit()
    return pid, old_keys, manifest, entries


async def test_on_production_a_dry_run_passes_the_gate_prints_the_hash_and_writes_nothing(
    tmp_path: Path,
    server: FakeObjectServer,
    db_session: AsyncSession,
    use_test_session: None,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    pid, _, manifest, _ = await _production_round(
        tmp_path, server, db_session, monkeypatch, capsys
    )
    before = await _images(db_session, pid)
    assert (
        await run(_prod_args(manifest, tmp_path), "test [--target production]", now=NOW)
        == 0
    )
    assert len(_extract_plan_hash(capsys.readouterr().out)) == 64
    assert await _images(db_session, pid) == before
    assert not (tmp_path / "audit" / "photo.jsonl").exists()


async def test_a_wrong_actor_is_refused_by_the_gate_before_anything_is_written(
    tmp_path: Path,
    server: FakeObjectServer,
    db_session: AsyncSession,
    use_test_session: None,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """ตัวฆ่า mutant "ตัดจุดเรียก `production_gate()`" — ไม่มีด่าน = ผ่านทั้งที่ไม่ใช่แอดมิน"""
    pid, _, manifest, _ = await _production_round(
        tmp_path, server, db_session, monkeypatch, capsys
    )
    before = await _images(db_session, pid)
    with pytest.raises(PrecheckError):
        await run(
            _prod_args(
                manifest,
                tmp_path,
                actor="nobody@example.test",
                commit=True,
                plan_hash="0" * 64,
            ),
            "test",
            now=NOW,
        )
    assert await _images(db_session, pid) == before
    assert "plan-hash" not in capsys.readouterr().out  # hash ไม่โผล่ถ้าด่านไม่ผ่าน


async def test_a_plan_hash_that_does_not_match_this_run_is_refused(
    tmp_path: Path,
    server: FakeObjectServer,
    db_session: AsyncSession,
    use_test_session: None,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    pid, _, manifest, _ = await _production_round(
        tmp_path, server, db_session, monkeypatch, capsys
    )
    before = await _images(db_session, pid)
    with pytest.raises(PrecheckError, match="plan-hash"):
        await run(
            _prod_args(
                manifest,
                tmp_path,
                commit=True,
                plan_hash="f" * 64,
                backup_ref=str(tmp_path / "backups" / "prod.dump"),
            ),
            "test",
            now=NOW,
        )
    assert await _images(db_session, pid) == before


async def test_a_database_change_after_the_dry_run_invalidates_the_plan_hash(
    tmp_path: Path,
    server: FakeObjectServer,
    db_session: AsyncSession,
    use_test_session: None,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    pid, _, manifest, _ = await _production_round(
        tmp_path, server, db_session, monkeypatch, capsys
    )
    await run(_prod_args(manifest, tmp_path), "test", now=NOW)
    plan_hash = _extract_plan_hash(capsys.readouterr().out)
    await _put_old_image(
        db_session, pid, "05-late.jpg", PosterImageKind.DEFECT, 205
    )  # DB ขยับหลัง dry-run
    _advance_totp(monkeypatch, at=NOW + timedelta(seconds=30))
    with pytest.raises(PrecheckError, match="plan-hash"):
        await run(
            _prod_args(
                manifest,
                tmp_path,
                commit=True,
                plan_hash=plan_hash,
                backup_ref=str(tmp_path / "backups" / "prod.dump"),
            ),
            "test",
            now=NOW,
        )


async def test_the_manifest_bytes_are_bound_into_the_plan_hash(
    tmp_path: Path,
    server: FakeObjectServer,
    db_session: AsyncSession,
    use_test_session: None,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _, _, manifest, _ = await _production_round(
        tmp_path, server, db_session, monkeypatch, capsys
    )
    await run(_prod_args(manifest, tmp_path), "test", now=NOW)
    first = _extract_plan_hash(capsys.readouterr().out)
    manifest.write_bytes(manifest.read_bytes() + b"\n\n")  # เนื้อเดียวกันแต่ไบต์ต่าง
    _advance_totp(monkeypatch, at=NOW + timedelta(seconds=30))
    await run(_prod_args(manifest, tmp_path), "test", now=NOW)
    assert _extract_plan_hash(capsys.readouterr().out) != first


async def test_a_full_production_commit_writes_intent_then_committed_with_the_removed_keys(
    tmp_path: Path,
    server: FakeObjectServer,
    db_session: AsyncSession,
    use_test_session: None,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    pid, old_keys, manifest, entries = await _production_round(
        tmp_path, server, db_session, monkeypatch, capsys
    )
    await run(_prod_args(manifest, tmp_path), "test", now=NOW)
    plan_hash = _extract_plan_hash(capsys.readouterr().out)
    _advance_totp(monkeypatch, at=NOW + timedelta(seconds=30))

    rc = await run(
        _prod_args(
            manifest,
            tmp_path,
            commit=True,
            plan_hash=plan_hash,
            backup_ref=str(tmp_path / "backups" / "prod.dump"),
        ),
        "test [--target production]",
        now=NOW,
    )

    assert rc == 0
    assert {r[0] for r in await _images(db_session, pid)} == {
        e.storage_key for e in entries
    }
    intent, committed = _lines(tmp_path / "audit" / "photo.jsonl")
    assert (intent["phase"], committed["phase"]) == ("intent", "committed")
    assert intent["lane"] == committed["lane"] == "photo"
    assert committed["plan_hash"] == plan_hash
    assert committed["file_sha256"] == hashlib.sha256(manifest.read_bytes()).hexdigest()
    assert committed["rows_written"] == len(old_keys) + len(entries)
    # A10-D6 — key ที่ถอดต่อใบ อยู่ที่ระดับ record ของ lane (ทั้ง intent และ committed)
    assert committed["removed_keys"] == {str(pid): sorted(old_keys)}
    assert intent["removed_keys"] == committed["removed_keys"]
    # ไม่มี URL/อีเมล/key ของรูปใหม่ใน audit (security-baseline §2 · A5-D3)
    text = (tmp_path / "audit" / "photo.jsonl").read_text(encoding="utf-8")
    assert PRODUCTION_ACTOR_EMAIL not in text and "http" not in text
    assert all(e.storage_key not in text for e in entries)


async def test_a_poster_with_nothing_removed_adds_no_removed_keys_entry(
    tmp_path: Path,
    server: FakeObjectServer,
    db_session: AsyncSession,
    use_test_session: None,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    pid, _, manifest, _ = await _production_round(
        tmp_path, server, db_session, monkeypatch, capsys, old_images=0
    )
    await run(_prod_args(manifest, tmp_path), "test", now=NOW)
    plan_hash = _extract_plan_hash(capsys.readouterr().out)
    _advance_totp(monkeypatch, at=NOW + timedelta(seconds=30))
    await run(
        _prod_args(
            manifest,
            tmp_path,
            commit=True,
            plan_hash=plan_hash,
            backup_ref=str(tmp_path / "backups" / "prod.dump"),
        ),
        "test",
        now=NOW,
    )
    assert _lines(tmp_path / "audit" / "photo.jsonl")[-1]["removed_keys"] == {}


async def test_on_production_the_lock_is_taken_only_after_every_human_gate(
    tmp_path: Path,
    server: FakeObjectServer,
    db_session: AsyncSession,
    use_test_session: None,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A10-D5 — ห้ามถือล็อกระหว่างรอคนกรอก TOTP/พิมพ์ชื่อ target · และ GET ตรวจ object เกิดก่อนล็อก"""
    pid, _, manifest, _ = await _production_round(
        tmp_path, server, db_session, monkeypatch, capsys
    )
    await run(_prod_args(manifest, tmp_path), "test", now=NOW)
    plan_hash = _extract_plan_hash(capsys.readouterr().out)
    _advance_totp(monkeypatch, at=NOW + timedelta(seconds=30))

    events: list[str] = []
    code_prompt = gate.getpass.getpass
    monkeypatch.setattr(
        gate.getpass,
        "getpass",
        lambda prompt="": events.append("totp") or code_prompt(prompt),
    )
    typed = __import__("builtins").input
    monkeypatch.setattr(
        "builtins.input", lambda prompt="": events.append("typed") or typed(prompt)
    )
    original_fetch = mod.fetch
    monkeypatch.setattr(
        mod,
        "fetch",
        lambda url, limit: events.append("get") or original_fetch(url, limit=limit),
    )
    from app.repositories import poster_repository

    original_lock = poster_repository.get_for_update

    async def spy(session, poster_id):
        events.append("lock")
        return await original_lock(session, poster_id)

    monkeypatch.setattr(poster_repository, "get_for_update", spy)
    audit_path = tmp_path / "audit" / "photo.jsonl"
    import scripts._audit as audit_mod

    real_append = audit_mod.append_audit_line

    def spy_append(path, record):
        events.append(f"audit:{record['phase']}")
        return real_append(path, record)

    monkeypatch.setattr(audit_mod, "append_audit_line", spy_append)

    rc = await run(
        _prod_args(
            manifest,
            tmp_path,
            commit=True,
            plan_hash=plan_hash,
            backup_ref=str(tmp_path / "backups" / "prod.dump"),
        ),
        "test",
        now=NOW,
    )

    assert rc == 0
    assert audit_path.exists()
    human = max(i for i, e in enumerate(events) if e in ("totp", "typed"))
    assert events.index("get") < events.index("lock")
    assert (
        human
        < events.index("audit:intent")
        < events.index("lock")
        < events.index("audit:committed")
    )
    assert events.count("lock") == 1


async def test_a_change_found_under_the_lock_rolls_back_and_audits_failed_not_committed(
    tmp_path: Path,
    server: FakeObjectServer,
    db_session: AsyncSession,
    use_test_session: None,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    pid, old_keys, manifest, _ = await _production_round(
        tmp_path, server, db_session, monkeypatch, capsys
    )
    await run(_prod_args(manifest, tmp_path), "test", now=NOW)
    plan_hash = _extract_plan_hash(capsys.readouterr().out)
    _advance_totp(monkeypatch, at=NOW + timedelta(seconds=30))

    async def reserved(session, poster_id):
        await session.execute(
            Poster.__table__.update()
            .where(Poster.id == poster_id)
            .values(status=PosterStatus.reserved)
        )

    _after_the_lock(monkeypatch, reserved)
    with pytest.raises(PlanChangedUnderLock):
        await run(
            _prod_args(
                manifest,
                tmp_path,
                commit=True,
                plan_hash=plan_hash,
                backup_ref=str(tmp_path / "backups" / "prod.dump"),
            ),
            "test",
            now=NOW,
        )
    assert [r["phase"] for r in _lines(tmp_path / "audit" / "photo.jsonl")] == [
        "intent",
        "failed",
    ]
    assert (
        _lines(tmp_path / "audit" / "photo.jsonl")[-1]["error"]
        == "PlanChangedUnderLock"
    )
    assert {r[0] for r in await _images(db_session, pid)} == set(old_keys)


async def test_if_the_intent_line_cannot_be_written_the_database_is_not_touched(
    tmp_path: Path,
    server: FakeObjectServer,
    db_session: AsyncSession,
    use_test_session: None,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from scripts._audit import AuditWriteFailed
    import scripts._audit as audit_mod

    pid, old_keys, manifest, _ = await _production_round(
        tmp_path, server, db_session, monkeypatch, capsys
    )
    await run(_prod_args(manifest, tmp_path), "test", now=NOW)
    plan_hash = _extract_plan_hash(capsys.readouterr().out)
    _advance_totp(monkeypatch, at=NOW + timedelta(seconds=30))

    def refuse(path, record):
        raise AuditWriteFailed("disk full")

    monkeypatch.setattr(audit_mod, "append_audit_line", refuse)
    locks = _record_locks(monkeypatch)
    rc = await run(
        _prod_args(
            manifest,
            tmp_path,
            commit=True,
            plan_hash=plan_hash,
            backup_ref=str(tmp_path / "backups" / "prod.dump"),
        ),
        "test",
        now=NOW,
    )
    assert rc == 1 and locks == []
    assert {r[0] for r in await _images(db_session, pid)} == set(old_keys)


async def test_the_dev_and_sit_targets_write_no_audit_file(
    tmp_path: Path,
    server: FakeObjectServer,
    db_session: AsyncSession,
    use_test_session: None,
) -> None:
    pid = await _poster(db_session)
    manifest, _ = published_manifest(
        tmp_path, server, _spec((pid, {"front.jpg": make_image()}))
    )
    await run(
        _args(manifest, commit=True, audit_log=str(tmp_path / "a.jsonl")),
        "test",
        now=NOW,
    )
    assert not (tmp_path / "a.jsonl").exists()


# ═══════════════════════════════════════════════════════════════════════════
# CLI + ตัวไฟล์เอง
# ═══════════════════════════════════════════════════════════════════════════


def test_the_target_help_no_longer_says_production_is_closed_for_this_lane(
    monkeypatch, capsys
) -> None:
    monkeypatch.setattr("sys.argv", ["photo_entry.py", "--help"])
    with pytest.raises(SystemExit):
        mod.main()
    help_text = capsys.readouterr().out
    assert "ยังไม่เปิด" not in help_text and "BL-153" not in help_text
    assert "A10-D1" in help_text and "--manifest" in help_text


def test_the_manifest_flag_has_no_default_and_production_requires_an_actor(
    monkeypatch, capsys
) -> None:
    monkeypatch.setattr("sys.argv", ["photo_entry.py"])
    with pytest.raises(SystemExit) as exc:
        mod.main()
    assert exc.value.code == 2 and "--manifest" in capsys.readouterr().err
    monkeypatch.setattr(
        "sys.argv", ["photo_entry.py", "--manifest", "x.csv", "--target", "production"]
    )
    with pytest.raises(SystemExit) as exc:
        mod.main()
    assert exc.value.code == 2 and "--actor" in capsys.readouterr().err


def test_the_lane_is_open_on_production_and_is_called_photo() -> None:
    assert mod.LANE == "photo" and mod.LANE in gate.PRODUCTION_LANES


def test_the_file_writes_only_poster_images_and_never_sends_an_empty_digest() -> None:
    import ast

    source = Path(mod.__file__).read_text(encoding="utf-8")
    assert 'plans_digest=""' not in source and "plans_digest=digest" in source
    tree = ast.parse(source)
    called = {
        node.func.id
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
    } | {
        node.func.attr
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr in {"update", "merge", "bulk_update_mappings"}
    }
    # ไม่มีทางเขียน `posters`: ไม่มี update/insert/setattr/สร้าง Poster — เขียนได้แค่ delete + add(PosterImage)
    assert not called & {
        "update",
        "insert",
        "setattr",
        "Poster",
        "merge",
        "bulk_update_mappings",
    }
    deletes = [
        n
        for n in ast.walk(tree)
        if isinstance(n, ast.Call) and getattr(n.func, "id", None) == "delete"
    ]
    assert len(deletes) == 1 and deletes[0].args[0].id == "PosterImage"


# ═══════════════════════════════════════════════════════════════════════════
# INF-59 critic รอบ 1 — เคสที่ใบเดียวมีทั้ง "คง" และ "ถอด" · plan-hash แบบสลับแถว
# ═══════════════════════════════════════════════════════════════════════════


async def test_a_poster_that_keeps_one_picture_and_drops_another_keeps_the_kept_rows_id(
    tmp_path: Path,
    server: FakeObjectServer,
    db_session: AsyncSession,
    use_test_session: None,
) -> None:
    """ขั้นอัปจริง front+back แล้วรันด้วย front อย่างเดียว — แถว front ต้องเป็นแถวเดิม (id เท่าเดิม)
    ถ้าโค้ดลบทุกรูปของใบแล้วเพิ่มใหม่ทั้งชุด id จะเปลี่ยน"""
    pid = await _poster(db_session)
    both, entries = published_manifest(
        tmp_path,
        server,
        _spec((pid, {"front.jpg": make_image(), "back.jpg": make_image(seed=2)})),
        name="both.csv",
    )
    await run(_args(both, commit=True), "test", now=NOW)
    front_key = next(e.storage_key for e in entries if e.kind == "FRONT")
    back_key = next(e.storage_key for e in entries if e.kind == "BACK")
    front_id = (
        await db_session.execute(
            select(PosterImage.id).where(PosterImage.storage_key == front_key)
        )
    ).scalar_one()

    only_front, _ = published_manifest(
        tmp_path, server, _spec((pid, {"front.jpg": make_image()})), name="front.csv"
    )
    await run(_args(only_front, commit=True), "test", now=NOW)

    rows = await _images(db_session, pid)
    assert [r[0] for r in rows] == [front_key] and back_key not in {r[0] for r in rows}
    assert (
        await db_session.execute(
            select(PosterImage.id).where(PosterImage.storage_key == front_key)
        )
    ).scalar_one() == front_id


def _gone(image_id: int, key: str) -> mod.ExistingImage:
    return mod.ExistingImage(uuid.UUID(int=image_id), key, "BACK", 100, False, 1, 1)


@pytest.mark.parametrize(
    "other",
    [_gone(2, "k1"), _gone(1, "k2"), _gone(2, "k2")],
    ids=["other_id", "other_key", "other_both"],
)
def test_swapping_the_row_to_be_removed_for_another_row_changes_the_digest(
    other,
) -> None:
    entries = [_entry(0, sha="a")]
    first = mod.plan_poster(PID, entries, _state(_gone(1, "k1")))
    second = mod.plan_poster(PID, entries, _state(other))
    assert len(first.remove) == len(second.remove) == 1
    assert mod._plan_digest_input([first]) != mod._plan_digest_input([second])


async def test_swapping_one_database_row_for_another_after_the_dry_run_invalidates_the_hash(
    tmp_path: Path,
    server: FakeObjectServer,
    db_session: AsyncSession,
    use_test_session: None,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """จำนวนแถวที่จะถอดเท่าเดิม แต่เป็นคนละแถว — hash ต้องเปลี่ยน"""
    pid, old_keys, manifest, _ = await _production_round(
        tmp_path, server, db_session, monkeypatch, capsys, old_images=1
    )
    await run(_prod_args(manifest, tmp_path), "test", now=NOW)
    plan_hash = _extract_plan_hash(capsys.readouterr().out)
    await db_session.execute(delete(PosterImage).where(PosterImage.poster_id == pid))
    await _put_old_image(db_session, pid, "00-swapped-in.jpg")
    await db_session.commit()
    _advance_totp(monkeypatch, at=NOW + timedelta(seconds=30))
    with pytest.raises(PrecheckError, match="plan-hash"):
        await run(
            _prod_args(
                manifest,
                tmp_path,
                commit=True,
                plan_hash=plan_hash,
                backup_ref=str(tmp_path / "backups" / "prod.dump"),
            ),
            "test",
            now=NOW,
        )
    assert old_keys[0] not in {r[0] for r in await _images(db_session, pid)}


async def test_a_manifest_size_that_disagrees_with_the_object_is_refused_even_when_the_hash_matches(
    tmp_path: Path, server: FakeObjectServer, db_session: AsyncSession
) -> None:
    import dataclasses

    pid = await _poster(db_session)
    _, entries = published_manifest(
        tmp_path, server, _spec((pid, {"front.jpg": make_image()}))
    )
    lying = dataclasses.replace(entries[0], size_bytes=entries[0].size_bytes + 5)
    with pytest.raises(PrecheckError, match="ขนาดไม่ตรง"):
        mod.verify_objects([lying])


def test_an_integrity_error_while_writing_is_not_reported_as_a_connection_failure(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    from sqlalchemy.exc import IntegrityError

    async def boom(*_a, **_k):
        raise IntegrityError("stmt", {}, Exception("duplicate key value secret-detail"))

    monkeypatch.setattr(mod, "_load_env", lambda target: None)
    monkeypatch.setattr(mod, "assert_target", lambda url, target: "db/test")
    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://u:p@127.0.0.1/x")
    monkeypatch.setattr(mod, "run", boom)
    monkeypatch.setattr(
        "sys.argv", ["photo_entry.py", "--manifest", str(tmp_path / "m.csv")]
    )
    assert mod.main() == 1
    err = capsys.readouterr().err
    assert (
        "ต่อ database ไม่ได้" not in err
        and "rollback" in err
        and "IntegrityError" in err
    )
    assert "secret-detail" not in err


async def test_every_fetch_sends_a_user_agent_that_the_cdn_does_not_block(
    tmp_path: Path, server: FakeObjectServer, db_session: AsyncSession
) -> None:
    """Cloudflare จริงตอบ 403 ให้ `Python-urllib/*` — ตัว server ปลอมจำลองกฎเดียวกัน"""
    import urllib.error
    import urllib.request

    pid = await _poster(db_session)
    _, entries = published_manifest(
        tmp_path, server, _spec((pid, {"front.jpg": make_image()}))
    )
    url = f"{server.base_url}/{entries[0].storage_key}"
    with pytest.raises(urllib.error.HTTPError) as exc:
        urllib.request.urlopen(url)  # noqa: S310 — UA เริ่มต้นของ urllib
    assert exc.value.code == 403
    assert (
        mod.fetch(url, limit=entries[0].size_bytes)
        == server.objects[entries[0].storage_key]
    )
