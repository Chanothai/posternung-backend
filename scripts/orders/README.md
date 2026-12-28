# `scripts/orders/` — เส้นธุรกรรมที่แอดมินทำมือ (INF-41)

ประตูตัวที่สอง แยกจาก `scripts/seed/` เพราะไม่เขียน `posters` เลยสักคอลัมน์โดยตรง
(เหตุผลเต็มอยู่ใน docstring หัวไฟล์ `order_ops.py` §มติ AC-8)

## รัน

```bash
./venv/bin/python scripts/orders/order_ops.py --help
./venv/bin/python scripts/orders/order_ops.py verify-payment --help
./venv/bin/python scripts/orders/order_ops.py reject-payment --help
./venv/bin/python scripts/orders/order_ops.py ship --help
./venv/bin/python scripts/orders/order_ops.py complete --help
```

สี่เส้นวันนี้:

| เส้น | ทำอะไร | เขียน |
|---|---|---|
| `verify-payment` | ยืนยันเงินเข้าจริง (BR-P2) | `PAYMENT_REVIEW → AWAITING_SHIPMENT` + `payments.status → VERIFIED` |
| `reject-payment` | ปฏิเสธสลิป = ยกเลิกทันที (BR-P10 · A2-D1) | `PAYMENT_REVIEW → CANCELLED` + `payments.status → REJECTED` + `posters.status → available` ทันที (สามตารางในทรานแซกชันเดียว — **ไม่มีหน้าต่างแก้ตัวอีกแล้ว ดู §concierge ด้านล่าง**) |
| `ship` | กดส่งของแทนผู้ขาย | `AWAITING_SHIPMENT → SHIPPED` + เลขพัสดุ + เริ่มนาฬิกา `inspection_period_days` |
| `complete` | ปิดออร์เดอร์ | `SHIPPED → COMPLETED` + `posters.status → sold` (ผ่านประตูเดียวกัน) |

ทุกเส้น dry-run เป็นค่าเริ่มต้น (ไม่พิมพ์ `--commit` = ไม่เรียก service ไม่แตะ DB เลย)
`--target dev|sit|production` — **production เปิดแล้ว** ผ่าน `production_gate()` ด่าน ①–⑧ (ADR-0015
Amendment 12 · `SCR-08`) ดู §production ข้างล่าง · เปิดเฉพาะ 4 เส้นนี้ ไม่มีเส้นยกเลิกออร์เดอร์ (ใบที่ไม่ชำระถูกยกเลิกเอง — ดู §ยกเลิกอัตโนมัติ)

## ข้อจำกัดที่รู้ตัว

- **`--target sit` ต้องรันข้างในคอนเทนเนอร์ sit** (`scripts` mount แบบ `:ro`) ⇒
  `--audit-log` ต้องชี้ path ที่**เขียนได้ในคอนเทนเนอร์** และไฟล์นั้น**หายเมื่อ
  container recreate** — ที่เก็บถาวรนอกเครื่องเจ้าของเป็นของ `INF-44` AC-4
  (ข้อจำกัดเดียวกับ `grant_admin.py` D6-b)
- `--actor <email>` เป็น **attribution ไม่ใช่ authentication** — อ่านเหตุผลเต็มใน
  docstring หัวไฟล์ `order_ops.py`

## `reject-payment` — concierge ก่อนกด (A2-D3 · process ไม่ใช่โค้ด)

- 🔴 **ติดต่อผู้ซื้อก่อนกดปฏิเสธเสมอ** — ปฏิเสธ = ยกเลิกออร์เดอร์ + ปล่อยของทันที
  ไม่มีหน้าต่างแก้ตัวให้ผู้ซื้อคนเดิมในระบบอีกเลย (ช่องทางติดต่อ: `order_shipping_details`)
  (ผลการติดต่อ **ไม่ลง `--reason`** — ดูข้อถัดไป)
- 🔴 **`--reason` คือข้อความที่ผู้ซื้ออ่านตรงตัวในแอป** (`cancellation_reason` ของ
  `GET /orders` ส่งให้ผู้ซื้อโดยไม่แก้ — ADR-0035 A7-D2) ⇒ เขียนเป็นข้อความถึงผู้ซื้อ
  สุภาพ บอกว่าทำไมจึงปฏิเสธและต้องทำอะไรต่อ · **ห้ามใส่บันทึกภายใน** (ชื่อแอดมิน ·
  ผลการโทร · ความสงสัยเรื่องสลิป) · audit log ของ lane นี้ไม่มีฟิลด์เหตุผล/บันทึก
  (มีแค่ lane · order_no · actor · phase) และ lane **ไม่มี argument สำหรับบันทึกภายใน**
  ⇒ ผลการติดต่อผู้ซื้อให้บันทึก**นอกระบบ**
- ผู้ที่โอนจริงแต่ถูกปฏิเสธ (โอนผิดยอด/โอนช้า) = **คืนเงินด้วยมือตาม BR-P9** — ไม่มี
  โค้ดของเรื่องนี้ในสคริปต์
- "จ่ายใหม่ได้อีก 30 นาที" ของ BR-P10 เดิม เปลี่ยนความหมายเป็น "จองและสั่งใหม่ได้"
  ผ่านแอปปกติ — ไม่มีหน้าต่างพิเศษให้ผู้ซื้อคนเดิมอีกแล้ว

## production (SCR-08 · ADR-0015 Amendment 12)

ผ่าน `production_gate()` ด่าน ①–⑧ ทั้งก้อนเหมือนทุก lane — TOTP enroll และรายละเอียดด่านอ่าน
`scripts/seed/README.md` §7 / §7.1 · บล็อกข้างล่างคือคำสั่งของ lane นี้ที่ก๊อปได้ · ต้องใช้
**`docker exec -it`** (มี TTY) — `-i` เฉย ๆ ถูกปฏิเสธตั้งใจ · ขั้น 1 · 4 · 5 · 6 รันบน host ตรง ๆ ·
ขั้น 2 · 3 เข้าคอนเทนเนอร์ app

🔴 **ต้องรู้ก่อนรัน**

- **หนึ่งออร์เดอร์ต้องรันสามครั้ง** (ยืนยัน → ส่ง → ปิด) และ**แต่ละครั้งต้องทำครบขั้น 1–6 ใหม่หมด**:
  backup ใหม่ · dry-run ใหม่ · TOTP ใหม่สองรหัส (รหัสที่ใช้แล้วใช้ซ้ำไม่ได้) — ไม่มีทางลัด (A12 · รอบนี้ไม่ลดด่าน)
- **ต้อง deploy release ที่มี lane นี้ขึ้น production ก่อน** — ด่าน ⑧ เทียบ sha ของ `scripts/` กับ image
  ที่รันอยู่ · **dry-run และ commit ต้องอยู่บน image เดียวกัน (`IMAGE_TAG` เดียวกัน)** · ถ้า deploy คั่นกลาง
  ระหว่างสองขั้น ให้ทำขั้น 2 ใหม่ (ห้ามเอา plan-hash เก่ามาใช้)
- **plan-hash ผูกกับแผนทั้งก้อน**: เส้น · ออร์เดอร์ · สถานะเดิม/ใหม่ · **ยอดออร์เดอร์ (`total_amount`)** · แถว
  `payments` ของออร์เดอร์นั้น (id · สถานะ · เวลาแก้ล่าสุด · **ยอดที่ต้องได้รับ `amount_expected`**) ·
  **เฉพาะ `ship`: `auto_confirm_due_at` ที่จะถูกเขียน** (คำนวณจาก `inspection_period_days` ซึ่งเปลี่ยนได้ระหว่างรอบ) ·
  และค่าที่คุณพิมพ์ (`--reason` · `--tracking-no` · `--carrier` · `--at` ·
  `--bank-statement-checked`) ⇒ **ขั้น 3 ต้องพิมพ์ค่าให้เหมือนขั้น 2 ทุกตัวอักษร** ไม่งั้น "plan-hash ไม่ตรง"
- 🔴 **เทียบยอดกับ bank statement ก่อนขั้น commit (ขั้น 3) เสมอ** — dry-run (ขั้น 2) พิมพ์ยอดออร์เดอร์
  และ `amount_expected` ทุกครั้ง · `verify-payment` พิมพ์บรรทัด "ยอดที่ต้องเห็นใน bank statement ก่อนยืนยัน" —
  ต้องเห็นยอด**เท่านั้น**ในบัญชีจริงก่อนจึงพิมพ์ `--commit` · ถ้ายอดไม่ตรง ห้ามยืนยัน
- `ship`: dry-run พิมพ์ `auto_confirm_due_at (ที่จะเขียน)` — ตรวจว่าตรงกับ `inspection_period_days` ที่ตั้งใจ ·
  ถ้าค่านั้นถูกแก้ระหว่างขั้น 2–3 → "plan-hash ไม่ตรง" หรือถูกปฏิเสธหลังล็อก (กลับไปขั้น 2)
- `verify-payment` / `reject-payment` กับออร์เดอร์ที่ไม่มีแถวชำระเงินสถานะ `CLAIMED` (ผู้ซื้อยังไม่แจ้งโอน
  หรือถูกตัดสินไปแล้ว) = ปฏิเสธตั้งแต่ dry-run ก่อนเข้า gate
- `verify-payment` ที่ยอดของแถว `CLAIMED` (`amount_expected`) ไม่เท่ากับยอดออร์เดอร์ = ปฏิเสธก่อนเข้า gate พร้อมบอกสองยอด
  (ADR-0033 A3-D1 กำหนดให้เท่ากันเสมอ ต่างกัน = ข้อมูลผิดปกติ — หยุดและตรวจข้อมูล) · `reject-payment` ไม่ถูกปฏิเสธ
  แต่ขึ้นคำเตือนบนจอ
- `ship`: ถ้า `auto_confirm_due_at` ที่ `ship_order()` เขียนจริงไม่ตรงกับที่เห็นบนจอ สคริปต์ rollback และบันทึก `failed`
  ก่อน commit (ไม่เขียนอะไร)
- หลังล็อก `posters → orders` สคริปต์ตรวจแผนซ้ำอีกรอบ — ถ้าออร์เดอร์หรือแถว payment ขยับระหว่างทาง ปฏิเสธ
  **ก่อนเขียนอะไร** (audit ปิดด้วย `failed` · error `PrecheckError`) → กลับไปขั้น 2
- **`--reason` ของ `reject-payment` คือข้อความถึงผู้ซื้อ** — ผู้ซื้ออ่านตรงตัวในแอป (ADR-0035 A7-D2) · เขียนให้สุภาพ
  บอกว่าทำไมและต้องทำอะไรต่อ · **ห้ามใส่บันทึกภายใน** · และ**ติดต่อผู้ซื้อก่อนกดเสมอ** (§concierge ข้างบน)
- lane นี้**ไม่พิมพ์และไม่บันทึกชื่อ ที่อยู่ เบอร์โทรของผู้ซื้อ** ทั้ง stdout และ audit — ถ้าต้องดูช่องทางติดต่อ
  ให้ query `order_shipping_details` เองแบบ read-only นอกสคริปต์ (ขั้น 5 ด้านล่างไม่แตะตารางนั้น)
- **ไม่มี subcommand ยกเลิกออร์เดอร์ที่ไม่ใช่การปฏิเสธสลิป** — ใบ `AWAITING_PAYMENT` ที่ไม่ชำระถูกยกเลิกโดยตัวรัน
  (§ยกเลิกอัตโนมัติ) ส่วนใบที่แจ้งโอนแล้วใช้ `reject-payment`

รันบน production host (`ssh deploy@<prod-host>`) — DB ไม่ publish port:

```bash
# 1. backup ตารางที่ lane นี้เขียน (ด่าน ⑦) — single-quoted ให้ตัวแปรขยายในคอนเทนเนอร์ db
# 🔴 dump นี้มีข้อมูลธุรกรรมของผู้ซื้อ (orders · payments) — ต้องลบในขั้น 6 ทุกครั้ง
docker exec posternung-production-db sh -c \
  'pg_dump -Fc -U "$POSTGRES_USER" -d "$POSTGRES_DB" \
   -t orders -t payments -t posters -t order_status_history -t notification_outbox -t poster_attribute_reviews \
   -f "/backups/$(date -u +%Y%m%dT%H%M%SZ)-order-ops.dump"'
```

**ขั้น 2 + 3 — เลือกหนึ่งคู่ตามเส้นที่จะทำ** (dry-run ก่อน แล้ว commit ด้วย plan-hash ที่ dry-run พิมพ์) ·
`--audit-log` ต้องมีแม้ dry-run (ด่าน ⑥ ตรวจ path) แต่ dry-run ไม่เขียนลงไฟล์ · dry-run ไม่ต้องมี `--backup-ref` ·
🔴 TOTP รหัสที่ 1 ถูกเผาแล้วหลังขั้น 2 — รอรหัส**ใหม่**จากแอปก่อนขั้น 3 · 🔴 backup ต้องสด ≤ 60 นาที (ด่าน ⑦) ·
แล้วพิมพ์ `production` ซ้ำที่ prompt ยืนยัน (ด่าน ⑤ · ไม่มี `--yes`)

**ก) ยืนยันเงินเข้า — `verify-payment`** (ยืนยันเมื่อเห็นยอดในบัญชีจริงแล้วเท่านั้น):

```bash
# 2ก. dry-run
docker exec -it posternung-production-app \
  python -m scripts.orders.order_ops verify-payment \
  --order-no <PN-YYMMDD-NNNN> --actor <อีเมลแอดมิน google> --target production \
  --at <เวลายืนยัน ISO-8601 พร้อม timezone> --bank-statement-checked \
  --audit-log /app/var/ops/audit/order-ops.jsonl

# 3ก. commit
docker exec -it posternung-production-app \
  python -m scripts.orders.order_ops verify-payment --commit \
  --order-no <PN-YYMMDD-NNNN> --actor <อีเมลแอดมิน google> --target production \
  --at <เวลายืนยัน ISO-8601 พร้อม timezone> --bank-statement-checked \
  --plan-hash <จากขั้น 2ก> \
  --backup-ref /app/var/ops/backups/<ไฟล์จากขั้น 1> \
  --audit-log /app/var/ops/audit/order-ops.jsonl
```

**ข) ปฏิเสธสลิป — `reject-payment`** (= ยกเลิกออร์เดอร์ทันที · ติดต่อผู้ซื้อก่อน · `--reason` คือข้อความถึงผู้ซื้อ):

```bash
# 2ข. dry-run
docker exec -it posternung-production-app \
  python -m scripts.orders.order_ops reject-payment \
  --order-no <PN-YYMMDD-NNNN> --actor <อีเมลแอดมิน google> --target production \
  --at <เวลาตัดสิน ISO-8601 พร้อม timezone> --reason "<ข้อความถึงผู้ซื้อ>" \
  --audit-log /app/var/ops/audit/order-ops.jsonl

# 3ข. commit
docker exec -it posternung-production-app \
  python -m scripts.orders.order_ops reject-payment --commit \
  --order-no <PN-YYMMDD-NNNN> --actor <อีเมลแอดมิน google> --target production \
  --at <เวลาตัดสิน ISO-8601 พร้อม timezone> --reason "<ข้อความถึงผู้ซื้อ>" \
  --plan-hash <จากขั้น 2ข> \
  --backup-ref /app/var/ops/backups/<ไฟล์จากขั้น 1> \
  --audit-log /app/var/ops/audit/order-ops.jsonl
```

**ค) กดส่งของแทนผู้ขาย — `ship`** (เลขพัสดุเป็นส่วนของแผน — พิมพ์ให้เหมือนกันสองรอบ):

```bash
# 2ค. dry-run
docker exec -it posternung-production-app \
  python -m scripts.orders.order_ops ship \
  --order-no <PN-YYMMDD-NNNN> --actor <อีเมลแอดมิน google> --target production \
  --at <เวลากดส่ง ISO-8601 พร้อม timezone> \
  --tracking-no <เลขพัสดุ> --carrier <ผู้ให้บริการขนส่ง> \
  --audit-log /app/var/ops/audit/order-ops.jsonl

# 3ค. commit
docker exec -it posternung-production-app \
  python -m scripts.orders.order_ops ship --commit \
  --order-no <PN-YYMMDD-NNNN> --actor <อีเมลแอดมิน google> --target production \
  --at <เวลากดส่ง ISO-8601 พร้อม timezone> \
  --tracking-no <เลขพัสดุ> --carrier <ผู้ให้บริการขนส่ง> \
  --plan-hash <จากขั้น 2ค> \
  --backup-ref /app/var/ops/backups/<ไฟล์จากขั้น 1> \
  --audit-log /app/var/ops/audit/order-ops.jsonl
```

**ง) ปิดออร์เดอร์ — `complete`** (ปล่อยโปสเตอร์เป็น `sold` — ทำเมื่อพัสดุถึงผู้ซื้อแล้วเท่านั้น):

```bash
# 2ง. dry-run
docker exec -it posternung-production-app \
  python -m scripts.orders.order_ops complete \
  --order-no <PN-YYMMDD-NNNN> --actor <อีเมลแอดมิน google> --target production \
  --at <เวลาปิดออร์เดอร์ ISO-8601 พร้อม timezone> \
  --audit-log /app/var/ops/audit/order-ops.jsonl

# 3ง. commit
docker exec -it posternung-production-app \
  python -m scripts.orders.order_ops complete --commit \
  --order-no <PN-YYMMDD-NNNN> --actor <อีเมลแอดมิน google> --target production \
  --at <เวลาปิดออร์เดอร์ ISO-8601 พร้อม timezone> \
  --plan-hash <จากขั้น 2ง> \
  --backup-ref /app/var/ops/backups/<ไฟล์จากขั้น 1> \
  --audit-log /app/var/ops/audit/order-ops.jsonl
```

**ขั้น 4 · 5 · 6 — ตรวจผลแล้วลบ dump** (ใช้ร่วมกันทั้งสี่เส้น):

```bash
# 4. ตรวจ audit บน host — ต้องเห็นคู่ intent แล้ว committed ที่ plan_hash เดียวกัน (ไม่มีชื่อ/ที่อยู่/เบอร์ผู้ซื้อ)
tail -2 /opt/posternung-ops/audit/order-ops.jsonl

# 5. ตรวจสถานะจริงใน DB แบบ read-only (heredoc · ไม่ใช่ -it · ตัวปิด SQL ต้องอยู่ต้นบรรทัด)
# แก้ <PN-YYMMDD-NNNN> ในบล็อกให้เป็นเลขออร์เดอร์ก่อนก๊อป · ผลต้องตรงกับ "สถานะ : A → B" ที่ขั้น 3 พิมพ์
docker exec -i posternung-production-db sh -c \
  'PGPASSWORD="$POSTGRES_PASSWORD" psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -At -v ON_ERROR_STOP=1' <<'SQL'
SET default_transaction_read_only = on;
SELECT o.order_no, o.status, pm.status AS payment_status, po.status AS poster_status
  FROM orders o
  JOIN posters po ON po.id = o.poster_id
  LEFT JOIN payments pm ON pm.order_id = o.id
 WHERE o.order_no = '<PN-YYMMDD-NNNN>';
SQL

# 6. ลบไฟล์ dump ของขั้น 1 ทิ้งหลังตรวจขั้น 4–5 ผ่านแล้ว
rm /opt/posternung-ops/backups/<ไฟล์จากขั้น 1>
```

🔴 **ถ้ารอบถูกปฏิเสธหรือเลิกกลางคัน (หลังทำขั้น 1 แล้ว) ต้องลบไฟล์ dump ของขั้น 1 ด้วย** — ไม่ใช่เฉพาะตอนสำเร็จ

ขึ้น "plan-hash ไม่ตรง" ที่ขั้น 3 = พิมพ์ค่าไม่ตรงกับขั้น 2 · หรือสถานะออร์เดอร์/แถว payment ขยับระหว่างสองขั้น
· หรือ `--at` ต่างกัน → กลับไปขั้น 2 ใหม่ ห้ามเอา hash เก่ามาใช้

ขึ้น "เส้นนี้จะถูกปฏิเสธ: X → Y ไม่อยู่ในตารางกฎ" ที่ dry-run = ออร์เดอร์ไม่ได้อยู่ในสถานะที่เส้นนี้ทำต่อได้
(เช่น `ship` กับออร์เดอร์ที่ยังไม่ยืนยันเงิน หรือเส้นนี้เพิ่งทำไปแล้ว) — ไม่ต้องใช้ TOTP รอบนั้น

### ถ้าขึ้น "commit ไม่ทราบผล"

แปลว่า error เกิดที่ตัวคำสั่ง commit เอง (เช่น การเชื่อมต่อหลุดก่อน DB ตอบ) — **DB อาจเขียนแล้วหรือยังไม่เขียนก็ได้**
audit มีบรรทัด `intent` แล้วตามด้วย `commit_unknown` (ไม่ใช่ `failed` — `failed` แปลว่าไม่ได้เขียนแน่)
**ห้ามเดา และห้ามรันขั้น commit ซ้ำทันที** — เช็กก่อน:

🔴 **audit จบที่ `intent` ไม่มีบรรทัดปิด** (กด Ctrl-C หรือ ssh หลุดระหว่าง commit) = ไม่ทราบผลเหมือนกัน → ทำขั้นตอนเดียวกันนี้

1. ดูสถานะจริงด้วยคำสั่งขั้น 5 (read-only)
2. สถานะเป็นปลายทางของเส้นนั้นแล้ว (เช่น `AWAITING_SHIPMENT` หลัง `verify-payment`) = DB เขียนแล้ว แต่ audit ไม่มี
   `committed` → ทำตามหัวข้อ "เขียน DB สำเร็จแล้ว…" ข้างล่างข้อ 2–4 (บันทึกเหตุการณ์ · `known_gaps` · ห้ามเขียน audit เอง)
3. สถานะยังเป็นเดิม = ยังไม่ได้เขียน → ทำขั้น 1–3 ใหม่ทั้งชุด (backup ใหม่ · dry-run ใหม่ · plan-hash ใหม่)

### ถ้าขึ้น "เขียน DB สำเร็จแล้วแต่เขียน audit 'committed' ไม่สำเร็จ"

**ห้ามรันซ้ำ** (ออร์เดอร์ขยับสถานะแล้ว — รันซ้ำจะถูกปฏิเสธและไม่เติมบรรทัด `committed`) และ **ห้ามเขียนบรรทัด
`committed` ลงไฟล์ `.jsonl` เอง** — audit ต้องเป็นสิ่งที่สคริปต์เขียนเท่านั้น

1. ยืนยันว่าออร์เดอร์เปลี่ยนจริงด้วยคำสั่งขั้น 5 (read-only · **ไม่พิมพ์ข้อมูลผู้ซื้อ**)
2. บันทึกเหตุการณ์ในไฟล์ของรอบนั้นใต้ `posternung-workspace/docs/status/lots/`
   (ทรงเดียวกับ `lot1-production.md` — ตั้งชื่อเช่น `scr-08-order-ops-production.md`): บรรทัด `intent`
   ล่าสุดของ `order-ops.jsonl` (`plan_hash` · `ran_at` · `from_status` → `to_status`) + ผล query ข้อ 1 + ข้อความ error ที่ขึ้น ·
   **ห้ามมีชื่อ ที่อยู่ เบอร์โทรของผู้ซื้อ**
3. เพิ่ม `known_gaps` ของ `SCR-08` ใน `posternung-workspace/docs/screens.yaml` หนึ่งบรรทัดที่ชี้ไปไฟล์ข้อ 2
   — audit ไม่ครบคู่ = SCR-08 ยังปิดเป็น `done` ไม่ได้
4. แก้สาเหตุที่เขียน audit ไม่ได้ (ดิสก์เต็ม · สิทธิ์ของ `/opt/posternung-ops/audit`) ก่อนรัน lane ใดอีก

## dev / sit

เหมือนขั้น 2–3 แต่ `--target dev|sit` · ไม่ต้อง TOTP/plan-hash/backup-ref · ไม่เรียก `production_gate()` ·
`--actor` ต้องเป็นแอดมิน (ไม่บังคับ google เท่านั้น — A12-D6) · `--commit` ยังต้องมี `--audit-log`
(dry-run ยังพิมพ์ plan-hash เหมือนกัน แต่ไม่มีใครตรวจ) · **`--target sit` ต้องรันข้างในคอนเทนเนอร์ sit**
(ดู §ข้อจำกัดที่รู้ตัว)

## audit

`--commit` เขียน audit สองบรรทัดต่อการรันหนึ่งครั้ง (`phase="intent"` ก่อนเรียก
service · `phase="committed"` หลัง commit สำเร็จ — ไม่สำเร็จได้ปิดด้วย `phase="failed"`
(ไม่ได้เขียน DB แน่ — รวมกรณีตรวจแผนซ้ำหลังล็อกแล้วไม่ตรง) หรือ `phase="commit_unknown"`
(error มาจากตัว `commit()` เอง — DB อาจเขียนแล้ว) พร้อม `error=<ชื่อ exception>` เท่านั้น ไม่มี message)
ทุกบรรทัดมี `plan_hash` · `backup_ref` · `image_tag` (สองตัวหลัง = `null` บน dev/sit) ผ่าน `append_audit_line()` ตัวเดียวกับ
`grant_admin.py` (`scripts/_audit.py`) — **ไม่มี email / DATABASE_URL / password ในบรรทัด
ไหนเลย**

## ยกเลิกอัตโนมัติ — ออร์เดอร์ที่ไม่ชำระ (INF-62 · ADR-0034 A2)

ตัวรันใน `app` ยกเลิกออร์เดอร์ `AWAITING_PAYMENT` ที่เลยกำหนดชำระครบ
`UNPAID_ORDER_CANCEL_GRACE_MINUTES` (SIT/production = 60 · `0` = ปิด) และไม่มีแถว `payments`
แล้วคืนโปสเตอร์เป็น `available` · **ย้อนไม่ได้** · ใบที่มีแถว `payments` ไม่ถูกยกเลิก และมี `WARNING`
ใน log ครั้งเดียวต่อการรันของ process (`docker logs <app> | grep "payment row exists"`)

**ก่อน deploy production ครั้งแรก** (AC-8) ดูรายการด้วย SQL อ่านอย่างเดียวนี้ (แก้ `60` ให้ตรงกับช่วงรอที่จะใช้):

```sql
BEGIN TRANSACTION READ ONLY;
SELECT o.order_no,
       r.expires_at                                   AS due_at,
       r.expires_at + g.grace                         AS cancel_after,
       coalesce(r.expires_at <= now() - g.grace, false)
         AND count(p.id) = 0                          AS will_cancel,
       r.status                                       AS reservation_status,
       po.status                                      AS poster_status,
       count(p.id)                                    AS payment_rows
  FROM orders o
 CROSS JOIN (SELECT interval '60 minutes' AS grace) g
  JOIN posters po          ON po.id = o.poster_id
  LEFT JOIN reservations r ON r.id = o.reservation_id
  LEFT JOIN payments p     ON p.order_id = o.id
 WHERE o.status = 'AWAITING_PAYMENT'
 GROUP BY o.id, r.id, po.id, g.grace
 ORDER BY r.expires_at NULLS LAST;
ROLLBACK;
```

`will_cancel = true` = ถูกยกเลิกในรอบแรกหลัง deploy · `payment_rows > 0` บนใบ `AWAITING_PAYMENT` คือข้อมูลผิดปกติ ต้องดูด้วยคน ·
`will_cancel = true` แต่ `poster_status` ไม่ใช่ `reserved` = ยกเลิกไม่สำเร็จและขึ้น `ERROR` ใน log ทุกรอบ ต้องดูด้วยคนเช่นกัน
