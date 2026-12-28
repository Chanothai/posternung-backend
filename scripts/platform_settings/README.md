# `scripts/platform_settings/` — เส้นตั้งค่า `platform_settings` ที่เจ้าของทำมือ (INF-46)

ประตูตัวที่ห้าของ operator lane (ADR-0015 Amendment 11 · lane `"bank_transfer"`) — เปิด**คีย์เดียว**
คือ `bank_transfer` (บัญชีรับโอน) · ไม่เขียน `posters` · `orders` · `payments` · คีย์อื่นของ `platform_settings`
**ยังไม่มีเส้น operator** (ต้องมี AC ของตัวเอง — ชื่อ lane ที่เปิดแล้วไม่ใช่ใบอนุญาตล่วงหน้า)

🔴 **เลขบัญชีจริงห้ามอยู่ใน repo นี้ · ใน shell history · ใน log** (BR-P11 · repo เป็น public) — ค่าจึงเข้าทาง
**prompt บน TTY เท่านั้น** ไม่มี option รับค่า ไม่อ่าน env ไม่อ่านไฟล์ ไม่อ่าน stdin ที่ไม่ใช่ TTY ·
จอและ audit แสดงเลขเป็น mask (4 หลักท้าย + จำนวนหลัก) เท่านั้น

## คำสั่ง

```bash
python -m scripts.platform_settings.platform_settings_ops set-bank-transfer \
    --actor <อีเมลแอดมิน> --target <dev|sit|production>        # dry-run (default) พิมพ์ plan-hash

python -m scripts.platform_settings.platform_settings_ops clear-bank-transfer \
    --actor <อีเมลแอดมิน> --target <dev|sit|production>        # ล้างเป็นค่าว่าง · ไม่มี prompt
```

option ที่มีมีแค่ `--actor` `--target` `--commit` `--audit-log` `--plan-hash` `--backup-ref`
`--commit` ต้องมี `--audit-log`; production ต้องมี `--plan-hash` (จาก dry-run) + `--backup-ref`
(`pg_dump -Fc` สด) ผ่าน `production_gate()` ①–⑧ ทั้งก้อน

`set-bank-transfer` ถามสี่ช่องตามลำดับ (ชื่อสะท้อนจอ · เลขไม่สะท้อน):

| ช่อง | กติกา |
|---|---|
| ชื่อธนาคาร · ชื่อบัญชี | ไม่ว่าง · ยาวไม่เกิน 100 / 200 ตัวอักษร · ไม่มีอักขระควบคุมหรือตัวแบ่งบรรทัด · จัดรูป NFC (พิมพ์สองรอบแล้วเทียบกันได้) |
| เลขบัญชี | ตัดช่องว่างและขีดให้ แล้วต้องเป็นตัวเลขล้วน 10–15 หลัก |
| PromptPay | เว้นว่าง (ไม่ใช้) · เลขอ้างอิง 15 หลัก · หรือเบอร์ 10 หลักขึ้นต้น 0 · **เลข 13 หลักถูกปฏิเสธ** เพราะเป็นรูปเลขประจำตัวประชาชนที่จะถูกส่งให้ผู้ซื้อทุกคน |

- ตัวตรวจรูปของค่าคือ `app/core/bank_transfer.py` ตัวเดียวกับเส้นที่ผู้ซื้ออ่าน — ผิดข้อไหนบอกทุกข้อในรอบเดียว
  **โดยไม่พิมพ์ค่าที่ผิดกลับมา**
- **ค่าปลอม/ค่าจริงตาม target** (ADR-0035 A11-D9): `dev`/`sit` รับเฉพาะเลขตัวเดียวซ้ำทั้งสตริง (เช่น `0000000000`)
  · `production` **ปฏิเสธ**เลขแบบนั้น · ซ้อมบน SIT จึงพิสูจน์กลไก ไม่ได้พิสูจน์ค่าจริง
- ค่าเท่าเดิมทุกฟิลด์ = "ไม่มีอะไรเปลี่ยน" exit 0 ไม่เขียน DB ไม่เขียน audit (รันซ้ำจึงเป็น no-op)
- ค่าเดิมใน DB ที่รูปเสีย: dry-run บอกว่า "ใช้ไม่ได้ (รูปของค่าเสีย — จะถูกทับ)" โดยไม่แสดงค่า · `set`/`clear` ทับได้ตามปกติ
- ลายนิ้วมือ (HMAC) ของค่าเดิม/ค่าใหม่ถูกผูกใน plan-hash — **dry-run กับ commit ที่พิมพ์ค่าไม่ตรงกัน = plan-hash ไม่ตรง**
  นี่คือด่านกันพิมพ์ผิด · production derive กุญแจจากไฟล์ `OPS_TOTP_SECRET_PATH` (อ่านไม่ได้ = ปฏิเสธ) ·
  หมุน TOTP secret ระหว่าง dry-run กับ commit = hash ไม่ตรง (รัน dry-run ใหม่)
- **dry-run บอก "ออร์เดอร์ที่กำลังเห็นบัญชี"** (พิมพ์ก่อนเข้า gate ทั้ง dry-run และ commit) (`AWAITING_PAYMENT` ที่ยังไม่เลยกำหนดชำระ) — ADR-0035 A11-D6 ไม่เก็บสำเนา
  บัญชีลงออร์เดอร์ ⇒ **ถ้าเปลี่ยนบัญชีตอนที่ตัวเลขนี้ > 0 ห้ามปิดบัญชีเดิมจนพ้นอายุการจอง** (`reservation_ttl_minutes`)
- audit บันทึก `intent` แล้วปิดด้วย `committed` / `failed` / `commit_unknown` เป็นเส้นเวลา "บัญชีไหนถูกแสดงช่วงไหน" สำหรับ reconcile ·
  ไม่มีชื่อบัญชี ไม่มีเลขเต็ม · ข้อความ error เป็นชื่อชนิด exception เท่านั้น

## production

ด่าน ①–⑧ และ TOTP enroll เหมือนทุก lane — อ่าน `scripts/seed/README.md` §7 / §7.1 ·
บล็อกข้างล่างคือคำสั่งของ lane นี้ที่ก๊อปได้ · ต้องใช้ **`docker exec -it`** (มี TTY) — `-i` เฉย ๆ ถูกปฏิเสธ
ตั้งใจ (`project-gotchas` §7) · ขั้น 1 · 2 · 3 เข้าคอนเทนเนอร์ · ขั้น 4 · 6 รันบน host ตรง ๆ

รันบน production host (`ssh deploy@<prod-host>`) · **ต้อง deploy release ที่มี lane นี้ก่อน** (ด่าน ⑧ เทียบ sha) ·
ต้องรันสองรอบ (dry-run แล้ว commit) และ**พิมพ์ค่าครบทั้งสองรอบให้เหมือนกันเป๊ะ**:

```bash
# 1. backup ตาราง platform_settings (ด่าน ⑦) — single-quoted ให้ตัวแปรขยายในคอนเทนเนอร์ db
# 🔴 ตั้งแต่รอบที่สอง ไฟล์นี้มีเลขบัญชีชุดก่อนหน้า — ต้องลบในขั้น 6 (ADR-0015 A11-D9)
docker exec posternung-production-db sh -c \
  'pg_dump -Fc -U "$POSTGRES_USER" -d "$POSTGRES_DB" \
   -t platform_settings \
   -f "/backups/$(date -u +%Y%m%dT%H%M%SZ)-platform-settings.dump"'

# 2. dry-run — พิมพ์ค่าสี่ช่อง แล้วกรอก TOTP รหัสที่ 1 · ตรวจ mask บนจอ · จด plan-hash
# --audit-log ต้องมีแม้ dry-run (ด่าน ⑥ ตรวจ path) แต่ dry-run ไม่เขียนลงไฟล์ · ไม่ต้องมี --backup-ref
docker exec -it posternung-production-app \
  python -m scripts.platform_settings.platform_settings_ops set-bank-transfer \
  --actor <อีเมลแอดมิน google> --target production \
  --audit-log /app/var/ops/audit/platform-settings.jsonl

# 3. commit — พิมพ์ค่าสี่ช่อง**ให้เหมือนขั้น 2 เป๊ะ** (ค่าเป็นส่วนของแผนที่ plan-hash ผูก)
# 🔴 TOTP รหัสที่ 1 ถูกเผาแล้ว (กัน replay) — รอรหัส**ใหม่**จากแอปแล้วค่อยกรอก
# 🔴 backup ต้องสด ≤ 60 นาที (ด่าน ⑦) — ถ้าเกิน ทำขั้น 1 ใหม่
# แล้วพิมพ์ production ซ้ำที่ prompt ยืนยัน (ด่าน ⑤ · ไม่มี --yes)
docker exec -it posternung-production-app \
  python -m scripts.platform_settings.platform_settings_ops set-bank-transfer --commit \
  --actor <อีเมลแอดมิน google> --target production \
  --plan-hash <จากขั้น 2> \
  --backup-ref /app/var/ops/backups/<ไฟล์จากขั้น 1> \
  --audit-log /app/var/ops/audit/platform-settings.jsonl

# 4. ตรวจ audit บน host — ต้องเห็นคู่ intent แล้ว committed ที่ plan_hash เดียวกัน (ไม่มีเลขเต็มในไฟล์)
tail -2 /opt/posternung-ops/audit/platform-settings.jsonl

# 5. รันขั้น 2 ซ้ำ (พิมพ์ค่าเดิม · TOTP รหัสใหม่) — ต้องได้ "ไม่มีอะไรเปลี่ยน"
docker exec -it posternung-production-app \
  python -m scripts.platform_settings.platform_settings_ops set-bank-transfer \
  --actor <อีเมลแอดมิน google> --target production \
  --audit-log /app/var/ops/audit/platform-settings.jsonl

# 6. ลบไฟล์ dump ของขั้น 1 ทิ้งหลังตรวจขั้น 4–5 ผ่านแล้ว (มีเลขบัญชีชุดก่อน · ADR-0015 A11-D9)
rm /opt/posternung-ops/backups/<ไฟล์จากขั้น 1>
```

🔴 **ถ้ารอบถูกปฏิเสธหรือเลิกกลางคัน (หลังทำขั้น 1 แล้ว) ต้องลบไฟล์ dump ของขั้น 1 ด้วย** — ไม่ใช่เฉพาะตอนสำเร็จ

**ล้างบัญชี** (`clear-bank-transfer`) ใช้ขั้น 1 · 2 · 3 · 4 · 6 เดิม โดยเปลี่ยนชื่อ subcommand และไม่มี prompt รับค่า ·
หลังล้าง ออร์เดอร์ที่รอชำระทุกใบได้ 503 `PAYMENT_DESTINATION_NOT_CONFIGURED` จากเส้นอ่านของผู้ซื้อ (ตั้งใจ — BR-P11
"ค่าว่าง = ล้มเสียงดัง")

ขึ้น "plan-hash ไม่ตรง" ที่ขั้น 3 = พิมพ์ค่าไม่ตรงกับขั้น 2 · หรือแถว/จำนวนออร์เดอร์ที่เห็นบัญชีเปลี่ยนระหว่างสองขั้น
· หรือหมุน TOTP secret → กลับไปขั้น 2 ใหม่ ห้ามเอา hash เก่ามาใช้

🔴 **พิมพ์ผิดกลางบรรทัด: กด Ctrl-U ล้างทั้งบรรทัดแล้วพิมพ์ใหม่ อย่ากดปุ่มลบกับอักษรไทย** — ปุ่มลบใน `docker exec -it` ลบได้ทีละไบต์
จึงเหลือเศษอักษรและได้ "มีอักขระควบคุม…" (ปฏิเสธ ไม่เขียนอะไร · รันใหม่ได้) · Ctrl-U ใช้ได้ทั้งช่องชื่อและช่องเลข · ซ้อมบน SIT 2026-12-25

**ชื่อบัญชีภาษาไทย** — ตรวจบรรทัด "ค่าใหม่" บนจอก่อน commit ทุกครั้ง (ชื่อสะท้อนจอ) · ถ้าพิมพ์ไทยที่ prompt ในคอนเทนเนอร์
ไม่ได้ **ห้ามเปลี่ยนวิธีรับค่าเอง** — กลับไปแก้ ADR-0015 A11 ก่อน (Alternatives ข้อ 8)

### ถ้าขึ้น "เขียน DB สำเร็จแล้วแต่เขียน audit 'committed' ไม่สำเร็จ"

**ห้ามรันซ้ำ** (รันซ้ำเป็น no-op ไม่เติมบรรทัด `committed`) และ **ห้ามเขียนบรรทัด `committed`
ลงไฟล์ `.jsonl` เอง** — audit ต้องเป็นสิ่งที่สคริปต์เขียนเท่านั้น

1. ยืนยันว่าแถวเปลี่ยนจริง โดย**ไม่พิมพ์ค่า** — heredoc + read-only ตาม `scripts/seed/README.md` §7.3 ข้อ 6
   (ห้ามฝัง SQL ใน `sh -c '…'` · `-i` ไม่ใช่ `-it`) · 🔴 บล็อกข้างล่างอยู่ชิดซ้าย**โดยตั้งใจ** —
   ตัวปิด `SQL` ต้องอยู่ต้นบรรทัด ถ้าย่อหน้า heredoc จะไม่จบเมื่อก๊อปจากไฟล์ดิบ:

```bash
docker exec -i posternung-production-db sh -c \
  'PGPASSWORD="$POSTGRES_PASSWORD" psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -At -v ON_ERROR_STOP=1' <<'SQL'
SET default_transaction_read_only = on;
SELECT key, value <> '' AS is_set, updated_by, updated_at FROM platform_settings WHERE key = 'bank_transfer';
SQL
```

2. บันทึกเหตุการณ์ในไฟล์ของรอบนั้นใต้ `posternung-workspace/docs/status/lots/`
   (ทรงเดียวกับ `lot1-production.md` — ตั้งชื่อเช่น `inf-46-bank-transfer-production.md`): บรรทัด `intent`
   ล่าสุดของ `platform-settings.jsonl` (`plan_hash` · `ran_at` · `after`) + ผล query ข้อ 1 + ข้อความ error ที่ขึ้น ·
   **ห้ามมีเลขบัญชีเต็ม**
3. เพิ่ม `known_gaps` ของ `INF-46` ใน `posternung-workspace/docs/screens.yaml` หนึ่งบรรทัดที่ชี้ไปไฟล์ข้อ 2
   — audit ไม่ครบคู่ = INF-46 ยังปิดเป็น `done` ไม่ได้
4. แก้สาเหตุที่เขียน audit ไม่ได้ (ดิสก์เต็ม · สิทธิ์ของ `/opt/posternung-ops/audit`) ก่อนรัน lane ใดอีก

### ถ้าขึ้น "commit ไม่ทราบผล"

แปลว่า error เกิดที่ตัวคำสั่ง commit เอง (เช่น การเชื่อมต่อหลุดก่อน DB ตอบ) — **DB อาจเขียนแล้วหรือยังไม่เขียนก็ได้**
audit มีบรรทัด `intent` แล้วตามด้วย `commit_unknown` (ไม่ใช่ `failed` — `failed` แปลว่าไม่ได้เขียนแน่)
**ห้ามเดา และห้ามรันขั้น commit ซ้ำทันที** — เช็กก่อน:

🔴 **audit จบที่ `intent` ไม่มีบรรทัดปิด** (กด Ctrl-C หรือ ssh หลุดระหว่าง commit) = ไม่ทราบผลเหมือนกัน → ทำขั้นตอนเดียวกันนี้

1. รันขั้น 2 (dry-run, ไม่ใส่ `--commit`) ด้วยค่าเดิมที่เพิ่งพิมพ์ (TOTP รหัสใหม่)
2. ขึ้น **"ไม่มีอะไรเปลี่ยน"** = DB เขียนแล้ว แต่ audit ไม่มีบรรทัด `committed` → ทำตามหัวข้อ
   "ถ้าขึ้น เขียน DB สำเร็จแล้ว…" ข้างบนทุกข้อ (บันทึกเหตุการณ์ · `known_gaps` · ห้ามเขียน audit เอง)
3. ขึ้น plan-hash และ "DRY-RUN" ตามปกติ = ยังไม่ได้เขียน → รันขั้น 3 ใหม่ได้ (hash ใหม่จากรอบ dry-run นี้)

**plan-hash ไม่ตรง — แยก "พิมพ์ผิด" กับ "จำนวนขยับ":** ทั้ง dry-run และ commit พิมพ์บรรทัด
`ออร์เดอร์ที่กำลังเห็นบัญชี ณ <เวลา> : <จำนวน>` **ก่อน**ถึงด่านต่าง ๆ — เทียบสองรอบ:
จำนวนเท่ากัน = น่าจะพิมพ์ค่าสี่ช่องไม่ตรงกัน (พิมพ์ใหม่ให้เหมือนขั้น 2 เป๊ะ) · จำนวนต่างกัน = ออร์เดอร์ขยับระหว่างสองขั้น
(ปกติช่วงเปิดร้าน) → กลับไปขั้น 2 แล้วทำขั้น 3 ต่อทันที · จำนวนเป็นส่วนของ hash ตามมติ ADR — ไม่มีวิธีลดทอน
บรรทัดนี้ไม่มีเลขบัญชีหรือลายนิ้วมือ

## dev / sit

เหมือนขั้น 2–3 แต่ `--target dev|sit` · ไม่ต้อง TOTP/plan-hash/backup-ref ·
`--actor` ต้องเป็นแอดมิน (ไม่บังคับ google เท่านั้น) · `--commit` ยังต้องมี `--audit-log` ·
prompt และ TTY บังคับเหมือน production · **ใส่ได้เฉพาะเลขตัวเดียวซ้ำ** (ค่าปลอม — ADR-0035 A11-D9)
