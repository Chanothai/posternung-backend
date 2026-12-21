"""`make_split_sheet.py --target dev|sit` — INF-52 AC-4 (ปิด BL-165 · BL-168)

มิเรอร์ของ `test_make_correction_sheet_target.py` (INF-50) — ด่าน `--target dev|sit` ของ
ตัวสร้างใบงาน split ต้องเป็นด่านชุดเดียวกัน ไม่ผ่อนสักข้อ และไม่เปิด `production` ในเครื่องมือนี้
(ADR-0015 A3-D1 ข้อ 3) · ต่างกันตรงที่เส้นนี้บังคับ `--counts` (ไม่มี default) และ
`load_from_db()` คืนสามค่า · ผลนับถูก patch ที่ `load_counted_parent_ids` (ไฟล์ --counts
ไม่ถูกเปิดจริง — ตรรกะอ่านผลนับมีเทสของตัวเองที่ `test_make_split_sheet.py`)
"""

from __future__ import annotations

import ast
import inspect
import sys
import uuid
from pathlib import Path

import pytest

from scripts._production_gate import TARGETS as PRODUCTION_TARGETS
from scripts.seed import apply_suggestions as suggest_mod
from scripts.seed import make_split_sheet as mod
from scripts.seed import manual_entry as manual_mod
from tests.unit.test_make_split_sheet import _db_row

CLEAN_SIT_URL = "postgresql+asyncpg://u:p@db:5432/poster_nung_db_sit"
OTHER_SIT_URL = "postgresql+asyncpg://u:p@db:5432/somewhere_sit"
DEV_URL = "postgresql+asyncpg://u:p@localhost:5432/poster_nung_db"
SECRET_SIT_URL = "postgresql+asyncpg://u:s3cr3t/xyz@db:5432/poster_nung_db_sit"
FORBIDDEN_SUBSTRINGS = ("s3cr3t", "xyz", "postgresql", "@")


def _fake_env(monkeypatch, files: dict[str, dict[str, str]]) -> None:
    def fake(path: object) -> dict[str, str]:
        return files.get(getattr(path, "name", str(path)), {})

    monkeypatch.setattr(manual_mod, "_parse_env_file", fake)
    monkeypatch.setattr(suggest_mod, "_parse_env_file", fake)


def _argv(tmp_path: Path, *extra: str, out: Path | None = None) -> list[str]:
    out_path = out if out is not None else tmp_path / "split-entry.csv"
    return [
        "make_split_sheet.py",
        "--out",
        str(out_path),
        "--counts",
        str(tmp_path / "manual-entry.csv"),
        *extra,
    ]


def _no_counts(monkeypatch, ids: set | None = None) -> None:
    monkeypatch.setattr(mod, "load_counted_parent_ids", lambda _p: set(ids or ()))


def _unreachable_load_from_db() -> None:
    raise AssertionError("load_from_db() ถูกเรียกทั้งที่ด่านก่อนหน้าควรหยุดไว้แล้ว")


def _fake_load_from_db(posters: list[dict]):
    async def _fn():
        return posters, {}, {}

    return _fn


async def _raise_os_error() -> None:
    raise OSError("Connection refused")


# --------------------------------------------------------------------------
# 1 — production/prod/uat ถูกปฏิเสธที่ argparse ก่อนอ่านไฟล์ใด ๆ
# --------------------------------------------------------------------------


@pytest.mark.parametrize("bad_target", ["production", "prod", "uat"])
def test_target_outside_dev_sit_is_rejected_before_reading_any_env_file(
    monkeypatch, tmp_path: Path, bad_target: str
) -> None:
    load_env_calls: list[str] = []
    parse_env_calls: list[object] = []
    monkeypatch.setattr(mod, "_load_env", lambda t: load_env_calls.append(t))
    monkeypatch.setattr(
        suggest_mod, "_parse_env_file", lambda p: (parse_env_calls.append(p), {})[1]
    )
    monkeypatch.setattr(sys, "argv", _argv(tmp_path, "--target", bad_target))

    with pytest.raises(SystemExit) as exc:
        mod.main()

    assert exc.value.code == 2
    assert load_env_calls == []
    assert parse_env_calls == []


def test_target_choices_is_a_dev_sit_literal_subset_of_TARGETS() -> None:
    tree = ast.parse(inspect.getsource(mod))
    call = next(
        n
        for n in ast.walk(tree)
        if isinstance(n, ast.Call)
        and isinstance(n.func, ast.Attribute)
        and n.func.attr == "add_argument"
        and n.args
        and isinstance(n.args[0], ast.Constant)
        and n.args[0].value == "--target"
    )
    choices = next(kw for kw in call.keywords if kw.arg == "choices")
    assert isinstance(choices.value, ast.Tuple)
    values = tuple(elt.value for elt in choices.value.elts)
    assert values == ("dev", "sit")
    assert set(values) <= set(PRODUCTION_TARGETS)


def test_counts_is_required_and_has_no_default() -> None:
    """A8-D4 / BL-168 — ไม่มี default ที่ชี้ manual-entry.csv ของ dev อีกต่อไป"""
    tree = ast.parse(inspect.getsource(mod))
    call = next(
        n
        for n in ast.walk(tree)
        if isinstance(n, ast.Call)
        and isinstance(n.func, ast.Attribute)
        and n.func.attr == "add_argument"
        and n.args
        and isinstance(n.args[0], ast.Constant)
        and n.args[0].value == "--counts"
    )
    kw = {k.arg: k.value for k in call.keywords}
    assert isinstance(kw["required"], ast.Constant) and kw["required"].value is True
    assert "default" not in kw
    assert "DEFAULT_MANUAL_CSV" not in inspect.getsource(mod.main)


def test_a_missing_counts_flag_is_refused_by_argparse(
    monkeypatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(
        sys, "argv", ["make_split_sheet.py", "--out", str(tmp_path / "s.csv")]
    )
    with pytest.raises(SystemExit) as exc:
        mod.main()
    assert exc.value.code == 2


# --------------------------------------------------------------------------
# 3 — ไม่ใส่ --target = dev
# --------------------------------------------------------------------------


def test_default_target_is_dev_and_wires_the_real_url_through(
    monkeypatch, tmp_path: Path
) -> None:
    calls: dict[str, object] = {}

    def fake_load_env(target: str) -> None:
        calls["load_env"] = target
        monkeypatch.setenv("DATABASE_URL", DEV_URL)

    def fake_assert_target(url: str, target: str) -> str:
        calls["assert_target"] = (url, target)
        return "localhost/poster_nung_db"

    monkeypatch.delenv("DATABASE_URL", raising=False)
    _no_counts(monkeypatch)
    monkeypatch.setattr(mod, "_load_env", fake_load_env)
    monkeypatch.setattr(mod, "assert_target", fake_assert_target)
    monkeypatch.setattr(mod, "load_from_db", _fake_load_from_db([]))
    monkeypatch.setattr(sys, "argv", _argv(tmp_path))

    assert mod.main() == 0
    assert calls["load_env"] == "dev"
    assert calls["assert_target"] == (DEV_URL, "dev")


# --------------------------------------------------------------------------
# 4/5/6 — precheck ปฏิเสธก่อนแตะ DB
# --------------------------------------------------------------------------


def test_sit_without_env_sit_file_is_refused_before_touching_db(
    monkeypatch, tmp_path: Path
) -> None:
    _fake_env(monkeypatch, {})
    _no_counts(monkeypatch)
    monkeypatch.delenv("ENVIRONMENT", raising=False)
    monkeypatch.setenv("DATABASE_URL", CLEAN_SIT_URL)
    monkeypatch.setattr(mod, "load_from_db", _unreachable_load_from_db)
    monkeypatch.setattr(sys, "argv", _argv(tmp_path, "--target", "sit"))

    assert mod.main() == 1


def test_sit_url_that_differs_from_env_sit_is_refused_before_touching_db(
    monkeypatch, tmp_path: Path
) -> None:
    _fake_env(monkeypatch, {".env.sit": {"DATABASE_URL": CLEAN_SIT_URL}})
    _no_counts(monkeypatch)
    monkeypatch.delenv("ENVIRONMENT", raising=False)
    monkeypatch.setenv("DATABASE_URL", OTHER_SIT_URL)
    monkeypatch.setattr(mod, "load_from_db", _unreachable_load_from_db)
    monkeypatch.setattr(sys, "argv", _argv(tmp_path, "--target", "sit"))

    assert mod.main() == 1


def test_environment_production_with_target_sit_is_refused(
    monkeypatch, tmp_path: Path
) -> None:
    _fake_env(monkeypatch, {".env.sit": {"DATABASE_URL": CLEAN_SIT_URL}})
    _no_counts(monkeypatch)
    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.setenv("DATABASE_URL", CLEAN_SIT_URL)
    monkeypatch.setattr(mod, "load_from_db", _unreachable_load_from_db)
    monkeypatch.setattr(sys, "argv", _argv(tmp_path, "--target", "sit"))

    assert mod.main() == 1


# --------------------------------------------------------------------------
# 7 — รหัสผ่านไม่หลุดทุกเส้น
# --------------------------------------------------------------------------


def _assert_no_leak(captured) -> None:
    combined = captured.out + captured.err
    for forbidden in FORBIDDEN_SUBSTRINGS:
        assert forbidden not in combined, f"{forbidden!r} หลุดออกมาใน output"


def test_secret_password_never_leaks_on_success(
    monkeypatch, tmp_path: Path, capsys
) -> None:
    _fake_env(monkeypatch, {".env.sit": {"DATABASE_URL": SECRET_SIT_URL}})
    _no_counts(monkeypatch)
    monkeypatch.delenv("ENVIRONMENT", raising=False)
    monkeypatch.setenv("DATABASE_URL", SECRET_SIT_URL)
    monkeypatch.setattr(mod, "load_from_db", _fake_load_from_db([]))
    monkeypatch.setattr(sys, "argv", _argv(tmp_path, "--target", "sit"))

    assert mod.main() == 0
    _assert_no_leak(capsys.readouterr())


def test_secret_password_never_leaks_on_precheck_failure(
    monkeypatch, tmp_path: Path, capsys
) -> None:
    _fake_env(monkeypatch, {".env.sit": {"DATABASE_URL": CLEAN_SIT_URL}})
    _no_counts(monkeypatch)
    monkeypatch.delenv("ENVIRONMENT", raising=False)
    monkeypatch.setenv("DATABASE_URL", SECRET_SIT_URL)
    monkeypatch.setattr(mod, "load_from_db", _unreachable_load_from_db)
    monkeypatch.setattr(sys, "argv", _argv(tmp_path, "--target", "sit"))

    assert mod.main() == 1
    _assert_no_leak(capsys.readouterr())


def test_secret_password_never_leaks_on_connection_failure(
    monkeypatch, tmp_path: Path, capsys
) -> None:
    _fake_env(monkeypatch, {".env.sit": {"DATABASE_URL": SECRET_SIT_URL}})
    _no_counts(monkeypatch)
    monkeypatch.delenv("ENVIRONMENT", raising=False)
    monkeypatch.setenv("DATABASE_URL", SECRET_SIT_URL)
    monkeypatch.setattr(mod, "load_from_db", _raise_os_error)
    monkeypatch.setattr(sys, "argv", _argv(tmp_path, "--target", "sit"))

    assert mod.main() != 0
    captured = capsys.readouterr()
    _assert_no_leak(captured)
    assert "docker exec posternung-sit-app" in captured.out + captured.err


# --------------------------------------------------------------------------
# 8/9 — ด่านกันเขียนทับ + โฟลเดอร์เขียนไม่ได้ ก่อนแตะ env
# --------------------------------------------------------------------------


def test_overwrite_guard_leaves_the_existing_file_untouched(
    monkeypatch, tmp_path: Path
) -> None:
    out = tmp_path / "existing.csv"
    original = b"parent_poster_uuid\n"
    out.write_bytes(original)
    load_env_calls: list[str] = []
    monkeypatch.setattr(mod, "_load_env", lambda t: load_env_calls.append(t))
    monkeypatch.setattr(mod, "load_from_db", _unreachable_load_from_db)
    monkeypatch.setattr(sys, "argv", _argv(tmp_path, out=out))

    assert mod.main() != 0
    assert out.read_bytes() == original
    assert load_env_calls == []


def test_unwritable_out_directory_is_refused_before_touching_db(
    monkeypatch, tmp_path: Path
) -> None:
    readonly_dir = tmp_path / "ro"
    readonly_dir.mkdir()
    readonly_dir.chmod(0o500)
    out = readonly_dir / "split-entry.csv"
    load_env_calls: list[str] = []
    _no_counts(monkeypatch)
    monkeypatch.setattr(mod, "_load_env", lambda t: load_env_calls.append(t))
    monkeypatch.setattr(mod, "load_from_db", _unreachable_load_from_db)
    monkeypatch.setattr(sys, "argv", _argv(tmp_path, out=out))
    try:
        rc = mod.main()
    finally:
        readonly_dir.chmod(0o700)

    assert rc != 0
    assert not out.exists()
    assert load_env_calls == []


# --------------------------------------------------------------------------
# 10 — รายงานบอก target จริง + จำนวนแถว
# --------------------------------------------------------------------------


def test_report_names_the_real_target_and_the_row_count(
    monkeypatch, tmp_path: Path, capsys
) -> None:
    ids = [uuid.uuid4(), uuid.uuid4()]
    posters = [_db_row(id=ids[0], title="A"), _db_row(id=ids[1], title="B")]
    _fake_env(monkeypatch, {".env.sit": {"DATABASE_URL": CLEAN_SIT_URL}})
    _no_counts(monkeypatch, set(ids))
    monkeypatch.delenv("ENVIRONMENT", raising=False)
    monkeypatch.setenv("DATABASE_URL", CLEAN_SIT_URL)
    monkeypatch.setattr(mod, "load_from_db", _fake_load_from_db(posters))
    out = tmp_path / "split-entry.csv"
    monkeypatch.setattr(sys, "argv", _argv(tmp_path, "--target", "sit", out=out))

    assert mod.main() == 0
    printed = capsys.readouterr().out
    assert "[--target sit]" in printed
    assert "2 แถว" in printed
    assert len(out.read_text(encoding="utf-8").splitlines()) == 1 + 2
