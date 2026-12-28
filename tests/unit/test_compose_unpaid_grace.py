"""INF-62 — `UNPAID_ORDER_CANCEL_GRACE_MINUTES` ผ่าน compose ของ SIT และ production

render จริงแบบเดียวกับ `test_compose_release_interval.py` (สำเนาใน `tmp_path` + env ปลอม) ·
ตรวจทั้งค่าเริ่ม 60 และการตั้ง `0` เพื่อปิด
"""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.unit.test_compose_release_interval import _render_app_environment

KEY = "UNPAID_ORDER_CANCEL_GRACE_MINUTES"


@pytest.mark.parametrize("env_name", ["sit", "production"])
@pytest.mark.parametrize(
    "env_file_lines, expected",
    [([], "60"), ([f"{KEY}=0"], "0"), ([f"{KEY}=120"], "120")],
    ids=["default", "off", "custom"],
)
def test_grace_reaches_the_app_container(
    tmp_path: Path, env_name: str, env_file_lines: list[str], expected: str
) -> None:
    environment = _render_app_environment(tmp_path, env_name, env_file_lines)
    assert environment[KEY] == expected
