"""`app/core/bank_transfer.py` — รูปของค่า `bank_transfer` (INF-46 · ADR-0035 A11-D1 · ADR-0015 A11-D7)

ตัวตรวจ/parse **ที่เดียว** — เส้นอ่านของผู้ซื้อกับ lane ของเจ้าของใช้ฟังก์ชันชุดนี้ชุดเดียว (เทส identity
ของฝั่ง lane อยู่ที่ `test_platform_settings_ops.py`) · ค่าปลอมมาจาก `tests/bank_transfer_support.py` ที่เดียว
"""

from __future__ import annotations

import json

import pytest

from app.core import bank_transfer as bt
from tests.bank_transfer_support import (
    FAKE_A_ACCOUNT_NAME,
    FAKE_A_ACCOUNT_NO,
    FAKE_A_BANK_NAME,
    FAKE_A_PROMPTPAY_REFERENCE,
    FAKE_B_PROMPTPAY_PHONE,
    NATIONAL_ID_SHAPED,
    NOT_A_PLACEHOLDER_ACCOUNT_NO,
    typed,
)

# literal ที่ไม่ใช่เลขตัวเดียวซ้ำ/ชื่อบัญชี ต้องไม่ผูกกับชื่อฟิลด์ตรง ๆ (closed-world · A11-D8 ข้อ 2)
SPACED_AND_DASHED = " 000-000 0000 "
DASHED = "000-000-0000"
BLANK = ""
SPACED_NAME = "  ชื่อ นามสกุล  "
THAI_NAME = "สมชาย ใจดี ๑๒"
NEWLINE_NAME = "ก\nข"
TWELVE_DIGITS = "12"
DISTINCT_NAME = "ชื่อพิเศษไม่ซ้ำ\n"


def _normalize(**overrides: object) -> bt.BankTransfer:
    return bt.normalize_bank_transfer(**{**typed(), **overrides})


def _problems(**overrides: object) -> tuple[str, ...]:
    with pytest.raises(bt.BankTransferInvalid) as exc:
        _normalize(**overrides)
    return exc.value.problems


def _stored(**fields: object) -> str:
    base = {
        "bank_name": FAKE_A_BANK_NAME,
        "account_name": FAKE_A_ACCOUNT_NAME,
        "account_no": FAKE_A_ACCOUNT_NO,
        "promptpay_id": FAKE_A_PROMPTPAY_REFERENCE,
    }
    base.update(fields)
    return json.dumps(base, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


# --------------------------------------------------------------------------
# เลขบัญชี
# --------------------------------------------------------------------------


@pytest.mark.parametrize("digits", ["0" * 10, "0" * 15])
def test_account_no_accepts_the_inclusive_boundaries(digits: str) -> None:
    assert _normalize(account_no=digits).account_no == digits


@pytest.mark.parametrize("digits", ["0" * 9, "0" * 16, "", "   "])
def test_account_no_rejects_outside_ten_to_fifteen_digits(digits: str) -> None:
    assert any(p.startswith("account_no:") for p in _problems(account_no=digits))


@pytest.mark.parametrize(
    "raw",
    [
        "0" * 9 + "x",  # ตัวอักษรแทรก
        "๐" * 10,  # เลขไทย — isdigit() ของ Unicode ผ่านแต่ไม่ใช่ 0-9
        "０" * 10,  # เลขเต็มความกว้าง
        "²" * 10,  # superscript ที่ isdigit() เป็นจริง
        "+" + "0" * 10,
        "0" * 5 + "\t" + "0" * 5,  # tab ไม่ใช่ช่องว่างที่ตัดให้
    ],
)
def test_account_no_accepts_only_ascii_digits(raw: str) -> None:
    assert any(p.startswith("account_no:") for p in _problems(account_no=raw))


def test_account_no_has_spaces_and_dashes_removed_before_checking() -> None:
    assert _normalize(account_no=SPACED_AND_DASHED).account_no == FAKE_A_ACCOUNT_NO


# --------------------------------------------------------------------------
# PromptPay
# --------------------------------------------------------------------------


@pytest.mark.parametrize("empty", [None, "", "   "])
def test_promptpay_blank_means_null(empty: str | None) -> None:
    assert _normalize(promptpay_id=empty).promptpay_id is None


def test_promptpay_accepts_the_15_digit_reference_and_the_10_digit_phone() -> None:
    assert _normalize(promptpay_id="0" * 15).promptpay_id == "0" * 15
    assert _normalize(promptpay_id=FAKE_B_PROMPTPAY_PHONE).promptpay_id == "0" * 10


@pytest.mark.parametrize(
    "raw", ["0" * 9, "0" * 11, "0" * 12, "0" * 14, "0" * 16, "1" * 10, "x" * 15]
)
def test_promptpay_rejects_every_other_shape(raw: str) -> None:
    problems = _problems(promptpay_id=raw)
    assert [p for p in problems if p.startswith("promptpay_id:")]
    # รูปอื่นไม่ใช่รูปบัตรประชาชน — ข้อความต้องเป็นข้อความทั่วไป ไม่ใช่ข้อความของ 13 หลัก
    assert not any("ประจำตัวประชาชน" in p for p in problems)


@pytest.mark.parametrize(
    "raw",
    [NATIONAL_ID_SHAPED, "1-1111-11111-11-1", " " + NATIONAL_ID_SHAPED + " "],
)
def test_promptpay_13_digits_is_rejected_as_a_national_id_shape(raw: str) -> None:
    problems = _problems(promptpay_id=raw)
    assert any("เลขประจำตัวประชาชน" in p for p in problems)


@pytest.mark.parametrize("digits", ["0" * 12, "0" * 14])
def test_the_national_id_message_is_only_for_exactly_13_digits(digits: str) -> None:
    assert not any("ประจำตัวประชาชน" in p for p in _problems(promptpay_id=digits))


# --------------------------------------------------------------------------
# ชื่อธนาคาร / ชื่อบัญชี
# --------------------------------------------------------------------------


@pytest.mark.parametrize("field,limit", [("bank_name", 100), ("account_name", 200)])
def test_names_accept_exactly_the_limit_and_reject_one_more(
    field: str, limit: int
) -> None:
    assert getattr(_normalize(**{field: "ก" * limit}), field) == "ก" * limit
    assert any(
        p.startswith(f"{field}:") for p in _problems(**{field: "ก" * (limit + 1)})
    )


@pytest.mark.parametrize("field", ["bank_name", "account_name"])
@pytest.mark.parametrize("blank", ["", "   "])
def test_names_reject_blank(field: str, blank: str) -> None:
    assert any(p.startswith(f"{field}:") for p in _problems(**{field: blank}))


@pytest.mark.parametrize("field", ["bank_name", "account_name"])
@pytest.mark.parametrize(
    "bad",
    [
        "ก\nข",  # ตัวแบ่งบรรทัด
        "ก\rข",
        "ก\tข",
        "ก\x00ข",
        "ก\x1bข",  # ESC
        "ก\u200bข",  # zero-width space (Cf)
        "ก\u202eข",  # right-to-left override (Cf)
        "ก\u2028ข",  # line separator (Zl)
        "ก\u2029ข",  # paragraph separator (Zp)
        "ก\u00a0ข",  # NBSP (Zs ที่ไม่ใช่ ASCII)
        "ก\u3000ข",  # ช่องว่างเต็มความกว้าง
        "กข\n",  # ท้ายบรรทัด (strip() ปกติจะกลืน — ต้องไม่ถูกกลืน)
    ],
)
def test_names_reject_control_format_and_exotic_whitespace_characters(
    field: str, bad: str
) -> None:
    assert any(p.startswith(f"{field}:") for p in _problems(**{field: bad}))


def test_names_are_nfc_normalized_so_two_typings_compare_equal() -> None:
    decomposed = "é"
    composed = "é"
    assert decomposed != composed
    assert _normalize(bank_name=decomposed).bank_name == composed
    assert (
        _normalize(bank_name=decomposed).bank_name
        == _normalize(bank_name=composed).bank_name
    )


def test_names_are_stripped_of_surrounding_ascii_spaces_but_keep_inner_text() -> None:
    assert _normalize(account_name=SPACED_NAME).account_name == "ชื่อ นามสกุล"


def test_thai_text_with_combining_marks_is_accepted() -> None:
    assert _normalize(account_name=THAI_NAME).account_name == THAI_NAME


def test_every_problem_is_reported_in_one_round() -> None:
    problems = _problems(
        bank_name=BLANK,
        account_name=NEWLINE_NAME,
        account_no=TWELVE_DIGITS,
        promptpay_id=NATIONAL_ID_SHAPED,
    )
    assert {p.split(":")[0] for p in problems} == {
        "bank_name",
        "account_name",
        "account_no",
        "promptpay_id",
    }


@pytest.mark.parametrize(
    "field", ["bank_name", "account_name", "account_no", "promptpay_id"]
)
def test_non_string_values_are_rejected_for_the_right_field(field: str) -> None:
    kwargs = {field: 12345}
    assert any(p.startswith(f"{field}:") for p in _problems(**kwargs))


# --------------------------------------------------------------------------
# 🔴 ข้อความ/repr ห้ามมีค่า (BR-P11)
# --------------------------------------------------------------------------

_DISTINCT = {
    "bank_name": "ชื่อแบงก์พิเศษ\n",  # ผิด → ต้องไม่ถูก echo
    "account_name": DISTINCT_NAME,
    "account_no": "9" * 9 + "x",
    "promptpay_id": "8" * 12,
}


def test_error_messages_never_contain_the_typed_values() -> None:
    with pytest.raises(bt.BankTransferInvalid) as exc:
        bt.normalize_bank_transfer(**_DISTINCT)
    text = str(exc.value) + " ".join(exc.value.problems) + repr(exc.value)
    for value in _DISTINCT.values():
        assert value.strip() not in text
    assert "9" * 9 not in text and "8" * 12 not in text


def test_national_id_rejection_does_not_echo_the_value_or_its_length() -> None:
    with pytest.raises(bt.BankTransferInvalid) as exc:
        _normalize(promptpay_id=NATIONAL_ID_SHAPED)
    text = str(exc.value)
    assert NATIONAL_ID_SHAPED not in text and "1111" not in text


def test_repr_and_str_show_masks_only_never_full_numbers_or_names() -> None:
    value = _normalize(
        account_no=NOT_A_PLACEHOLDER_ACCOUNT_NO,
        promptpay_id="1" * 14 + "2",
    )
    for rendered in (repr(value), str(value), f"{value}", f"{value!r}"):
        assert NOT_A_PLACEHOLDER_ACCOUNT_NO not in rendered
        assert "1" * 14 + "2" not in rendered
        assert FAKE_A_ACCOUNT_NAME not in rendered
        assert "****1112 (10 หลัก)" in rendered
        assert "****1112 (15 หลัก)" in rendered


def test_mask_digits_is_last_four_plus_length_and_null_is_marked() -> None:
    assert bt.mask_digits("1234567890") == "****7890 (10 หลัก)"
    assert bt.mask_digits("1" * 14 + "2") == "****1112 (15 หลัก)"
    assert bt.mask_digits(None) == "(ไม่มี)"


@pytest.mark.parametrize(
    "digits,expected",
    [
        ("0000000000", True),
        ("1" * 15, True),
        ("0000000001", False),
        ("", False),
        ("๐๐๐๐๐๐๐๐๐๐", False),
        ("aaaaaaaaaa", False),
    ],
)
def test_is_repeated_digit(digits: str, expected: bool) -> None:
    assert bt.is_repeated_digit(digits) is expected


# --------------------------------------------------------------------------
# ค่าที่เก็บ
# --------------------------------------------------------------------------


def test_stored_form_is_canonical_json_with_thai_text_unescaped() -> None:
    stored = _normalize().to_stored()
    assert json.loads(stored) == {
        "bank_name": FAKE_A_BANK_NAME,
        "account_name": FAKE_A_ACCOUNT_NAME,
        "account_no": FAKE_A_ACCOUNT_NO,
        "promptpay_id": FAKE_A_PROMPTPAY_REFERENCE,
    }
    assert FAKE_A_BANK_NAME in stored  # ไม่ถูก escape เป็น \uXXXX
    assert stored == _stored()  # คีย์เรียงคงที่ ไม่มีช่องว่าง


def test_empty_string_is_unset() -> None:
    reading = bt.parse_stored("")
    assert reading.state is bt.BankTransferState.UNSET and reading.value is None


def test_canonical_value_round_trips_to_valid() -> None:
    original = _normalize()
    reading = bt.parse_stored(original.to_stored())
    assert reading.state is bt.BankTransferState.VALID
    assert reading.value == original


def test_null_promptpay_round_trips() -> None:
    original = _normalize(promptpay_id=None)
    reading = bt.parse_stored(original.to_stored())
    assert reading.state is bt.BankTransferState.VALID
    assert reading.value is not None and reading.value.promptpay_id is None


@pytest.mark.parametrize(
    "raw",
    [
        " ",  # ว่างแต่ไม่ใช่ "" — ไม่มีรูปที่สาม
        "null",
        "[]",
        "{}",
        "not json",
        '{"bank_name":"x"',  # JSON ขาด
        "[" * 100000,  # ซ้อนลึกจน parser ล้ม
        json.dumps({"bank_name": FAKE_A_BANK_NAME}),  # คีย์ไม่ครบ
        _stored()[:-1] + ',"extra":"x"}',  # คีย์เกิน
        _stored(account_no=DASHED),  # ผ่านตัวตรวจแต่ไม่ canonical
        _stored(account_no="0" * 9),  # สั้นไป
        _stored(promptpay_id=NATIONAL_ID_SHAPED),  # 13 หลักเก็บไม่ได้แม้อยู่ใน DB แล้ว
        _stored(promptpay_id=BLANK),  # "" ไม่ใช่ null
        _stored(bank_name="  " + FAKE_A_BANK_NAME),  # ไม่ canonical
        _stored(bank_name=""),
        _stored(account_name=123),
        _stored(account_no=None),
        " " + _stored(),  # เว้นวรรคนำ → ไม่ใช่ canonical
        _stored().replace('":"', '": "', 1),  # เว้นวรรคใน JSON
        json.dumps(  # escape \uXXXX แทนอักษรไทย → ไม่ canonical
            json.loads(_stored()),
            ensure_ascii=True,
            sort_keys=True,
            separators=(",", ":"),
        ),
    ],
)
def test_every_other_stored_shape_is_unusable_not_an_exception(raw: str) -> None:
    reading = bt.parse_stored(raw)
    assert reading.state is bt.BankTransferState.UNUSABLE
    assert reading.value is None


# --------------------------------------------------------------------------
# เลขหลุดเข้าช่องชื่อ (INF-46 M-3) — ตัวตรวจกลาง ใช้ทั้ง lane และตัวอ่าน
# --------------------------------------------------------------------------

_SIX_DIGITS_IN_ONE_RUN = [
    "สาขา 123456",
    "สาขา 1234-56",
    "สาขา 123 456",
    "สาขา 12 34 56",
    "1234–567–890",  # en dash (Pd)
    "สาขา ๑๒๓๔๕๖",  # เลขไทย
    "สาขา ١٢٣٤٥٦",  # อารบิก-อินดิก
    "สาขา １２３４５６",  # เต็มความกว้าง
    "สาขา 12๓4５6",  # ผสมหลายอักษร
    "123456789012",
]
_ALLOWED_DIGITS = [
    "สาขาปี 2567",  # พ.ศ. 4 หลัก
    "สาขา 12345",  # 5 หลัก = ขอบที่ยังผ่าน
    "12345 ก 67890",  # ตัวอักษรคั่น = รีเซ็ต
    "สาขา 2567 / 2568 ก",  # เครื่องหมาย / คั่น
    "เลขที่ 99/9 หมู่ 1",
]


@pytest.mark.parametrize("field", ["bank_name", "account_name"])
@pytest.mark.parametrize("bad", _SIX_DIGITS_IN_ONE_RUN)
def test_names_reject_six_or_more_consecutive_digits_without_echoing_them(
    field: str, bad: str
) -> None:
    problems = _problems(**{field: bad})
    assert [p for p in problems if p.startswith(f"{field}:")]
    rendered = " ".join(problems)
    assert bad not in rendered
    assert not any(ch.isdigit() and ch not in "0123456789" for ch in rendered)
    assert "123456" not in rendered


@pytest.mark.parametrize("field", ["bank_name", "account_name"])
@pytest.mark.parametrize("ok", _ALLOWED_DIGITS)
def test_names_with_short_digit_runs_are_accepted(field: str, ok: str) -> None:
    assert getattr(_normalize(**{field: ok}), field) == ok


def test_a_stored_value_with_an_account_number_in_the_name_is_unusable() -> None:
    """ตัวอ่านใช้ตัวตรวจเดียวกัน — ค่าที่เก็บไว้แล้วมีเลขในชื่อต้องนับว่าใช้ไม่ได้ ไม่ถูกส่งให้ผู้ซื้อ"""
    leaky = _stored(bank_name=_SIX_DIGITS_IN_ONE_RUN[0])
    assert bt.parse_stored(leaky).state is bt.BankTransferState.UNUSABLE
