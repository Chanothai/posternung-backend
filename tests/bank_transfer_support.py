"""ค่าปลอมชุดเดียวของบัญชีรับโอน — **ประกาศที่นี่ที่เดียว** (ADR-0035 A11-D8 ข้อ 2 · INF-46)

repo เป็น public (BR-P11) ⇒ ทุกค่าในไฟล์นี้เป็นของปลอมที่ดูออกทันทีว่าไม่ใช่บัญชีจริง:

* เลขบัญชี/PromptPay = **เลขตัวเดียวซ้ำทั้งสตริง** (ชุด A `0…0` · ชุด B `1…1`) — รูปเดียวกับที่ lane ยอมรับบน dev/sit
  (A11-D9) และที่เทส closed-world (`test_bank_transfer_closed_world.py`) ตรวจ
* ชื่อบัญชี = ข้อความปลอมที่ไม่ใช่ชื่อแพลตฟอร์ม (A6-D4 · A10) · ไม่มีเทสไฟล์ไหนเขียนชื่อบัญชีเป็น literal เอง —
  ต้อง import จากที่นี่ (closed-world ตรวจ)

🔴 ค่าที่ production **ยอมรับ** (ไม่ใช่เลขตัวเดียวซ้ำ) สร้างด้วยนิพจน์ (`"1" * 9 + "2"`) ไม่ใช่ literal ที่ผูกกับชื่อฟิลด์ —
ไม่ใช่ช่องโหว่ของ closed-world แต่เป็นรูปที่ A11-D8 ข้อ 4 ยอมรับว่าตัวตรวจไม่ครอบ
"""

# ชุด A
FAKE_A_BANK_NAME = "ธนาคารทดสอบ"
FAKE_A_ACCOUNT_NAME = "บัญชีทดสอบ INF46 ชุดเอ"
FAKE_A_ACCOUNT_NO = "0000000000"
FAKE_A_PROMPTPAY_REFERENCE = "000000000000000"

# ชุด B (ต่างจาก A ทุกฟิลด์ — ใช้พิสูจน์ "เปลี่ยน A → B โดยไม่แก้โค้ด")
FAKE_B_BANK_NAME = "ธนาคารทดสอบสอง"
FAKE_B_ACCOUNT_NAME = "บัญชีทดสอบ INF46 ชุดบี"
FAKE_B_ACCOUNT_NO = "1111111111"
FAKE_B_PROMPTPAY_PHONE = "0000000000"

# รูปที่ production ยอมรับ (ไม่ใช่เลขตัวเดียวซ้ำ) — ไม่ใช่บัญชีจริงของใคร
NOT_A_PLACEHOLDER_ACCOUNT_NO = "1" * 9 + "2"
NOT_A_PLACEHOLDER_PROMPTPAY_REFERENCE = "1" * 14 + "2"
NOT_A_PLACEHOLDER_PROMPTPAY_PHONE = "0" + "1" * 8 + "2"

# เลข 13 หลัก = รูปเลขประจำตัวประชาชน (ต้องถูกปฏิเสธ) · สร้างด้วยนิพจน์
NATIONAL_ID_SHAPED = "1" * 13


def typed(**overrides: str) -> dict[str, str]:
    """ค่าที่ "พิมพ์" ที่ prompt สี่ช่อง — ค่าเริ่มต้นคือชุด A เต็มชุด (เลขตัวเดียวซ้ำ ผ่านบน dev/sit)"""
    values = {
        "bank_name": FAKE_A_BANK_NAME,
        "account_name": FAKE_A_ACCOUNT_NAME,
        "account_no": FAKE_A_ACCOUNT_NO,
        "promptpay_id": FAKE_A_PROMPTPAY_REFERENCE,
    }
    values.update(overrides)
    return values


def typed_b() -> dict[str, str]:
    return {
        "bank_name": FAKE_B_BANK_NAME,
        "account_name": FAKE_B_ACCOUNT_NAME,
        "account_no": FAKE_B_ACCOUNT_NO,
        "promptpay_id": FAKE_B_PROMPTPAY_PHONE,
    }
