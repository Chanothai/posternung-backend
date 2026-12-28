"""INF-62 — ขั้นยกเลิกในลูปเดิม · การส่งค่าจาก config · ค่า config

ไม่แตะ DB — งานของสองขั้นถูกแทนด้วยตัวปลอม · ไม่มี sleep ที่เดาเวลา (รอ event)
"""

from __future__ import annotations

import asyncio
import logging

import pytest
from pydantic import ValidationError

from app import main as app_main
from app.core.config import Settings, settings
from app.jobs import cancel_unpaid_orders as cancel_job
from app.jobs import release_expired_reservations as job
from tests.unit.test_release_job_loop import (  # noqa: F401 (fixture)
    _restore_job_logger,
    _settings_kwargs,
    fake_loop,
)


async def _run_rounds(
    monkeypatch, *, grace: int, release=None, cancel=None, rounds: int = 2
) -> tuple[list, list]:
    """วนลูปจริง `rounds` รอบ คืน (at ของขั้นปล่อย, (at, grace, reported) ของขั้นยกเลิก)"""
    released_at: list = []
    cancel_calls: list = []
    done = asyncio.Event()

    async def _release(session_factory, *, at):
        released_at.append(at)
        if len(released_at) > rounds:
            done.set()
            await asyncio.Event().wait()
        if release:
            release()

    async def _cancel(session_factory, *, at, grace_minutes, reported):
        cancel_calls.append((at, grace_minutes, reported))
        if cancel:
            cancel()

    monkeypatch.setattr(job, "release_expired_once", _release)
    monkeypatch.setattr(job, "cancel_unpaid_once", _cancel)
    task = asyncio.create_task(
        job.run_release_loop(
            object(), interval_seconds=0.001, cancel_grace_minutes=grace
        )
    )
    try:
        await asyncio.wait_for(done.wait(), 5)
    finally:
        task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    return released_at[:rounds], cancel_calls


async def test_both_steps_of_a_round_share_one_clock_reading_and_one_warned_set(
    monkeypatch,
) -> None:
    released_at, calls = await _run_rounds(monkeypatch, grace=60)

    assert [at for at, _, _ in calls] == released_at
    assert [grace for _, grace, _ in calls] == [60, 60]
    assert calls[0][2] is calls[1][2]  # set เดิมข้ามรอบ = เตือนใบผิดปกติครั้งเดียว


async def test_grace_zero_never_calls_the_cancel_step(monkeypatch) -> None:
    _, calls = await _run_rounds(monkeypatch, grace=0)
    assert calls == []


def _boom():
    raise ConnectionError("SECRET-db-host-and-password")


@pytest.mark.parametrize("broken", ["release", "cancel"])
async def test_the_two_steps_fail_independently(monkeypatch, caplog, broken) -> None:
    caplog.set_level(logging.INFO, logger="app.jobs")

    released_at, calls = await _run_rounds(monkeypatch, grace=60, **{broken: _boom})

    assert len(released_at) == 2 and len(calls) == 2
    logged = "\n".join(r.getMessage() for r in caplog.records)
    name = "release" if broken == "release" else "unpaid cancel"
    assert f"{name} round failed error_class=ConnectionError" in logged
    assert "SECRET" not in logged
    assert all(r.exc_info is None and not r.exc_text for r in caplog.records)


async def test_the_loop_announces_the_cancel_step_only_when_it_is_on(
    monkeypatch, caplog
) -> None:
    caplog.set_level(logging.INFO, logger="app.jobs")
    await _run_rounds(monkeypatch, grace=60, rounds=1)
    assert "unpaid order cancel step enabled grace_minutes=60" in [
        r.getMessage() for r in caplog.records
    ]

    caplog.clear()
    await _run_rounds(monkeypatch, grace=0, rounds=1)
    assert "unpaid order cancel step" not in caplog.text


async def test_lifespan_passes_the_configured_grace_to_the_loop(
    monkeypatch, fake_loop  # noqa: F811
) -> None:
    monkeypatch.setattr(settings, "RESERVATION_RELEASE_INTERVAL_SECONDS", 7)
    monkeypatch.setattr(settings, "UNPAID_ORDER_CANCEL_GRACE_MINUTES", 45)

    async with asyncio.timeout(5), app_main.lifespan(app_main.app):
        await asyncio.wait_for(fake_loop.started.wait(), 5)

    assert fake_loop.cancel_grace_minutes == 45


def test_the_job_module_name_is_covered_by_the_app_jobs_logger() -> None:
    assert cancel_job.logger.name.startswith("app.jobs.")


@pytest.mark.parametrize("value, expected", [(None, 0), (0, 0), (60, 60)])
def test_grace_config_defaults_to_off(value, expected) -> None:
    extra = {} if value is None else {"UNPAID_ORDER_CANCEL_GRACE_MINUTES": value}
    loaded = Settings(_env_file=None, **_settings_kwargs(**extra))
    assert loaded.UNPAID_ORDER_CANCEL_GRACE_MINUTES == expected


def test_negative_grace_is_rejected_at_boot() -> None:
    with pytest.raises(ValidationError, match="UNPAID_ORDER_CANCEL_GRACE_MINUTES"):
        Settings(
            _env_file=None,
            **_settings_kwargs(UNPAID_ORDER_CANCEL_GRACE_MINUTES=-1),
        )
