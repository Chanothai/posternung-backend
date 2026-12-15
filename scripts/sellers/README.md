# `scripts/sellers/` — เส้นผู้ขายที่แอดมินทำมือ (INF-47)

ประตูตัวที่สามของ operator lane (ADR-0015 Amendment 6 · lane `"seller"`) — ไม่เขียน `posters`

## `repoint-house`

ผูกแถว `HOUSE_SELLER_ID` เข้ากับบัญชี Google ของผู้ขาย + ตั้งชื่อร้าน (`user_id` + `display_name` เท่านั้น)

```bash
python -m scripts.sellers.seller_ops repoint-house \
    --user-email <อีเมลผู้ขาย> --display-name "<ชื่อร้าน>" \
    --actor <อีเมลแอดมิน> --target <dev|sit|production>        # dry-run (default) พิมพ์ plan-hash
```

`--commit` ต้องมี `--audit-log`; production ต้องมี `--plan-hash` (จาก dry-run) + `--backup-ref`
(`pg_dump -Fc` สด) ผ่าน `production_gate()` ①–⑧ ทั้งก้อน · ค่าอีเมล/ชื่อร้านพิมพ์ตอนรันเท่านั้น ไม่อยู่ใน repo

- user เป้าหมายต้อง: มีอยู่ · `is_verified` · มี provider google (ไม่ต้อง google เท่านั้น) ·
  ไม่ใช่แอดมิน · ไม่ใช่ `HOUSE_USER_ID` · ไม่ถือ seller profile อื่น
- รันซ้ำด้วยค่าเดิม = "ไม่มีอะไรเปลี่ยน" ไม่เขียน audit
- ไม่บันทึก/พิมพ์อีเมลผู้ขายที่ไหนเลย — ใช้ `user_id`
- `notification_outbox` / `order_status_history` เก่าที่ชี้ `HOUSE_USER_ID` ไม่ถูกแก้ย้อนหลัง (ข้อจำกัดที่ยอมรับ — A6)
