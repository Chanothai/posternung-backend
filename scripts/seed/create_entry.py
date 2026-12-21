"""สร้างแถวโปสเตอร์ใหม่ที่ไม่มีแถวใดแทนอยู่ — "เส้นที่ 9" · ADR-0015 Amendment 8 (INF-52)

    # 1. เขียนใบงาน create-entry.csv เอง (ไม่มีตัวสร้างใบงาน — ไม่มีอะไรให้ดึงจาก DB)
    ./venv/bin/python scripts/seed/create_entry.py                       # 2. dry-run (default)
    ./venv/bin/python scripts/seed/create_entry.py --commit \
        --reviewed-at <เวลาที่คุณตัดสิน ISO-8601 พร้อม timezone>

🔴 **ค่าตัวอย่างข้างบนเป็น placeholder ที่ก๊อปทั้งบรรทัดแล้วรันไม่ผ่านโดยตั้งใจ** — ดู
`correction_entry.py` `assert_not_in_the_future()` · **`--target production` เปิดแล้ว**
(A8-D1) ผ่าน `production_gate()` ทั้งก้อน ①–⑧ — ขั้นตอนเต็มอยู่ที่ `scripts/seed/README.md`
§7 · บน production ใช้ `--actor` (ไม่มี `--reviewed-by` เพราะแถวนี้ไม่มีคอลัมน์ผู้ตรวจ)

## เส้นนี้ทำอะไร และ **ไม่ทำอะไร** (ADR-0015 A8-D2 · A8-D5)

**INSERT แถว `posters` อิสระอย่างเดียว** — ของที่ไม่มีแถวใดแทนอยู่เลย (เช่น ดีไซน์ที่สอง
ของหนังเรื่องเดียวกัน) · ไม่มีพ่อ ไม่เขียน `poster_splits` ไม่เขียน `poster_images`
ไม่ UPDATE แถวใดทั้งสิ้น · ของชิ้นเพิ่มของดีไซน์ที่มีแถวอยู่แล้วและยัง `is_unique = f`
ไปทางเส้นที่ 6 (`split_entry.py`) ไม่ใช่ที่นี่ · พ่อที่ `is_unique = t` แล้ว (เซ็นแล้ว)
ชิ้นเพิ่มมาทางนี้ (A8 OD-1 → b — ไม่แก้ ADR-0024 D3)

| คอลัมน์ | ที่มา |
|---|---|
| `title` · `price` · `condition_grade` · `width_in` · `height_in` | ใบงาน — allowlist ปิดห้าตัว (A8 OD-4) |
| `size_format` | **derive** จาก `width_in`/`height_in` ด้วย `app.core.size_format.derive_size_format()` ตัวเดียว (ADR-0009 D4/D16) — ไม่ใช่คอลัมน์ในใบงาน |
| `id` | `uuid4()` ออกตอน **commit** (A8-D6) — dry-run ไม่ออก id และ digest ไม่ผูก id |
| `seller_id` | `HOUSE_SELLER_ID` **ตายตัวในโค้ด ไม่ใช่คอลัมน์ในใบงาน** (ADR-0035 OD-1) |
| `approved_at` · `approved_by` | `--reviewed-at` · actor ที่ผ่านด่านบน production (A8 OD-3) — dev/sit ไม่มี actor ⇒ `approved_by` เป็น NULL |
| `status` · `is_unique` · `needs_review` · … | **ไม่เขียน** — `server_default` ของคอลัมน์ (ADR-0025 D5 — เซตผู้เขียน `posters.status` ไม่ขยับ) |
| `verified_at` · `published_at` | **NULL เสมอ** (ADR-0027) — แถวใหม่ยังไม่ขึ้นขาย ต้องผ่านเส้นที่ 5 (เซ็น) และเส้นรูปแยกรอบ |

## กันรันซ้ำ (A8-D7)

uuid4 ไม่มีวันชนกัน จึงไม่มี constraint ใดกัน `--commit` ไฟล์เดิมสองรอบ ⇒ ถ้าให้
`--audit-log` (บังคับบน production) lane **ปฏิเสธเมื่อไฟล์ audit ของ target นี้มี record
`committed` ของ lane `create` ที่ `file_sha256` เท่ากับไฟล์นี้** · dry-run พิมพ์จำนวนแถว
เดิมที่ `title` ตรงกัน (เทียบแบบไม่สนตัวพิมพ์ใหญ่เล็กและช่องว่างหัวท้าย) ของทุกแถวให้คนเห็น
— ตรงกัน**ไม่ใช่เหตุให้ปฏิเสธ** (ดีไซน์ที่สองของเรื่องเดียวกันตรงกันโดยชอบธรรม)
⚠️ ด่านนี้พึ่ง audit log — log หาย = ด่านหาย · บน dev/sit ที่ไม่ให้ `--audit-log` ไม่มีด่านนี้
"""

from __future__ import annotations

import argparse
import hashlib
import os
import sys
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

SEED_DIR = Path(__file__).resolve().parent
REPO_ROOT = SEED_DIR.parents[1]
sys.path.insert(0, str(REPO_ROOT))

from app.core.size_format import derive_size_format  # noqa: E402
from scripts.seed._shared import (  # noqa: E402
    PrecheckError,
    _parse_reviewed_at,
    assert_not_in_the_future,
    read_sheet_rows,
)
from scripts.seed.apply_suggestions import _load_env  # noqa: E402
from scripts.seed.correction_entry import DEFAULT_CORRECTION_CSV  # noqa: E402
from scripts.seed.manual_entry import (  # noqa: E402
    DEFAULT_MANUAL_CSV,
    SIT_ENV_FILE,
    TARGETS,
    assert_target,
    field_specs as manual_field_specs,
)
from scripts.seed.reference_entry import DEFAULT_REFERENCE_CSV  # noqa: E402
from scripts.seed.split_entry import (  # noqa: E402
    DEFAULT_SPLIT_CSV,
    _parse_price,
)

LANE = "create"
DEFAULT_CREATE_CSV = SEED_DIR / "create-entry.csv"

# 🔴 allowlist ปิด (A8 OD-4) — คอลัมน์ที่ใบงานกรอกได้ **มีห้าตัวเท่านั้น** ไม่มี `id` /
# `seller_id` / `status` / `is_unique` / `size_format` · เพิ่มคอลัมน์ = ADR-0015 amendment
# ก่อน (มีเทสล็อกรายชื่อ + เทสล็อกว่า header ที่มีคอลัมน์อื่นปนถูกปฏิเสธ)
CREATE_SHEET_COLUMNS = ("title", "price", "condition_grade", "width_in", "height_in")

# ความยาวของ posters.title (String(255)) — เกินแล้ว PostgreSQL ปฏิเสธเป็น 500 ตอน commit
TITLE_MAX_LENGTH = 255


# --------------------------------------------------------------------------
# นิยามฟิลด์ + การตรวจรูปแบบ (pure — ไม่แตะ DB)
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class CreateRow:
    """หนึ่งแถวของใบงานที่ผ่านการตรวจรูปแบบแล้ว (ใบงานนี้ไม่มีแนวคิด "แถวที่ยังไม่กรอก")"""

    lineno: int
    title: str
    price: Decimal
    condition_grade: (
        "PosterCondition"  # noqa: F821 - forward ref (import ข้างใน parse_rows)
    )
    width_in: Decimal | None
    height_in: Decimal | None


def _title_key(title: str) -> str:
    """กุญแจเทียบ title ซ้ำ — ตัดช่องว่างหัวท้าย + ไม่สนตัวพิมพ์ (ตรงกับ SQL lower(trim()))"""
    return title.strip().lower()


def assert_header_is_the_closed_allowlist(raw_rows: list[dict[str, str]]) -> None:
    """ใบงานที่มีคอลัมน์นอก allowlist (เช่น `id` · `seller_id` · `status`) ถูกปฏิเสธทั้งไฟล์

    `read_sheet_rows()` ตรวจแค่ว่า "ขาดคอลัมน์ที่ต้องมี" — ไม่ตรวจว่า "เกินมา" ซึ่งสำหรับ
    เส้นนี้คือสิ่งสำคัญกว่า: คอลัมน์เกินแล้วถูกเมินเงียบ ๆ ทำให้คนเชื่อว่าตั้ง `seller_id`
    หรือ `status` ได้ทั้งที่ไม่มีผลอะไร
    """
    if not raw_rows:
        return
    extra = [name for name in raw_rows[0] if name not in CREATE_SHEET_COLUMNS]
    if extra:
        raise PrecheckError(
            f"ใบงานมีคอลัมน์นอก allowlist: {', '.join(extra)}\n"
            f"เส้นนี้รับเฉพาะ {', '.join(CREATE_SHEET_COLUMNS)} (A8 OD-4) — seller เป็น "
            "house ตายตัว · id ออกตอน commit · status/is_unique เป็น server_default · "
            "size_format derive เอง"
        )


def parse_rows(raw_rows: list[dict[str, str]]) -> tuple[list[CreateRow], int]:
    """ตรวจรูปแบบทุกแถว → (แถวที่ถูกต้อง, จำนวนแถวว่างที่ข้าม) — ผิดแม้แถวเดียว raise ทั้งไฟล์

    แถวที่ว่างครบห้าช่องข้ามเงียบ ๆ (แถวจุลภาคล้วนที่ spreadsheet ทิ้งไว้ท้ายไฟล์) แต่ **นับ**
    แล้วรายงาน · แถวที่กรอกบางช่อง = ปฏิเสธทั้งไฟล์ (เส้นนี้ INSERT ครั้งเดียวจบ ไม่มี
    "เติมทีหลัง") · `width_in`/`height_in` ต้องมาคู่กันหรือว่างคู่กัน — ขาดด้านเดียวทำให้
    `derive_size_format()` คืน NULL เงียบ ๆ ซึ่งคือการหลุดของข้อมูลที่ตั้งใจกรอก
    """
    assert_header_is_the_closed_allowlist(raw_rows)
    specs = manual_field_specs()
    rows: list[CreateRow] = []
    errors: list[str] = []
    blank = 0

    for lineno, raw in enumerate(raw_rows, start=2):  # +1 header, +1 นับจาก 1
        prefix = f"บรรทัด {lineno}"
        texts = {name: raw.get(name, "") for name in CREATE_SHEET_COLUMNS}
        if not any(texts.values()):
            blank += 1
            continue

        row_errors: list[str] = []
        for name in ("title", "price", "condition_grade"):
            if not texts[name]:
                row_errors.append(f"{prefix}: {name} ว่าง — ต้องกรอก")
        if bool(texts["width_in"]) != bool(texts["height_in"]):
            row_errors.append(
                f"{prefix}: width_in/height_in ต้องกรอกคู่กันหรือเว้นว่างคู่กัน "
                "(ขาดด้านเดียว = size_format เป็น NULL เงียบ ๆ — ADR-0009 D16)"
            )
        if row_errors:
            errors.extend(row_errors)
            continue

        errors_before = len(errors)
        parsed: dict[str, Any] = {"width_in": None, "height_in": None}
        try:
            parsed["title"] = specs["title"].parse(texts["title"])
            if len(parsed["title"]) > TITLE_MAX_LENGTH:
                raise ValueError(
                    f"ยาว {len(parsed['title'])} ตัวอักษร เกินคอลัมน์ posters.title "
                    f"({TITLE_MAX_LENGTH})"
                )
        except ValueError as exc:
            errors.append(f"{prefix}: title — {exc}")
        for name, parse in (
            ("price", _parse_price),
            ("condition_grade", specs["condition_grade"].parse),
        ):
            try:
                parsed[name] = parse(texts[name])
            except ValueError as exc:
                errors.append(f"{prefix}: {name} — {exc}")
        for name in ("width_in", "height_in"):
            if not texts[name]:
                continue
            try:
                parsed[name] = specs[name].parse(texts[name])
            except ValueError as exc:
                errors.append(f"{prefix}: {name} — {exc}")

        if len(errors) == errors_before:  # ไม่มี error ใดของแถวนี้
            rows.append(
                CreateRow(
                    lineno=lineno,
                    title=parsed["title"],
                    price=parsed["price"],
                    condition_grade=parsed["condition_grade"],
                    width_in=parsed["width_in"],
                    height_in=parsed["height_in"],
                )
            )

    if errors:
        raise PrecheckError(
            f"ใบงานไม่ผ่านการตรวจรูปแบบ {len(errors)} จุด — ไม่เขียนอะไรเลยทั้งไฟล์:\n  "
            + "\n  ".join(errors)
        )
    return rows, blank


def assert_own_sheet(path: Path) -> None:
    """ปฏิเสธใบงานของเส้นอื่น — pure เพื่อให้ test ครอบได้โดยไม่ต้องมีไฟล์จริง

    ใบงานของเส้นที่ 3/4/5/6 มีคอลัมน์คนละชุด — ส่งมาผิดไฟล์จะชนด่าน allowlist อยู่แล้ว
    แต่บอกชื่อเส้นให้ตรง ๆ ดีกว่าให้คนไล่หาว่าคอลัมน์ไหนเกิน
    """
    others = {
        DEFAULT_MANUAL_CSV.name: ("เส้นที่ 3", "manual_entry.py"),
        DEFAULT_REFERENCE_CSV.name: ("เส้นที่ 4", "reference_entry.py"),
        DEFAULT_CORRECTION_CSV.name: ("เส้นที่ 5", "correction_entry.py"),
        DEFAULT_SPLIT_CSV.name: ("เส้นที่ 6", "split_entry.py"),
    }
    hit = others.get(path.name)
    if hit is None:
        return
    lane, script = hit
    raise PrecheckError(
        f"--file ชี้ไปที่ {path.name} ซึ่งเป็นใบงานของ **{lane}** ({script}) — "
        f"เส้นนี้ใช้ {DEFAULT_CREATE_CSV.name} ที่เขียนเอง (คอลัมน์: "
        f"{', '.join(CREATE_SHEET_COLUMNS)})"
    )


def read_sheet(path: Path) -> list[dict[str, str]]:
    if not path.is_file():
        raise PrecheckError(
            f"ไม่พบใบงาน {path}\n"
            f"เขียน {DEFAULT_CREATE_CSV.name} เอง — header: {','.join(CREATE_SHEET_COLUMNS)}"
        )
    return read_sheet_rows(
        path,
        required_columns=CREATE_SHEET_COLUMNS,
        sheet_columns=CREATE_SHEET_COLUMNS,
        maker_script="(เขียนเอง — ไม่มีตัวสร้างใบงาน)",
        free_text_columns=("title",),
    )


# --------------------------------------------------------------------------
# วางแผนการเขียน (pure — รับสถานะปัจจุบันเข้ามา ไม่ query เอง)
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class PlannedCreate:
    row: CreateRow
    # derive_size_format() — None เมื่อไม่ได้กรอกขนาด · OTHER เมื่อวัดแล้วไม่เข้าสเกล
    size_format: "SizeFormat | None"  # noqa: F821 - forward ref
    # จำนวนแถวเดิมใน DB ที่ title ตรงกัน — ข้อมูลให้คนเห็นตอน dry-run ไม่ใช่เงื่อนไขปฏิเสธ
    existing_title_matches: int


def plan_creates(
    rows: list[CreateRow], existing_title_counts: dict[str, int]
) -> list[PlannedCreate]:
    """แถวใบงาน + จำนวนแถวเดิมต่อ title → แผนสร้าง — pure · ไม่มีด่านปฏิเสธรายแถว

    `existing_title_counts` = {`_title_key(title)`: จำนวนแถวใน `posters` ที่ title เทียบแล้ว
    ตรงกัน} · ไม่มีใน dict = 0 · **ไม่มี action แบบ SKIP** — ทุกแถวที่ผ่านการตรวจรูปแบบ
    ถูกสร้าง (ดีไซน์ที่สองของเรื่องเดียวกันมี title ตรงกับของเดิมได้โดยชอบธรรม)
    """
    return [
        PlannedCreate(
            row=row,
            size_format=derive_size_format(row.width_in, row.height_in),
            existing_title_matches=existing_title_counts.get(_title_key(row.title), 0),
        )
        for row in rows
    ]


def _plan_digest_input(plans: list[PlannedCreate]) -> str:
    """สตริง deterministic ของแผน ใช้เป็น `plans_repr` ของ `plan_digest()` (A3-D3 ④)

    ผูกทุกค่าที่จะลงแถวใหม่ + จำนวนแถวเดิมที่ title ตรงกัน (สถานะ DB ที่เปลี่ยนระหว่างรอ
    → hash เปลี่ยน) · **ไม่ผูก `id`** (A8-D6) · คงลำดับของไฟล์ — แถวของใบงานนี้ไม่มีกุญแจ
    ธรรมชาติให้เรียง (สองชิ้นที่ title/ราคา/เกรดเหมือนกันเป็นเรื่องปกติ)
    """
    parts = [
        (
            plan.row.lineno,
            plan.row.title,
            str(plan.row.price),
            plan.row.condition_grade.value,
            None if plan.row.width_in is None else str(plan.row.width_in),
            None if plan.row.height_in is None else str(plan.row.height_in),
            None if plan.size_format is None else plan.size_format.value,
            plan.existing_title_matches,
        )
        for plan in plans
    ]
    return repr(parts)


def assert_not_already_committed(
    records: list[dict[str, Any]], *, target: str, file_sha256: str
) -> None:
    """A8-D7 — ปฏิเสธเมื่อ audit log มี record `committed` ของ lane นี้ที่ `file_sha256`
    เท่ากัน **ใน target เดียวกัน** (pure — รับ records ที่อ่านมาแล้ว)

    🔴 เทียบ `target` ด้วย — ไฟล์เดียวกันซ้อมที่ SIT แล้วรันจริงที่ production ได้ ถ้าใช้ไฟล์
    audit ร่วมกัน (บรรทัดของ SIT ต้องไม่บล็อก production) · เทียบ `phase == "committed"`
    เท่านั้น: `intent`/`failed` ไม่ใช่หลักฐานว่า INSERT เกิดขึ้น
    """
    for record in records:
        if (
            record.get("phase") == "committed"
            and record.get("lane") == LANE
            and record.get("target") == target
            and record.get("file_sha256") == file_sha256
        ):
            raise PrecheckError(
                "ใบงานนี้ถูก --commit ไปแล้ว (audit log มี record 'committed' ของ lane "
                f"{LANE!r} บน target {target!r} ที่ file_sha256 เดียวกัน — ran_at "
                f"{record.get('ran_at')}) · รันซ้ำจะสร้างแถวซ้ำเพราะ id เป็น uuid4 ไม่มี "
                "constraint ใดกัน (ADR-0015 A8-D7) · ถ้าต้องการสร้างเพิ่มจริง ให้แก้ใบงาน "
                "(เนื้อไฟล์ต้องต่างไป) · ดู id ที่สร้างไปแล้วในบรรทัด committed นั้น"
            )


def find_unfinished_intent(
    records: list[dict[str, Any]], *, target: str, file_sha256: str
) -> dict[str, Any] | None:
    """L-1 — record `intent` ล่าสุดของไฟล์นี้บน target นี้ที่ **ไม่มี `committed`/`failed` ตามหลัง**

    แปลว่ารอบก่อนอาจเขียน DB ไปแล้วแต่ audit ไม่ครบ (process ตายกลางทาง / เขียน `committed`
    ไม่สำเร็จ) — guard A8-D7 มองไม่เห็นเพราะมันดูแค่ `committed` · เป็นคำเตือน ไม่ใช่เหตุปฏิเสธ
    (intent ค้างอาจเป็น commit ที่ล้มก่อนเขียนอะไรจริงก็ได้) · pure
    """
    pending: dict[str, Any] | None = None
    for record in records:
        if (
            record.get("lane") != LANE
            or record.get("target") != target
            or record.get("file_sha256") != file_sha256
        ):
            continue
        phase = record.get("phase")
        if phase == "intent":
            pending = record
        elif phase in ("committed", "failed"):
            pending = None
    return pending


def assert_schema_ready(missing_columns: list[str], has_house_seller: bool) -> None:
    """ปลายทางต้องมีคอลัมน์ครบและมีแถว house seller — pure เพื่อให้ test ครอบได้"""
    if missing_columns:
        raise PrecheckError(
            "ตาราง posters ของปลายทางไม่มีคอลัมน์: "
            f"{', '.join(missing_columns)}\n"
            "แปลว่า **ปลายทางตามหลัง develop อยู่** — ถ้ารันในคอนเทนเนอร์คือ image เก่า "
            "(ต้อง build/pull ใหม่) ถ้ารันบน host คือ DB ยังไม่ `alembic upgrade head`"
        )
    if not has_house_seller:
        raise PrecheckError(
            "ไม่พบแถว HOUSE_SELLER_ID ใน seller_profiles ของปลายทาง — เส้นนี้ผูก seller "
            "เป็น house ตายตัว (ADR-0035 OD-1) ไม่มีแถวนี้ = FK ชน · ตรวจ migration"
        )


# --------------------------------------------------------------------------
# รายงาน
# --------------------------------------------------------------------------


def _report(
    plans: list[PlannedCreate], blank_rows: int, target_label: str, committed: bool
) -> None:
    print()
    print("=" * 72)
    print(f"ปลายทาง : {target_label}")
    print(f"แถวในใบงาน : {len(plans)} (ข้ามแถวว่าง {blank_rows})")
    print()
    print(
        f"🔴 จะสร้างแถวใหม่ {len(plans)} แถว (INSERT อย่างเดียว · ไม่แตะแถวเดิมใด ๆ):"
    )
    for plan in plans:
        row = plan.row
        size = (
            "ไม่ได้ระบุขนาด"
            if row.width_in is None
            else f"{row.width_in} × {row.height_in} นิ้ว → size_format "
            f"{plan.size_format.value if plan.size_format else None}"
        )
        print(
            f"  บรรทัด {row.lineno:>4}  {row.title!r} · เกรด {row.condition_grade.value} · "
            f"ราคา {row.price} บาท · {size}"
        )
        if plan.existing_title_matches:
            print(
                f"                ⚠️  มีแถวเดิมใน DB ที่ title ตรงกัน "
                f"{plan.existing_title_matches} แถว — ตั้งใจสร้างดีไซน์/ชิ้นใหม่จริงไหม?"
            )
        else:
            print("                ไม่มีแถวเดิมที่ title ตรงกัน")
    print()
    print(
        "  ↑ seller = house ตายตัว · status/is_unique/needs_review เป็น server_default · "
        "verified_at/published_at = NULL (แถวใหม่ยังไม่ขึ้นขาย — ต้องผ่านเส้นที่ 5 แล้ว"
        "ค่อยเปิดขาย) · id ออกตอน --commit"
    )
    print()
    print(f"สรุป: จะสร้าง {len(plans)} แถว")
    if not committed:
        print()
        print("DRY-RUN — ไม่ได้เขียนอะไรลง database (ใส่ --commit เพื่อเขียนจริง)")
        print(f"🔴 ยืนยันจำนวน {len(plans)} แถวข้างบนก่อนใส่ --commit")
    print("=" * 72)


# --------------------------------------------------------------------------
# ตัวรัน
# --------------------------------------------------------------------------

_REQUIRED_POSTER_COLUMNS = (
    "seller_id",
    "approved_at",
    "approved_by",
    "width_in",
    "height_in",
    "size_format",
)


async def _check_schema(session: Any) -> None:
    from sqlalchemy import select, text

    from app.models.poster import Poster
    from app.models.seller import HOUSE_SELLER_ID, SellerProfile

    result = await session.execute(
        text(
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_schema = current_schema() AND table_name = :table"
        ),
        {"table": Poster.__tablename__},
    )
    present = set(result.scalars().all())
    missing = [c for c in _REQUIRED_POSTER_COLUMNS if c not in present]
    has_house = False
    if not missing:
        has_house = (
            await session.scalar(
                select(SellerProfile.id).where(SellerProfile.id == HOUSE_SELLER_ID)
            )
        ) is not None
    assert_schema_ready(missing, has_house)


async def _load_existing_title_counts(
    session: Any, rows: list[CreateRow]
) -> dict[str, int]:
    from sqlalchemy import func, select

    from app.models.poster import Poster

    keys = sorted({_title_key(row.title) for row in rows})
    if not keys:
        return {}
    key_expr = func.lower(func.trim(Poster.title))
    result = await session.execute(
        select(key_expr, func.count()).where(key_expr.in_(keys)).group_by(key_expr)
    )
    return {key: count for key, count in result.all()}


async def run(args: argparse.Namespace, target_label: str, *, now: datetime) -> int:
    from sqlalchemy.exc import IntegrityError

    from app.core.database import async_session_maker
    from app.models.poster import Poster
    from app.models.seller import HOUSE_SELLER_ID
    from scripts import _production_gate
    from scripts._audit import (
        AuditReadFailed,
        AuditWriteFailed,
        append_audit_line,
        read_audit_lines,
    )

    assert_own_sheet(args.file)
    rows, blank_rows = parse_rows(read_sheet(args.file))
    if not rows:
        print("ใบงานไม่มีแถวข้อมูล — ไม่มีอะไรให้ทำ")
        return 0

    is_production = getattr(args, "target", "dev") == "production"
    file_sha256 = hashlib.sha256(args.file.read_bytes()).hexdigest()

    async with async_session_maker() as session:
        await _check_schema(session)
        plans = plan_creates(rows, await _load_existing_title_counts(session, rows))

        gate_result = None
        digest = ""
        if is_production:
            # A8-D5 — ด่าน 8 ข้อบังคับทั้ง dry-run และ commit · ④ = ไฟล์ + แผน (ไม่มี
            # ไฟล์อื่นที่ lane นี้อ่าน — ไม่มี --counts)
            digest = _production_gate.plan_digest(
                args.file.read_bytes(), _plan_digest_input(plans)
            )
            gate_result = await _production_gate.production_gate(
                session, args, lane=LANE, plans_digest=digest, now=now
            )
            print(f"\nplan-hash (ใช้กับ --plan-hash ตอน --commit): {digest}")

        # A8-D7 — กันรันซ้ำ · production บังคับมี --audit-log (ด่าน ⑥ ผ่านแล้วข้างบน)
        # dev/sit ใช้เมื่อให้ --audit-log มาเท่านั้น
        audit_path = Path(args.audit_log) if getattr(args, "audit_log", None) else None
        if audit_path is not None:
            try:
                audit_records = read_audit_lines(audit_path)
                assert_not_already_committed(
                    audit_records,
                    target=args.target,
                    file_sha256=file_sha256,
                )
                unfinished = find_unfinished_intent(
                    audit_records, target=args.target, file_sha256=file_sha256
                )
                if unfinished is not None:
                    print(
                        "\n⚠️  audit log มี 'intent' ของไฟล์นี้ (ran_at "
                        f"{unfinished.get('ran_at')}) ที่ไม่มี 'committed'/'failed' ตามหลัง — "
                        "รอบก่อนอาจเขียน DB ไปแล้วแต่ audit ไม่ครบ · ตรวจ posters ว่ามีแถว "
                        "ที่ title/ราคาตรงใบงานนี้อยู่แล้วหรือยัง **ก่อน** --commit",
                        file=sys.stderr,
                    )
            except AuditReadFailed as exc:
                raise PrecheckError(
                    f"อ่าน --audit-log ไม่ได้ ({exc}) — ตรวจไม่ได้ว่าใบงานนี้ถูก commit "
                    "ไปแล้วหรือยัง จึงไม่รัน (ADR-0015 A8-D7)"
                ) from None

        _report(plans, blank_rows, target_label, committed=args.commit)
        if not args.commit:
            return 0

        approved_by = gate_result.actor_user_id if gate_result is not None else None
        created_ids: list[tuple[uuid.UUID, str]] = []

        audit_kwargs: dict[str, Any] = {}
        if audit_path is not None:
            audit_kwargs = dict(
                lane=LANE,
                target=args.target,
                file_name=args.file.name,
                file_sha256=file_sha256,
                plan_hash=digest,
                rows_planned=len(plans),
                actor_user_id=approved_by,
                reviewed_at=args.reviewed_at,
                ran_at=now,
                backup_ref=getattr(args, "backup_ref", None),
                image_tag=gate_result.image_tag if gate_result is not None else None,
            )
            try:
                append_audit_line(
                    audit_path,
                    _production_gate.audit_record(
                        phase="intent", rows_written=0, **audit_kwargs
                    ),
                )
            except AuditWriteFailed as exc:
                print(
                    f"เขียน audit ไม่สำเร็จ ({exc}) — ไม่เขียนอะไรลง DB",
                    file=sys.stderr,
                )
                return 1

        def _note_failed(exc: Exception) -> None:
            if audit_path is None:
                return
            try:
                append_audit_line(
                    audit_path,
                    _production_gate.audit_record(
                        phase="failed",
                        rows_written=0,
                        error=type(exc).__name__,
                        **audit_kwargs,
                    ),
                )
            except AuditWriteFailed:
                pass  # rollback ไปแล้ว — เขียน audit ไม่ได้ก็ไม่มีอะไรให้ทำต่อ

        try:
            for plan in plans:
                # 🔴 คอลัมน์ที่ตั้งค่าได้ **ปิดรายการ** (A8-D5) — id/seller/approved_*
                # มาจากระบบ · title/price/grade/ขนาดมาจากใบงาน · size_format derive ·
                # ห้ามมี status/is_unique/verified_at/published_at (มีเทส AST ล็อก)
                poster_id = uuid.uuid4()
                session.add(
                    Poster(
                        id=poster_id,
                        title=plan.row.title,
                        price=plan.row.price,
                        condition_grade=plan.row.condition_grade,
                        width_in=plan.row.width_in,
                        height_in=plan.row.height_in,
                        size_format=plan.size_format,
                        seller_id=HOUSE_SELLER_ID,
                        approved_at=args.reviewed_at,
                        approved_by=approved_by,
                    )
                )
                created_ids.append((poster_id, plan.row.title))
            await session.commit()
        except IntegrityError as exc:
            await session.rollback()
            _note_failed(exc)
            print(
                f"\n🔴 commit ล้มเหลว (IntegrityError) — rollback แล้ว ไม่มีอะไรถูกเขียนจริง:"
                f"\n{exc}",
                file=sys.stderr,
            )
            return 1
        except Exception as exc:
            await session.rollback()
            _note_failed(exc)
            raise

    print(f"\nสร้างแถวใหม่แล้ว {len(created_ids)} แถว")
    # A8-D6 — พิมพ์ id ของทุกแถวใหม่ **ก่อน** เขียนบรรทัด committed (ถ้าเขียน audit พัง
    # id ยังอยู่บนจอ) · INF-59 ต้องใช้ id นี้ตั้งชื่อโฟลเดอร์รูป · เส้นที่ 5 ใช้ทำใบงานถัดไป
    print("\nid ของแถวที่สร้าง (ส่งต่อ INF-59 / เส้นที่ 5 — ไม่ผูกกับ digest):")
    for poster_id, title in created_ids:
        print(f"  {poster_id}  {title!r}")

    if audit_path is not None:
        # `audit_record()` ไม่ถูกเพิ่มคีย์ (A5-D3) — รายการ id ใส่ที่ระดับ record ของ
        # lane นี้เอง (A8-D6 · ทรง A6-D5)
        record = _production_gate.audit_record(
            phase="committed", rows_written=len(created_ids), **audit_kwargs
        )
        record["created_poster_ids"] = [str(poster_id) for poster_id, _ in created_ids]
        try:
            append_audit_line(audit_path, record)
        except AuditWriteFailed as exc:
            print(
                f"🔴 เขียน DB สำเร็จแล้วแต่เขียน audit 'committed' ไม่สำเร็จ ({exc}) — "
                "มีบรรทัด intent อยู่แล้ว · ห้ามรันซ้ำ (จะสร้างแถวซ้ำ) · คัดลอก id "
                "ข้างบนเก็บไว้ทันที",
                file=sys.stderr,
            )
            return 1
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument(
        "--commit",
        action="store_true",
        help="เขียนลง database จริง (ไม่ใส่ = dry-run นับแถวอย่างเดียว)",
    )
    parser.add_argument(
        "--file",
        type=Path,
        default=DEFAULT_CREATE_CSV,
        help=f"ใบงาน (default: {DEFAULT_CREATE_CSV.name})",
    )
    parser.add_argument(
        "--target",
        choices=TARGETS,
        default="dev",
        help="ปลายทาง — sit ต้องรันข้างในคอนเทนเนอร์ sit และ "
        f"DATABASE_URL ต้องตรงกับ {SIT_ENV_FILE} เป๊ะ · production เปิดแล้วตาม ADR-0015 "
        "Amendment 8 (A8-D1) ต้องผ่านด่าน 8 ข้อ (--actor · TOTP · --plan-hash · "
        "--audit-log · --backup-ref)",
    )
    parser.add_argument(
        "--reviewed-at",
        metavar="<เวลาที่คุณตัดสิน ISO-8601 พร้อม timezone>",
        help="บังคับเมื่อ --commit · ใช้เป็น approved_at ของแถวใหม่ · 🔴 ไม่มี default เป็น"
        "เวลาปัจจุบัน และค่าที่อยู่ในอนาคตถูกปฏิเสธ (เวลาที่คนตัดสินย้อนไปข้างหน้าไม่ได้)",
    )
    parser.add_argument(
        "--actor",
        default=None,
        metavar="<อีเมลแอดมิน google-only>",
        help="บังคับเมื่อ --target production (A3-D3 ①) · กลายเป็น approved_by ของแถวใหม่",
    )
    parser.add_argument(
        "--plan-hash",
        default=None,
        metavar="<sha256>",
        help="บังคับตอน --commit บน production (A3-D3 ④)",
    )
    parser.add_argument(
        "--audit-log",
        default=None,
        metavar="<path ใต้ OPS_AUDIT_DIR>",
        help="บังคับเมื่อ --target production (A3-D3 ⑥) · dev/sit ให้หรือไม่ให้ก็ได้ — ถ้าให้ "
        "จะเปิดด่านกันรันซ้ำ (A8-D7) และเขียน audit เหมือน production",
    )
    parser.add_argument(
        "--backup-ref",
        default=None,
        metavar="<path ใต้ OPS_BACKUP_DIR>",
        help="บังคับตอน --commit บน production (A3-D3 ⑦)",
    )
    args = parser.parse_args()

    # 🔴 จุดเดียวในโมดูลที่อ่านนาฬิกา — และอ่านเพื่อ **ปฏิเสธ** เท่านั้น
    # ไม่เคยถูกใช้เป็นค่าให้ args.reviewed_at
    now = datetime.now(timezone.utc)

    if args.target == "production" and not args.actor:
        parser.error("--target production ต้องระบุ --actor ด้วย (A3-D3 ①)")

    if args.commit:
        if not args.reviewed_at:
            parser.error("--commit ต้องระบุ --reviewed-at ด้วย")
        try:
            args.reviewed_at = _parse_reviewed_at(args.reviewed_at)
            assert_not_in_the_future(args.reviewed_at, now=now)
        except PrecheckError as exc:
            parser.error(str(exc))

    # ‹INF-39 · code-critic M-1› `_load_env()` โยน `PrecheckError` ได้ — ต้องครอบ
    try:
        _load_env(args.target)
    except PrecheckError as exc:
        print(f"precheck ไม่ผ่าน: {exc}", file=sys.stderr)
        return 1
    database_url = os.environ.get("DATABASE_URL", "")
    if not database_url:
        print(f"ไม่พบ DATABASE_URL (target={args.target})", file=sys.stderr)
        return 1

    try:
        target_label = (
            f"{assert_target(database_url, args.target)}  [--target {args.target}]"
        )
    except PrecheckError as exc:
        print(
            f"precheck ไม่ผ่าน: {exc}\n"
            f"(--target sit ต้องรันข้างในคอนเทนเนอร์ sit และ DATABASE_URL ต้องตรงกับ "
            f"{SIT_ENV_FILE} เป๊ะ · --target production ต้องตรงกับ .env.production เป๊ะ"
            " และรันในคอนเทนเนอร์ production — ADR-0015 Amendment 3)",
            file=sys.stderr,
        )
        return 1

    import asyncio

    from asyncpg.exceptions import PostgresError
    from sqlalchemy.exc import SQLAlchemyError

    def _sit_hint() -> str:
        if args.target != "sit":
            return ""
        return (
            "\n--target sit ต้องรัน **ข้างในคอนเทนเนอร์ sit** ไม่ใช่จากเครื่องนี้:\n"
            "  docker compose -p posternung-sit \\\n"
            "    -f docker-compose.yml -f docker-compose.sit.yml --env-file .env.sit \\\n"
            "    exec app python scripts/seed/create_entry.py --target sit"
        )

    try:
        return asyncio.run(run(args, target_label, now=now))
    except PrecheckError as exc:
        print(f"precheck ไม่ผ่าน: {exc}", file=sys.stderr)
        return 1
    except OSError as exc:
        print(
            f"ต่อ database ไม่ได้ (target={args.target}): {exc}{_sit_hint()}",
            file=sys.stderr,
        )
        return 1
    except (PostgresError, SQLAlchemyError) as exc:
        # ‹INF-51 · มติ 2 GATE 1› พิมพ์แค่ชื่อ exception — ข้อความอาจฝัง credential
        print(
            f"ต่อ database ไม่ได้ (target={args.target}): "
            f"{type(exc).__name__}{_sit_hint()}",
            file=sys.stderr,
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
