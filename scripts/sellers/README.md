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

## production

ด่าน ①–⑧ และ TOTP enroll เหมือนทุก lane — อ่าน `scripts/seed/README.md` §7 / §7.1 ·
บล็อกข้างล่างคือคำสั่งของ lane นี้ที่ก๊อปได้ (‹BL-186 · เดิมชี้ไป §7.2 ซึ่งเป็นคำสั่งของ `poster_ops.py`
และ dump `posters` ไม่ใช่ตารางที่ lane นี้เขียน›)

**ก่อนเริ่ม:** ผู้ขายต้อง sign-in ด้วย Google บนแอป production อย่างน้อยหนึ่งครั้ง
(ไม่งั้นไม่มีแถว user ให้ผูก — ขั้น 2 จะปฏิเสธว่า "ไม่พบบัญชี")

รันบน production host (`ssh deploy@<prod-host>`) ในคอนเทนเนอร์เท่านั้น — DB ไม่ publish port:

```bash
# 1. backup ตารางที่ lane นี้เขียน — single-quoted ให้ตัวแปรขยายในคอนเทนเนอร์ db (เหตุผลที่ §7.2)
docker exec posternung-production-db sh -c \
  'pg_dump -Fc -U "$POSTGRES_USER" -d "$POSTGRES_DB" \
   -t seller_profiles \
   -f "/backups/$(date -u +%Y%m%dT%H%M%SZ)-seller.dump"'

# 2. dry-run — กรอก TOTP รหัสที่ 1 · จด plan-hash ที่พิมพ์ออกมา
# --audit-log ต้องมีแม้ dry-run (ด่าน ⑥ ตรวจ path) แต่ dry-run ไม่เขียนลงไฟล์ · ไม่ต้องมี --backup-ref
docker exec -it posternung-production-app \
  python -m scripts.sellers.seller_ops repoint-house \
  --user-email <อีเมลผู้ขาย> --display-name "<ชื่อร้าน>" \
  --actor <อีเมลแอดมิน google> --target production \
  --audit-log /app/var/ops/audit/seller.jsonl

# 3. commit — ค่า --user-email/--display-name ต้องเท่ากับขั้น 2 เป๊ะ (เป็นส่วนของแผนที่ hash ผูก)
# 🔴 TOTP รหัสที่ 1 ถูกเผาแล้ว (กัน replay) — รอรหัส**ใหม่**จากแอปแล้วค่อยกรอก
# 🔴 backup ต้องสด ≤ 60 นาที (ด่าน ⑦) — ถ้าเกิน ทำขั้น 1 ใหม่
# แล้วพิมพ์ production ซ้ำที่ prompt ยืนยัน (ด่าน ⑤ · ไม่มี --yes)
docker exec -it posternung-production-app \
  python -m scripts.sellers.seller_ops repoint-house --commit \
  --user-email <อีเมลผู้ขาย> --display-name "<ชื่อร้าน>" \
  --actor <อีเมลแอดมิน google> --target production \
  --plan-hash <จากขั้น 2> \
  --backup-ref /app/var/ops/backups/<ไฟล์จากขั้น 1> \
  --audit-log /app/var/ops/audit/seller.jsonl

# 4. ตรวจ audit บน host — ต้องเห็นคู่ intent แล้ว committed ที่ plan_hash เดียวกัน
tail -2 /opt/posternung-ops/audit/seller.jsonl

# 5. รันขั้น 2 ซ้ำ (TOTP รหัสใหม่) — ต้องได้ "ไม่มีอะไรเปลี่ยน"
```

ขึ้น "plan-hash ไม่ตรง" ที่ขั้น 3 = มีอะไรเปลี่ยนระหว่างสองขั้น (ผู้ขาย · ชื่อร้าน · หรือสภาพแถว house
เอง) → กลับไปขั้น 2 ใหม่ ห้ามเอา hash เก่ามาใช้

### ถ้าขึ้น "เขียน DB สำเร็จแล้วแต่เขียน audit 'committed' ไม่สำเร็จ"

**ห้ามรันซ้ำ** (รันซ้ำเป็น no-op ไม่เติมบรรทัด `committed`) และ **ห้ามเขียนบรรทัด `committed`
ลงไฟล์ `.jsonl` เอง** — audit ต้องเป็นสิ่งที่สคริปต์เขียนเท่านั้น

1. ยืนยันว่าแถวเปลี่ยนจริง — heredoc + read-only ตาม `scripts/seed/README.md` §7.3 ข้อ 6
   (ห้ามฝัง SQL ใน `sh -c '…'` · `-i` ไม่ใช่ `-it`):
   ```bash
   docker exec -i posternung-production-db sh -c \
     'PGPASSWORD="$POSTGRES_PASSWORD" psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -At -v ON_ERROR_STOP=1' <<'SQL'
   SET default_transaction_read_only = on;
   SELECT id, user_id, display_name, updated_at
     FROM seller_profiles WHERE is_house_account;
   SQL
   ```
2. บันทึกเหตุการณ์ในไฟล์ของรอบนั้นใต้ `posternung-workspace/docs/status/lots/`
   (ทรงเดียวกับ `lot1-production.md` — ตั้งชื่อเช่น `inf-47-seller-production.md`): บรรทัด `intent`
   ล่าสุดของ `seller.jsonl` (`plan_hash` · `ran_at` · `user_id_after`) + ผล query ข้อ 1 +
   ข้อความ error ที่ขึ้น · **`user_id` เท่านั้น ห้ามอีเมล**
3. เพิ่ม `known_gaps` ของ `INF-47` ใน `posternung-workspace/docs/screens.yaml` หนึ่งบรรทัดที่ชี้ไปไฟล์ข้อ 2
   — audit ไม่ครบคู่ = INF-47 ยังปิดเป็น `done` ไม่ได้
4. แก้สาเหตุที่เขียน audit ไม่ได้ (ดิสก์เต็ม · สิทธิ์ของ `/opt/posternung-ops/audit`) ก่อนรัน lane ใดอีก

## dev / sit

เหมือนขั้น 2–3 แต่ `--target dev|sit` · ไม่ต้อง TOTP/plan-hash/backup-ref ·
`--actor` ต้องเป็นแอดมิน (ไม่บังคับ google เท่านั้น) · `--commit` ยังต้องมี `--audit-log`
