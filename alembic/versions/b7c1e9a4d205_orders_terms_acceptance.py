"""orders.terms_version + terms_accepted_at — หลักฐานการยอมรับเงื่อนไขการซื้อขาย (ADR-0038 D2 · SCR-08 AC-19)

## ขอบเขต

เพิ่มสองคอลัมน์ nullable บน `orders` + CHECK ให้สองคอลัมน์มีค่าหรือว่าง **พร้อมกัน** ·
🔴 **ไม่ backfill** — แถวเก่าไม่มีข้อมูลว่าใครยอมรับฉบับไหน การเติมค่าย้อนหลังคือการสร้างหลักฐานเท็จ

`downgrade()` ลบ CHECK แล้วลบสองคอลัมน์ — **หลักฐานการยอมรับที่เก็บไว้หายตอน downgrade** โดยธรรมชาติ
(ไม่มีที่อื่นเก็บ) ⇒ ห้ามรันบน DB ที่มีออร์เดอร์จริงโดยไม่ถามเจ้าของ

Revision ID: b7c1e9a4d205
Revises: 6cdc6e4b373d
Create Date: 2026-12-25 12:00:00.000000
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "b7c1e9a4d205"
down_revision: Union[str, Sequence[str], None] = "6cdc6e4b373d"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

CHECK_NAME = "ck_orders_terms_version_pairs_with_accepted_at"


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column("orders", sa.Column("terms_version", sa.String(32), nullable=True))
    op.add_column(
        "orders",
        sa.Column("terms_accepted_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_check_constraint(
        CHECK_NAME,
        "orders",
        "(terms_version IS NULL) = (terms_accepted_at IS NULL)",
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_constraint(CHECK_NAME, "orders", type_="check")
    op.drop_column("orders", "terms_accepted_at")
    op.drop_column("orders", "terms_version")
