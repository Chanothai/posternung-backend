"""closed-world ของ "ไม่มีค่าจริงใน repo" และ "ใครเขียน `bank_transfer` ได้" (INF-46 · ADR-0035 A11-D8 · ADR-0015 A11)

ตรวจ **ตามที่ที่ค่าเข้าได้** ไม่ใช่ตามรูปตัวเลขทั้ง repo (regex 10–13 หลักของ AC-1 เดิมชนของเดิม 321 จุด) ·
🔴 **ข้อจำกัดที่ยอมรับ (A11-D8 ข้อ 4):** เลขที่ถูกวางใน comment/docstring หรือผูกกับตัวแปรชื่ออื่น **ไม่ถูกจับ** —
ด่านนี้กันความพลั้งเผลอตามเส้นทางปกติ ไม่ใช่ตัวสแกนความลับ
"""

from __future__ import annotations

import ast
import json
import re
import sys
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.bank_transfer import is_repeated_digit
from scripts._production_gate import PRODUCTION_LANES
from scripts.platform_settings import platform_settings_ops as ops
from tests.unit.test_seed_lane_shared_rules import (
    DOC_SOURCES,
    TARGET_GUARD_IDS,
)

ROOT = Path(__file__).resolve().parents[2]
KEY = "bank_transfer"

# ชื่อที่ผูกกับเลขบัญชี/PromptPay — literal ที่ผูกกับชื่อเหล่านี้ต้องเป็นเลขตัวเดียวซ้ำ (A11-D8 ข้อ 2)
NUMBER_NAMES = frozenset(
    {
        "account_no",
        "promptpay_id",
        "bank_account_no",
        "promptpay_phone",
        "promptpay_reference",
    }
)
# ชื่อบัญชีต้องมาจากค่าปลอมชุดเดียวที่ประกาศที่ `tests/bank_transfer_support.py` — ไม่มี literal ผูกชื่อนี้ที่ไหนเลย
NAME_NAMES = frozenset({"account_name"})
OLD_SETTING_KEY = "platform_promptpay_id"


def _py_files(*parts: str) -> list[Path]:
    return sorted(
        p for p in (ROOT.joinpath(*parts)).rglob("*.py") if "__pycache__" not in p.parts
    )


def bound_string_literals(
    source: str, names: frozenset[str], *, suffix: bool = False
) -> list[tuple[str, str]]:
    """(ชื่อ, ค่า) ของทุก literal สตริงที่ถูก **ผูก** กับชื่อใน `names` — keyword · key ของ dict · assign ·
    ค่า default ของพารามิเตอร์"""
    found: list[tuple[str, str]] = []

    def _hit(name: str | None) -> bool:
        # `suffix=True`: ค่าคงที่แบบ FAKE_B_ACCOUNT_NO (ตัวพิมพ์ใหญ่ + คำนำหน้า) ก็นับว่าผูกกับชื่อเลข
        if name is None:
            return False
        lowered = name.lower()
        if lowered == OLD_SETTING_KEY:  # ชื่อคีย์เก่าของ migration — ไม่ใช่เลขบัญชี
            return False
        return lowered in names or (
            suffix and any(lowered.endswith("_" + n) for n in names)
        )

    def _is_str(node: ast.AST | None) -> bool:
        return isinstance(node, ast.Constant) and isinstance(node.value, str)

    def _target_name(target: ast.AST) -> str | None:
        if isinstance(target, ast.Name):
            return target.id
        if isinstance(target, ast.Attribute):
            return target.attr
        return None

    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.keyword) and _hit(node.arg) and _is_str(node.value):
            found.append((node.arg, node.value.value))
        elif isinstance(node, ast.Dict):
            for key, value in zip(node.keys, node.values):
                if (
                    isinstance(key, ast.Constant)
                    and isinstance(key.value, str)
                    and _hit(key.value)
                    and _is_str(value)
                ):
                    found.append((key.value, value.value))
        elif isinstance(node, (ast.Tuple, ast.List)) and len(node.elts) == 2:
            # ("account_no", "1234567890") — คู่ชื่อ/ค่า (เช่น parametrize, dict(items))
            first, second = node.elts
            if (
                _is_str(first)
                and _hit(first.value)
                and _is_str(second)
                and not _hit(
                    second.value
                )  # รายชื่อฟิลด์ ("account_no", "promptpay_id") ไม่ใช่คู่ชื่อ/ค่า
            ):
                found.append((first.value, second.value))
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            # JSON ทั้งก้อนในสตริง: '{"account_no": "1234567890", ...}'
            stripped = node.value.lstrip()
            if stripped.startswith("{"):
                try:
                    blob = json.loads(stripped)
                except ValueError:
                    blob = None
                if isinstance(blob, dict):
                    for key, value in blob.items():
                        if isinstance(value, str) and _hit(key):
                            found.append((key, value))
        elif isinstance(node, ast.Assign):
            for target in node.targets:
                name = _target_name(target)
                if _hit(name) and _is_str(node.value):
                    found.append((name, node.value.value))
        elif isinstance(node, ast.AnnAssign):
            name = _target_name(node.target)
            if _hit(name) and _is_str(node.value):
                found.append((name, node.value.value))
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            args = node.args
            positional = [*args.posonlyargs, *args.args]
            for arg, default in zip(positional[-len(args.defaults) :], args.defaults):
                if arg.arg in names and _is_str(default):
                    found.append((arg.arg, default.value))
            for arg, default in zip(args.kwonlyargs, args.kw_defaults):
                if arg.arg in names and _is_str(default):
                    found.append((arg.arg, default.value))
    return found


# ไฟล์นี้เอง: ข้อมูลทดสอบของตัวสแกน (เลขไม่ซ้ำโดยตั้งใจ ใน JSON/tuple ที่ตัวสแกนต้องจับได้) ไม่ใช่ fixture —
# ยกเว้นเฉพาะไฟล์นี้ไฟล์เดียว และ `test_the_scan_exempts_only_this_one_file` ล็อกว่าไม่ลามไปไฟล์อื่น
SELF = Path(__file__).resolve()


def _offenders(files: list[Path]) -> list[str]:
    bad: list[str] = []
    for path in files:
        if path.resolve() == SELF:
            continue
        source = path.read_text(encoding="utf-8")
        for name, value in bound_string_literals(source, NUMBER_NAMES, suffix=True):
            if not is_repeated_digit(value):
                bad.append(
                    f"{path.relative_to(ROOT)}: {name} ผูกกับ literal ที่ไม่ใช่เลขตัวเดียวซ้ำ"
                )
        for name, _ in bound_string_literals(source, NAME_NAMES):
            bad.append(
                f"{path.relative_to(ROOT)}: {name} ผูกกับ literal (ต้อง import จาก tests/bank_transfer_support.py)"
            )
    return bad


# --------------------------------------------------------------------------
# ข้อ 2 — fixture ตามชื่อฟิลด์
# --------------------------------------------------------------------------


def test_every_literal_bound_to_an_account_field_is_a_single_repeated_digit() -> None:
    """🔴 mutation ของ AC-1: ใส่เลขไม่ซ้ำใน fixture (`account_no="1234567890"`) แล้วต้องแดง —
    ตัวที่ฆ่าคือเทสนี้ (สแกนไฟล์จริง) และ `test_the_detector_...` ด้านล่าง (พิสูจน์ตัวสแกนเอง)
    """
    files = _py_files("tests") + _py_files("scripts")
    assert len(files) > 100  # glob ชี้ผิดที่ = รายการว่าง = ผ่านเงียบ
    assert _offenders(files) == []


def test_the_existing_seller_fixtures_are_covered_by_the_rule_not_exempted() -> None:
    """15 จุดของ `bank_account_no="0000000000"` ที่มีอยู่ก่อนใบนี้ต้องถูกสแกนเจอและผ่านโดยไม่ต้องแก้"""
    hits = [
        (path, value)
        for path in _py_files("tests")
        for name, value in bound_string_literals(path.read_text("utf-8"), NUMBER_NAMES)
        if name == "bank_account_no"
    ]
    assert len(hits) >= 10
    assert all(is_repeated_digit(value) for _, value in hits)


@pytest.mark.parametrize(
    "source",
    [
        'f(account_no="1234567890")',
        'f(promptpay_id="0812345678")',
        'f(bank_account_no="1234567890")',
        '{"account_no": "1234567890"}',
        'account_no = "1234567890"',
        'self.account_no = "1234567890"',
        'account_no: str = "1234567890"',
        'def f(account_no="1234567890"): ...',
        'def f(*, promptpay_id="1234567890"): ...',
        'f(account_no="")',  # ว่างก็ไม่ใช่เลขตัวเดียวซ้ำ — ใช้ตัวแปรแทน
        'f(account_no="0000000001")',
    ],
)
def test_the_detector_flags_each_binding_shape_that_carries_a_non_repeated_number(
    source: str,
) -> None:
    hits = bound_string_literals(source, NUMBER_NAMES, suffix=True)
    assert hits and not all(is_repeated_digit(v) for _, v in hits)


@pytest.mark.parametrize(
    "source",
    [
        'f(account_no="0000000000")',
        '{"promptpay_id": "111111111111111"}',
        "f(account_no=FAKE)",
        'f(account_no="0" * 10)',
        'f(other="1234567890")',
    ],
)
def test_the_detector_passes_repeated_digits_and_non_literal_bindings(
    source: str,
) -> None:
    hits = bound_string_literals(source, NUMBER_NAMES, suffix=True)
    assert all(is_repeated_digit(v) for _, v in hits)


def test_an_account_name_literal_is_flagged_wherever_it_is_bound() -> None:
    assert bound_string_literals('f(account_name="x")', NAME_NAMES)
    assert bound_string_literals('{"account_name": "x"}', NAME_NAMES)
    assert not bound_string_literals("f(account_name=FAKE_A_ACCOUNT_NAME)", NAME_NAMES)


# --------------------------------------------------------------------------
# ข้อ 1 — ผู้เขียนคีย์เป็นเซตปิด
# --------------------------------------------------------------------------

# ที่เดียวที่ literal `"bank_transfer"` ล้วน ๆ ปรากฏได้ในโค้ดจริง (ไม่นับ tests/):
EXPECTED_KEY_LITERAL_FILES = {
    # migration ของใบนี้ — ใส่ค่า "" เท่านั้น (ตรวจจากแถวจริงด้านล่าง)
    "alembic/versions/6cdc6e4b373d_bank_transfer_setting.py",
    # ตัวอ่าน/ตัวเขียนในชั้น repository (BANK_TRANSFER_KEY)
    "app/repositories/platform_setting_repository.py",
    # เส้น operator — เป็นชื่อ lane (LANE) ไม่ใช่คีย์: คีย์มาจาก BANK_TRANSFER_KEY ของ repository
    "scripts/platform_settings/platform_settings_ops.py",
    # ชื่อ lane ใน PRODUCTION_LANES
    "scripts/_production_gate.py",
}


def _files_with_literal(literal: str, roots: tuple[str, ...]) -> set[str]:
    out: set[str] = set()
    for root in roots:
        for path in _py_files(root):
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                if isinstance(node, ast.Constant) and node.value == literal:
                    out.add(str(path.relative_to(ROOT)))
    return out


def test_the_key_literal_appears_only_in_the_closed_set_of_files() -> None:
    found = _files_with_literal(KEY, ("app", "scripts", "alembic"))
    assert found == EXPECTED_KEY_LITERAL_FILES


def _files_referencing_names(names: set[str], roots: tuple[str, ...]) -> set[str]:
    out: set[str] = set()
    for root in roots:
        for path in _py_files(root):
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                if (isinstance(node, ast.Name) and node.id in names) or (
                    isinstance(node, ast.Attribute) and node.attr in names
                ):
                    out.add(str(path.relative_to(ROOT)))
    return out


def test_only_the_repository_and_the_operator_lane_can_write_the_key() -> None:
    writers = _files_referencing_names(
        {"set_bank_transfer_raw", "BANK_TRANSFER_KEY"}, ("app", "scripts")
    )
    assert writers == {
        "app/repositories/platform_setting_repository.py",
        "scripts/platform_settings/platform_settings_ops.py",
    }


_WRITE_SQL = re.compile(
    r"\b(update|insert\s+into|delete\s+from)\s+platform_settings\b", re.IGNORECASE
)


def test_no_app_or_script_writes_platform_settings_with_raw_sql_and_only_the_repository_uses_update() -> (
    None
):
    raw_sql = []
    update_users = []
    for path in _py_files("app") + _py_files("scripts"):
        source = path.read_text(encoding="utf-8")
        if _WRITE_SQL.search(source):
            raw_sql.append(str(path.relative_to(ROOT)))
        for node in ast.walk(ast.parse(source)):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, (ast.Name, ast.Attribute))
                and getattr(node.func, "id", getattr(node.func, "attr", "")) == "update"
                and any(
                    isinstance(a, ast.Name) and a.id == "PlatformSetting"
                    for a in node.args
                )
            ):
                update_users.append(str(path.relative_to(ROOT)))
    assert raw_sql == []
    assert update_users == ["app/repositories/platform_setting_repository.py"]


async def test_the_migration_leaves_the_key_empty_and_removes_the_old_one(
    db_session: AsyncSession,
) -> None:
    """ตรวจจาก **แถวจริง** หลัง `alembic upgrade head` ของ conftest — ไม่ใช่จากซอร์ส"""
    rows = (
        await db_session.execute(
            text(
                "SELECT key, value FROM platform_settings "
                "WHERE key IN ('bank_transfer', 'platform_promptpay_id')"
            )
        )
    ).all()
    assert [(r.key, r.value) for r in rows] == [(KEY, "")]


# --------------------------------------------------------------------------
# ข้อ 3 — เส้น operator ไม่มี argument รับค่า · ค่าเข้าทาง prompt เท่านั้น
# --------------------------------------------------------------------------

ALLOWED_OPTIONS = {
    "--actor",
    "--target",
    "--commit",
    "--audit-log",
    "--plan-hash",
    "--backup-ref",
    "--help",
    "-h",
}


def _subparsers() -> dict:
    parser = ops.build_parser()
    action = next(
        a for a in parser._actions if a.choices and hasattr(a, "_name_parser_map")
    )
    return dict(action.choices)


def test_both_subcommands_exist_and_their_option_set_is_the_closed_set() -> None:
    subparsers = _subparsers()
    assert set(subparsers) == {"set-bank-transfer", "clear-bank-transfer"}
    for name, sub in subparsers.items():
        options = {s for action in sub._actions for s in action.option_strings}
        assert options == ALLOWED_OPTIONS, name
        assert not [
            a for a in sub._actions if not a.option_strings and a.dest != "help"
        ], f"{name}: มี positional argument"


@pytest.mark.parametrize(
    "argv",
    [
        [
            "set-bank-transfer",
            "--actor",
            "a@example.test",
            "--account-no",
            "0000000000",
        ],
        ["set-bank-transfer", "--actor", "a@example.test", "--account-name", "x"],
        [
            "set-bank-transfer",
            "--actor",
            "a@example.test",
            "--promptpay-id",
            "0000000000",
        ],
        ["set-bank-transfer", "--actor", "a@example.test", "--bank-name", "x"],
        ["set-bank-transfer", "--actor", "a@example.test", "--value", "x"],
        ["set-bank-transfer", "--actor", "a@example.test", "--file", "x"],
        ["set-bank-transfer", "--actor", "a@example.test", "0000000000"],
    ],
)
def test_there_is_no_way_to_pass_the_value_on_the_command_line(argv: list[str]) -> None:
    with pytest.raises(SystemExit) as exc:
        ops.build_parser().parse_args(argv)
    assert exc.value.code == 2


def _calls(tree: ast.AST) -> list[ast.Call]:
    return [n for n in ast.walk(tree) if isinstance(n, ast.Call)]


def _callee(call: ast.Call) -> str:
    return ast.unparse(call.func)


def test_the_lane_reads_values_only_through_the_tty_prompter_and_reads_no_files_or_env_for_them() -> (
    None
):
    tree = ast.parse(Path(ops.__file__).read_text(encoding="utf-8"))
    prompter_class = next(
        n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "TtyPrompter"
    )
    inside = {id(c) for c in _calls(prompter_class)}
    reads = [
        _callee(c)
        for c in _calls(tree)
        if _callee(c) in {"input", "getpass.getpass"} and id(c) not in inside
    ]
    assert reads == []  # input()/getpass() อยู่ใน TtyPrompter เท่านั้น
    assert {_callee(c) for c in _calls(prompter_class)} >= {"input", "getpass.getpass"}

    forbidden = {
        "open",
        "read_text",
        "read_bytes",
        "sys.stdin.read",
        "sys.stdin.readline",
        "os.getenv",
    }
    assert [_callee(c) for c in _calls(tree) if _callee(c) in forbidden] == []
    assert not [
        c
        for c in _calls(tree)
        if _callee(c).endswith((".read_text", ".read_bytes", ".readlines"))
    ]

    env_keys = {
        c.args[0].value
        for c in _calls(tree)
        if _callee(c) == "os.environ.get"
        and c.args
        and isinstance(c.args[0], ast.Constant)
    }
    assert env_keys == {"OPS_TOTP_SECRET_PATH", "DATABASE_URL"}
    assert not [
        n
        for n in ast.walk(tree)
        if isinstance(n, ast.Subscript) and ast.unparse(n.value) == "os.environ"
    ]


# --------------------------------------------------------------------------
# A11 Context ข้อ 4 — lane ใหม่ต้องอยู่ในทุกรายชื่อ closed-world ของ lane (ไม่ใช่ lane ที่ไม่มีด่านใดเห็น)
# --------------------------------------------------------------------------


def test_the_new_lane_is_in_every_closed_world_list_that_sweeps_lanes() -> None:
    assert "platform_settings_ops" in TARGET_GUARD_IDS
    names = {p.name for p in DOC_SOURCES}
    assert {"platform_settings_ops.py", "README.md"} <= names
    readmes = [
        p
        for p in DOC_SOURCES
        if p.name == "README.md" and p.parent.name == "platform_settings"
    ]
    assert len(readmes) == 1
    assert "bank_transfer" in PRODUCTION_LANES


def test_the_directory_does_not_shadow_a_standard_library_module() -> None:
    """A11-D2: `python scripts/<file>.py` ใส่ `scripts/` ไว้หัว `sys.path` — ไดเรกทอรีชื่อ `platform`
    จะบังโมดูลมาตรฐาน · ตรวจทุกชื่อใต้ `scripts/` ไม่ใช่แค่ชื่อเดียว"""
    scripts = ROOT / "scripts"
    shadows = sorted(
        entry.name
        for entry in scripts.iterdir()
        if (entry.is_dir() or entry.suffix == ".py")
        and entry.stem in sys.stdlib_module_names
    )
    assert shadows == []
    assert not (scripts / "platform").exists()
    assert (scripts / "platform_settings" / "platform_settings_ops.py").is_file()


def test_the_detector_also_sees_prefixed_uppercase_constants_when_suffix_matching() -> (
    None
):
    """🔴 mutation C1: `FAKE_B_ACCOUNT_NO = <เลขไม่ซ้ำ>` ต้องถูกจับ — ชื่อคงที่มีคำนำหน้าและตัวพิมพ์ใหญ่"""
    source = 'FAKE_B_ACCOUNT_NO = "1234567890"\nPLATFORM_PROMPTPAY_ID = "x"'
    assert (
        bound_string_literals(source, NUMBER_NAMES) == []
    )  # โหมดเดิมไม่จับ (พิสูจน์ว่าต่างกันจริง)
    assert bound_string_literals(source, NUMBER_NAMES, suffix=True) == [
        ("FAKE_B_ACCOUNT_NO", "1234567890")
    ]


@pytest.mark.parametrize(
    "source",
    [
        'x = ("account_no", "1234567890")',
        'x = ["promptpay_id", "0812345678"]',
        """x = '{"bank_name": "b", "account_no": "1234567890"}'""",
        """x = '{"promptpay_id": "0812345678"}'""",
    ],
)
def test_the_detector_sees_name_value_pairs_and_whole_json_blobs(source: str) -> None:
    """L-4 — เส้นทางที่ keyword/dict/assign ไม่ครอบ · 🔴 mutation: ถอด branch นี้ทิ้ง → ทั้งสี่ต้องแดง"""
    hits = bound_string_literals(source, NUMBER_NAMES, suffix=True)
    assert len(hits) == 1 and not is_repeated_digit(hits[0][1])


def test_the_detector_ignores_pairs_and_blobs_that_are_not_account_fields() -> None:
    source = 'a = ("order_no", "1234567890")\nb = \'{"order_no": "1234567890"}\'\nc = ("account_no", x)'
    assert bound_string_literals(source, NUMBER_NAMES, suffix=True) == []


def test_the_name_field_is_also_caught_inside_a_json_blob() -> None:
    source = """x = '{"account_name": "นายสมชาย"}'"""
    assert bound_string_literals(source, NAME_NAMES) == [("account_name", "นายสมชาย")]


def test_the_scan_exempts_only_this_one_file() -> None:
    files = _py_files("tests") + _py_files("scripts")
    exempt = [p for p in files if p.resolve() == SELF]
    assert exempt == [Path(__file__).resolve()]
    # ยกเว้นแล้วไม่ได้แปลว่าตัวสแกนตาบอด: ไฟล์นี้ถ้าไม่ยกเว้นมี offender จริง (พิสูจน์ว่าข้อมูลทดสอบถูกจับ)
    hits = bound_string_literals(SELF.read_text("utf-8"), NUMBER_NAMES, suffix=True)
    assert [v for _, v in hits if not is_repeated_digit(v)]
