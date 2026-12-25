"""รูปเลขใน schema ของ `OrderPaymentResponse` ผูกกับตัวตรวจกลาง (INF-46 L-7)

schema ต้องไม่มีสำเนา regex ของตัวเอง — ถ้าตัวตรวจกลางเปลี่ยน (เช่นเพิ่มรูปเบอร์) schema/สัญญาต้องขยับตาม
และเทสนี้ล็อกว่าสตริง pattern ตรงกับที่สัญญาอนุมัติไว้ตัวอักษรต่อตัวอักษร
"""

import pytest
from pydantic import ValidationError

from app.core.bank_transfer import normalize_bank_transfer
from app.schemas.payment import PROMPTPAY_SCHEMA_PATTERN, BankTransferDetails
from tests.bank_transfer_support import typed, typed_b

CONTRACT_PROMPTPAY_PATTERN = (
    "^(0[0-9]{9}|[0-9]{15})$"  # BankTransferDetails.promptpay_id ใน new.yaml
)


def test_the_promptpay_pattern_is_the_contract_string_exactly() -> None:
    assert PROMPTPAY_SCHEMA_PATTERN == CONTRACT_PROMPTPAY_PATTERN
    field = BankTransferDetails.model_fields["promptpay_id"]
    assert any(
        getattr(m, "pattern", None) == CONTRACT_PROMPTPAY_PATTERN
        for m in field.metadata
    )


@pytest.mark.parametrize("values", [typed(), typed_b()])
def test_everything_the_central_validator_accepts_passes_the_response_schema(
    values: dict[str, str],
) -> None:
    value = normalize_bank_transfer(**values)
    BankTransferDetails(
        bank_name=value.bank_name,
        account_name=value.account_name,
        account_no=value.account_no,
        promptpay_id=value.promptpay_id,
    )


@pytest.mark.parametrize("bad", ["1" * 13, "1" * 14, "12345", "1" * 9 + "0", "x" * 15])
def test_shapes_the_central_validator_rejects_fail_the_response_schema_too(
    bad: str,
) -> None:
    some_bank, some_owner = "b", "n"
    with pytest.raises(ValidationError):
        BankTransferDetails(
            bank_name=some_bank,
            account_name=some_owner,
            account_no="1" * 10,
            promptpay_id=bad,
        )
