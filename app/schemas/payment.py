"""Response ของ `GET /orders/{order_id}/payment` และ `POST /orders/{order_id}/payment/claim`
(ADR-0035 A11-D3 · A12-D4 · INF-46 · SCR-08)

🔴 ห้ามเพิ่มฟิลด์ — มีเทส closed-world ของ key ทั้งสองชั้นล็อกไว้ · ทุกฟิลด์ required ตรงกับ contract
(`bank_transfer` เป็น nullable ไม่ใช่ optional) · ไม่มีฟิลด์ระบุวิธีจ่ายโดยตั้งใจ (ADR-0029 A2-D5)
"""

import uuid
from datetime import datetime
from decimal import Decimal

from pydantic import BaseModel, Field

from app.core.bank_transfer import (
    PROMPTPAY_PHONE_PATTERN,
    PROMPTPAY_REFERENCE_PATTERN,
)
from app.schemas.order import OrderStatus, PaymentStatus

# รูป PromptPay มาจาก `app/core/bank_transfer.py` ที่เดียว (ตัวตรวจที่ lane กับตัวอ่านใช้) —
# ได้ `^(0[0-9]{9}|[0-9]{15})$` ตรงกับ contract · มีเทสผูกว่าสตริงนี้ตรงกับสัญญาและกับตัวตรวจ
PROMPTPAY_SCHEMA_PATTERN = (
    f"^({PROMPTPAY_PHONE_PATTERN.pattern}|{PROMPTPAY_REFERENCE_PATTERN.pattern})$"
)


class BankTransferDetails(BaseModel):
    """บัญชีรับโอนของร้าน — ค่าปัจจุบันจาก `platform_settings` ไม่ใช่ snapshot (A11-D6)"""

    bank_name: str = Field(min_length=1)
    account_name: str = Field(min_length=1)
    account_no: str = Field(pattern=r"^[0-9]+$")
    promptpay_id: str | None = Field(pattern=PROMPTPAY_SCHEMA_PATTERN)


class OrderPaymentResponse(BaseModel):
    order_id: uuid.UUID
    order_no: str = Field(max_length=20)
    status: OrderStatus
    total_amount: Decimal
    payment_due_at: datetime | None
    is_payment_overdue: bool
    # ความหมายเดียวกับ `OrderListItem.payment_status` / `.cancellation_reason` (A12-D4) —
    # ค่ามาจากตัวคำนวณเดียวกัน (`order_repository._latest_payment_status()`) ไม่ใช่สูตรชุดที่สอง
    payment_status: PaymentStatus | None
    cancellation_reason: str | None
    bank_transfer: BankTransferDetails | None
