"""เส้นที่ 8 แยกสองขั้นคนละเครื่อง — ขอบเขตของแต่ละขั้นต้องไม่รั่วเข้าหากัน (ADR-0015 A10-D2 · INF-59 AC-2)

* **ขั้นเขียนแถว** (`photo_entry.py`) รันในคอนเทนเนอร์ app: image ไม่มี Pillow/boto3 และไม่มี credential
  ของ bucket (`ADR-0006` A1-D2) ⇒ ห้าม import สองตัวนั้น ไม่ว่าตอน import โมดูลหรือตอนรัน
* **ขั้นอัป** (`photo_upload.py`) รันบนเครื่องผู้ดูแล: ไม่ต่อ DB ⇒ ห้ามพึ่ง `app`/SQLAlchemy/asyncpg
  และ credential ต้องไม่มีทางผ่าน argv

สองด่านต่อขั้น: AST (ไม่มี import นั้นในไฟล์เลย) + subprocess ที่ **บล็อก** โมดูลต้องห้ามไว้ล่วงหน้าแล้ว
import จริง (จับ import ทางอ้อมผ่านโมดูลที่เราเรียก ซึ่ง AST ของไฟล์เดียวเห็นไม่ได้)
"""

from __future__ import annotations

import ast
import re
import subprocess
import sys
from pathlib import Path

import pytest

from scripts.seed import _photo_manifest, photo_entry, photo_upload

REPO_ROOT = Path(__file__).resolve().parents[2]


def _imported_roots(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    roots: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            roots |= {alias.name.split(".")[0] for alias in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module:
            roots.add(node.module.split(".")[0])
    return roots


# ค่าที่ `app.core.config` ต้องมีตอน import — ส่งเองเพื่อไม่ให้เทสพึ่ง `.env` ของเครื่อง (CI ไม่มีไฟล์นั้น)
APP_ENV = {
    "ENVIRONMENT": "sit",
    "DATABASE_URL": "postgresql+asyncpg://u:p@127.0.0.1:1/none",
    "JWT_SECRET": "test-dummy-secret-not-a-real-key",
    "MEDIA_BASE_URL": "https://media.invalid",
}


def _run_blocked(
    blocked: list[str], body: str, extra_env: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    """รัน `body` ใน interpreter ใหม่ที่ import โมดูลใน `blocked` ไม่ได้ (`sys.modules[x] = None`)"""
    program = (
        "import sys\n"
        + "".join(f"sys.modules[{name!r}] = None\n" for name in blocked)
        + body
    )
    return subprocess.run(  # noqa: S603
        [sys.executable, "-c", program],
        cwd=REPO_ROOT,
        env={
            "PYTHONPATH": str(REPO_ROOT),
            "PATH": "/usr/bin:/bin",
            "HOME": "/nonexistent",
            **(extra_env or {}),
        },
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


IMAGE_LIBS = ["PIL", "boto3", "botocore"]
DB_LIBS = ["sqlalchemy", "asyncpg", "app", "alembic"]


@pytest.mark.parametrize(
    "module", [photo_entry, _photo_manifest], ids=lambda m: m.__name__
)
def test_the_row_writing_step_never_imports_pillow_or_boto3_anywhere_in_its_files(
    module,
) -> None:
    assert not _imported_roots(Path(module.__file__)) & set(IMAGE_LIBS)


def test_the_row_writing_step_imports_and_plans_with_pillow_and_boto3_unavailable() -> (
    None
):
    result = _run_blocked(
        IMAGE_LIBS,
        "import uuid\n"
        "from scripts.seed import photo_entry\n"
        "from scripts.seed._photo_manifest import parse_manifest\n"
        "from app.core.media import build_media_url\n"
        "state = photo_entry.PosterState(True, 't', None, False, False, False, ())\n"
        "plan = photo_entry.plan_poster(uuid.uuid4(), [], state)\n"
        "photo_entry.verify_objects([])\n"
        "assert not any(m.split('.')[0] in ('PIL', 'boto3', 'botocore') and sys.modules[m] for m in sys.modules)\n"
        "print('ok')\n",
        APP_ENV,
    )
    assert result.returncode == 0 and "ok" in result.stdout, result.stderr


@pytest.mark.parametrize(
    "path",
    [Path(photo_upload.__file__), Path(_photo_manifest.__file__)],
    ids=["photo_upload", "_photo_manifest"],
)
def test_the_upload_step_does_not_import_the_app_or_a_database_library(
    path: Path,
) -> None:
    roots = _imported_roots(path)
    assert not roots & set(DB_LIBS), roots
    # import ข้ามไฟล์ได้เฉพาะที่ stdlib ล้วน: ไม่ลาก manual_entry (ซึ่งลาก `app.*` ตอน import)
    source = path.read_text(encoding="utf-8")
    assert "manual_entry" not in source and "apply_suggestions" not in source


def test_the_upload_step_imports_and_plans_without_the_app_or_any_database_library() -> (
    None
):
    result = _run_blocked(
        DB_LIBS,
        "import uuid\n"
        "from pathlib import Path\n"
        "from scripts.seed import photo_upload\n"
        "planned = photo_upload.plan_folder(uuid.uuid4(), [Path('front.jpg'), Path('back.jpg')])\n"
        "assert [p.sort_order for p in planned] == [0, 100]\n"
        "assert not any(m.split('.')[0] in ('app', 'sqlalchemy', 'asyncpg') and sys.modules[m] for m in sys.modules)\n"
        "print('ok')\n",
    )
    assert result.returncode == 0 and "ok" in result.stdout, result.stderr


def test_the_upload_step_runs_a_full_dry_run_with_a_clean_environment(
    tmp_path: Path,
) -> None:
    """ไม่มี `DATABASE_URL`/`R2_*`/`.env` ใน environment ของ subprocess เลย — dry-run ต้องผ่านได้"""
    from tests.photo_support import make_image, write_folders

    pid = "3f2a8c91-1111-2222-3333-444455556666"
    import uuid

    root = write_folders(tmp_path / "p", {uuid.UUID(pid): {"front.jpg": make_image()}})
    result = subprocess.run(  # noqa: S603
        [
            sys.executable,
            "scripts/seed/photo_upload.py",
            "--dir",
            str(root),
            "--out",
            str(tmp_path / "m.csv"),
            "--public-base-url",
            "https://media.example.test",
        ],
        cwd=REPO_ROOT,
        env={"PATH": "/usr/bin:/bin", "HOME": "/nonexistent"},
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert "DRY-RUN" in result.stdout and pid in result.stdout
    assert not (tmp_path / "m.csv").exists()


def test_no_credential_can_be_passed_on_the_command_line(monkeypatch, capsys) -> None:
    monkeypatch.setattr("sys.argv", ["photo_upload.py", "--help"])
    with pytest.raises(SystemExit):
        photo_upload.main()
    flags = set(re.findall(r"--[a-z][a-z-]+", capsys.readouterr().out))
    assert flags == {"--help", "--dir", "--out", "--public-base-url", "--commit"}
    assert set(photo_upload.R2_ENV) == {
        "R2_ENDPOINT_URL",
        "R2_ACCESS_KEY_ID",
        "R2_SECRET_ACCESS_KEY",
        "R2_BUCKET",
    }


# --------------------------------------------------------------------------
# README §เส้นที่ 8 — รูปร่างของคำสั่งที่คนจะก๊อปไปรันบน production (A10-D1 · INF-59)
# --------------------------------------------------------------------------

README = Path(photo_entry.__file__).with_name("README.md")


def _section() -> str:
    text = README.read_text(encoding="utf-8")
    return text[
        text.index("### เส้นที่ 8 — นำเข้ารูป") : text.index(
            "## 6. กติกาที่ใช้ร่วมกันทุกตัว"
        )
    ]


def test_readme_production_steps_are_full_commands_in_the_right_order() -> None:
    section = _section()
    markers = [
        "# P1 ",
        "photo_upload.py --dir <โฟลเดอร์รูป> \\\n  --out scripts/seed/photo-manifest-prod-<รอบ>.csv --public-base-url",
        "# P2 ",
        "read -rs R2_SECRET_ACCESS_KEY",
        "--public-base-url <URL สาธารณะของ bucket production> --commit",
        "# P3 ",
        "scp scripts/seed/photo-manifest-prod-<รอบ>.csv",
        "# P4 ",
        "-t posters -t poster_attribute_reviews -t poster_images",
        "# P5 ",
        "poster_ops.py photo apply \\\n  --target production",
        "# P6 ",
        "H3='<plan-hash",
        "poster_ops.py photo apply --commit",
        '--plan-hash "$H3" --backup-ref "/app/var/ops/backups/$B3"',
        "# P7 ",
        "tail -2 /opt/posternung-ops/audit/photo.jsonl",
        "# P8 ",
        "unset R2_ENDPOINT_URL",
        "ซ้อมบน SIT ก่อนเสมอ",
        "-p posternung-sit",
        "ROLLBACK",
    ]
    positions = []
    cursor = 0
    for marker in markers:
        found = section.index(marker, cursor)  # ต้องเจอหลังตัวก่อนหน้า = เรียงตามลำดับ
        positions.append(found)
        cursor = found
    assert positions == sorted(positions)


def test_readme_rollback_is_its_own_section_and_never_follows_the_normal_steps_directly() -> (
    None
):
    section = _section()
    rollback_heading = section.index("#### เส้นที่ 8 — ROLLBACK")
    last_step = section.index("# P8 ")
    sit_rehearsal = section.index("ซ้อมบน SIT ก่อนเสมอ")
    assert last_step < sit_rehearsal < rollback_heading  # มีหัวข้อ/ขั้นซ้อมคั่นกลาง
    # ไม่มีคำสั่งกู้ติดอยู่ในบล็อกขั้นปกติ (บล็อก bash ของ P1–P8 ปิดก่อน ROLLBACK)
    steps_block = section[section.index("# P1 ") : last_step]
    assert "pg_restore" not in steps_block and "rollback" not in steps_block.lower()
    assert "ห้ามลบ object" in section[rollback_heading:]


def test_readme_never_tells_the_operator_to_pass_a_secret_or_a_target_to_the_upload_step() -> (
    None
):
    section = _section()
    for line in section.splitlines():
        if "photo_upload.py" in line and "scripts/seed/photo_upload.py" in line:
            assert "--target" not in line and "SECRET" not in line
    assert "R2_SECRET_ACCESS_KEY=" not in section  # ไม่มีรูป NAME=value ของ secret
    assert "--reviewed-at" not in section.split("#### เส้นที่ 8 บน production")[
        1
    ].split("ซ้อมบน SIT")[0].replace("ไม่มี `--reviewed-at`", "")


def test_readme_no_longer_carries_the_texts_that_were_false() -> None:
    text = README.read_text(encoding="utf-8")
    assert (
        "ไฟล์เดิมจึงถูก**ข้าม" not in text
    )  # "รันซ้ำได้ = ข้ามไฟล์เดิมตาม hash" (เท็จ)
    assert "แค่สามเส้น" not in text
    assert "`photo` ติด `BL-153`" not in text
    assert "เส้นที่ 7 กับ 8 มีแค่" not in text
    assert "photo_entry.py --dir" not in text  # ธง --dir ย้ายไปขั้นอัปแล้ว
    assert "PRODUCTION_LANES" in text


def test_readme_scp_and_ssh_lines_never_use_a_shell_variable_that_the_mac_would_expand() -> (
    None
):
    """`${SCRIPTS_HOST_PATH}` ในคำสั่ง scp/ssh ขยายบน Mac (ค่าว่าง) ก่อนส่งไป host"""
    lines = [
        line
        for line in _section().splitlines()
        if line.lstrip().startswith(("scp ", "ssh ", "deploy@"))
        or "deploy@<prod-host>:" in line
    ]
    assert lines
    for line in lines:
        assert "${" not in line and "$SCRIPTS_HOST_PATH" not in line, line


def test_readme_sets_h3_and_b3_before_the_commit_command_uses_them() -> None:
    section = _section()
    assert section.index("B3=$(") < section.index("# P5 ")
    assert section.index("H3='") < section.index('--plan-hash "$H3"')
    assert "setopt interactive_comments" in section


def test_readme_out_examples_live_under_the_gitignored_seed_directory() -> None:
    for line in _section().splitlines():
        if "--out " in line:
            assert "--out scripts/seed/" in line, line
    assert "`.jpeg`" in _section()
