"""บัญชีรับโอนเข้า platform_settings คีย์เดียว `bank_transfer` (ADR-0035 A11-D1/D2 · INF-46)

## ทำไมคีย์เดียวเป็น JSON

ชื่อธนาคาร · ชื่อบัญชี · เลขบัญชี · PromptPay ต้องถูกอ่าน/เขียนเป็นชุดเดียวกัน — แถวเดียวทำให้ผู้อ่านเห็นชุดเดิมหรือ
ชุดใหม่ทั้งชุดเสมอ ไม่มีสถานะ "ครึ่งเดียว" · รูปของค่าอยู่ที่ `app/core/bank_transfer.py` ที่เดียว

## ขอบเขต

**data migration ล้วน — ไม่แตะ schema** · 🔴 **ใส่ค่าว่าง `""` เท่านั้น** — repo เป็น public ห้ามมีเลขบัญชีจริง
(BR-P11) ค่าจริงเข้าทาง lane `bank_transfer` ของ operator บนเครื่องที่รันเท่านั้น

`platform_promptpay_id` (ที่ `e4d0f6021357` seed เป็น `""` และไม่เคยมีโค้ดอ่านหรือเขียน) ถูก**ลบ**ใน revision นี้
· **ไม่ยกค่าเดิมข้าม** — ค่าเดียวไม่ครบชุดคือสถานะ "ครึ่งเดียว" · ถ้าค่าเดิมไม่ว่าง ให้พิมพ์แจ้งโดย**ไม่พิมพ์ค่า**

`downgrade()` ลบ `bank_transfer` แล้วใส่ `platform_promptpay_id` ค่า `""` คืน — **ค่าที่ตั้งไว้บน production หายตอน
downgrade โดยตั้งใจ** (ตั้งใหม่ผ่านเส้น operator) · ไม่แก้ไฟล์ `e4d0f6021357` ที่ apply ไปแล้ว

Revision ID: 6cdc6e4b373d
Revises: 07b34457489c
Create Date: 2026-12-24 18:00:00.000000
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "6cdc6e4b373d"
down_revision: Union[str, Sequence[str], None] = "07b34457489c"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

NEW_KEY = "bank_transfer"
NEW_DESCRIPTION = (
    "บัญชีรับโอนของแพลตฟอร์ม (ADR-0035 A11-D1) — ว่าง หรือ JSON ครบ 4 คีย์ "
    "🔴 ห้ามมีเลขจริงใน repo · เขียนได้ทางเดียวคือ scripts/platform_settings/platform_settings_ops.py"
)
OLD_KEY = "platform_promptpay_id"
OLD_DESCRIPTION = (
    "PromptPay ของบัญชีกลาง (ADR-0029 D1) 🔴 ว่างอยู่ — บัญชีกลางแยกยังไม่ถูกเปิด "
    "(ADR-0029 D2 · งานนอกโค้ด) ห้ามใส่เลขจริงลง migration เพราะ repo เป็น public"
)


def upgrade() -> None:
    """Upgrade schema."""
    bind = op.get_bind()
    old_value = bind.execute(
        sa.text("SELECT value FROM platform_settings WHERE key = :key"),
        {"key": OLD_KEY},
    ).scalar_one_or_none()
    if old_value:
        # ไม่พิมพ์ค่า — แจ้งแค่ว่ามี (A11-D2)
        print(
            f"NOTICE: {OLD_KEY} ไม่ว่าง และจะถูกลบโดยไม่ยกค่าข้ามไป "
            f"— ตั้งบัญชีใหม่ผ่าน lane {NEW_KEY} (ไม่พิมพ์ค่า)"
        )
    bind.execute(
        sa.text(
            "INSERT INTO platform_settings (key, value, description) "
            "VALUES (:key, '', :description)"
        ),
        {"key": NEW_KEY, "description": NEW_DESCRIPTION},
    )
    bind.execute(
        sa.text("DELETE FROM platform_settings WHERE key = :key"), {"key": OLD_KEY}
    )


def downgrade() -> None:
    """Downgrade schema."""
    bind = op.get_bind()
    bind.execute(
        sa.text("DELETE FROM platform_settings WHERE key = :key"), {"key": NEW_KEY}
    )
    bind.execute(
        sa.text(
            "INSERT INTO platform_settings (key, value, description) "
            "VALUES (:key, '', :description) ON CONFLICT (key) DO NOTHING"
        ),
        {"key": OLD_KEY, "description": OLD_DESCRIPTION},
    )
