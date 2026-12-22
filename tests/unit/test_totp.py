"""`scripts/_totp.py` — RFC 6238 + กัน replay + mode ไฟล์ secret (INF-44 A3-D3 ②)"""

from __future__ import annotations

import base64
import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

from scripts import _totp
from scripts.seed._shared import PrecheckError

# RFC 6238 Appendix B — secret ASCII "12345678901234567890" (SHA-1 test vector)
_RFC_SECRET_B32 = base64.b32encode(b"12345678901234567890").decode()


@pytest.mark.parametrize(
    "unix_time, expected",
    [
        (59, "287082"),
        (1111111109, "081804"),
        (1111111111, "050471"),
        (1234567890, "005924"),
        (2000000000, "279037"),
    ],
)
def test_rfc6238_appendix_b_vectors(unix_time: int, expected: str) -> None:
    at = datetime.fromtimestamp(unix_time, tz=timezone.utc)
    assert _totp.totp(_RFC_SECRET_B32, at=at) == expected


def test_totp_is_six_digits_zero_padded() -> None:
    at = datetime.fromtimestamp(0, tz=timezone.utc)
    code = _totp.totp(_RFC_SECRET_B32, at=at)
    assert len(code) == 6
    assert code.isdigit()


# --------------------------------------------------------------------------
# verify() — window ±1 step + กัน replay
# --------------------------------------------------------------------------


def test_verify_accepts_the_current_code(tmp_path: Path) -> None:
    at = datetime.fromtimestamp(1111111109, tz=timezone.utc)
    code = _totp.totp(_RFC_SECRET_B32, at=at)
    _totp.verify(_RFC_SECRET_B32, code, at=at, replay_file=tmp_path / "replay.json")


def test_verify_accepts_one_step_before_and_after(tmp_path: Path) -> None:
    base = 1111111109
    at = datetime.fromtimestamp(base, tz=timezone.utc)
    before_code = _totp.totp(
        _RFC_SECRET_B32, at=datetime.fromtimestamp(base - 30, tz=timezone.utc)
    )
    _totp.verify(
        _RFC_SECRET_B32, before_code, at=at, replay_file=tmp_path / "replay-a.json"
    )

    after_code = _totp.totp(
        _RFC_SECRET_B32, at=datetime.fromtimestamp(base + 30, tz=timezone.utc)
    )
    _totp.verify(
        _RFC_SECRET_B32, after_code, at=at, replay_file=tmp_path / "replay-b.json"
    )


def test_verify_rejects_two_steps_away(tmp_path: Path) -> None:
    base = 1111111109
    at = datetime.fromtimestamp(base, tz=timezone.utc)
    far_code = _totp.totp(
        _RFC_SECRET_B32, at=datetime.fromtimestamp(base + 60, tz=timezone.utc)
    )
    with pytest.raises(PrecheckError, match="ไม่ถูกต้อง"):
        _totp.verify(_RFC_SECRET_B32, far_code, at=at, replay_file=tmp_path / "r.json")


def test_verify_rejects_wrong_code(tmp_path: Path) -> None:
    at = datetime.fromtimestamp(1111111109, tz=timezone.utc)
    with pytest.raises(PrecheckError):
        _totp.verify(_RFC_SECRET_B32, "000000", at=at, replay_file=tmp_path / "r.json")


def test_verify_rejects_a_code_already_used_once(tmp_path: Path) -> None:
    """🔴 กัน replay — code เดิมใช้ซ้ำต้องถูกปฏิเสธแม้ยังอยู่ในหน้าต่างเวลาเดิม"""
    at = datetime.fromtimestamp(1111111109, tz=timezone.utc)
    code = _totp.totp(_RFC_SECRET_B32, at=at)
    replay_file = tmp_path / "replay.json"

    _totp.verify(_RFC_SECRET_B32, code, at=at, replay_file=replay_file)
    with pytest.raises(PrecheckError, match="replay"):
        _totp.verify(_RFC_SECRET_B32, code, at=at, replay_file=replay_file)


def test_verify_rejects_a_code_from_a_step_older_than_the_last_accepted(
    tmp_path: Path,
) -> None:
    """แม้ code จะตรง (คำนวณจากนาฬิกาที่ถอยหลัง) step เก่ากว่าที่เคยรับแล้วต้องถูกปฏิเสธ"""
    replay_file = tmp_path / "replay.json"
    later = datetime.fromtimestamp(1111111109 + 30, tz=timezone.utc)
    later_code = _totp.totp(_RFC_SECRET_B32, at=later)
    _totp.verify(_RFC_SECRET_B32, later_code, at=later, replay_file=replay_file)

    earlier = datetime.fromtimestamp(1111111109, tz=timezone.utc)
    earlier_code = _totp.totp(_RFC_SECRET_B32, at=earlier)
    with pytest.raises(PrecheckError):
        _totp.verify(_RFC_SECRET_B32, earlier_code, at=later, replay_file=replay_file)


def test_replay_file_records_the_accepted_step_not_the_secret_or_code(
    tmp_path: Path,
) -> None:
    """security-baseline §2 — ไฟล์ replay ต้องไม่มี secret/code อ่านออกได้"""
    at = datetime.fromtimestamp(1111111109, tz=timezone.utc)
    code = _totp.totp(_RFC_SECRET_B32, at=at)
    replay_file = tmp_path / "replay.json"
    _totp.verify(_RFC_SECRET_B32, code, at=at, replay_file=replay_file)

    data = json.loads(replay_file.read_text(encoding="utf-8"))
    assert set(data.keys()) == {"step"}
    assert _RFC_SECRET_B32 not in replay_file.read_text(encoding="utf-8")
    assert code not in replay_file.read_text(encoding="utf-8")


# --------------------------------------------------------------------------
# read_secret() — mode ไฟล์
# --------------------------------------------------------------------------


def test_read_secret_rejects_group_readable_file(tmp_path: Path) -> None:
    path = tmp_path / "secret"
    path.write_text(_RFC_SECRET_B32, encoding="utf-8")
    path.chmod(0o640)
    with pytest.raises(PrecheckError, match="permission"):
        _totp.read_secret(path)


def test_read_secret_accepts_0400(tmp_path: Path) -> None:
    path = tmp_path / "secret"
    path.write_text(_RFC_SECRET_B32, encoding="utf-8")
    path.chmod(0o400)
    assert _totp.read_secret(path) == _RFC_SECRET_B32


def test_read_secret_missing_file_is_a_precheck_error(tmp_path: Path) -> None:
    with pytest.raises(PrecheckError, match="ไม่พบไฟล์"):
        _totp.read_secret(tmp_path / "nope")


# --------------------------------------------------------------------------
# enroll() — สร้างครั้งเดียว ห้ามเขียนทับ
# --------------------------------------------------------------------------


def test_enroll_writes_a_0400_file_and_returns_otpauth_uri(tmp_path: Path) -> None:
    path = tmp_path / "totp" / "secret"
    uri = _totp.enroll(path)
    assert uri.startswith("otpauth://totp/PosterNung:ops?secret=")
    assert path.stat().st_mode & 0o777 == 0o400


def test_enroll_refuses_to_overwrite_an_existing_secret(tmp_path: Path) -> None:
    path = tmp_path / "secret"
    _totp.enroll(path)
    with pytest.raises(PrecheckError, match="มีอยู่แล้ว"):
        _totp.enroll(path)


# --------------------------------------------------------------------------
# BL-174 — รหัสที่ไม่ใช่ตัวเลข ASCII 6 หลัก = PrecheckError ที่บอกวิธีแก้ ไม่ใช่ TypeError
# (INF-60 AC-10) · ยัง fail-closed · ไม่ normalize · ไม่แตะไฟล์ replay เลย
# --------------------------------------------------------------------------

_AT = datetime.fromtimestamp(1111111109, tz=timezone.utc)
_KEYBOARD_HINT = "ตรวจว่าแป้นเป็นภาษาอังกฤษ"

# ทุกรูปที่ไม่ใช่ `[0-9]{6}` ASCII — ที่ต้องเป็น PrecheckError ไม่ใช่ TypeError/ผ่านเงียบ
_MALFORMED_CODES = [
    pytest.param("๐๘๑๘๐๔", id="thai-digits"),  # เลขไทย: isdigit() เป็นจริง
    pytest.param("\uff10\uff18\uff11\uff18\uff10\uff14", id="fullwidth-digits"),
    pytest.param("กขคงจฉ", id="thai-letters"),
    pytest.param("abcdef", id="ascii-letters"),
    pytest.param("08180", id="five-digits"),
    pytest.param("0818044", id="seven-digits"),
    pytest.param("081 804", id="space-in-the-middle"),
    pytest.param("08-804", id="hyphen"),
    pytest.param("081804\n", id="trailing-newline"),
    pytest.param("+81804", id="plus-sign"),
    pytest.param("", id="empty"),
]


@pytest.mark.parametrize("code", _MALFORMED_CODES)
def test_a_malformed_code_is_a_precheck_error_with_the_keyboard_hint_not_a_type_error(
    code: str, tmp_path: Path
) -> None:
    with pytest.raises(PrecheckError, match=_KEYBOARD_HINT):
        _totp.verify(
            _RFC_SECRET_B32, code, at=_AT, replay_file=tmp_path / "replay.json"
        )


@pytest.mark.parametrize("code", _MALFORMED_CODES)
def test_a_malformed_code_never_creates_the_replay_file(
    code: str, tmp_path: Path
) -> None:
    replay_file = tmp_path / "replay.json"
    with pytest.raises(PrecheckError):
        _totp.verify(_RFC_SECRET_B32, code, at=_AT, replay_file=replay_file)
    assert not replay_file.exists()


@pytest.mark.parametrize("code", _MALFORMED_CODES)
def test_a_malformed_code_leaves_an_existing_replay_file_byte_for_byte(
    code: str, tmp_path: Path
) -> None:
    replay_file = tmp_path / "replay.json"
    before = json.dumps({"step": 12345}).encode()
    replay_file.write_bytes(before)
    with pytest.raises(PrecheckError):
        _totp.verify(_RFC_SECRET_B32, code, at=_AT, replay_file=replay_file)
    assert replay_file.read_bytes() == before


def test_a_malformed_code_is_rejected_before_the_replay_file_is_even_read(
    tmp_path: Path,
) -> None:
    """ไฟล์ replay พัง (อ่านไม่ออก) + รหัสผิดรูป ⇒ ต้องได้ข้อความของรหัส ไม่ใช่ของไฟล์ —
    พิสูจน์ว่าการตรวจรูปแบบมาก่อนการอ่านไฟล์ (ไม่แตะ replay เลยแม้แต่ read)"""
    replay_file = tmp_path / "replay.json"
    replay_file.write_text("{not json", encoding="utf-8")
    with pytest.raises(PrecheckError, match=_KEYBOARD_HINT):
        _totp.verify(_RFC_SECRET_B32, "๐๘๑๘๐๔", at=_AT, replay_file=replay_file)


def test_thai_digits_of_a_correct_code_are_not_normalised_into_acceptance(
    tmp_path: Path,
) -> None:
    """🔴 fail-closed ไม่ใช่ "ช่วยแปลง" — เลขไทยของรหัสที่ **ถูกต้อง** ก็ต้องถูกปฏิเสธ
    (positive control: รหัสเดียวกันแบบ ASCII ผ่าน ที่ `at` และไฟล์ replay เดียวกัน)"""
    thai = str.maketrans("0123456789", "๐๑๒๓๔๕๖๗๘๙")
    correct = _totp.totp(_RFC_SECRET_B32, at=_AT)
    replay_file = tmp_path / "replay.json"

    with pytest.raises(PrecheckError, match=_KEYBOARD_HINT):
        _totp.verify(
            _RFC_SECRET_B32, correct.translate(thai), at=_AT, replay_file=replay_file
        )
    assert not replay_file.exists()  # ไม่เผา step ของรหัสที่ถูก

    _totp.verify(_RFC_SECRET_B32, correct, at=_AT, replay_file=replay_file)
    assert json.loads(replay_file.read_text())["step"] == _AT.timestamp() // 30


def test_a_wellformed_but_wrong_code_still_gets_the_old_message_not_the_keyboard_hint(
    tmp_path: Path,
) -> None:
    """ขอบเขตของการแก้: รหัส 6 หลัก ASCII ที่ผิดค่า ยังเป็น "ไม่ถูกต้อง/หมดอายุ" เหมือนเดิม"""
    with pytest.raises(PrecheckError, match="ไม่ถูกต้อง") as exc:
        _totp.verify(
            _RFC_SECRET_B32, "000000", at=_AT, replay_file=tmp_path / "replay.json"
        )
    assert _KEYBOARD_HINT not in str(exc.value)
