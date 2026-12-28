"""README ของ lane `bank_transfer` — คำสั่งที่เจ้าของก๊อปไปรันบน production ต้องใช้ได้จริง (INF-46 · ADR-0015 A11)

ล็อกทั้งบรรทัดคำสั่ง ไม่ใช่แค่ชื่อ subcommand: ลำดับขั้น, ทุก option parse ผ่าน parser จริง, ทุกคำสั่งที่เข้า lane
ใช้ `docker exec -it`, ไม่มีทางส่งเลขบัญชีทาง argv, path ตรงกับที่ gate รับ (`docker-compose.production.yml`)
และ heredoc ใน README ปิดได้เมื่อก๊อปจากไฟล์ดิบ
"""

from __future__ import annotations

import re
import shlex
from pathlib import Path

import pytest

from app.core.bank_transfer import is_repeated_digit
from scripts.platform_settings import platform_settings_ops as ops

ROOT = Path(__file__).resolve().parents[2]
README = ROOT / "scripts" / "platform_settings" / "README.md"
COMPOSE = (ROOT / "docker-compose.production.yml").read_text(encoding="utf-8")
MODULE = "scripts.platform_settings.platform_settings_ops"
TEXT = README.read_text(encoding="utf-8")


def _bash_blocks() -> list[str]:
    return re.findall(r"^```bash\n(.*?)^```", TEXT, flags=re.S | re.M)


def _commands(block: str) -> list[str]:
    """รวมบรรทัดต่อด้วย `\\` แล้วตัดบรรทัดคอมเมนต์/ว่าง"""
    joined = re.sub(r"\\\n\s*", " ", block)
    return [
        line.strip()
        for line in joined.splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    ]


PRODUCTION_BLOCK = next(b for b in _bash_blocks() if "pg_dump -Fc" in b)
STEPS = _commands(PRODUCTION_BLOCK)
LANE_COMMANDS = [c for c in STEPS if MODULE in c]


def _argv(command: str) -> list[str]:
    # placeholder `<...>` (อาจมีช่องว่างข้างใน) แทนด้วยค่าตัวอย่างที่ parser รับได้ก่อนแยก token
    tokens = shlex.split(re.sub(r"<[^>]+>", "x", command))
    return tokens[tokens.index(MODULE) + 1 :]


def test_production_steps_run_in_the_documented_order() -> None:
    kinds = []
    for c in STEPS:
        if "pg_dump -Fc" in c:
            kinds.append("backup")
        elif MODULE in c and "--commit" in c:
            kinds.append("commit")
        elif MODULE in c:
            kinds.append("dry-run")
        elif c.startswith("tail "):
            kinds.append("tail-audit")
        elif c.startswith("rm "):
            kinds.append("rm-dump")
        else:
            raise AssertionError(f"คำสั่งที่ไม่รู้จักในบล็อก production: {c}")
    # ขั้น 5 (รันซ้ำ) คือ dry-run รอบที่สองหลัง tail-audit
    assert kinds == [
        "backup",
        "dry-run",
        "commit",
        "tail-audit",
        "dry-run",
        "rm-dump",
    ]


def test_the_dump_is_deleted_last_and_names_the_file_of_step_one() -> None:
    assert STEPS[-1].startswith("rm ") and "<ไฟล์จากขั้น 1>" in STEPS[-1]
    assert "-t platform_settings" in STEPS[0]  # dump เฉพาะตารางนี้ ไม่ใช่ทั้งฐาน
    assert (
        "$(date" in STEPS[0] and STEPS[0].count("'") == 2
    )  # ตัวแปรขยายในคอนเทนเนอร์ ไม่ใช่บน Mac


@pytest.mark.parametrize("command", LANE_COMMANDS)
def test_every_option_in_every_lane_command_parses_with_the_real_parser(
    command: str,
) -> None:
    args = ops.build_parser().parse_args(_argv(command))
    assert args.command in (ops.COMMAND_SET, ops.COMMAND_CLEAR)
    assert args.target == "production"
    assert args.audit_log and args.actor


@pytest.mark.parametrize("command", LANE_COMMANDS)
def test_every_command_that_enters_the_lane_uses_docker_exec_it(command: str) -> None:
    assert command.startswith("docker exec -it posternung-production-app ")


@pytest.mark.parametrize("command", LANE_COMMANDS)
def test_no_lane_command_carries_an_account_value(command: str) -> None:
    argv = _argv(command)
    options = {a for a in argv if a.startswith("--")}
    assert options <= {
        "--actor", "--target", "--commit", "--audit-log", "--plan-hash", "--backup-ref"
    }  # fmt: skip
    # ไม่มีอาร์กิวเมนต์ตัวเลขยาว ๆ (เลขบัญชี/PromptPay) และไม่มี `=` ผูกค่า
    assert not [a for a in argv if re.fullmatch(r"[\d\-\s]{8,}", a)]
    assert "=" not in command.split(MODULE, 1)[1]


def test_commit_step_has_plan_hash_backup_ref_and_audit_log_dry_runs_do_not() -> None:
    dry, commit, _again = (c for c in LANE_COMMANDS)
    d, c = (ops.build_parser().parse_args(_argv(x)) for x in (dry, commit))
    assert c.commit and c.plan_hash and c.backup_ref and c.audit_log
    assert not d.commit and d.plan_hash is None and d.backup_ref is None


def test_audit_and_backup_paths_are_the_ones_the_gate_accepts() -> None:
    audit_dir = re.search(r"OPS_AUDIT_DIR: (\S+)", COMPOSE).group(1)
    backup_dir = re.search(r"OPS_BACKUP_DIR: (\S+)", COMPOSE).group(1)
    for command in LANE_COMMANDS:
        args = ops.build_parser().parse_args(_argv(command))
        assert Path(args.audit_log).parent == Path(audit_dir)
        assert args.audit_log.endswith(".jsonl")
        if args.backup_ref:
            assert args.backup_ref.startswith(backup_dir + "/")
    # host-side: audit/backups bind-mount จาก OPS_HOST_DIR ที่ README อ้างเป็น /opt/posternung-ops
    assert "/opt/posternung-ops/audit/platform-settings.jsonl" in TEXT
    assert "/opt/posternung-ops/backups/" in TEXT


def test_the_readme_mentions_no_real_looking_account_number() -> None:
    numbers = re.findall(r"(?<![\w.:-])\d{10,}(?![\w.:-])", TEXT)
    assert all(is_repeated_digit(n) for n in numbers)  # เฉพาะค่าปลอมตัวเดียวซ้ำ


# --------------------------------------------------------------------------
# heredoc ซ้อนใน list (INF-46 รอบ 2) — ตัวปิดต้องอยู่ต้นบรรทัด
# --------------------------------------------------------------------------


def test_every_heredoc_terminator_is_at_the_start_of_its_line() -> None:
    blocks = _bash_blocks()
    heredocs = 0
    for block in blocks:
        lines = block.splitlines()
        for i, line in enumerate(lines):
            m = re.search(r"<<-?\s*'?\"?(\w+)'?\"?\s*$", line)
            if not m:
                continue
            heredocs += 1
            tag = m.group(1)
            closers = [j for j, row in enumerate(lines[i + 1 :], i + 1) if row == tag]
            assert closers, f"ตัวปิด heredoc {tag} ไม่อยู่ต้นบรรทัด"
            indented = [
                row for row in lines[i + 1 :] if row.strip() == tag and row != tag
            ]
            assert not indented, f"ตัวปิด {tag} มีช่องว่างนำหน้า"
    assert heredocs >= 1  # README ต้องยังมี heredoc ให้ตรวจ (กัน regex ผ่านเงียบ)


def test_fenced_blocks_are_not_indented_inside_lists() -> None:
    """บล็อกโค้ดย่อหน้าในลิสต์ทำให้ก๊อปจากไฟล์ดิบแล้วเพี้ยน — ทุก fence ต้องชิดซ้าย"""
    fences = [row for row in TEXT.splitlines() if row.strip().startswith("```")]
    assert fences and all(row == row.lstrip() for row in fences)


def test_the_recovery_heading_the_lane_points_to_exists() -> None:
    assert (
        "### ถ้าขึ้น \"เขียน DB สำเร็จแล้วแต่เขียน audit 'committed' ไม่สำเร็จ\""
        in TEXT
    )
