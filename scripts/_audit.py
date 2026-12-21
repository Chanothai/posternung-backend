"""Audit trail แบบ append-only — ที่อยู่เดียวของ `append_audit_line()` (INF-41 §10.5)

🔴 **ย้ายมาจาก `scripts/grant_admin.py` 2026-09-18** — เดิมฟังก์ชันนี้ประกาศอยู่ที่นั่น
เพราะเป็นสคริปต์แรกที่ต้องเขียน audit (ADR-0031 D6-b) พอ `scripts/orders/order_ops.py`
(INF-41) ต้องใช้กลไกเดียวกัน การ `import` ข้ามจาก `grant_admin.py` จะทำให้สคริปต์นั้น
กลายเป็นโมดูลกลางโดยบังเอิญ — บทเรียนเดียวกับที่ `scripts/seed/_shared.py` แยกออกมา
(ดู docstring ของไฟล์นั้น: *"ทิศทางเป็นทางเดียวเสมอ: lane → module กลาง"*)

`grant_admin.py` **import กลับจากที่นี่แล้ว** — พฤติกรรมของมันเท่าเดิมทุกประการ
ไม่มีอะไรเปลี่ยนสำหรับผู้เรียกเดิม (มีเทส identity ยืนยัน:
`grant_admin.append_audit_line is _audit.append_audit_line`)

รูปแบบไฟล์ audit: JSON หนึ่งบรรทัดต่อหนึ่งเหตุการณ์ (JSONL) เปิดโหมด append เท่านั้น
— ไม่มีเส้นทางไหนในทั้งสองสคริปต์ที่เขียนทับของเดิมได้
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any


class AuditReadFailed(RuntimeError):
    """อ่านไฟล์ audit ไม่ได้ หรือมีบรรทัดที่ไม่ใช่ JSON object — ผู้เรียกต้อง**ปฏิเสธ**
    ไม่ใช่ถือว่า "ไม่เคยมีอะไร" (ด่านกันรันซ้ำของ lane `create` — ADR-0015 A8-D7 —
    ที่อ่านประวัติไม่ได้ = ไม่รู้ว่ารันซ้ำหรือเปล่า จึงต้อง fail-closed)
    """


class AuditWriteFailed(RuntimeError):
    """เขียนไฟล์ audit ไม่สำเร็จ — ผู้เรียกต้องไม่ทำผลข้างเคียงที่ไม่มีร่องรอยต่อ

    (ADR-0031 D6-b: *"ถ้าเขียนร่องรอยไม่ได้ ต้องไม่มีการให้สิทธิ์เกิดขึ้นเลย"* — กฎ
    เดียวกันใช้กับทุกผู้เรียก ไม่ใช่แค่ `grant_admin.py`)
    """


def append_audit_line(audit_path: Path, record: dict[str, Any]) -> None:
    """เขียน 1 บรรทัด JSON ต่อท้ายไฟล์ audit (append-only)

    เปิดด้วยโหมด `"a"` เท่านั้น — ไม่มีเส้นทางไหนที่เขียนทับของเดิมได้
    """
    try:
        audit_path.parent.mkdir(parents=True, exist_ok=True)
        with audit_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")
    except OSError as exc:
        raise AuditWriteFailed(str(exc)) from exc


def read_audit_lines(audit_path: Path) -> list[dict[str, Any]]:
    """อ่านทุกบรรทัดของไฟล์ audit (JSONL) กลับมาเป็น list ของ dict — อ่านอย่างเดียว

    ไฟล์ไม่มีอยู่ = `[]` (ยังไม่เคยเขียนอะไรเลย ไม่ใช่ความผิดพลาด) · บรรทัดว่างข้าม ·
    **บรรทัดที่ไม่ใช่ JSON object = `AuditReadFailed`** (ไม่ข้ามเงียบ ๆ — ไฟล์ที่เสีย
    แปลว่าประวัติอาจหายไปบางส่วน) · เพิ่มตอน INF-52 (ADR-0015 A8-D7) เป็นทางอ่านย้อน
    ทางแรกของโมดูลนี้ — ไม่ได้ใช้เขียนหรือแก้บรรทัดใด ๆ
    """
    try:
        if not audit_path.exists():
            return []
        text = audit_path.read_text(encoding="utf-8")
    except OSError as exc:
        raise AuditReadFailed(str(exc)) from exc
    records: list[dict[str, Any]] = []
    for lineno, line in enumerate(text.splitlines(), start=1):
        if not line.strip():
            continue
        try:
            record = json.loads(line)
        except json.JSONDecodeError:
            raise AuditReadFailed(f"บรรทัด {lineno} ไม่ใช่ JSON") from None
        if not isinstance(record, dict):
            raise AuditReadFailed(f"บรรทัด {lineno} ไม่ใช่ JSON object")
        records.append(record)
    return records
