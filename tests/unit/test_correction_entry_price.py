"""`price` เป็นฟิลด์ที่ 5 ของเส้นที่ 5 — ส่วนที่เป็น pure (ไม่ต้องมี DB) · INF-60

ADR-0015 **Amendment 9** (A9-D1 · D2 · D3 · D4 · D8) — ด่านของ DB สด (D6 ล็อก · D7 ไม่มีใครถือของ)
อยู่ที่ `test_correction_entry_price_lane.py` และ `tests/integration/test_correction_price_race.py`

🔴 เทสในไฟล์นี้ทุกตัวถูกพิสูจน์ด้วย mutation แล้ว (ตารางผลอยู่ในรายงานของใบงาน) — ตัวที่ล็อก
กฎ "ราคาไม่ล้างลายเซ็น แต่เกรดล้าง" คือคู่ `test_a_price_only_change_*` / `test_a_grade_change_*`
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from decimal import Decimal

import pytest

from app.models.enums import PosterCondition, PosterStatus
from scripts.seed import correction_entry as mod
from scripts.seed._shared import PrecheckError
from scripts.seed.correction_entry import (
    CASCADE_TRIGGER_FIELDS,
    CorrectionRow,
    PosterState,
    RowAction,
    assert_price_changes_within_bounds,
    assert_signable,
    audit_entries,
    parse_price,
    parse_rows,
    plan_writes,
    price_ceiling,
    render_price,
    verify_corrections,
)

PID = uuid.UUID("11111111-1111-1111-1111-111111111111")
PID2 = uuid.UUID("22222222-2222-2222-2222-222222222222")
SIGNED = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)
REVIEWED_AT = datetime(2026, 12, 22, 9, 0, tzinfo=UTC)
WHY_PRICE = "ลดตามเกรดจริงของชิ้นนี้ (ขั้นละ 200 จากฐาน mint)"
WHY_GRADE = "ดูใบจริงซ้ำ พบรอยพับที่มุมล่างขวา"


def _state(**over: object) -> PosterState:
    status = over.pop("status", PosterStatus.available)
    title = over.pop("title", "THOR: RAGNAROK")
    values: dict[str, object] = {
        "condition_grade": PosterCondition.very_fine,
        "is_unique": True,
        "price": Decimal("1890.00"),
        "verified_at": SIGNED,
        "published_at": SIGNED,
    }
    values.update(over)
    return PosterState(values=values, status=status, front_image_count=1, title=title)


def _row(values: dict, reasons: dict, *, pid: uuid.UUID = PID) -> CorrectionRow:
    return CorrectionRow(poster_uuid=pid, values=values, reasons=reasons, lineno=2)


def _price_row(new: int, *, pid: uuid.UUID = PID) -> CorrectionRow:
    return _row({"price": Decimal(new)}, {"price": WHY_PRICE}, pid=pid)


# --------------------------------------------------------------------------
# A9-D3 — ค่าที่รับ (ตัดสินจากไฟล์ล้วน)
# --------------------------------------------------------------------------


@pytest.mark.parametrize("raw", ["1", "890", "1490", "9999999999"])
def test_a_whole_baht_amount_is_read_as_that_exact_decimal(raw: str) -> None:
    assert parse_price(raw) == Decimal(raw)


@pytest.mark.parametrize(
    "raw",
    [
        "0",  # ศูนย์ (OD-2)
        "00",
        "-690",  # ติดลบ
        "+690",
        "890.00",  # ทศนิยม — แม้จะเป็นจำนวนเต็มก็ไม่รับ
        "890.5",
        "1,490",  # ตัวคั่นหลักพัน
        "1 490",
        " 890",
        "890 ",
        "฿890",
        "890฿",
        "890บาท",
        "๑๔๙๐",  # เลขไทย — str.isdigit() รับ แต่ราคาต้องไม่รับ
        "１４９０",  # เลขเต็มความกว้าง
        # 🔴 INF-60 critic L-2 — เลขปนภาษา: ตัวแรกเป็น ASCII `1` ผ่าน `[1-9]` ได้ ที่เหลือเป็นเลข
        # Unicode ซึ่ง `\d` (ไม่มี re.ASCII) รับและ `Decimal()` อ่านเป็น 1490 ได้ — ชุดเลขไทยล้วน
        # ข้างบนไม่จับ mutant นั้นเพราะตายที่ตัวแรกอยู่แล้ว
        "1๔๙๐",
        "1４９０",
        "1490๐",
        "14٩0",  # เลขอาหรับ-อินดิก
        "0890",  # ขึ้นต้นด้วย 0 — กำกวมกับฐานแปด/พิมพ์ผิด
        "1e3",
        "abc",
        "10000000000",  # เกินเพดาน Numeric(12,2) = 9,999,999,999 บาท
    ],
)
def test_anything_but_plain_ascii_whole_baht_is_refused(raw: str) -> None:
    with pytest.raises(ValueError):
        parse_price(raw)


def test_the_ceiling_comes_from_the_column_not_from_a_copy() -> None:
    assert price_ceiling() == 9_999_999_999


def test_a_price_sheet_row_is_refused_whole_file_when_one_amount_is_not_a_whole_baht() -> (
    None
):
    good = {"poster_uuid": str(PID), "price": "1490", "price_reason": WHY_PRICE}
    bad = {"poster_uuid": str(PID2), "price": "1,490", "price_reason": WHY_PRICE}
    with pytest.raises(PrecheckError, match="บรรทัด 3: price"):
        parse_rows([good, bad])


def test_a_price_without_its_reason_is_refused_like_every_other_overwrite() -> None:
    """ADR-0010 A-D2 ข้อ 2 ใช้กับ `price` ครบ — เหตุผลบังคับต่อค่า"""
    with pytest.raises(PrecheckError, match="price_reason ว่าง"):
        parse_rows([{"poster_uuid": str(PID), "price": "1490"}])


def test_a_reason_for_a_price_that_is_not_given_is_refused() -> None:
    with pytest.raises(PrecheckError, match="price ว่าง"):
        parse_rows([{"poster_uuid": str(PID), "price_reason": WHY_PRICE}])


# --------------------------------------------------------------------------
# A9-D3 — ค่าเท่าเดิม = SKIP_SAME (890 กับ 890.00 ต้องไม่ถูกนับเป็นการเขียน)
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "stored", [Decimal("890.00"), Decimal("890"), Decimal("890.0")]
)
def test_the_same_price_in_any_decimal_spelling_is_not_a_write(stored: Decimal) -> None:
    (plan,) = plan_writes(
        [_price_row(890)], {PID: _state(price=stored)}, signed_at=REVIEWED_AT
    )
    assert plan.action is RowAction.SKIP_SAME
    assert plan.field_writes == {}
    assert plan.overwrites == {}
    assert plan.unchanged == {"price": "890.00"}
    assert audit_entries(plan) == ()


def test_render_price_normalises_to_two_places_and_leaves_none_blank() -> None:
    assert render_price(Decimal("890")) == "890.00"
    assert render_price(Decimal("890.00")) == "890.00"
    assert render_price(Decimal("1490.5")) == "1490.50"
    assert render_price(None) == ""


# --------------------------------------------------------------------------
# A9-D2 — แก้ราคาอย่างเดียวไม่ล้างลายเซ็น · แก้เกรดยังล้าง (สองทิศ)
# --------------------------------------------------------------------------


def test_the_cascade_trigger_set_is_the_two_physical_dimensions_and_not_price() -> None:
    assert CASCADE_TRIGGER_FIELDS == ("condition_grade", "is_unique")
    assert "price" not in CASCADE_TRIGGER_FIELDS


def test_a_price_only_change_leaves_signature_and_publication_alone() -> None:
    (plan,) = plan_writes([_price_row(1490)], {PID: _state()}, signed_at=REVIEWED_AT)
    assert plan.action is RowAction.WRITE
    assert plan.field_writes == {"price": Decimal(1490)}
    assert plan.overwrites == {"price": ("1890.00", "1490.00")}
    # assertion เชิงลบ — ลายเซ็นและสถานะเปิดขายต้องไม่ถูกแตะแม้แต่คอลัมน์เดียว
    assert "verified_at" not in plan.field_writes
    assert "published_at" not in plan.field_writes
    assert "verified_at" not in plan.overwrites
    assert "published_at" not in plan.overwrites


def test_a_grade_change_still_clears_signature_and_publication() -> None:
    row = _row(
        {"condition_grade": PosterCondition.fine},
        {"condition_grade": WHY_GRADE},
    )
    (plan,) = plan_writes([row], {PID: _state()}, signed_at=REVIEWED_AT)
    assert plan.field_writes["verified_at"] is None
    assert plan.field_writes["published_at"] is None


def test_grade_and_price_in_one_row_clear_the_shelf_and_keep_both_reasons() -> None:
    row = _row(
        {"condition_grade": PosterCondition.fine, "price": Decimal(1290)},
        {"condition_grade": WHY_GRADE, "price": WHY_PRICE},
    )
    (plan,) = plan_writes([row], {PID: _state()}, signed_at=REVIEWED_AT)
    assert set(plan.field_writes) == {
        "condition_grade",
        "price",
        "verified_at",
        "published_at",
    }
    reasons = {e.field: e.reason for e in audit_entries(plan)}
    assert reasons["price"] == WHY_PRICE  # เหตุผลของคน ไม่ใช่ข้อความ cascade
    assert reasons["condition_grade"] == WHY_GRADE
    assert reasons["verified_at"].startswith("อัตโนมัติ (ADR-0027 D6)")
    # ข้อความ cascade ระบุตัวจุดชนวนเป็นเกรด ไม่ใช่ราคา
    assert "condition_grade" in reasons["verified_at"]
    assert "price" not in reasons["verified_at"]


def test_a_price_audit_row_carries_the_old_value_and_never_a_null_before() -> None:
    (plan,) = plan_writes([_price_row(1490)], {PID: _state()}, signed_at=REVIEWED_AT)
    (entry,) = audit_entries(plan)
    assert (entry.field, entry.value_before, entry.value_after, entry.reason) == (
        "price",
        "1890.00",
        "1490.00",
        WHY_PRICE,
    )


def test_a_price_whose_current_value_is_unknown_is_skipped_not_invented() -> None:
    (plan,) = plan_writes(
        [_price_row(1490)], {PID: _state(price=None)}, signed_at=REVIEWED_AT
    )
    assert plan.action is RowAction.SKIP_NO_TARGET
    assert plan.field_writes == {}


# --------------------------------------------------------------------------
# A9-D4 — กันพิมพ์เลขผิดหลัก (เกณฑ์ 5 เท่า · ไม่มี flag ข้าม)
# --------------------------------------------------------------------------


@pytest.mark.parametrize("new", [378, 1490, 9450])
def test_a_price_inside_one_fifth_to_five_times_passes_the_bound(new: int) -> None:
    assert_price_changes_within_bounds([_price_row(new)], {PID: _state()})


@pytest.mark.parametrize("new", [377, 9451, 18900, 189])
def test_a_price_outside_one_fifth_to_five_times_is_refused(new: int) -> None:
    with pytest.raises(PrecheckError, match="เกิน 5 เท่า"):
        assert_price_changes_within_bounds([_price_row(new)], {PID: _state()})


def test_any_new_price_is_too_big_when_the_old_one_is_zero() -> None:
    with pytest.raises(PrecheckError):
        assert_price_changes_within_bounds(
            [_price_row(1)], {PID: _state(price=Decimal("0.00"))}
        )


def test_the_bound_refuses_the_whole_file_not_just_the_offending_row() -> None:
    fine = _price_row(1490)
    wild = _price_row(18900, pid=PID2)
    with pytest.raises(PrecheckError) as exc:
        assert_price_changes_within_bounds(
            [fine, wild], {PID: _state(), PID2: _state()}
        )
    assert str(PID2) in str(exc.value)
    assert str(PID) not in str(exc.value)


def test_the_bound_has_no_escape_flag_on_the_command_line() -> None:
    import inspect

    source = inspect.getsource(mod.main)
    for escape in ("--force", "--allow-price", "--skip-price", "--allow-large"):
        assert escape not in source


# --------------------------------------------------------------------------
# A9-D8 — digest ④ ผูกค่าราคาเดิม→ใหม่ (ราคาใน DB ขยับระหว่างรอ = hash ไม่ตรง)
# --------------------------------------------------------------------------


def test_the_plan_digest_input_binds_the_old_and_new_price() -> None:
    first = plan_writes([_price_row(1490)], {PID: _state()}, signed_at=REVIEWED_AT)
    moved = plan_writes(
        [_price_row(1490)],
        {PID: _state(price=Decimal("1990.00"))},
        signed_at=REVIEWED_AT,
    )
    assert "1890.00" in mod._plan_digest_input(first)
    assert mod._plan_digest_input(first) != mod._plan_digest_input(moved)


# --------------------------------------------------------------------------
# verify_corrections อ่านราคากลับมาเทียบแบบ normalize (ไม่ใช่เทียบสตริงดิบ)
# --------------------------------------------------------------------------


def test_the_read_back_accepts_the_price_whatever_scale_the_database_returns() -> None:
    plans = plan_writes([_price_row(1490)], {PID: _state()}, signed_at=REVIEWED_AT)
    for stored in (Decimal("1490.00"), Decimal("1490")):
        after = {PID: _state(price=stored)}
        assert verify_corrections(plans, after, signed_at=REVIEWED_AT) == []


def test_the_read_back_reports_a_price_that_did_not_land() -> None:
    plans = plan_writes([_price_row(1490)], {PID: _state()}, signed_at=REVIEWED_AT)
    problems = verify_corrections(plans, {PID: _state()}, signed_at=REVIEWED_AT)
    assert len(problems) == 1
    assert "price ควรเป็น '1490.00'" in problems[0]


# --------------------------------------------------------------------------
# A9-D4 — รายงาน dry-run (ข้อมูลมาจาก DB ที่โหลด ไม่ใช่จากใบงาน)
# --------------------------------------------------------------------------


def _report_text(plans, states, capsys, fields=mod.WRITABLE_FIELDS) -> str:
    mod._report(plans, "test", fields, committed=False, states=states)
    return capsys.readouterr().out


def test_the_report_prints_the_price_block_from_the_loaded_state(capsys) -> None:
    states = {PID: _state(title="THOR: THE DARK WORLD")}
    plans = plan_writes([_price_row(1490)], states, signed_at=REVIEWED_AT)
    out = _report_text(plans, states, capsys)
    assert "THOR: THE DARK WORLD" in out
    assert "เกรดหลังรอบนี้ : very_fine" in out
    assert "status : available" in out
    assert "อยู่บนร้านตอนนี้ : ใช่" in out
    assert "ราคา 1890.00 → 1490.00" in out
    assert "-400.00 บาท (-21.2%)" in out


def test_a_price_only_row_is_not_listed_among_the_rows_leaving_the_shelf(
    capsys,
) -> None:
    states = {PID: _state(title="STAYS ON SHELF")}
    plans = plan_writes([_price_row(1490)], states, signed_at=REVIEWED_AT)
    out = _report_text(plans, states, capsys)
    assert "แถวที่จะหลุดร้าน" not in out
    assert "STAYS ON SHELF" in out  # อยู่ในบล็อกราคา แต่ไม่อยู่ในรายการหลุดร้าน


def test_a_grade_change_on_a_published_row_is_listed_as_leaving_the_shelf(
    capsys,
) -> None:
    states = {PID: _state(title="LEAVES THE SHELF"), PID2: _state(title="STAYS")}
    grade_row = _row(
        {"condition_grade": PosterCondition.fine, "price": Decimal(1290)},
        {"condition_grade": WHY_GRADE, "price": WHY_PRICE},
    )
    plans = plan_writes(
        [grade_row, _price_row(1490, pid=PID2)], states, signed_at=REVIEWED_AT
    )
    out = _report_text(plans, states, capsys)
    assert "แถวที่จะหลุดร้านหลังรอบนี้ 1 แถว" in out
    leaving = out.split("แถวที่จะหลุดร้านหลังรอบนี้")[1]
    assert "LEAVES THE SHELF" in leaving
    assert "STAYS" not in leaving
    assert "เส้นที่ 3" in leaving  # บอกทางเปิดขายกลับ


def test_a_row_that_is_not_on_the_shelf_is_not_reported_as_leaving_it(capsys) -> None:
    """🔴 INF-60 critic L-3(ข) — ของเดิมใช้ใบที่ไม่เคย publish ⇒ แผนไม่มี `published_at` ให้ล้าง
    อยู่แล้ว เทสจึงเขียวแม้ถอด `_on_the_shelf` ออก · ตัวนี้ใช้ใบที่ `published_at` **มีค่า** (แผนล้าง
    มันจริง) แต่ `status = draft` ⇒ ลูกค้าไม่เห็นอยู่แล้ว ไม่ใช่ "หลุดร้าน"

    positive control: ใบ available หน้าตาเดียวกันทุกอย่างต้องถูกลงรายการ — พิสูจน์ว่าแผนล้าง
    `published_at` จริงทั้งสองกรณี สิ่งเดียวที่ต่างคือ status
    """
    row = _row(
        {"condition_grade": PosterCondition.fine}, {"condition_grade": WHY_GRADE}
    )
    on_shelf = {PID: _state(title="LIVE")}
    draft = {PID: _state(title="DRAFT", status=PosterStatus.draft)}

    live_plans = plan_writes([row], on_shelf, signed_at=REVIEWED_AT)
    draft_plans = plan_writes([row], draft, signed_at=REVIEWED_AT)
    assert "published_at" in live_plans[0].overwrites
    assert "published_at" in draft_plans[0].overwrites

    assert "แถวที่จะหลุดร้านหลังรอบนี้ 1 แถว" in _report_text(
        live_plans, on_shelf, capsys
    )
    assert "แถวที่จะหลุดร้าน" not in _report_text(draft_plans, draft, capsys)


def test_the_report_marks_a_non_public_status_as_not_on_the_shelf(capsys) -> None:
    """`published_at` มีค่า แต่ `status` เป็น draft ⇒ ลูกค้าไม่เห็น — ต้องไม่พิมพ์ว่า "ใช่"
    (เรียก `poster_service.is_published()` ตัวเดียวกับหน้าร้าน ไม่ใช่ดู published_at ลอย ๆ)
    """
    states = {PID: _state(status=PosterStatus.draft)}
    plans = plan_writes([_price_row(1490)], states, signed_at=REVIEWED_AT)
    out = _report_text(plans, states, capsys)
    assert "status : draft" in out
    assert "อยู่บนร้านตอนนี้ : ไม่" in out
    assert "อยู่บนร้านตอนนี้ : ใช่" not in out


# --------------------------------------------------------------------------
# INF-60 critic M-1 — รายงานและด่านก่อนเซ็นอ่าน "สิ่งที่แผนจะเขียนจริง" ไม่ใช่ใบงานตรง ๆ
# --------------------------------------------------------------------------


def _grade_and_price_row() -> CorrectionRow:
    return _row(
        {"condition_grade": PosterCondition.fine, "price": Decimal(1490)},
        {"condition_grade": WHY_GRADE, "price": WHY_PRICE},
    )


def test_the_grade_after_the_round_is_the_one_the_plan_writes_not_the_one_in_the_sheet(
    capsys,
) -> None:
    """`--field price` บนแถวที่ใบงานมีเกรดด้วย — เกรดไม่ถูกเขียน รายงานต้องพิมพ์เกรดจาก DB"""
    states = {PID: _state(condition_grade=PosterCondition.very_fine)}
    plans = plan_writes(
        [_grade_and_price_row()], states, ("price",), signed_at=REVIEWED_AT
    )
    assert (
        "condition_grade" not in plans[0].field_writes
    )  # positive: เกรดไม่ถูกเขียนจริง
    out = _report_text(plans, states, capsys)
    assert "เกรดหลังรอบนี้ : very_fine" in out
    assert "เกรดหลังรอบนี้ : fine" not in out


def test_the_grade_after_the_round_follows_the_plan_when_the_grade_is_written(
    capsys,
) -> None:
    states = {PID: _state(condition_grade=PosterCondition.very_fine)}
    plans = plan_writes([_grade_and_price_row()], states, signed_at=REVIEWED_AT)
    assert plans[0].field_writes["condition_grade"] is PosterCondition.fine
    out = _report_text(plans, states, capsys)
    assert "เกรดหลังรอบนี้ : fine" in out
    assert "เกรดหลังรอบนี้ : very_fine" not in out


def test_a_field_filled_in_the_sheet_but_closed_by_the_flag_is_warned_about(
    capsys,
) -> None:
    states = {PID: _state()}
    plans = plan_writes(
        [_grade_and_price_row()], states, ("price",), signed_at=REVIEWED_AT
    )
    assert mod.fields_filled_but_closed_by_flag(plans, ("price",)) == [
        (2, "condition_grade")
    ]
    out = _report_text(plans, states, capsys, fields=("price",))
    assert "ถูก --field ตัดออก 1 ช่อง" in out
    assert "บรรทัด    2  condition_grade" in out


def test_no_warning_when_every_filled_field_is_open(capsys) -> None:
    states = {PID: _state()}
    plans = plan_writes([_grade_and_price_row()], states, signed_at=REVIEWED_AT)
    assert mod.fields_filled_but_closed_by_flag(plans, mod.WRITABLE_FIELDS) == []
    assert "ถูก --field ตัดออก" not in _report_text(plans, states, capsys)


def test_a_grade_in_the_sheet_that_is_not_written_cannot_make_a_signature_pass() -> (
    None
):
    """fail-open ชนิดเดียวกับ M-1 — `--field verified_at` กับใบงานที่มีเกรดไว้: ใบใน DB ไม่มีเกรด
    และเกรดในใบงานไม่ถูกเขียน ⇒ เซ็นไม่ได้ (positive: เปิด `condition_grade` ด้วยก็ผ่าน)
    """
    row = _row(
        {"verified_at": "SIGN", "condition_grade": PosterCondition.fine},
        {"verified_at": "ตรวจครบแล้ว", "condition_grade": WHY_GRADE},
    )
    states = {PID: _state(condition_grade=None)}
    counts = {PID: 1}

    assert_signable([row], states, counts, signed_at=REVIEWED_AT)  # ไม่ระบุ = ทุกฟิลด์
    assert_signable(
        [row],
        states,
        counts,
        signed_at=REVIEWED_AT,
        fields=("verified_at", "condition_grade"),
    )
    with pytest.raises(PrecheckError) as exc:
        assert_signable(
            [row], states, counts, signed_at=REVIEWED_AT, fields=("verified_at",)
        )
    assert "NO_CONDITION_GRADE" in str(exc.value) or "เกรด" in str(exc.value)
