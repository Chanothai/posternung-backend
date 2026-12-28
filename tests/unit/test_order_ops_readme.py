"""README ของ lane `order_ops` — คำสั่งที่เจ้าของก๊อปไปรันบน production ต้องใช้ได้จริง (SCR-08 · ADR-0015 A12)

ล็อกทั้งบรรทัดคำสั่ง ไม่ใช่แค่ชื่อ subcommand (บทเรียน INF-55 `project-gotchas` §6): ทุก option parse ผ่าน
parser จริง · ทั้งสี่ subcommand มีทั้ง dry-run และ commit · commit มี plan-hash + backup-ref + audit-log ·
path ตรงกับที่ gate รับ · ลำดับขั้นถูก · รายการตารางใน `pg_dump -t` ครอบตารางที่ lane เขียนจริง (วัดด้วย SQL spy)
"""

from __future__ import annotations

import re
import shlex
from pathlib import Path

import pytest
from sqlalchemy import event

from app.models.enums import OrderStatus
from scripts.orders import order_ops
from tests.unit.test_order_ops import TARGET_LABEL, _args
from tests.unit.test_order_ops_production import (
    RUN_NOW,
    _order_in,
)
from tests.unit.test_order_service_admin_lanes import _an_admin

ROOT = Path(__file__).resolve().parents[2]
README = ROOT / "scripts" / "orders" / "README.md"
COMPOSE = (ROOT / "docker-compose.production.yml").read_text(encoding="utf-8")
MODULE = "scripts.orders.order_ops"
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


_BLOCKS = _bash_blocks()
# บล็อกแรกของ README คือ `--help` ของ dev · ขั้นตอน production เริ่มที่บล็อก backup
_FIRST_PROD = next(i for i, b in enumerate(_BLOCKS) if "pg_dump -Fc" in b)
ALL_STEPS = [c for b in _BLOCKS[_FIRST_PROD:] for c in _commands(b)]
LANE_COMMANDS = [c for c in ALL_STEPS if MODULE in c]
BACKUP = next(c for c in ALL_STEPS if "pg_dump -Fc" in c)


def _argv(command: str) -> list[str]:
    # placeholder `<...>` (อาจมีช่องว่างข้างใน) แทนด้วยค่าตัวอย่างที่ parser รับได้ก่อนแยก token
    tokens = shlex.split(re.sub(r"<[^>]+>", "x", command))
    return tokens[tokens.index(MODULE) + 1 :]


def _parsed(command: str):
    return order_ops.build_parser().parse_args(_argv(command))


def test_every_subcommand_has_a_dry_run_and_a_commit_command() -> None:
    seen: dict[str, set[bool]] = {lane: set() for lane in order_ops.LANES}
    for command in LANE_COMMANDS:
        args = _parsed(command)
        seen[args.lane].add(args.commit)
    assert seen == {lane: {True, False} for lane in order_ops.LANES}
    assert len(LANE_COMMANDS) == 2 * len(order_ops.LANES)


@pytest.mark.parametrize("command", LANE_COMMANDS)
def test_every_lane_command_parses_with_the_real_parser_and_targets_production(
    command: str,
) -> None:
    args = _parsed(command)
    assert args.target == "production" and args.actor and args.order_no
    assert command.startswith("docker exec -it posternung-production-app ")
    assert args.audit_log  # ด่าน ⑥ ตรวจ path แม้ dry-run


@pytest.mark.parametrize("command", LANE_COMMANDS)
def test_a_commit_carries_plan_hash_and_backup_ref_and_a_dry_run_carries_neither(
    command: str,
) -> None:
    args = _parsed(command)
    if args.commit:
        assert args.plan_hash and args.backup_ref
    else:
        assert args.plan_hash is None and args.backup_ref is None


@pytest.mark.parametrize("command", LANE_COMMANDS)
def test_the_option_set_of_each_lane_command_is_the_documented_one(
    command: str,
) -> None:
    args = _parsed(command)
    options = {a for a in _argv(command) if a.startswith("--")}
    common = {
        "--order-no",
        "--actor",
        "--target",
        "--at",
        "--audit-log",
        "--plan-hash",
        "--backup-ref",
        "--commit",
    }
    per_lane = {
        "verify-payment": {"--bank-statement-checked"},
        "reject-payment": {"--reason"},
        "ship": {"--tracking-no", "--carrier"},
        "complete": set(),
    }[args.lane]
    assert options <= common | per_lane
    assert per_lane <= options  # เส้นที่บังคับ option เฉพาะต้องมีในตัวอย่างจริง


def test_the_reject_example_tells_the_admin_it_is_a_message_to_the_buyer() -> None:
    reject = next(c for c in LANE_COMMANDS if _parsed(c).lane == "reject-payment" and c)
    assert "<ข้อความถึงผู้ซื้อ>" in reject
    assert "ข้อความถึงผู้ซื้อ" in TEXT and "ADR-0035 A7-D2" in TEXT
    assert "ห้ามใส่บันทึกภายใน" in TEXT


def test_the_audit_and_backup_paths_are_the_ones_the_gate_accepts() -> None:
    audit_dir = re.search(r"OPS_AUDIT_DIR: (\S+)", COMPOSE).group(1)
    backup_dir = re.search(r"OPS_BACKUP_DIR: (\S+)", COMPOSE).group(1)
    for command in LANE_COMMANDS:
        args = _parsed(command)
        assert Path(args.audit_log).parent == Path(audit_dir)
        assert args.audit_log.endswith(".jsonl")
        if args.backup_ref:
            assert args.backup_ref.startswith(backup_dir + "/")
    assert "/opt/posternung-ops/audit/order-ops.jsonl" in TEXT
    assert "/opt/posternung-ops/backups/" in TEXT


def test_the_steps_run_in_the_documented_order() -> None:
    kinds = []
    for c in ALL_STEPS:
        if "pg_dump -Fc" in c:
            kinds.append("backup")
        elif MODULE in c:
            kinds.append("commit" if "--commit" in c else "dry-run")
        elif c.startswith("tail "):
            kinds.append("tail-audit")
        elif c.startswith("rm "):
            kinds.append("rm-dump")
        elif c.startswith("docker exec -i ") and "psql" in c:
            kinds.append("check-status")
        elif c in {"SET default_transaction_read_only = on;", "SQL"} or c.startswith(
            ("SELECT", "FROM", "JOIN", "LEFT JOIN", "WHERE")
        ):
            continue  # เนื้อใน heredoc ของขั้นตรวจสถานะ
        else:
            raise AssertionError(f"คำสั่งที่ไม่รู้จักในบล็อกของ README: {c}")
    # backup → (dry-run → commit) × 4 เส้น → tail → ตรวจสถานะ → ลบ dump
    assert kinds == (
        ["backup"]
        + ["dry-run", "commit"] * len(order_ops.LANES)
        + ["tail-audit", "check-status", "rm-dump"]
    )
    assert ALL_STEPS[-1].startswith("rm ") and "<ไฟล์จากขั้น 1>" in ALL_STEPS[-1]


def test_the_backup_command_expands_variables_inside_the_db_container() -> None:
    assert BACKUP.startswith("docker exec posternung-production-db sh -c ")
    assert "$(date" in BACKUP and BACKUP.count("'") == 2  # single-quoted ตามกฎ §7.2


def test_the_status_check_is_read_only_and_never_reads_buyer_tables() -> None:
    block = next(b for b in _bash_blocks() if "psql" in b)
    assert "SET default_transaction_read_only = on;" in block
    command = next(c for c in _commands(block) if c.startswith("docker exec"))
    assert command.startswith("docker exec -i ") and " -it " not in command
    assert "order_shipping_details" not in block
    assert "<<'SQL'" in block and re.search(r"^SQL$", block, flags=re.M)


def test_the_prerequisites_the_owner_must_know_before_running_are_stated() -> None:
    assert "ต้อง deploy release ที่มี lane นี้ขึ้น production ก่อน" in TEXT
    assert "IMAGE_TAG" in TEXT and "image เดียวกัน" in TEXT
    assert "หนึ่งออร์เดอร์ต้องรันสามครั้ง" in TEXT
    assert "ไม่พิมพ์และไม่บันทึกชื่อ ที่อยู่ เบอร์โทรของผู้ซื้อ" in TEXT
    assert "ลบไฟล์ dump" in TEXT


def test_the_recovery_headings_the_script_points_to_exist() -> None:
    assert f"### {order_ops.README_HEADING_COMMIT_UNKNOWN}" in TEXT
    assert f"### {order_ops.README_HEADING_COMMITTED_AUDIT_FAILED}" in TEXT
    # เฉพาะ commit_unknown มีทั้งสองทาง: สถานะเปลี่ยนแล้ว / ยังไม่เปลี่ยน
    assert "audit จบที่ `intent` ไม่มีบรรทัดปิด" in TEXT


def test_every_heredoc_terminator_is_at_the_start_of_its_line_and_fences_are_flush() -> (
    None
):
    for block in _bash_blocks():
        lines = block.splitlines()
        for i, line in enumerate(lines):
            m = re.search(r"<<-?\s*'?\"?(\w+)'?\"?\s*$", line)
            if m:
                assert m.group(1) in lines[i + 1 :], "ตัวปิด heredoc ไม่อยู่ต้นบรรทัด"
    fences = [row for row in TEXT.splitlines() if row.strip().startswith("```")]
    assert fences and all(row == row.lstrip() for row in fences)


def test_no_scp_or_ssh_line_uses_a_shell_variable_that_expands_on_the_mac() -> None:
    for line in TEXT.splitlines():
        if re.match(r"\s*(scp|ssh)\b", line):
            assert "${" not in line


def test_the_readme_carries_no_real_looking_secret_or_person() -> None:
    assert not re.search(r"[\w.+-]+@[\w-]+\.[\w.]+", TEXT)  # ไม่มีอีเมลจริง
    assert not re.search(
        r"(?<![\w.:-])\d{10,}(?![\w.:-])", TEXT
    )  # ไม่มีเลขบัญชี/โทรศัพท์


# --------------------------------------------------------------------------
# `pg_dump -t` ต้องครอบทุกตารางที่ lane เขียนจริง (วัดด้วย SQL spy ไม่ใช่เดา)
# --------------------------------------------------------------------------


def _dump_tables() -> set[str]:
    return set(re.findall(r"-t (\w+)", BACKUP))


@pytest.mark.parametrize("lane", list(order_ops.LANES))
async def test_the_backup_covers_every_table_the_lane_writes(
    db_session, tmp_path, lane: str
) -> None:
    from tests.unit.test_order_ops_production import SCENARIOS

    start, with_payment, kw, _ = SCENARIOS[lane]
    admin = await _an_admin(db_session)
    order, _, _ = await _order_in(db_session, start, with_payment)
    written: set[str] = set()
    conn = db_session.bind.sync_connection

    def _spy(_c, _cur, statement, *_a):
        m = re.match(r"\s*(?:UPDATE|INSERT INTO|DELETE FROM)\s+(\w+)", statement)
        if m:
            written.add(m.group(1))

    event.listen(conn, "before_cursor_execute", _spy)
    try:
        rc = await order_ops_dispatch(db_session, admin, order, lane, tmp_path, kw)
    finally:
        event.remove(conn, "before_cursor_execute", _spy)

    assert rc == 0 and written
    assert written <= _dump_tables(), written - _dump_tables()
    assert OrderStatus  # import ใช้จริง (ชนิดของ `start`)


async def order_ops_dispatch(db_session, admin, order, lane, tmp_path, kw) -> int:
    return await order_ops.dispatch(
        db_session,
        _args(
            lane=lane,
            order_no=order.order_no,
            actor=admin.email,
            commit=True,
            audit_log=tmp_path / "a.jsonl",
            **kw,
        ),
        TARGET_LABEL,
        now=RUN_NOW,
    )


def test_the_readme_tells_the_owner_to_compare_the_amount_with_the_statement_before_commit() -> (
    None
):
    assert "เทียบยอดกับ bank statement ก่อนขั้น commit" in TEXT
    assert "ยอดที่ต้องเห็นใน bank statement ก่อนยืนยัน" in TEXT
    assert "auto_confirm_due_at" in TEXT and "amount_expected" in TEXT
    assert TEXT.index("เทียบยอดกับ bank statement") < TEXT.index("# 3ก. commit")
