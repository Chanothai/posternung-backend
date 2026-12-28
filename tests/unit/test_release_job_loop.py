"""INF-61 — ลูปของตัวปล่อยการจองที่หมดเวลา · lifespan · ขอบเขต import · config

ไม่แตะ DB — งานหนึ่งรอบถูกแทนด้วยตัวปลอมที่นับ/ล้ม · **ไม่มี sleep ที่เดาเวลา**:
เทสรอ `asyncio.Event` ที่ตัวปลอมตั้งเอง (เพดาน 5 วินาทีมีไว้ให้เทสล้มแทนที่จะค้าง)
"""

from __future__ import annotations

import ast
import asyncio
import logging
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from app import main as app_main
from app.core.config import Settings, settings
from app.jobs import release_expired_reservations as job

REPO_ROOT = Path(__file__).resolve().parents[2]
JOBS_DIR = REPO_ROOT / "app" / "jobs"


async def _wait(event: asyncio.Event) -> None:
    await asyncio.wait_for(event.wait(), 5)


# ══════════════════════════════════════════════════════════════════════════
# ลูป
# ══════════════════════════════════════════════════════════════════════════


async def test_a_failing_round_is_caught_logged_and_the_loop_keeps_going(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger="app.jobs")
    calls: list[object] = []
    second_round_ran = asyncio.Event()

    async def _round(session_factory, *, at):
        calls.append(at)
        if len(calls) == 1:
            raise ConnectionError("SECRET-db-host-and-password")  # DB หลุดทั้งรอบ
        second_round_ran.set()
        return job.RoundResult(released=0, failed=0)

    monkeypatch.setattr(job, "release_expired_once", _round)
    task = asyncio.create_task(job.run_release_loop(object(), interval_seconds=0.001))
    try:
        await _wait(second_round_ran)  # รอบที่สองเกิดขึ้น = ลูปรอดจากรอบแรกที่ล้ม
    finally:
        task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    logged = "\n".join(r.getMessage() for r in caplog.records)
    assert "ConnectionError" in logged
    assert "SECRET-db-host-and-password" not in logged
    assert all(r.exc_info is None and not r.exc_text for r in caplog.records)


async def test_cancellation_escapes_the_loop_even_in_the_middle_of_a_round(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    in_round = asyncio.Event()

    async def _round(session_factory, *, at):
        in_round.set()
        await asyncio.Event().wait()  # ค้างกลางรอบจนถูก cancel

    monkeypatch.setattr(job, "release_expired_once", _round)
    task = asyncio.create_task(job.run_release_loop(object(), interval_seconds=60))
    await _wait(in_round)

    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, 5)
    assert task.cancelled()


async def test_the_clock_is_read_once_per_round_and_passed_down(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list = []
    two_rounds = asyncio.Event()

    async def _round(session_factory, *, at):
        seen.append(at)
        if len(seen) == 2:
            two_rounds.set()
        return job.RoundResult(0, 0)

    monkeypatch.setattr(job, "release_expired_once", _round)
    task = asyncio.create_task(job.run_release_loop(object(), interval_seconds=0.001))
    try:
        await _wait(two_rounds)
    finally:
        task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert all(at.tzinfo is not None for at in seen)  # timezone-aware (UTC)
    assert seen[0] <= seen[1]


async def test_the_loop_announces_itself_and_waits_the_configured_interval(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """คาบที่ถูกมองข้าม = busy loop ที่ล็อกทุกใบที่จองอยู่ไม่หยุด · เทสที่ใช้คาบจิ๋วจับไม่ได้"""
    caplog.set_level(logging.INFO, logger="app.jobs")
    slept: list[float] = []

    async def _round(session_factory, *, at):
        return job.RoundResult(0, 0)

    async def _sleep(seconds: float) -> None:
        slept.append(seconds)
        raise asyncio.CancelledError

    monkeypatch.setattr(job, "release_expired_once", _round)
    monkeypatch.setattr(job, "asyncio", SimpleNamespace(sleep=_sleep))
    with pytest.raises(asyncio.CancelledError):
        await job.run_release_loop(object(), interval_seconds=60)

    assert slept == [60]
    assert [r.getMessage() for r in caplog.records] == [
        "reservation release loop started interval_seconds=60"
    ]


# ══════════════════════════════════════════════════════════════════════════
# lifespan = ผู้เริ่ม/ผู้หยุดเท่านั้น
# ══════════════════════════════════════════════════════════════════════════


@pytest.fixture
def fake_loop(monkeypatch: pytest.MonkeyPatch):
    """แทน `run_release_loop` ด้วยตัวที่บันทึกการเริ่ม/การถูก cancel"""

    class _Spy:
        started = asyncio.Event()
        cancelled = False
        interval = None

    spy = _Spy()
    spy.started = asyncio.Event()

    async def _loop(session_factory, *, interval_seconds, cancel_grace_minutes):
        spy.interval = interval_seconds
        spy.cancel_grace_minutes = cancel_grace_minutes
        spy.started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            spy.cancelled = True
            raise

    monkeypatch.setattr(app_main, "run_release_loop", _loop)
    return spy


@pytest.fixture(autouse=True)
def _restore_job_logger():
    job_logger = logging.getLogger("app.jobs")
    handlers, level = list(job_logger.handlers), job_logger.level
    yield
    job_logger.handlers[:] = handlers
    job_logger.setLevel(level)


async def test_interval_zero_starts_no_task(
    monkeypatch: pytest.MonkeyPatch, fake_loop
) -> None:
    monkeypatch.setattr(settings, "RESERVATION_RELEASE_INTERVAL_SECONDS", 0)
    tasks_before = asyncio.all_tasks()

    async with app_main.lifespan(app_main.app):
        assert asyncio.all_tasks() == tasks_before
        await asyncio.sleep(0)  # ให้ task ที่ (ไม่ควร) ถูกสร้างได้เริ่ม
        assert not fake_loop.started.is_set()

    assert asyncio.all_tasks() == tasks_before


async def test_positive_interval_starts_the_loop_without_blocking_startup_and_stops_it_cleanly(
    monkeypatch: pytest.MonkeyPatch, fake_loop
) -> None:
    monkeypatch.setattr(settings, "RESERVATION_RELEASE_INTERVAL_SECONDS", 7)
    job_logger = logging.getLogger("app.jobs")
    job_logger.handlers.clear()
    job_logger.setLevel(logging.NOTSET)
    tasks_before = asyncio.all_tasks()

    # เข้า lifespan ได้ทั้งที่ลูปไม่มีวันจบ = การเริ่มไม่ถ่วงการรับ request
    # (timeout: ถ้าใครเปลี่ยนเป็น await ลูปตรง ๆ เทสต้องแดง ไม่ใช่ค้าง)
    async with asyncio.timeout(5), app_main.lifespan(app_main.app):
        await _wait(fake_loop.started)
        assert fake_loop.interval == 7
        assert not fake_loop.cancelled
        # AC-4 — uvicorn ไม่ตั้ง handler ให้ `app.*` ถ้า lifespan ไม่เปิด log นี้ บรรทัด
        # started/released จะหายจาก `docker logs` เงียบ ๆ
        assert job_logger.handlers
        assert job_logger.level == logging.INFO

    assert fake_loop.cancelled
    assert asyncio.all_tasks() == tasks_before  # ไม่มี task ค้าง


async def test_lifespan_stops_the_loop_even_when_the_app_body_raises(
    monkeypatch: pytest.MonkeyPatch, fake_loop
) -> None:
    monkeypatch.setattr(settings, "RESERVATION_RELEASE_INTERVAL_SECONDS", 7)

    with pytest.raises(RuntimeError, match="app crashed"):
        async with asyncio.timeout(5), app_main.lifespan(app_main.app):
            await _wait(fake_loop.started)
            raise RuntimeError("app crashed")

    assert fake_loop.cancelled


def test_enabling_job_logs_touches_only_the_app_jobs_logger() -> None:
    root_handlers = list(logging.getLogger().handlers)
    root_level = logging.getLogger().level

    app_main._make_job_logs_visible()
    app_main._make_job_logs_visible()  # เรียกซ้ำไม่เพิ่ม handler

    job_logger = logging.getLogger("app.jobs")
    assert len(job_logger.handlers) == 1
    assert job_logger.level == logging.INFO
    assert logging.getLogger().handlers == root_handlers
    assert logging.getLogger().level == root_level


# ══════════════════════════════════════════════════════════════════════════
# ขอบเขต import (A1-D2 · AC-7)
# ══════════════════════════════════════════════════════════════════════════


def _imported_roots(path: Path) -> set[str]:
    roots: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            roots.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            roots.add(node.module.split(".")[0])
    return roots


def test_jobs_package_has_python_files_to_check() -> None:
    # กัน AST test ข้างล่างผ่านเปล่า ๆ ถ้าโฟลเดอร์ถูกย้าย/ว่าง
    assert (JOBS_DIR / "release_expired_reservations.py").is_file()


@pytest.mark.parametrize("path", sorted(JOBS_DIR.glob("*.py")), ids=lambda p: p.name)
def test_jobs_modules_do_not_import_fastapi_or_starlette(path: Path) -> None:
    assert not _imported_roots(path) & {"fastapi", "starlette"}


def test_importing_the_job_does_not_pull_in_fastapi_transitively() -> None:
    """AST เห็นแค่ import ตรง ๆ — นี่ดูของที่ถูกลากเข้ามาจริงใน interpreter ใหม่"""
    code = (
        "import sys; sys.path.insert(0, '.'); "
        "import app.jobs.release_expired_reservations; "
        "bad = sorted(m for m in sys.modules if m.split('.')[0] in "
        "('fastapi', 'starlette')); "
        "print(bad); sys.exit(1 if bad else 0)"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stdout + result.stderr


# ══════════════════════════════════════════════════════════════════════════
# config
# ══════════════════════════════════════════════════════════════════════════


def _settings_kwargs(**overrides) -> dict:
    kwargs = {
        "ENVIRONMENT": "sit",
        "DATABASE_URL": "postgresql+asyncpg://user:pass@localhost:5432/db",
        "JWT_SECRET": "test-secret",
        "MEDIA_BASE_URL": "https://cdn.example.com",
    }
    kwargs.update(overrides)
    return kwargs


def test_release_interval_defaults_to_off() -> None:
    assert (
        Settings(
            _env_file=None, **_settings_kwargs()
        ).RESERVATION_RELEASE_INTERVAL_SECONDS
        == 0
    )


def test_release_interval_accepts_a_positive_value() -> None:
    s = Settings(
        _env_file=None, **_settings_kwargs(RESERVATION_RELEASE_INTERVAL_SECONDS=60)
    )
    assert s.RESERVATION_RELEASE_INTERVAL_SECONDS == 60


def test_negative_release_interval_is_rejected_at_boot() -> None:
    with pytest.raises(ValidationError, match="RESERVATION_RELEASE_INTERVAL_SECONDS"):
        Settings(
            _env_file=None, **_settings_kwargs(RESERVATION_RELEASE_INTERVAL_SECONDS=-1)
        )
