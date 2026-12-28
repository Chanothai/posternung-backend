"""`platform_settings` table access — thin DB layer (ไม่มี business logic)

ค่าที่ BUSINESS_RULES บังคับว่า **ต้องแก้ได้โดยไม่ต้อง deploy** อยู่ในตารางนี้
(BR-L7 `commission_rate_bps` · ADR-0030 D3 `reservation_ttl_minutes` ·
ADR-0033 OD-3 `max_active_reservations_per_user` · …)

🔴 **ไม่มีพารามิเตอร์ `default`** โดยตั้งใจ — คีย์ที่หายไปต้องล้มเสียงดัง
ไม่ใช่ตกไปใช้เลขในโค้ดซึ่งจะทำให้ *แหล่งความจริงมีสองที่* และการแก้ config
จะไม่มีผลโดยไม่มีใครรู้
"""

import uuid
from dataclasses import dataclass, field
from datetime import datetime

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.bank_transfer import (
    BankTransfer,
    BankTransferReading,
    parse_stored,
)
from app.core.exceptions import PlatformSettingMissing
from app.models.platform import PlatformSetting

# 🔴 ADR-0035 A11-D8 ข้อ 1 — ผู้ใช้คีย์นี้เป็นเซตปิด (เทส `test_bank_transfer_closed_world.py`):
# ตัวอ่านที่นี่ · migration ของ INF-46 · เส้น operator เท่านั้น
BANK_TRANSFER_KEY = "bank_transfer"


async def get_int(session: AsyncSession, key: str) -> int:
    """อ่านค่าคีย์หนึ่งเป็นจำนวนเต็ม — ไม่มีแถว/แปลงไม่ได้ = `PlatformSettingMissing`"""
    raw = await session.scalar(
        select(PlatformSetting.value).where(PlatformSetting.key == key)
    )
    if raw is None:
        raise PlatformSettingMissing(details=[{"key": key}])
    try:
        return int(raw.strip())
    except ValueError as exc:
        raise PlatformSettingMissing(details=[{"key": key}]) from exc


@dataclass(frozen=True)
class BankTransferRow:
    """แถว `bank_transfer` ตามที่เก็บจริง — `raw` ไม่อยู่ใน `repr()` (มีเลขบัญชีเต็ม)"""

    raw: str = field(repr=False)
    updated_at: datetime
    reading: BankTransferReading


async def get_bank_transfer_row(
    session: AsyncSession, *, for_update: bool = False
) -> BankTransferRow:
    """แถว `bank_transfer` + ผล parse — แถวหาย = `PlatformSettingMissing` (migration ไม่ได้รัน)

    `for_update=True` ใช้เฉพาะเส้นเขียนของ operator (ล็อกแถวก่อนตรวจซ้ำแล้วเขียน — ADR-0015 A11-D6)
    """
    stmt = select(PlatformSetting.value, PlatformSetting.updated_at).where(
        PlatformSetting.key == BANK_TRANSFER_KEY
    )
    if for_update:
        stmt = stmt.with_for_update()
    row = (await session.execute(stmt)).one_or_none()
    if row is None:
        raise PlatformSettingMissing(details=[{"key": BANK_TRANSFER_KEY}])
    return BankTransferRow(
        raw=row.value, updated_at=row.updated_at, reading=parse_stored(row.value)
    )


async def get_bank_transfer(session: AsyncSession) -> BankTransfer | None:
    """บัญชีรับโอนที่ใช้ได้ หรือ `None` ถ้ายังไม่ตั้ง/รูปเสีย — **ตัวอ่านของเส้นอ่านผู้ซื้อ (A11-D3)**

    `None` ครอบทั้งสองกรณีโดยตั้งใจ: ผู้ซื้อเห็นผลเดียวกัน (503 `PAYMENT_DESTINATION_NOT_CONFIGURED`
    — A11-D5) · แถวหายทั้งแถวยัง raise `PlatformSettingMissing` เดิม · ไม่มี default (เหตุผลเดียวกับ `get_int`)
    """
    return (await get_bank_transfer_row(session)).reading.value


async def set_bank_transfer_raw(
    session: AsyncSession, raw: str, *, updated_by: uuid.UUID
) -> None:
    """เขียน `value` + `updated_by` ของแถว `bank_transfer` เท่านั้น — **ผู้เขียนเดียวคือเส้น operator**

    `raw` ต้องมาจาก `BankTransfer.to_stored()` หรือ `""` · ไม่ commit (ผู้เรียกคุมทรานแซกชัน)
    """
    result = await session.execute(
        update(PlatformSetting)
        .where(PlatformSetting.key == BANK_TRANSFER_KEY)
        .values(value=raw, updated_by=updated_by)
    )
    if result.rowcount != 1:
        raise PlatformSettingMissing(details=[{"key": BANK_TRANSFER_KEY}])
