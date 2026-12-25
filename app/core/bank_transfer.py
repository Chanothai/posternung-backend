"""รูปของค่า `platform_settings.bank_transfer` — **ตัวตรวจ/parse ที่เดียว** (ADR-0035 A11-D1)

ผู้ใช้สองฝั่ง ใช้ฟังก์ชันชุดเดียวกัน ไม่มีสำเนา:

* เส้นอ่านของผู้ซื้อ (`platform_setting_repository.get_bank_transfer`) — ตัดสินว่าค่าที่เก็บไว้ใช้ได้ไหม
* เส้นเขียนของเจ้าของ (`scripts/platform_settings/platform_settings_ops.py`) — ตัดสินว่าค่าที่พิมพ์เข้ามาเก็บได้ไหม

ค่าที่เก็บมีสองรูปเท่านั้น (ไม่มีรูปที่สาม): `""` = ยังไม่ตั้ง · หรือ JSON object ที่มีคีย์ครบ 4 ตัว
(`bank_name` · `account_name` · `account_no` · `promptpay_id` ซึ่งเป็น null ได้) ที่ **อยู่ในรูป canonical แล้ว**
— ค่าที่ผ่านตัวตรวจได้แต่ยังไม่ canonical (เช่น เลขบัญชีมีขีด) ถือว่าใช้ไม่ได้ เพื่อให้การเทียบสตริงสองก้อนเท่ากับ
การเทียบค่า

🔴 **ข้อความผิดพลาดทุกข้อในไฟล์นี้ไม่มีค่าที่ตรวจ** (BR-P11 · `security-baseline` §2) — ระบุได้แค่ชื่อฟิลด์กับกติกา
และ `repr()` ของ dataclass ที่เก็บเลขถูกปิดไว้ ไม่งั้น traceback / logger ที่พิมพ์ object จะพาเลขเต็มออกไปด้วย
"""

from __future__ import annotations

import enum
import json
import re
import unicodedata
from dataclasses import dataclass, field

BANK_NAME_MAX = 100
ACCOUNT_NAME_MAX = 200

# ‹ยังไม่ได้ยืนยันกับแหล่งทางการ — ADR-0015 A11 §"ยังไม่ได้ยืนยัน"› ช่วงกว้าง + พึ่งการพิมพ์สองรอบ + mask
ACCOUNT_NO_PATTERN = re.compile(r"[0-9]{10,15}")
# PromptPay ของร้าน = เลขอ้างอิง 15 หลัก (ผู้ใช้ตอบ 2026-12-24) หรือเบอร์มือถือ 10 หลักขึ้นต้น 0
PROMPTPAY_REFERENCE_PATTERN = re.compile(r"[0-9]{15}")
PROMPTPAY_PHONE_PATTERN = re.compile(r"0[0-9]{9}")
NATIONAL_ID_DIGITS = 13

FIELD_KEYS = ("bank_name", "account_name", "account_no", "promptpay_id")


class BankTransferInvalid(ValueError):
    """ค่าไม่ผ่านตัวตรวจ — `problems` รายงานครบทุกข้อในรอบเดียว และ**ไม่มีค่าที่ตรวจอยู่ในนั้น**"""

    def __init__(self, problems: list[str]) -> None:
        self.problems = tuple(problems)
        super().__init__("; ".join(problems))


@dataclass(frozen=True)
class BankTransfer:
    """ค่าที่ผ่านตัวตรวจแล้ว (canonical) — `repr()` ไม่แสดงตัวเลขเต็ม"""

    bank_name: str = field(repr=False)
    account_name: str = field(repr=False)
    account_no: str = field(repr=False)
    promptpay_id: str | None = field(repr=False)

    def __repr__(self) -> str:
        return (
            "BankTransfer("
            f"account_no={mask_digits(self.account_no)}, "
            f"promptpay_id={mask_digits(self.promptpay_id)})"
        )

    def to_stored(self) -> str:
        """สตริงที่เก็บลง `platform_settings.value` — คีย์เรียงคงที่ ไม่ escape อักษรไทย"""
        return json.dumps(
            {
                "bank_name": self.bank_name,
                "account_name": self.account_name,
                "account_no": self.account_no,
                "promptpay_id": self.promptpay_id,
            },
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )


class BankTransferState(str, enum.Enum):
    UNSET = "unset"  # value == ""
    VALID = "valid"
    UNUSABLE = "unusable"  # มีค่าแต่รูปเสีย — ผู้อ่านปฏิบัติเหมือน UNSET (503) · ผู้เขียนแสดงว่า "ใช้ไม่ได้"


@dataclass(frozen=True)
class BankTransferReading:
    state: BankTransferState
    value: BankTransfer | None


def mask_digits(digits: str | None) -> str:
    """4 หลักท้าย + จำนวนหลัก — รูปเดียวที่ stdout / audit ของ lane ใช้แสดงเลข (A11-D4)"""
    if digits is None:
        return "(ไม่มี)"
    return f"****{digits[-4:]} ({len(digits)} หลัก)"


def is_repeated_digit(digits: str) -> bool:
    """เลข "ตัวเดียวซ้ำทั้งสตริง" (เช่น `0000000000`) — รูปของค่าปลอมตาม A11-D9"""
    return digits.isascii() and digits.isdigit() and len(set(digits)) == 1


NAME_MAX_DIGIT_RUN = 5  # ปี พ.ศ. 4 หลักผ่าน · 6 หลักต่อเนื่องขึ้นไปดูเหมือนเลขบัญชี


def _longest_digit_run(text: str) -> int:
    """ความยาวของเลขที่ต่อเนื่องกันมากที่สุด — นับข้ามช่องว่างและขีด (ทุกชนิด Pd) และรวมเลขทุกอักษร
    (ไทย อารบิกตะวันออก เต็มความกว้าง ฯลฯ = หมวด Nd) เพราะ `1234-567 890` ก็คือเลขบัญชี
    """
    best = run = 0
    for ch in text:
        category = unicodedata.category(ch)
        if category == "Nd":
            run += 1
            best = max(best, run)
        elif ch == " " or category == "Pd":
            continue
        else:
            run = 0
    return best


def _text(label: str, raw: object, limit: int, problems: list[str]) -> str:
    if not isinstance(raw, str):
        problems.append(f"{label}: ต้องเป็นข้อความ")
        return ""
    text = unicodedata.normalize("NFC", raw)
    for ch in text:
        category = unicodedata.category(ch)
        # ตัวควบคุม · ตัวจัดรูปที่มองไม่เห็น (ZWSP/bidi) · ตัวแบ่งบรรทัด/ย่อหน้า · ช่องว่างที่ไม่ใช่ ASCII
        # — ค่าสองก้อนที่ตาเห็นเหมือนกันต้องเทียบกันได้ตรง ๆ
        if (
            category[0] == "C"
            or category in ("Zl", "Zp")
            or (category == "Zs" and ch != " ")
        ):
            problems.append(
                f"{label}: มีอักขระควบคุม ตัวแบ่งบรรทัด หรือช่องว่างพิเศษ (ไม่รับ)"
            )
            return ""
    text = text.strip(" ")
    if not text:
        problems.append(f"{label}: ต้องไม่ว่าง")
    elif len(text) > limit:
        problems.append(f"{label}: ยาวเกิน {limit} ตัวอักษร")
    elif _longest_digit_run(text) > NAME_MAX_DIGIT_RUN:
        # ไม่ echo ค่า — ช่องชื่อสะท้อนจอตอนพิมพ์ แต่สรุป stdout/audit/DB ต้องไม่มีเลขบัญชีหลุดมาทางนี้
        problems.append(
            f"{label}: มีตัวเลขต่อเนื่องเกิน {NAME_MAX_DIGIT_RUN} หลัก "
            "(ดูเหมือนเลขบัญชี — ใส่ที่ช่องเลขบัญชี)"
        )
        return ""
    return text


def _account_no(raw: object, problems: list[str]) -> str:
    if not isinstance(raw, str):
        problems.append("account_no: ต้องเป็นข้อความตัวเลข")
        return ""
    digits = raw.strip().replace(" ", "").replace("-", "")
    if not ACCOUNT_NO_PATTERN.fullmatch(digits):
        problems.append(
            "account_no: ต้องเป็นตัวเลข 0-9 ล้วน 10-15 หลัก (ตัดช่องว่างและขีดให้แล้ว)"
        )
        return ""
    return digits


def _promptpay_id(raw: object, problems: list[str]) -> str | None:
    if raw is None:
        return None
    if not isinstance(raw, str):
        problems.append("promptpay_id: ต้องเป็นข้อความตัวเลขหรือว่าง")
        return None
    value = raw.strip()
    if not value:
        return None
    compact = value.replace(" ", "").replace("-", "")
    if compact.isascii() and compact.isdigit() and len(compact) == NATIONAL_ID_DIGITS:
        problems.append(
            "promptpay_id: เป็นรูปเลขประจำตัวประชาชน 13 หลัก — ปฏิเสธ "
            "(ค่านี้จะถูกส่งให้ผู้ซื้อทุกคน) ใช้เลขอ้างอิง 15 หลักหรือเบอร์ 10 หลักขึ้นต้น 0"
        )
        return None
    if PROMPTPAY_REFERENCE_PATTERN.fullmatch(
        value
    ) or PROMPTPAY_PHONE_PATTERN.fullmatch(value):
        return value
    problems.append(
        "promptpay_id: ต้องว่าง · เลข 15 หลัก · หรือเบอร์ 10 หลักขึ้นต้น 0 "
        "(ตัวเลขล้วน ไม่มีขีด/ช่องว่าง)"
    )
    return None


def normalize_bank_transfer(
    *,
    bank_name: object,
    account_name: object,
    account_no: object,
    promptpay_id: object,
) -> BankTransfer:
    """ตรวจ + ทำให้เป็น canonical · ผิดข้อไหนรายงานทุกข้อใน `BankTransferInvalid` ครั้งเดียว"""
    problems: list[str] = []
    result = BankTransfer(
        bank_name=_text("bank_name", bank_name, BANK_NAME_MAX, problems),
        account_name=_text("account_name", account_name, ACCOUNT_NAME_MAX, problems),
        account_no=_account_no(account_no, problems),
        promptpay_id=_promptpay_id(promptpay_id, problems),
    )
    if problems:
        raise BankTransferInvalid(problems)
    return result


def parse_stored(raw: str) -> BankTransferReading:
    """แปลงค่าที่เก็บใน DB — `""` = UNSET · รูปเสียทุกแบบ = UNUSABLE (ไม่ raise ไม่พิมพ์ค่า)

    ปฏิเสธทุกอย่างที่ไม่ใช่ JSON object คีย์ครบ 4 ตัวพอดี และ canonical แล้ว
    """
    if raw == "":
        return BankTransferReading(BankTransferState.UNSET, None)
    unusable = BankTransferReading(BankTransferState.UNUSABLE, None)
    try:
        data = json.loads(raw)
    except (ValueError, RecursionError):
        return unusable
    if not isinstance(data, dict) or set(data) != set(FIELD_KEYS):
        return unusable
    try:
        value = normalize_bank_transfer(**data)
    except BankTransferInvalid:
        return unusable
    if value.to_stored() != raw:
        # ผ่านตัวตรวจแต่ไม่ canonical (ขีดในเลขบัญชี · ช่องว่างหัวท้าย · คีย์ซ้ำ · เว้นวรรคใน JSON)
        return unusable
    return BankTransferReading(BankTransferState.VALID, value)
