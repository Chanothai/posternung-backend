"""INF-61 AC-4/A1-D3 — `RESERVATION_RELEASE_INTERVAL_SECONDS` ผ่าน compose ของ SIT และ production

render จริงด้วย `docker compose config` จากสำเนาใน `tmp_path` + env ปลอม (ห้ามแตะ
`.env.sit` / `.env.production` จริง — ทรงเดียวกับ `test_compose_production.py`)

🔴 สิ่งที่เทสนี้กัน: `environment:` ชนะ `env_file:` ใน compose ⇒ ถ้าบรรทัดนี้ถูกเขียนเป็น
ค่าตายตัว (`: "60"`) การตั้ง `0` ใน env file เพื่อ **ปิด** จะไม่มีผลเลยโดยไม่มีใครรู้ ·
เทสจึงตรวจสองทาง: ไม่ตั้ง → 60 · ตั้ง 0 ใน env file → 0
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from tests.unit.test_compose_production import _docker_daemon_reachable

REPO_ROOT = Path(__file__).resolve().parents[2]
KEY = "RESERVATION_RELEASE_INTERVAL_SECONDS"

_FAKE_ENV = [
    "POSTGRES_USER=u",
    "POSTGRES_PASSWORD=p",
    "POSTGRES_DB=d",
    "POSTGRES_PORT=5432",
    "IMAGE_TAG=abcdef0123456789abcdef0123456789abcdef01",
    "FIREBASE_SA_HOST_PATH=/opt/x/firebase-sa.json",
    "SCRIPTS_HOST_PATH=/opt/x/scripts",
    "ENV_FILE_HOST_PATH=/opt/x/.env.production",
    "OPS_HOST_DIR=/opt/x-ops",
    "OPS_TOTP_SECRET_PATH=/opt/x-ops/totp",
]


def _render_app_environment(tmp_path: Path, env_name: str, extra: list[str]) -> dict:
    if not _docker_daemon_reachable():
        pytest.skip("docker CLI ไม่มี หรือ daemon ไม่ตอบบนเครื่องนี้")
    for name in ("docker-compose.yml", f"docker-compose.{env_name}.yml"):
        shutil.copy(REPO_ROOT / name, tmp_path / name)
    (tmp_path / f".env.{env_name}").write_text("", encoding="utf-8")
    env_file = tmp_path / "fake.env"
    env_file.write_text("\n".join(_FAKE_ENV + extra) + "\n", encoding="utf-8")

    result = subprocess.run(
        [
            "docker",
            "compose",
            "-f",
            "docker-compose.yml",
            "-f",
            f"docker-compose.{env_name}.yml",
            "--env-file",
            str(env_file),
            "config",
            "--format",
            "json",
        ],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr[:2000]
    return json.loads(result.stdout)["services"]["app"]["environment"]


@pytest.mark.parametrize("env_name", ["sit", "production"])
def test_interval_defaults_to_60_when_the_env_file_does_not_set_it(
    tmp_path: Path, env_name: str
) -> None:
    environment = _render_app_environment(tmp_path, env_name, [])
    assert environment[KEY] == "60"


@pytest.mark.parametrize("env_name", ["sit", "production"])
def test_setting_zero_in_the_env_file_turns_the_runner_off(
    tmp_path: Path, env_name: str
) -> None:
    environment = _render_app_environment(tmp_path, env_name, [f"{KEY}=0"])
    assert environment[KEY] == "0"


@pytest.mark.parametrize("env_name", ["sit", "production"])
def test_a_custom_interval_in_the_env_file_is_passed_through(
    tmp_path: Path, env_name: str
) -> None:
    environment = _render_app_environment(tmp_path, env_name, [f"{KEY}=300"])
    assert environment[KEY] == "300"
