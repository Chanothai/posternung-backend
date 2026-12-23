"""🔴 INF-59 **AC-4 · AC-8** — ล็อก `posters` ของเส้นที่ 8 ชนกับการจองจริงข้าม connection

## ทำไมไม่ใช้ `db_session`

`db_session` ครอบทุกเทสด้วยทรานแซกชันเดียวบน connection เดียว ⇒ `SELECT ... FOR UPDATE` ไม่มีวันบล็อก
ตัวเอง และคอนเนกชันอื่นมองไม่เห็นข้อมูลที่มันสร้าง · ไฟล์นี้เปิด **คอนเนกชันจริงหลายตัว commit จริง**
แล้วเก็บกวาดเองด้วยป้าย (ทรง `test_reserve_listing_race.py`)

## สิ่งที่พิสูจน์ (และไม่พิสูจน์)

* ✅ การจอง (`order_service.reserve_listing()` ตัวจริง) ที่ commit ระหว่าง "ผ่านด่านสถานะ" กับ "ได้ล็อก" ·
  ขั้นเขียนแถวต้องเห็นและปฏิเสธ — 0 แถวถูกเขียน
* ✅ ขณะขั้นเขียนแถวถือล็อก การจองที่ยิงเข้ามาต้อง**รอจริง** (วัดได้ว่ายังไม่จบ ไม่ใช่เดาจากผลลัพธ์) แล้วจึงเห็น
  รูปชุดใหม่หลังขั้นเขียนแถว commit
* ✅ ผู้อ่านคู่ขนานบนคอนเนกชันอื่นไม่เห็นใบเหลือ `FRONT` 0 รูปที่จังหวะใดเลย — รวมจังหวะที่ลบไปแล้วแต่ยังไม่
  เพิ่ม (หยุดขั้นเขียนไว้ตรงนั้นเอง ไม่ใช่รอให้บังเอิญ)
* ❌ ไม่พิสูจน์ deadlock-free ทุกกรณี (ลำดับ `posters → orders` รักษาด้วยการรีวิว · ADR-0033 D3)
"""

from __future__ import annotations

import argparse
import asyncio
import uuid
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.config import settings
from app.models.enums import (
    PosterCondition,
    PosterImageKind,
    PosterStatus,
    ReservationStatus,
)
from app.models.platform import NotificationOutbox
from app.models.poster import Poster, PosterImage
from app.models.reservation import Reservation
from app.models.user import User
from app.repositories import poster_repository
from app.services import order_service
from scripts.seed import photo_entry as mod
from scripts.seed.photo_entry import PlanChangedUnderLock
from tests.conftest import TEST_DATABASE_URL
from tests.photo_support import FakeObjectServer, make_image, published_manifest
from tests.support import HOUSE_SELLER_ID

NOW = datetime(2026, 3, 3, 4, 0, tzinfo=UTC)
PUBLISHED_AT = datetime(2026, 1, 1, tzinfo=UTC)
# ป้ายสำหรับเก็บกวาด — ลบด้วยป้ายไม่ใช่ id (รอบที่ล้มกลางทาง seed จะไม่มี id ให้ลบ)
TITLE_MARKER = "INF59 photo race"
EMAIL_MARKER = "inf59-race-%@example.test"
OLD_KEYS = ("00-old-front.jpg", "01-old-front.jpg")


@pytest.fixture(autouse=True)
def _no_proxy(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    monkeypatch.setenv("no_proxy", "127.0.0.1")


async def _cleanup(engine) -> None:
    async with AsyncSession(engine, expire_on_commit=False) as session:
        user_ids = select(User.id).where(User.email.like(EMAIL_MARKER))
        poster_ids = select(Poster.id).where(Poster.title == TITLE_MARKER)
        await session.execute(
            delete(NotificationOutbox).where(
                NotificationOutbox.recipient_user_id.in_(user_ids)
            )
        )
        await session.execute(
            delete(Reservation).where(Reservation.poster_id.in_(poster_ids))
        )
        await session.execute(
            delete(Poster).where(Poster.title == TITLE_MARKER)
        )  # รูปตาม CASCADE
        await session.execute(delete(User).where(User.email.like(EMAIL_MARKER)))
        await session.commit()


async def _seed(engine) -> tuple[uuid.UUID, uuid.UUID]:
    async with AsyncSession(engine, expire_on_commit=False) as session:
        buyer = User(
            email=f"inf59-race-{uuid.uuid4().hex[:8]}@example.test", is_verified=True
        )
        session.add(buyer)
        await session.flush()
        poster = Poster(
            seller_id=HOUSE_SELLER_ID,
            approved_at=PUBLISHED_AT,
            title=TITLE_MARKER,
            price=Decimal("4500.00"),
            shipping_fee=Decimal("150.00"),
            condition_grade=PosterCondition.very_fine,
            status=PosterStatus.available,
            published_at=PUBLISHED_AT,
            verified_at=PUBLISHED_AT,
        )
        session.add(poster)
        await session.flush()
        for index, name in enumerate(OLD_KEYS):
            session.add(
                PosterImage(
                    poster_id=poster.id,
                    storage_key=f"posters/public/{poster.id}/{name}",
                    kind=PosterImageKind.FRONT,
                    sort_order=index,
                    is_primary=index == 0,
                )
            )
        await session.commit()
        return poster.id, buyer.id


@pytest.fixture
async def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """DB จริง + bucket ปลอม + `async_session_maker` ของ lane ชี้ที่ engine นี้ (commit จริง)"""
    engine = create_async_engine(TEST_DATABASE_URL)
    await _cleanup(engine)
    poster_id, buyer_id = await _seed(engine)
    import app.core.database as db_mod

    class Hooks:
        pause_after_first_flush = False
        paused = asyncio.Event()
        resume = asyncio.Event()
        fired = False

    class PausingSession(AsyncSession):
        async def flush(self, *args, **kwargs):
            await super().flush(*args, **kwargs)
            if Hooks.pause_after_first_flush and not Hooks.fired:
                Hooks.fired = True
                Hooks.paused.set()
                await Hooks.resume.wait()

    maker = async_sessionmaker(engine, class_=PausingSession, expire_on_commit=False)
    monkeypatch.setattr(db_mod, "async_session_maker", maker)
    with FakeObjectServer() as server:
        monkeypatch.setattr(settings, "MEDIA_BASE_URL", server.base_url)
        manifest, entries = published_manifest(
            tmp_path,
            server,
            {poster_id: {"front.jpg": make_image(), "back.jpg": make_image(seed=2)}},
        )
        try:
            yield engine, poster_id, buyer_id, manifest, entries, Hooks
        finally:
            await _cleanup(engine)
            await engine.dispose()


def _args(manifest: Path) -> argparse.Namespace:
    return argparse.Namespace(
        manifest=manifest,
        commit=True,
        target="dev",
        actor=None,
        plan_hash=None,
        audit_log=None,
        backup_ref=None,
    )


async def _keys(engine, poster_id) -> set[str]:
    async with AsyncSession(engine) as session:
        rows = await session.execute(
            select(PosterImage.storage_key).where(PosterImage.poster_id == poster_id)
        )
        return set(rows.scalars())


async def _reserve(engine, poster_id, buyer_id) -> None:
    async with AsyncSession(engine, expire_on_commit=False) as session:
        await order_service.reserve_listing(
            session, poster_id, buyer_user_id=buyer_id, at=NOW
        )
        await session.commit()


async def test_a_reservation_that_commits_between_the_gate_and_the_lock_stops_the_write(
    world, monkeypatch: pytest.MonkeyPatch
) -> None:
    engine, poster_id, buyer_id, manifest, _entries, _hooks = world
    old = await _keys(engine, poster_id)
    original = poster_repository.get_for_update
    calls = {"n": 0}

    async def reserve_then_lock(session, pid):
        calls["n"] += 1
        if calls["n"] == 1:
            await _reserve(
                engine, pid, buyer_id
            )  # คอนเนกชันอื่น · commit จริงก่อนเราได้ล็อก
        return await original(session, pid)

    monkeypatch.setattr(poster_repository, "get_for_update", reserve_then_lock)

    with pytest.raises(PlanChangedUnderLock):
        await mod.run(_args(manifest), "test", now=NOW)

    assert await _keys(engine, poster_id) == old  # 0 แถวถูกเขียน — ทั้งลบและเพิ่ม
    async with AsyncSession(engine) as session:
        status = (
            await session.execute(
                select(Reservation.status).where(Reservation.poster_id == poster_id)
            )
        ).scalar_one()
        assert status is ReservationStatus.active


async def test_while_the_lane_holds_the_lock_a_concurrent_reserve_really_waits_then_sees_the_new_pictures(
    world, monkeypatch: pytest.MonkeyPatch
) -> None:
    engine, poster_id, buyer_id, manifest, entries, _hooks = world
    original = poster_repository.get_for_update
    locked, release = asyncio.Event(), asyncio.Event()
    order: list[str] = []

    async def lock_then_wait(session, pid):
        locked_row = await original(session, pid)
        locked.set()
        await release.wait()
        return locked_row

    monkeypatch.setattr(poster_repository, "get_for_update", lock_then_wait)

    async def lane() -> int:
        try:
            return await mod.run(_args(manifest), "test", now=NOW)
        finally:
            order.append("lane")

    async def buyer() -> None:
        try:
            await _reserve(engine, poster_id, buyer_id)
        finally:
            order.append("reserve")

    lane_task = asyncio.create_task(lane())
    await asyncio.wait_for(locked.wait(), 20)
    reserve_task = asyncio.create_task(buyer())

    # ตัวควบคุม: ถ้า lane ไม่ได้ถือล็อกจริง การจองจะจบภายในมิลลิวินาที — ต้องยังไม่จบหลังรอ 1 วินาที
    done, _pending = await asyncio.wait({reserve_task}, timeout=1.0)
    assert (
        done == set()
    ), "การจองจบทั้งที่ lane ถือล็อกอยู่ — ล็อกไม่ทำงาน หรือเทสไม่ได้ชนกันจริง"

    release.set()
    assert await asyncio.wait_for(lane_task, 20) == 0
    await asyncio.wait_for(reserve_task, 20)

    assert order == ["lane", "reserve"]  # lane commit ก่อน แล้วการจองจึงผ่านไปได้
    assert await _keys(engine, poster_id) == {e.storage_key for e in entries}
    async with AsyncSession(engine) as session:
        status = (
            await session.execute(
                select(Reservation.status).where(Reservation.poster_id == poster_id)
            )
        ).scalar_one()
        assert status is ReservationStatus.active


async def test_a_parallel_reader_never_sees_a_poster_with_zero_front_photos(
    world,
) -> None:
    """AC-4 — หยุดขั้นเขียนไว้ตรงจังหวะ "ลบแล้ว · ยังไม่เพิ่ม" เอง แล้วให้ผู้อ่านบนอีกคอนเนกชันนับ FRONT"""
    engine, poster_id, _buyer_id, manifest, entries, hooks = world
    hooks.pause_after_first_flush = True

    async def front_count() -> int:
        async with AsyncSession(engine) as session:
            return (
                await session.execute(
                    select(func.count())
                    .select_from(PosterImage)
                    .where(
                        PosterImage.poster_id == poster_id,
                        PosterImage.kind == PosterImageKind.FRONT,
                    )
                )
            ).scalar_one()

    seen: list[int] = []
    stop = asyncio.Event()

    async def reader() -> None:
        while not stop.is_set():
            seen.append(await front_count())
            await asyncio.sleep(0.005)

    lane_task = asyncio.create_task(mod.run(_args(manifest), "test", now=NOW))
    await asyncio.wait_for(hooks.paused.wait(), 20)
    reader_task = asyncio.create_task(reader())
    # จังหวะที่ลบไปแล้วในทรานแซกชันของ lane (ยังไม่ commit) — ผู้อ่านต้องยังเห็นชุดเดิมครบ
    assert await front_count() == len(OLD_KEYS)
    await asyncio.sleep(0.2)
    hooks.resume.set()
    assert await asyncio.wait_for(lane_task, 20) == 0
    await asyncio.sleep(0.05)
    stop.set()
    await reader_task

    assert seen and min(seen) >= 1, seen
    assert await front_count() == sum(1 for e in entries if e.kind == "FRONT")
    assert await _keys(engine, poster_id) == {e.storage_key for e in entries}
