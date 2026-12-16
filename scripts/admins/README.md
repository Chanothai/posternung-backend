# `scripts/admins/` — เส้นแอดมินที่ทำมือ (INF-55)

ประตูตัวที่สี่ของ operator lane (ADR-0015 Amendment 7 · lane `"admin"`) · เงื่อนไขปฏิเสธอยู่ที่
ADR-0031 Amendment 2 A2-D4 ที่เดียว — ไม่เล่าซ้ำที่นี่ · ไม่เขียน `posters`

## `revoke`

ถอน `users.is_admin` ของบัญชีเดียว (ไม่ลบ user · ไม่แตะ `oauth_identities`) · ฝั่งให้สิทธิ์คือ `scripts/grant_admin.py`

```bash
python -m scripts.admins.admin_ops revoke \
    --user-email <อีเมลบัญชีที่จะถอน> --actor <อีเมลแอดมินผู้สั่ง> \
    --target <dev|sit|production>                              # dry-run (default) พิมพ์ plan-hash
```

`--commit` ต้องมี `--audit-log`; production ต้องมี `--plan-hash` (จาก dry-run) + `--backup-ref`
(`pg_dump -Fc` สด) ผ่าน `production_gate()` ①–⑧ ทั้งก้อน · ค่าอีเมลพิมพ์ตอนรันเท่านั้น ไม่อยู่ใน repo

- บัญชีที่ไม่ได้เป็นแอดมินอยู่แล้ว = "ไม่มีอะไรเปลี่ยน" exit 0 ไม่เขียน audit (รันซ้ำจึงเป็น no-op)
- ไม่บันทึก/พิมพ์อีเมลที่ไหนเลย — ใช้ `user_id`
- ถอนแล้วมีผลที่ request ถัดไปด้วย token เดิม (`require_admin` อ่านแถวจาก DB ทุกครั้ง)

## production

ด่าน ①–⑧ และ TOTP enroll เหมือนทุก lane — อ่าน `scripts/seed/README.md` §7 / §7.1 ·
บล็อกข้างล่างคือคำสั่งของ lane นี้ที่ก๊อปได้

รันบน production host (`ssh deploy@<prod-host>`) — DB ไม่ publish port · **ขั้นที่รันในคอนเทนเนอร์**
คือขั้น 1 (`docker exec` เข้า db) · 2 · 3 (`docker exec` เข้า app) · **ขั้นที่รันบน host ตรง ๆ** คือ
4 · 5 · 6 (`tail` · `python3 check_admin_providers.py` · `rm`):

```bash
# 1. backup ตาราง users (ด่าน ⑦) — single-quoted ให้ตัวแปรขยายในคอนเทนเนอร์ db
# 🔴 ไฟล์นี้มีข้อมูลส่วนบุคคลของผู้ใช้ทุกคน — ต้องลบในขั้น 6 (ADR-0015 A7-D7)
docker exec posternung-production-db sh -c \
  'pg_dump -Fc -U "$POSTGRES_USER" -d "$POSTGRES_DB" \
   -t users \
   -f "/backups/$(date -u +%Y%m%dT%H%M%SZ)-admin.dump"'

# 2. dry-run — กรอก TOTP รหัสที่ 1 · จด plan-hash ที่พิมพ์ออกมา
# --audit-log ต้องมีแม้ dry-run (ด่าน ⑥ ตรวจ path) แต่ dry-run ไม่เขียนลงไฟล์ · ไม่ต้องมี --backup-ref
docker exec -it posternung-production-app \
  python -m scripts.admins.admin_ops revoke \
  --user-email <อีเมลบัญชีที่จะถอน> \
  --actor <อีเมลแอดมิน google> --target production \
  --audit-log /app/var/ops/audit/admin.jsonl

# 3. commit — ค่า --user-email ต้องเท่ากับขั้น 2 เป๊ะ (เป็นส่วนของแผนที่ hash ผูก)
# 🔴 TOTP รหัสที่ 1 ถูกเผาแล้ว (กัน replay) — รอรหัส**ใหม่**จากแอปแล้วค่อยกรอก
# 🔴 backup ต้องสด ≤ 60 นาที (ด่าน ⑦) — ถ้าเกิน ทำขั้น 1 ใหม่
# แล้วพิมพ์ production ซ้ำที่ prompt ยืนยัน (ด่าน ⑤ · ไม่มี --yes)
docker exec -it posternung-production-app \
  python -m scripts.admins.admin_ops revoke --commit \
  --user-email <อีเมลบัญชีที่จะถอน> \
  --actor <อีเมลแอดมิน google> --target production \
  --plan-hash <จากขั้น 2> \
  --backup-ref /app/var/ops/backups/<ไฟล์จากขั้น 1> \
  --audit-log /app/var/ops/audit/admin.jsonl

# 4. ตรวจ audit บน host — ต้องเห็นคู่ intent แล้ว committed ที่ plan_hash เดียวกัน
tail -2 /opt/posternung-ops/audit/admin.jsonl

# 5. ตรวจว่าแอดมินที่เหลือเข้าได้ทางเดียวคือ google (ADR-0031 A1) — รันบน **host** (ไม่ใช่ใน
#    คอนเทนเนอร์: สคริปต์นี้เรียก `docker exec` เอง และ image ไม่มี docker CLI) · ใช้ stdlib ล้วน
#    ไม่ต้องมี venv · ⚠️ ยังไม่มีใครยืนยันว่า production host มี python3 (deploy.sh รัน
#    check_container_migrations.py บน CI runner ผ่าน docker context ไม่ใช่บน host) — ตรวจ `python3 --version` ก่อน
#    · ต้อง exit 0 · <SCRIPTS_HOST_PATH> = ค่าของตัวแปรเดียวกันใน .env.production
python3 <SCRIPTS_HOST_PATH>/check_admin_providers.py posternung-production-app

# 6. ลบไฟล์ dump ของขั้น 1 ทิ้งหลังตรวจขั้น 4–5 ผ่านแล้ว (PII · ADR-0015 A7-D7 · ไม่ใช่ backup ระยะยาว)
rm /opt/posternung-ops/backups/<ไฟล์จากขั้น 1>

# 7. รันขั้น 2 ซ้ำ (TOTP รหัสใหม่) — ต้องได้ "ไม่มีอะไรเปลี่ยน"
```

🔴 **ถ้ารอบถูกปฏิเสธหรือเลิกกลางคัน (หลังทำขั้น 1 แล้ว) ต้องลบไฟล์ dump ของขั้น 1 ด้วย** —
ไฟล์มี PII ของผู้ใช้ทุกคน ไม่ใช่เฉพาะตอนสำเร็จ (ADR-0015 A7-D7) · ทำขั้น 1 ใหม่เมื่อเริ่มรอบใหม่

ขึ้น "plan-hash ไม่ตรง" ที่ขั้น 3 = มีอะไรเปลี่ยนระหว่างสองขั้น (บัญชีที่จะถอน · แอดมินคนอื่นถูกเพิ่ม/ถอน ·
หรือ provider ของแอดมินคนใดเปลี่ยน) → กลับไปขั้น 2 ใหม่ ห้ามเอา hash เก่ามาใช้

### ถ้าขึ้น "เขียน DB สำเร็จแล้วแต่เขียน audit 'committed' ไม่สำเร็จ"

**ห้ามรันซ้ำ** (รันซ้ำเป็น no-op ไม่เติมบรรทัด `committed`) และ **ห้ามเขียนบรรทัด `committed`
ลงไฟล์ `.jsonl` เอง** — audit ต้องเป็นสิ่งที่สคริปต์เขียนเท่านั้น

1. ยืนยันว่าแถวเปลี่ยนจริง — heredoc + read-only ตาม `scripts/seed/README.md` §7.3 ข้อ 6
   (ห้ามฝัง SQL ใน `sh -c '…'` · `-i` ไม่ใช่ `-it` · พิมพ์ `user_id` ไม่ใช่อีเมล):
   ```bash
   docker exec -i posternung-production-db sh -c \
     'PGPASSWORD="$POSTGRES_PASSWORD" psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -At -v ON_ERROR_STOP=1' <<'SQL'
   SET default_transaction_read_only = on;
   SELECT id, is_admin, updated_at FROM users WHERE is_admin OR id = '<user_id จากบรรทัด intent>';
   SQL
   ```
2. บันทึกเหตุการณ์ในไฟล์ของรอบนั้นใต้ `posternung-workspace/docs/status/lots/`
   (ทรงเดียวกับ `lot1-production.md` — ตั้งชื่อเช่น `inf-55-admin-production.md`): บรรทัด `intent`
   ล่าสุดของ `admin.jsonl` (`plan_hash` · `ran_at` · `subject_user_id`) + ผล query ข้อ 1 +
   ข้อความ error ที่ขึ้น · **`user_id` เท่านั้น ห้ามอีเมล**
3. เพิ่ม `known_gaps` ของ `INF-55` ใน `posternung-workspace/docs/screens.yaml` หนึ่งบรรทัดที่ชี้ไปไฟล์ข้อ 2
   — audit ไม่ครบคู่ = INF-55 ยังปิดเป็น `done` ไม่ได้
4. แก้สาเหตุที่เขียน audit ไม่ได้ (ดิสก์เต็ม · สิทธิ์ของ `/opt/posternung-ops/audit`) ก่อนรัน lane ใดอีก

## dev / sit

เหมือนขั้น 2–3 แต่ `--target dev|sit` · ไม่ต้อง TOTP/plan-hash/backup-ref ·
`--actor` ต้องเป็นแอดมิน (ไม่บังคับ google เท่านั้น) · `--commit` ยังต้องมี `--audit-log` ·
เงื่อนไขปฏิเสธของ ADR-0031 A2-D4 บังคับเหมือน production
