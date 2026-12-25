# `scripts/seed/` — วิธีรัน

> **คำตอบสั้นที่สุด: รัน*บนเครื่อง*ด้วย `./venv/bin/python` ไม่ใช่ในคอนเทนเนอร์
> และไม่ใช่ `python3` เปล่า ๆ**
>
> ```bash
> cd ~/Desktop/movieposter/posternung-backend
> docker compose up -d db                       # ต้องมี db ขึ้นก่อน
> ./venv/bin/python scripts/seed/make_manual_sheet.py
> ```

---

## 1. `python3` เปล่า ๆ ใช้ไม่ได้ — มี venv 2 ตัวในโปรเจกต์นี้ คนละหน้าที่

| venv | มีอะไร | ใช้กับสคริปต์ไหน |
|---|---|---|
| **`venv/` ที่ root ของ repo** | ทั้ง stack ของแอป (`sqlalchemy` · `asyncpg` · `alembic` · `pydantic`) | **ทุกตัวที่แตะ DB** — ทั้ง 6 ตัวในตาราง §4 ยกเว้น `ai_suggest.py` |
| `scripts/seed/.venv` | `anthropic` + `requests` เท่านั้น | **`ai_suggest.py` ตัวเดียว** (คุยกับ Claude API ไม่แตะ DB เลย) |

🔴 **`ModuleNotFoundError: No module named 'sqlalchemy'` = หยิบ venv ผิดตัว**
`scripts/seed/.venv` ถูกสร้างไว้ตอนทำ `ai_suggest.py` โดยเฉพาะ มันไม่มี `sqlalchemy`
และ **ไม่ควรมี** — สคริปต์ที่คุยกับ Claude API ไม่ควรลากทั้ง stack ของแอปมาด้วย
· `python3` ของระบบ (`/usr/local/bin/python3`) ก็ไม่มีเหมือนกัน

ทั้งสอง venv อยู่ใน `.gitignore` (`venv/` บรรทัด 17 · `.venv/` บรรทัด 18) — clone ใหม่
แล้วไม่มี ต้องสร้างเอง:

```bash
python3 -m venv venv && ./venv/bin/pip install -r requirements.txt
```

## 2. ทำไมต้องบนเครื่อง ไม่ใช่ `docker compose exec`

**ไม่ใช่เพราะ `:ro` — แต่เพราะ guard ของตัวสคริปต์เองปฏิเสธ (`--target dev` ซึ่งเป็น default)**

สคริปต์ที่เขียน DB ทุกตัวเรียก `assert_target_database(url, "dev")` ซึ่งบังคับว่า
host ต้องเป็นเครื่องนี้ (`localhost` · `127.0.0.1` · `::1` · ว่าง) แต่ `docker-compose.dev.yml`
ตั้ง `DATABASE_URL` ของคอนเทนเนอร์ให้ชี้ hostname **`db`** (ต้องเป็นแบบนั้นเพราะมันคุยกัน
ผ่าน docker network) → รันข้างในได้ผลนี้เสมอ:

```
precheck ไม่ผ่าน: --target dev แต่ DATABASE_URL ชี้ db/poster_db ซึ่งไม่ใช่เครื่องนี้
```

🔴 ‹แก้ 2026-09-27 · INF-51 (BL-167)› ข้อความข้างบนอ้าง **ป้าย `host/database`**
(`_url_label()`) ไม่ใช่ `host` ดิบเหมือนก่อนหน้านี้ — ถ้ารหัสผ่านใน `DATABASE_URL` มี
`/` `?` `#` โดยไม่ percent-encode ป้ายนี้จะกลายเป็น `<url ที่แยกส่วนไม่ได้>` แทน (ดู
§7.2/§7.3 ด้านล่าง) — **ไม่ใช่ error ของสคริปต์** เป็นการตั้งใจไม่พิมพ์เศษรหัสผ่านออกมา

**ดังนั้นคำถามเรื่อง "เขียน `manual-entry.csv` ออกมาที่ไหนตอน mount เป็น `:ro`"
ไม่เกิดขึ้นเลยสำหรับ `--target dev`** — เส้นทางคอนเทนเนอร์ตันตั้งแต่ก่อนถึงจุดเขียนไฟล์

🔴 **ข้อยกเว้น (2026-09-26 · INF-49) — `--target sit` ตั้งใจให้รันข้างในคอนเทนเนอร์
`posternung-sit-app` เท่านั้น** ทั้ง `make_manual_sheet.py --target sit` (อ่านอย่างเดียว)
และ `apply_suggestions.py --target sit` (เขียน) — `assert_target()`/`assert_target_database()`
บังคับให้ `DATABASE_URL` ตรงกับ `.env.sit` เป๊ะ ซึ่งชี้ hostname `db` (resolve ได้เฉพาะใน
docker network ของ SIT) จึงเป็นด่านเดียวกันที่ทำให้ **ต้อง** รันข้างในคอนเทนเนอร์ ไม่ใช่
ข้อยกเว้นของด่าน — ดู §"`make_manual_sheet.py --target sit`" ด้านล่างสำหรับขั้นตอนเต็ม
(รวมวิธีเอาไฟล์ออกมาเพราะ `scripts/` mount แบบ `:ro`)

### 🔴 ห้ามถอด `:ro` ออกจาก `./scripts:/app/scripts:ro`

mount นั้น**ไม่ได้มีไว้ให้เขียนกลับ** — มันมีไว้ให้ `apply_suggestions.py --target sit`
และ `make_manual_sheet.py --target sit` (INF-49) ซึ่งเป็นสองโหมดที่ยอมให้ host ไม่ใช่
เครื่องนี้ (เทียบกับ `.env.sit` แทน) · โฟลเดอร์นี้มี CSV ที่มีราคา · `seller_sku` ·
`tiktok_product_id` และ object key ของ R2 ครบทุกใบ การให้คอนเทนเนอร์เขียนกลับได้
ไม่ได้แลกอะไรกลับมาเลยในเมื่อไม่มีสคริปต์ตัวไหนต้องการ — ทั้งสองตัวเขียนออก `/tmp`
แล้ว `docker cp` ออกมาแทน (ดูขั้นตอนของ `make_manual_sheet.py` ด้านล่าง)

## 3. dev DB ต่อจากเครื่องได้จริง — ยืนยันแล้ว

- `.env` ตั้ง `DATABASE_URL` ชี้ `localhost:5432/poster_nung_db`
- `docker-compose.yml` service `db` publish port ออกมาแล้ว
  (`docker ps` → `posternung-backend-db-1  0.0.0.0:5432->5432/tcp`)
- ผลรันจริง: `make_manual_sheet.py` → `อ่านจาก localhost/poster_nung_db — 117 ใบ`

ถ้าต่อไม่ได้ ให้ไล่ตามลำดับนี้ก่อนไปแก้โค้ด:

```bash
docker compose up -d db                        # db ขึ้นหรือยัง
docker ps --format '{{.Names}}\t{{.Ports}}'    # port 5432 publish ออกมาไหม
```

⚠️ `posternung-sit-db` **ไม่** publish port ออกมา (เห็นเป็น `5432/tcp` เฉย ๆ) — ตั้งใจ
· รายละเอียด gotcha ระดับ Docker อยู่ในสกิล `docker-environments` ไม่เขียนซ้ำที่นี่

## 4. สคริปต์ทั้งหมดในโฟลเดอร์นี้

| สคริปต์ | ทำอะไร | แตะ DB | รันด้วย |
|---|---|---|---|
| `make_triage_sheet.py` | ใบงานให้คนตัดสิน `is_poster`/`needs_review` | ไม่ | `./venv/bin/python` |
| `seed_posters.py` | **INSERT** แถวตั้งต้น (`on_conflict_do_nothing`) | ✅ เขียน | `./venv/bin/python` |
| `ai_suggest.py` | ให้ Claude อ่านรูป → `ai-suggestions.csv` | ❌ **ไม่แตะ DB เลย** | `scripts/seed/.venv/bin/python` |
| `make_review_sheet.py` | ใบงานให้คนเซ็นรับผลของ AI | ไม่ | `./venv/bin/python` |
| `apply_suggestions.py` | **UPDATE** `release_date_text` (ADR-0010) | ✅ เขียน | `./venv/bin/python` |
| `make_manual_sheet.py` | ใบงานให้คนกรอกเอง (อ่าน DB) — `--target dev\|sit` (INF-49) | อ่านอย่างเดียว | `./venv/bin/python` (`sit` → `docker exec posternung-sit-app`) |
| `manual_entry.py` | **UPDATE** 7 ฟิลด์ + `size_format` + `published_at` (ADR-0015) | ✅ เขียน | `./venv/bin/python` |
| `make_reference_sheet.py` | ใบงานให้คนแปะลิงก์แหล่งอ้างอิง (อ่าน DB) | อ่านอย่างเดียว | `./venv/bin/python` |
| `reference_entry.py` | **UPDATE** `reference_url`/`reference_note` + `verification_status` ที่ derive เอง (ADR-0014 Amendment 3) | ✅ เขียน | `./venv/bin/python` |
| `make_correction_sheet.py` | ใบงานให้คนตรวจซ้ำแล้วแก้ค่าที่ผิด (อ่าน DB) — `--target dev\|sit` (INF-50) | อ่านอย่างเดียว | `./venv/bin/python` (`sit` → `docker exec posternung-sit-app`) |
| `correction_entry.py` | **ทับ** `condition_grade`/`is_unique` พร้อมเหตุผลต่อค่า (ADR-0010 Amendment 2026-08-09) — `--counts <path>` บังคับเมื่อมีแถว SIGN (INF-50) | ✅ เขียน | `./venv/bin/python` |
| `make_split_sheet.py` | ใบงานให้คนกรอกเกรด/ราคา/เหตุผลของชิ้นที่จะแตกออกจากแถวพ่อ (อ่าน DB) — `--target dev\|sit` · `--counts` บังคับ ไม่มี default (INF-52) | อ่านอย่างเดียว | `./venv/bin/python` (`sit` → `docker exec posternung-sit-app`) |
| `split_entry.py` | **INSERT** แถวลูกใหม่ + แถว `poster_splits` คู่กัน (ADR-0024 · INF-22) — `--target production` เปิดแล้ว · `--counts` บังคับเมื่อมีแถวที่กรอก (INF-52 A8) | ✅ เขียน | `./venv/bin/python` |
| `create_entry.py` | **INSERT** แถว `posters` อิสระ ไม่มีพ่อ (เส้นที่ 9 · ADR-0015 A8 · INF-52) — ไม่มีตัวสร้างใบงาน | ✅ เขียน | `./venv/bin/python` |
| `sold_entry.py` | เรียก `poster_service.mark_sold()` — **UPDATE** `status`→`sold` + `sold_at` (ADR-0025 · INF-24, **ไม่เขียน ORM ตรง**) | ✅ เขียน | `./venv/bin/python` |
| `photo_upload.py` | ขั้น 1 ของเส้นที่ 8: ล้าง EXIF + อัปขึ้น R2 + GET กลับตรวจ + เขียนใบรายการ — **ไม่ต่อ DB** (ADR-0015 A10 · INF-59) | ไม่เขียน DB | `./venv/bin/python` (บน Mac) |
| `photo_entry.py` | ขั้น 2 ของเส้นที่ 8: **DELETE+INSERT** `poster_images` ตามใบรายการ ใต้ล็อก — ไม่เขียน `posters` ไม่ลบ object (ADR-0015 A10 · INF-59) | ✅ เขียน | `./venv/bin/python` |
| `poster_ops.py` | **ไม่ทำอะไรเอง** — เรียกสคริปต์ข้างบนตามชื่อ lane (INF-26 · ดูหัวข้อถัดไป) | ผ่านตัวที่มันเรียก | `./venv/bin/python` |

**cwd ไหนก็ได้** — ทุกตัวอ้าง path จากตำแหน่งไฟล์ตัวเอง (`Path(__file__)`) และอ่าน `.env`
จาก root ของ repo เสมอ · ตัวอย่างในเอกสารใช้ root เพื่อให้ path สั้น

🔴 **เส้นธุรกรรม (order/payment) ไม่อยู่ในโฟลเดอร์นี้** — อยู่ที่ `scripts/orders/`
(`order_ops.py` — INF-41) เพราะไม่เขียน `posters` เลยสักคอลัมน์โดยตรง ดูเหตุผลเต็มที่
`scripts/orders/README.md`

### 🔴 ขั้นนำเข้าครั้งแรกไม่มีสคริปต์เหลืออยู่แล้ว ‹ลบ 2026-08-16 · คำสั่งเจ้าของ›

**`prepare_seed.py` และ `migrate_to_r2.py` ถูกลบออกจากโฟลเดอร์นี้** — ทั้งคู่เป็นสคริปต์
ของการนำเข้า **ครั้งเดียว** จาก TikTok export และ **รันไม่ได้มาก่อนหน้านี้แล้ว** เพราะ
input ต้นทาง (`posters-seed.csv` · `images-manifest.csv`) ไม่มีในเครื่องและติด `.gitignore`
· การถอด `prepare_seed.py` ผ่าน **ADR-0019 A-D3** เพราะ D9 เคยระบุชื่อมันเป็นเจ้าของ
ประตูนำเข้า (ซึ่งวัดแล้วว่ามันไม่เคยบังคับ — ด่านจริงคือ `assert_no_zero_quantity_rows()`
ใน `seed_posters.py`)

**สิ่งที่หายไปพร้อมมันคือคำอธิบายว่าข้อมูลตั้งต้นเกิดขึ้นมายังไง** — ที่ยังเหลือและใช้ได้:

| ไฟล์ที่ยังอยู่ | ใครอ่าน |
|---|---|
| `posters-seed-v2.csv` · `images-manifest-v2.csv` · `review-needed.csv` | `seed_posters.py` · `make_triage_sheet.py` |
| `migration-result.csv` (ผลอัปโหลดรายไฟล์: `object_key` · `sha256` · `bytes` · `width` · `height`) | `seed_posters.py` |

🔴 **ทั้งหมดเป็นฉบับสุดท้าย สร้างใหม่ไม่ได้** — ลบไฟล์เหล่านี้เมื่อไหร่ = ไม่มีทางกู้
· `NOT_A_POSTER_REASON` ที่ `make_triage_sheet.py` ใช้ย้ายไปอยู่ `_shared.py` แล้ว และ
**ห้ามแก้ข้อความ** เพราะต้องแมตช์กับค่าที่อยู่ใน `review-needed.csv`
· **รูปชุดใหม่ของ BL-40 ต้องมีเครื่องมือใหม่อยู่แล้ว** (ต้นทางเป็นโฟลเดอร์ในเครื่อง
ไม่ใช่ URL ปลายทาง) — ไม่ได้เสียอะไรไปจากการลบสองไฟล์นี้

### `poster_ops.py` — ประตูเดียวสำหรับคนที่จำชื่อไฟล์ไม่ไหว (INF-26)

```bash
./venv/bin/python scripts/seed/poster_ops.py --help          # เห็นครบทั้ง 7 เส้นในจอเดียว
./venv/bin/python scripts/seed/poster_ops.py manual sheet    # = make_manual_sheet.py
./venv/bin/python scripts/seed/poster_ops.py manual apply --commit --target sit
```

`<lane> <action>` โดย lane = `seed` · `suggest` · `manual` · `reference` · `correction`
· `split` · `sold` · `photo` (เรียงตามหมายเลขเส้นใน §5) และ action = `sheet` (สร้างใบงาน)
หรือ `apply` (เขียน DB) · **เส้นที่ 7 มีแค่ `apply`** — ไม่มีใบงาน CSV (ADR-0025 OD-3) ·
เส้นที่ 8 `sheet` = `photo_upload.py` (อัปรูป + เขียนใบรายการ บน Mac) ส่วน `apply` = `photo_entry.py` (เขียนแถว)

🔴 **คำสั่งเดิมทุกตัวยังใช้ได้เหมือนเดิม ไม่ถูก deprecate และจะไม่ถูกถอด** — ตัวอย่าง
ที่เหลือทั้งหน้านี้จึงยังเขียนด้วยชื่อไฟล์ตรง ๆ ต่อไป · `poster_ops.py` เป็น**หน้ากาก
คำสั่ง**ที่เรียก `subprocess` ไปหาสคริปต์ตัวเดิม ไม่ได้ห่อ ไม่ได้แก้ ไม่ได้เพิ่มกฎ
อะไรทั้งสิ้น (ADR-0015 **D1** ห้ามยุบเส้นเข้าด้วยกัน — ใบนี้ไม่ได้ยุบ)
· argument ทุกตัวหลัง `<action>` ถูกส่งต่อทั้งก้อนโดยไม่ตีความ ⇒
`poster_ops.py <lane> <action> --help` แสดง help **ของสคริปต์นั้นเอง**

**ตัวเดียวที่เรียกผ่านประตูนี้ไม่ได้โดยตั้งใจ:** `ai_suggest.py` — รันด้วย **venv คนละตัว**
(§1) ถ้าเรียกจากที่นี่จะได้ interpreter ผิดตัวแบบเงียบ ๆ · `--help` บอกเหตุผลไว้ด้วย

## 5. เก้าเส้นทางของข้อมูลโปสเตอร์ — คนละแหล่ง คนละกฎ (ADR-0015 D1 · ADR-0024 D2 · ADR-0025 · ADR-0026)

**แบ่งเส้นด้วย *แหล่งของค่า* ไม่ใช่ *ใครเป็นคนกรอก*** — เส้นที่ 3 กับเส้นที่ 4 เป็นคน
คนเดียวกันและดูรูปชุดเดียวกัน แต่ค่ามาจากคนละที่ (จับใบจริง ↔ เปิดเว็บอ้างอิง)
จึงยังเป็นคนละเส้น · เหตุผลเต็ม: ADR-0015 D1 (Amendment 2026-08-08) + ADR-0014 D28

🔴 **เส้นที่ 1–4 เติมช่องที่ยังว่าง · เส้นที่ 5 ทับค่าที่ลูกค้าเห็นไปแล้ว · เส้นที่ 6
INSERT แถวใหม่ · เส้นที่ 7 ไม่เขียน ORM ตรงเองเลยสักบรรทัด** — นั่นคือเส้นแบ่งที่
สำคัญที่สุดในหน้านี้ และเป็นเหตุผลที่เส้นที่ 5 มีกติกาที่เส้นอื่นไม่มี (ADR-0015 D1
Amendment 2026-08-09 · ADR-0010 A-D2) ส่วนเส้นที่ 6 เป็นเส้นแรกที่สร้างแถว `posters`
ใหม่นอกจาก `seed_posters.py` (ADR-0024) และเส้นที่ 7 เป็นเส้นแรก (และเส้นเดียว)
ที่เรียก `app/services/poster_service.mark_sold()` แทนที่จะเขียน `posters` ตรง
(ADR-0025 D1 — `status` เป็นแกนที่ service คุมแต่ผู้เดียว)

### เส้นที่ 1 — ข้อมูลตั้งต้นจาก TikTok export

```bash
./venv/bin/python scripts/seed/make_triage_sheet.py    # → กรอก is_poster/needs_review เอง
./venv/bin/python scripts/seed/seed_posters.py                       # dry-run
./venv/bin/python scripts/seed/seed_posters.py --commit --status available
```

‹2026-08-16› **ขั้นแรกของเส้นนี้ (`prepare_seed.py`) ไม่มีแล้ว** — ดู §4 · CSV ที่มันเคย
สร้างยังอยู่ครบและสองคำสั่งข้างบนอ่านมันได้ตามปกติ

### เส้นที่ 2 — AI เสนอ คนเซ็นรับ (ADR-0010 · `release_date_text` ฟิลด์เดียว)

```bash
scripts/seed/.venv/bin/python scripts/seed/ai_suggest.py --limit 5   # ← venv คนละตัว
./venv/bin/python scripts/seed/make_review_sheet.py    # → กรอก approved/corrected_text เอง
./venv/bin/python scripts/seed/apply_suggestions.py                  # dry-run
./venv/bin/python scripts/seed/apply_suggestions.py --commit \
    --reviewed-by <ชื่อคุณ> \
    --reviewed-at <เวลาที่คุณตัดสิน ISO-8601 พร้อม timezone>
```

🔴 **ค่าในวงเล็บมุมเป็น placeholder ที่ก๊อปแล้วรันไม่ผ่านโดยตั้งใจ** — ดูเหตุผลที่
§เส้นที่ 4 · `apply_suggestions.py` ปฏิเสธ `--reviewed-at` ที่อยู่ในอนาคตตั้งแต่ก่อน
แตะ database เหมือนกันทั้งหกเส้นที่รับ `--reviewed-at`

`ai_suggest.py` ต้องมี `ANTHROPIC_API_KEY` + `MEDIA_BASE_URL` (ดู `.env.ai` — **ไม่อยู่ใน git**)

### เส้นที่ 3 — คนกรอกเอง (ADR-0015 · INF-11)

```bash
./venv/bin/python scripts/seed/make_manual_sheet.py    # → เปิดรูปดูแล้วกรอกเอง
./venv/bin/python scripts/seed/manual_entry.py                       # dry-run
./venv/bin/python scripts/seed/manual_entry.py --commit \
    --reviewed-by <ชื่อคุณ> \
    --reviewed-at <เวลาที่คุณตัดสิน ISO-8601 พร้อม timezone>
```

🔴 **ค่าในวงเล็บมุมเป็น placeholder ที่ก๊อปแล้วรันไม่ผ่านโดยตั้งใจ** — เส้นนี้แพงที่สุด
ในหกเส้นเพราะ `--reviewed-at` ถูกใช้เป็น `published_at` ของแถวที่ `publish=Y` ด้วย
ค่าที่ผิดตรงนั้นคือบันทึกผิดว่า *ใครสั่งเอาของขึ้นขายเมื่อไหร่* · `manual_entry.py`
ปฏิเสธค่าที่อยู่ในอนาคตตั้งแต่ก่อนแตะ database

🔴 **เฟส 1 กรอกเกรดอย่างเดียว `publish=N` ทั้งหมด** — ห้ามใช้ `publish=Y` จนกว่า
**SCR-11 Condition Guide** และแถบแสดงตำแหน่งบนสเกลจะเสร็จ (ADR-0003 §ข้อบังคับด้าน UI:
`fine > very_good` สวนสัญชาตญาณ → dispute ที่คืนเงินอัตโนมัติไม่ได้ตาม ADR-0002)

#### `--target sit` — ใช้ได้จริงแล้ว (ใช้ครั้งแรก 2026-08-07)

`manual_entry.py` · `reference_entry.py` · `correction_entry.py` รับ `--target dev|sit`
(default `dev`) ·
🔴 **`production` เปิดแล้วเฉพาะ `manual_entry.py` และ `correction_entry.py` ตาม
ADR-0015 Amendment 3 (ดู §7) — `reference_entry.py` ยังไม่เปิด** ‹แก้ 2026-09-27 ·
INF-50 — เดิมย่อหน้านี้เขียนว่า "production ไม่มีให้เลือกและห้ามเพิ่มโดยไม่แก้
ADR-0015 D8" ทั้งสามตัว ซึ่งค้างมาตั้งแต่ก่อน `INF-44` (2026-09-21) เปิด production
ให้สองในสามเส้นนี้แล้ว — ขัดกับ §7 ข้างล่างตรง ๆ› ·
`reference_entry.py` **import `assert_target()` ตัวเดียวกัน ไม่ก๊อป** — guard สองชั้น
จะได้ไม่ drift · `--target sit` ต้อง:

- **รันข้างในคอนเทนเนอร์ sit** — `.env.sit` ชี้ hostname `db` ซึ่ง resolve ได้เฉพาะใน
  docker network และ SIT DB ไม่ publish port ออกมาที่ host (นี่คือเหตุผลที่ mount
  `./scripts:/app/scripts:ro` มีอยู่)
- `DATABASE_URL` **ตรงกับ `.env.sit` เป๊ะ** · ไม่มีไฟล์ = **ไม่ให้รัน** ไม่ใช่เดาจาก
  ชื่อ database (เข้มกว่า `apply_suggestions.py --target sit` หนึ่งชั้น)

```bash
docker compose -p posternung-sit \
  -f docker-compose.yml -f docker-compose.sit.yml --env-file .env.sit \
  exec app python scripts/seed/manual_entry.py --target sit      # dry-run
```

🔴 **`-p posternung-sit` ห้ามลืม** — ไม่ใส่แล้ว compose จะใช้ project เดียวกับ dev
(ชื่อมาจากโฟลเดอร์) แล้วไป recreate/แย่ง `posternung-backend-db-1` ซึ่งคือ **dev db**
· รายละเอียดอยู่ในสกิล `docker-environments` §"ทำไมต้อง `-p`"

`docker-compose.sit.yml` mount `./.env.sit:/app/.env.sit:ro` ให้ด้วย เพราะ guard เทียบกับ
**ไฟล์** ไม่ใช่ env var — image COPY แค่ `app/` `alembic/` `alembic.ini` ไฟล์ env จึงไม่มี
อยู่ข้างใน · ไม่ได้เพิ่มความเสี่ยงใหม่ (ค่าทุกตัวอยู่ใน env ของคอนเทนเนอร์อยู่แล้วผ่าน
`env_file:`) และ **production/uat ไม่ inherit** (ตรวจแล้วด้วยคำสั่งในสกิล `docker-environments`)

#### `make_manual_sheet.py --target sit` — สร้างใบงานจาก DB ของ SIT (INF-49)

ตัวสร้างใบงาน (อ่านอย่างเดียว) รับ `--target dev|sit` ผ่านด่านเดียวกับ `manual_entry.py`
ข้างบนทุกประการ แต่**ไม่เปิด `production`** — เหตุผลเต็มอยู่ที่ `INF-49` AC-7(ค) และ
ADR-0015 A3-D1 ข้อ 3 (ไม่ก๊อปมาซ้ำที่นี่)

`scripts/` mount แบบ `:ro` ในคอนเทนเนอร์ sit ⇒ `--out` ต้องชี้ `/tmp` แล้ว `docker cp`
ออกมาเอง (คนละขั้นจาก `manual_entry.py --target sit` ข้างบนซึ่งไม่เขียนไฟล์เลย):

```bash
docker exec posternung-sit-app python scripts/seed/make_manual_sheet.py \
  --target sit --all --out /tmp/manual-entry-v3.csv

test ! -e scripts/seed/manual-entry-v3.csv   # ยืนยันบน host ก่อนเสมอ — docker cp เขียนทับปลายทางโดยไม่เตือน

docker cp posternung-sit-app:/tmp/manual-entry-v3.csv scripts/seed/manual-entry-v3.csv
docker exec posternung-sit-app rm /tmp/manual-entry-v3.csv   # เก็บกวาดไฟล์ชั่วคราวในคอนเทนเนอร์
```

🔴 **`--out` ที่ชี้ใต้ `/app/scripts` ถูกปฏิเสธก่อนแตะ DB เลย** (ตรวจว่าโฟลเดอร์ปลายทาง
เขียนได้ก่อนเสมอ) — ไม่ใช่ไปพังตอนเปิดไฟล์เขียนหลังอ่าน DB มาแล้วทั้งก้อน · รันจากนอก
คอนเทนเนอร์ (เช่นจาก Mac ตรง ๆ ที่ `.env.sit` ชี้ hostname `db` ซึ่ง resolve ไม่ได้)
ได้ error พร้อมคำสั่ง `docker exec` ที่ถูกต้องเสมอ ไม่ใช่ traceback ดิบ

✅ **SIT พร้อมรับแล้ว — ยืนยันด้วย query จริง 2026-08-07** (`BACKLOG.md` **BL-75** และ
**BL-83** ปิดแล้วทั้งคู่) · SIT มีคอลัมน์ครบ มี CHECK ของ ADR-0013 D3 และ app ที่รันอยู่
มี `published_only()` แล้ว · `--target sit --commit` ถูกใช้จริงครั้งแรกวันนั้น
‹ข้อความเดิมตรงนี้เขียนว่า "SIT ยังรับไม่ได้จริงวันนี้ — ตามหลัง migration 2 ตัว"
ซึ่ง **ตกยุคและทำให้เข้าใจผิดว่าเส้นทางนี้ยังใช้ไม่ได้"** แก้ 2026-08-08›

🔴 **`publish=Y` ของเส้นที่ 3 ต้องมีลายเซ็นมาก่อนเสมอ — สามจังหวะ ไม่ใช่สอง
(ADR-0027 D8)** · กรอกเกรดกับ `publish=Y` ในแถวเดียวกันแล้วของขึ้นร้านเลยแบบเดิม
**ใช้ไม่ได้อีกต่อไป** ต้องผ่านเส้นที่ 5 มาเซ็นก่อนเสมอ → **ไดอะแกรมและรายละเอียดอยู่ที่
§เส้นที่ 5 (*"ทับค่าที่ผิด · เซ็นรับว่าตรวจแล้ว · ถอนของออกจากชั้น"*) ที่เดียว**
(ADR-0027 §ต้องทำตามมา ข้อ 7 ระบุบ้านของบล็อกนี้ไว้ที่นั่น — ที่นี่ชี้ไป ไม่ก๊อป)

**กติกาที่ `publish=Y` ต้องผ่านทั้งหมดวันนี้มีนิยามเดียวคือ
`poster_service.publish_blockers()`** (`PublishReadiness` — ADR-0027 D3/D5)
🔴 **อ่านเงื่อนไขจากฟังก์ชันนั้นเสมอ ห้ามอ่านจากที่นี่** — `README` นี้ห้ามเป็นแหล่ง
ความจริงที่สองของกฎ และการไล่รายการไว้ที่นี่คือวิธีที่มันกลายเป็นแหล่งที่สองโดยไม่มีใคร
สังเกต (ประโยคเดิมตรงนี้เคยเขียนว่า *"ผ่านได้ถ้ามีเกรดและมีรูป"* แล้วค้างเป็นเท็จอยู่
ตั้งแต่ INF-28 merge จนถูกจับได้ที่ `code-critic` รอบ 2 ของ INF-29)

สิ่งเดียวที่ต้องรู้ก่อนกด `publish=Y` คือ **มันเข้มขึ้นกว่าเดิมมากหลัง INF-27/28/29**
และ **ทุกฟิลด์ที่ยังไม่รู้ค่า (`None`) = ไม่ผ่านเสมอ** (fail-closed · ADR-0027 D5)
— `None` ไม่เคยแปลว่า "ไม่เกี่ยวกับใบนี้" · dry-run ของเส้นที่ 3 พิมพ์เหตุผลที่ถูกบล็อก
เป็นรายใบให้อยู่แล้ว **ใช้ผลรันจริงเป็นคำตอบ ไม่ใช่รายการในเอกสาร**

⚠️ **นโยบาย SCR-11 ยังเป็นเงื่อนไขของ `publish=Y` อยู่ และ `publish_blockers()` ไม่ได้
บังคับให้** — ย่อหน้า *"เฟส 1 กรอกเกรดอย่างเดียว `publish=N` ทั้งหมด"* ข้างบนยังยืน
· ADR-0016 **D8** นิยามว่า *"SCR-11 เสร็จ"* = `AC-1 + AC-2 + AC-3a + AC-4` ครบ
(**AC-3b รูป ไม่นับ**) — D8 **ไม่ได้**ตัดสินว่า SCR-11 เลิกเป็นเงื่อนไข
🔴 และ **D8 ข้อจำกัดข้อ 1 เขียนเองว่าไม่มีด่านในโค้ดเลย มีแต่ข้อความในเอกสาร**
⇒ **ย่อหน้าข้างบนนั้นคือด่านเดียวที่มีจริง** การกด publish เร็วเกินไปเป็นไปได้ทางเทคนิค
เสมอ · ดู `screens.yaml` SCR-11 · INF-11 `known_gaps` · **BL-75** (บน SIT ยังไม่มีด่าน
เปิดขายเลย — D8 ข้อจำกัดข้อ 2 · ยังเปิดอยู่)

### เส้นที่ 4 — คนเปิดเว็บอ้างอิงแล้วแปะลิงก์ (ADR-0014 Amendment 3 · INF-13)

```bash
./venv/bin/python scripts/seed/make_reference_sheet.py   # → เปิดเว็บหาแล้วกรอกเอง
./venv/bin/python scripts/seed/reference_entry.py                    # dry-run
./venv/bin/python scripts/seed/reference_entry.py --commit \
    --reviewed-by <ชื่อคุณ> \
    --reviewed-at <เวลาที่คุณตัดสิน ISO-8601 พร้อม timezone>
```

🔴 **ค่าในวงเล็บมุมเป็น placeholder ที่ก๊อปแล้วรันไม่ผ่านโดยตั้งใจ** — บล็อกนี้เคยเขียน
`--reviewed-at` เป็นเวลาจริง แล้วถูกก๊อปมาทั้งบรรทัดเมื่อ 2026-08-08 จน `reviewed_at`
ของ **232 แถวลงเป็นเวลาในอนาคต 3.5 ชั่วโมง** · ตอนนี้ `reference_entry.py` ปฏิเสธ
`--reviewed-at` ที่อยู่ในอนาคตตั้งแต่ก่อนแตะ database และบอกว่าล้ำหน้าไปเท่าไหร่
(ดูข้อ `--reviewed-at` ใน §6)

ใบงาน `reference-entry.csv` มี **2 ช่องที่คนกรอก** — กรอกได้ **ช่องเดียวต่อแถว**:

| กรอกอะไร | ผล |
|---|---|
| `reference_url` (URL ล้วน ๆ) | `verification_status = REFERENCE_FOUND` |
| `reference_note` (เหตุผลตอนหาไม่เจอ) | `verification_status = NO_REFERENCE_FOUND` |
| ไม่กรอกอะไรเลย | คงเป็น `NULL` (= ยังไม่มีใครเปิดหา) |
| **กรอกทั้งคู่** | 🔴 **ปฏิเสธทั้งไฟล์** — ข้อมูลขัดกันเอง (ADR-0014 D29) |

- 🔴 **ไม่มีคอลัมน์ `verification_status` ให้กรอก** — สคริปต์ derive เอง (ADR-0014 D22)
- คอลัมน์ `previous_note` เป็น **ช่องช่วยจำของคน** ยกมาจาก `note` ของ `manual-entry.csv`
  — `reference_entry.py` **ไม่อ่านมันเลย** (ADR-0014 D28 · มีเทสล็อก)
- เขียนเฉพาะใบที่ **ทั้งสามคอลัมน์เป็น `NULL` ครบ** · ไม่มีโหมดเขียนทับ (D29)
- ⚠️ **`reference_url` ซ้ำข้ามแถวเป็นเรื่องปกติ ไม่ใช่บั๊ก** — ขึ้นเป็น warning แล้วเดินต่อ
  · เหตุผล (ใบไทยใช้อาร์ตเวิร์กชุดเดียวกับฉบับต่างประเทศ) อยู่ที่ **ADR-0014 D30**
  และ docstring ของสคริปต์ · 🔴 **ห้ามใครเปลี่ยนเป็นด่านปฏิเสธ**
- 🔴 **สคริปต์นี้ไม่ต่อเน็ต** — ไม่ยิง HTTP ไปเช็คว่าลิงก์มีชีวิต และไม่ normalize URL
- audit ลง `poster_attribute_reviews` **2 แถวต่อใบที่เขียนจริง** (ช่องที่คนกรอก +
  `verification_status` ที่ derive ได้) · `value_before` เป็น `NULL` เสมอ (ADR-0014 D31)

### เส้นที่ 5 — ทับค่าที่ผิด · เซ็นรับว่าตรวจแล้ว · ถอนของออกจากชั้น
(ADR-0010 Amendment 2026-08-09 · INF-21 — ADR-0027 · INF-29)

```bash
./venv/bin/python scripts/seed/make_correction_sheet.py  # → หยิบใบจริงมาตรวจซ้ำแล้วกรอกเอง
./venv/bin/python scripts/seed/correction_entry.py                   # dry-run
./venv/bin/python scripts/seed/correction_entry.py --commit \
    --reviewed-by <ชื่อคุณ> \
    --reviewed-at <เวลาที่คุณตัดสิน ISO-8601 พร้อม timezone> \
    --counts <path ไปยังใบงาน manual ที่มี count_actual — บังคับเฉพาะเมื่อไฟล์มีแถว SIGN>
```

🔴 **ค่าในวงเล็บมุมเป็น placeholder ที่ก๊อปแล้วรันไม่ผ่านโดยตั้งใจ** — เหมือนอีกหกเส้น

#### `make_correction_sheet.py --target sit` — สร้างใบงานจาก DB ของ SIT (INF-50)

ตัวสร้างใบงาน (อ่านอย่างเดียว) รับ `--target dev|sit` ผ่านด่านเดียวกับ `manual_entry.py`
ทุกประการ — ทรงเดียวกับ `make_manual_sheet.py --target sit` (INF-49) ข้างบนเป๊ะ
(รายละเอียดเต็ม ไม่ก๊อปมาซ้ำที่นี่) แต่**ไม่เปิด `production`** เช่นกัน:

```bash
docker exec posternung-sit-app python scripts/seed/make_correction_sheet.py \
  --target sit --all --out /tmp/correction-entry-v3.csv

test ! -e scripts/seed/correction-entry-v3.csv   # ยืนยันบน host ก่อนเสมอ

docker cp posternung-sit-app:/tmp/correction-entry-v3.csv scripts/seed/correction-entry-v3.csv
docker exec posternung-sit-app rm /tmp/correction-entry-v3.csv
```

🔴 **`--all` ของเส้นนี้มีความหมายต่างจาก `make_manual_sheet.py`** — ปริยาย (ไม่ใส่
`--all`) ของเส้นนี้กรองเอาเฉพาะ **ใบที่มีเกรดอยู่แล้ว** เพราะเส้นนี้ *แก้* ไม่ใช่ *เติม*
(ดู §เส้นที่ 5 ด้านบน) ใบที่ยังไม่มีเกรดถูก `correction_entry.py` ข้ามพร้อมรายงานเสมอ

#### `--counts <path>` — แหล่ง `count_actual` ของด่านก่อนเซ็น (INF-50)

ใบงาน `--file` (correction) กับใบงาน `--counts` (manual — ถือ `count_actual`) เป็น
**คนละไฟล์กัน**: `--file` มาจาก `make_correction_sheet.py` ส่วน `--counts` มาจาก
`make_manual_sheet.py --target <target เดียวกัน> --all` — ทั้งคู่ต้องสร้างจาก DB ของ
**target เดียวกัน** ไม่งั้นด่าน provenance (AC-4) จะปฏิเสธทั้งไฟล์เมื่อ `poster_uuid`
ในไฟล์ counts ไม่ตรง DB · บังคับเฉพาะตอนใบงาน correction มีแถวสั่ง `SIGN` เท่านั้น
(ไม่มีแถว SIGN ห้ามระบุ `--counts` เลย — ให้มาเฉย ๆ ก็ถูกปฏิเสธ)

🔴 **เส้นเดียวที่ *ทับ* ค่าที่มีอยู่แล้ว** — อีกหกเส้นทับไม่ได้เลย: เส้นที่ 2–4 เขียนได้
เฉพาะช่องที่ยังว่าง · เส้นที่ 1 กับ 6 **สร้างแถวใหม่** จึงไม่มีค่าเดิมให้ทับตั้งแต่ต้น ·
เส้นที่ 7 เปลี่ยน `status` จาก `available` (ค่าที่กำหนดไว้ล่วงหน้าเสมอ ไม่ใช่ค่าที่คน
กรอกไว้ก่อน) และเขียน `sold_at` ซึ่งเริ่มเป็น `NULL` เสมอ จึงเป็นการเติม ไม่ใช่ทับ
ค่าที่เส้นนี้ทับคือค่าที่ลูกค้าอ่านไปแล้วก่อนตัดสินใจซื้อ (หรือกระทบว่าใบนี้อยู่บนร้าน
ไหม) บนระบบที่ ADR-0002 ยืนยันว่า **คืนเงินอัตโนมัติไม่ได้** · กติกาทั้งหมดข้างล่าง
มาจากข้อนั้นข้อเดียว

ใบงาน `correction-entry.csv` มี **10 ช่องที่คนกรอก** (5 ฟิลด์ × ค่า+เหตุผล) — ค่ากับ
เหตุผลต้องมาคู่กันเสมอ · สามฟิลด์แรก (`condition_grade` · `is_unique` · `price`) เป็นคอลัมน์
**ค่า** สองฟิลด์หลังเป็นคอลัมน์ **คำสั่ง** (ADR-0027 — คนละความหมาย) ·
`price` เพิ่มเป็นฟิลด์ที่ 5 โดย **ADR-0015 Amendment 9 (INF-60)**:

| คอลัมน์ | โหมด | กรอกอะไร | ผล |
|---|---|---|---|
| `condition_grade` | ค่า | เกรดใหม่ + เหตุผล | ทับเกรดเดิม + audit 1 แถว |
| `is_unique` | ค่า | **`Y` เท่านั้น** + เหตุผล | ทับค่าเดิม + audit 1 แถว |
| `is_unique` | ค่า | **`N`** | 🔴 ปฏิเสธทั้งไฟล์ทุกกรณี — อ่านออกแต่เขียนไม่ได้ (เหมือนเดิม) |
| `price` | ค่า | **จำนวนเต็มบาท** (`1490`) + เหตุผล | ทับราคาเดิม + audit 1 แถว (`field='price'`) · **ไม่ล้างลายเซ็น/สถานะเปิดขาย** (A9-D2) |
| `price` | ค่า | ทศนิยม · `0` · ติดลบ · `1,490` · `฿` · เลขไทย · ขึ้นต้นด้วย `0` | 🔴 ปฏิเสธทั้งไฟล์ (A9-D3 · `BR-L3`) |
| `price` | ค่า | ต่างจากราคาเดิมเกิน **5 เท่า** หรือต่ำกว่า **หนึ่งในห้า** | 🔴 ปฏิเสธทั้งไฟล์ — **ไม่มี flag ข้าม** (A9-D4 · กันพิมพ์เลขผิดหลัก) |
| `price` | ค่า | ค่าเท่าราคาเดิม (`890` กับ `890.00`) | ข้าม ไม่มีแถว audit (`SKIP_SAME` — A9-D3) |
| `verified_at` | คำสั่ง | **`SIGN`** + เหตุผล | เซ็นรับว่าตรวจครบทุกมิติแล้ว — `verified_at := --reviewed-at` |
| `verified_at` | คำสั่ง | `KEEP` | ไม่ทำอะไร — เหมือนเว้นว่างช่องนี้ทั้งคู่ (เหตุผลติดมาด้วยก็ได้ ไม่ error) |
| `verified_at` | คำสั่ง | `UNSIGN` | 🔴 อ่านออกแต่เขียนไม่ได้ — ไม่มีสถานะ "ตรวจแล้วไม่ผ่าน" แก้ค่าแล้วเซ็น SIGN ใหม่แทน |
| `published_at` | คำสั่ง | **`WITHDRAW`** + เหตุผล | ถอนของออกจากชั้น — `published_at := NULL` |
| `published_at` | คำสั่ง | `KEEP` | ไม่ทำอะไร — เหมือนเว้นว่างช่องนี้ทั้งคู่ (เหตุผลติดมาด้วยก็ได้ ไม่ error) |
| `published_at` | คำสั่ง | `PUBLISH` | 🔴 อ่านออกแต่เขียนไม่ได้ — การ *เปิด* ขายเป็นของเส้นที่ 3 ที่เดียว |
| ไม่กรอกอะไรเลย | — | — | ไม่ทำอะไร (สถานะปกติของใบงานที่ทำไปครึ่งเดียว) |
| **กรอกค่าแต่ไม่กรอกเหตุผล** | — | — | 🔴 **ปฏิเสธทั้งไฟล์** — ไม่ใช่ข้ามแถวนั้น (A-D2 ข้อ 2) |
| **กรอกเหตุผลแต่ไม่กรอกค่า** | — | — | 🔴 ปฏิเสธทั้งไฟล์ — ข้อมูลขัดกันเอง |

🔴 **ใบงานเส้นที่ 5 ทุกใบที่ทำก่อน INF-60 ใช้ไม่ได้** — ต้องมีคอลัมน์ `current_price` · `price` ·
`price_reason` เพิ่ม (ข้อความ error บอกให้ regenerate) · ใบงานที่ `make_correction_sheet.py`
สร้างหลังจากนี้มีครบ · **ใบงานบน production เขียนมือ** (ดู §7.3a)

🔴 **ราคาไม่อยู่ในรายการที่ล้างลายเซ็น** (A9-D2) — แก้ `price` อย่างเดียว แถวที่ publish อยู่
**ยังอยู่บนร้าน** · ส่วนแถวที่แก้ **เกรด** ในรอบเดียวกันยังหลุดร้านตาม D6 เหมือนเดิม ⇒
**ต้องตามด้วยเส้นที่ 3 `publish=Y` เสมอ** (เซ็นรับใหม่ด้วย `SIGN` ในแถวเดียวกันของเส้นที่ 5
ได้ แต่ `SIGN` ไม่คืน `published_at`) · dry-run พิมพ์รายการ "แถวที่จะหลุดร้าน" แยกให้เห็น

🔴 **แถวที่แก้ราคาต้อง "ไม่มีใครถือของอยู่" (A9-D7)** — ปฏิเสธทั้งไฟล์ถ้าแถวใดที่จะเขียน
`price` มี `status` ไม่ใช่ `available` · มี reservation `active` (รวมที่หมดเวลาแล้วแต่ยังไม่ถูก
พลิก — เส้นนี้ไม่พลิกให้) · หรือมีออร์เดอร์ที่ยังไม่จบ → รอให้จบแล้ว dry-run ใหม่

🔴 **ล็อกแถวก่อนเขียน ทุกรอบ ทุก target (A9-D6)** — หลังผ่านด่าน/TOTP/พิมพ์ชื่อ target แล้ว
`--commit` ล็อก `posters` ของแถวที่จะเขียนด้วย `FOR UPDATE` **เรียงตาม id** แล้วอ่านสถานะ
ซ้ำและคำนวณแผนใหม่ใต้ล็อก — ไม่เท่าแผนที่ผ่านด่านมา = rollback + audit `failed` + ไม่เขียนอะไร
(ให้รัน dry-run ใหม่) · ระหว่างรอคนกรอก TOTP **ไม่มีล็อกค้าง**

🔴 **นโยบายความสด (ADR-0027 D6) — แก้เกรด/จำนวนจริง ⇒ ลายเซ็นและสถานะเปิดขายเดิม
(ถ้ามี) ถูกล้างอัตโนมัติในธุรกรรมเดียวกัน** เสมอ ไม่ว่า `--field` จะจำกัดรอบนี้ไว้แค่
คอลัมน์ไหนก็ตาม — แถวจะหลุดจากร้านจนกว่าจะมีคนตรวจและเซ็นใหม่ · ถ้าแถวเดียวกันสั่ง
`SIGN` ด้วย ลายเซ็นใหม่จะ **ทับผลของ cascade** (ไม่ได้จบด้วย `verified_at = NULL`)

🔴 **ปฏิเสธทั้งไฟล์เมื่อมีแถวใดสั่งเขียนอะไรก็ตามลงใบที่ `status = 'sold'`**
(ADR-0027 A-D11) — กว้างกว่าการห้ามเฉพาะ `WITHDRAW` เพราะ cascade ของ D6 ถอนแถวออก
จากร้านให้เองเมื่อแก้เกรด แม้คนกรอกไม่ได้สั่งถอนเลยสักช่อง **การแก้เกรดของใบที่
ขายแล้วจึงไม่มีเครื่องมือรองรับเลยนับจากรอบนี้** — เป็นผลที่ยอมรับแล้ว ไม่ใช่บั๊ก

🔴 **ด่านก่อนเซ็น (ADR-0027 D3) — เขียน `verified_at` ไม่ได้ถ้าเครื่องตรวจแล้วไม่ผ่าน**
เรียก `poster_service.publish_blockers()` ตัวเดียวกับที่เส้นที่ 3 ใช้ · `count_actual`
อ่านข้ามไฟล์จาก **`--counts <path>`** (`manual_entry.load_count_actual_by_poster()`
ตัวเดียวกับเส้นที่ 6) เฉพาะตอนมีแถวที่สั่ง `SIGN` — ไม่พบไฟล์/ไม่มีผลนับ = ปฏิเสธทั้งไฟล์
· 🔴 **INF-50** — ก่อนหน้านี้ hardcode เป็น `manual-entry.csv` ที่รากของโฟลเดอร์
(ใบงานชุด seed-v2 เก่าซึ่ง id ไม่ตรง DB ของ target ไหนเลยอีกแล้ว — `BL-162`) วันนี้
ต้องระบุ `--counts` เอง (สร้างจาก `make_manual_sheet.py --target <target นี้> --all`)
และต้องไม่ระบุเลยถ้าไฟล์ไม่มีแถว SIGN (ให้มาเฉย ๆ ก็ถูกปฏิเสธ กัน confuse ว่ามันมีผล
ต่อ digest ④) · ทุกแถวในไฟล์ `--counts` ที่กรอก `count_actual` ต้องมี `poster_uuid`
อยู่ใน `posters.id` ของ target นี้ด้วย ไม่งั้นปฏิเสธทั้งไฟล์ (กัน `BL-162` ครึ่งหลัง)

🔴 **`publish=Y` ของเส้นที่ 3 ต้องมีลายเซ็นมาก่อนเสมอ (ADR-0027 D8 — "สามจังหวะ
ไม่ใช่สอง")** — ผลตรงของ D1 (`published_at IS NOT NULL ⇒ verified_at IS NOT NULL`)
+ D5 (ด่านก่อนเซ็นข้างบน): แถวที่ยังไม่มีลายเซ็น **publish ไม่ได้** ⇒ ลำดับงานจริงของ
operator เปลี่ยนจากสองจังหวะเป็นสาม:

```
เส้นที่ 3  ให้เกรด  →  เส้นที่ 5  ตรวจ+เซ็น (verified_at)  →  เส้นที่ 3  publish=Y
```

กรอกเกรดกับ `publish=Y` ในแถวเดียวกันของเส้นที่ 3 แล้วของขึ้นร้านเลยแบบเดิม **ใช้ไม่ได้
อีกต่อไป** — ต้องผ่านเส้นที่ 5 มาเซ็นก่อนเสมอ

✅ **CHECK ระดับ DB ของ invariant `published ⇒ verified` ลงแล้ว**
(`ck_posters_published_requires_verified` — ADR-0027 Amendment 3 A3-D1 · INF-38)
บังคับทั้งฝั่ง Python (ด่านก่อนเซ็นข้างบน) และ DB พร้อมกัน — เว้นข้อยกเว้นเดียวคือ
ใบที่ `status = 'sold'` (ของที่ขายไปแล้วไม่มีใครหยิบขึ้นมาเซ็นย้อนหลังได้อีก A3-D2)

- 🔴 **`--allow-overwrite` ของเส้นที่ 3 ไม่เปลี่ยนเลย** ยังเป็น `title` · `year` เท่านั้น
  (A-D4 ข้อ 3 · มีเทสล็อก) — ห้าฟิลด์ของเส้นนี้ **ห้าม**เข้ารายการนั้นตลอดกาล (A-D1 · A9 ข้อ "ทางเลือกที่ปฏิเสธ" 3)
- `--field {condition_grade,is_unique,price,verified_at,published_at}` จำกัดว่ารอบนี้จะ
  **เขียน**อะไร ระบุซ้ำได้ · **ไม่มีรูปแบบที่แปลว่า "ทุกฟิลด์" แบบเปิดกว้าง** ·
  ไม่ว่าจะระบุอะไร ด่าน `reason` ยัง**ตรวจทั้งไฟล์**เสมอ และ **cascade ของ D6 ไม่ฟัง
  แฟล็กนี้เลย** (ไม่งั้น `--field` จะกลายเป็นทางเลี่ยงด่าน)
- 🔴 **`is_unique = N` เขียนไม่ได้เลย ไม่มีเงื่อนไข — เกรดไม่เกี่ยว แม้แต่ `mint`**
  ‹แก้ 2026-08-09 หลัง code-critic รอบที่ 1 — ข้อความเดิมเขียนว่า *"เขียนได้เฉพาะแถวที่
  เกรดเป็น mint"* ตาม **D1** ซึ่งอ่าน ADR ไม่ครบ›
  **ADR-0019 D6** เขียนหัวข้อของตัวเองว่า `is_unique` ต้องเป็น `true` **ทุกแถว** และ
  **D5** ปิดท้ายว่า *"แม้ใบ `mint` ก็เก็บเป็น 1 แถว 1 ชิ้น — D1 คือสิทธิ์ที่ยังไม่มี
  เครื่องมือรองรับ"* · เหตุผลอยู่ในโค้ดจริง: `posters.status` เป็นสถานะของ**แถว** ·
  reservation ผูกกับ `poster_id` ไม่ใช่กับชิ้น · `uq_active_reservation_per_poster`
  ปฏิเสธ active reservation ที่สองของแถวเดียวกันที่ระดับ DB
  · วันเปิดกลไกต้องทำ **สามอย่างพร้อมกันรอบเดียว** (`quantity` + รื้อ unique index
  พร้อมเขียน concurrency ใหม่ + BR-04 ทั้ง 5 จุดของ D7) — มติเจ้าของเขียนว่า
  **"ห้ามทยอย"** ⇒ สคริปต์ที่ยอมให้เขียน `N` คือการทยอยข้อแรก
  · จะเปิดจริงต้องมี **amendment ของ ADR-0019 ก่อน ไม่ใช่แก้สคริปต์**
  · ของหลายชิ้นต้อง **แตกเป็นหลายแถว** = **INF-22**
- ⚠️ **"อ่านไม่ออก" กับ "อ่านออกแต่ห้าม" เป็นคนละข้อความ** — ใช้กับทั้ง `is_unique=N`
  และ `UNSIGN`/`PUBLISH` (**ไม่ใช่** `KEEP` — `KEEP` เขียนได้ในความหมายว่าไม่ทำอะไร
  ไม่ใช่ "ห้าม") — parser ยัง parse ได้ตามปกติ (ไม่ใช่ค่ากำกวม) ส่วนด่านนโยบายอยู่ที่
  `parse_rows()` และอธิบายเหตุผลของตัวเอง · คนที่พิมพ์ค่าถูกตามที่เข้าใจต้องไม่ได้
  ข้อความว่าพิมพ์ผิด
- 🔴 **ช่อง `is_unique` รับแค่ `Y`/`N`** — `1`/`0`/`true`/`false` ถูกปฏิเสธ**โดยเจตนา**
  เพราะช่องนี้อยู่ในใบงานเดียวกับงานนับใบจริง: คนที่นับได้ `0` แล้วพิมพ์ `0` จะได้
  *"หลายชิ้น"* ซึ่งคือเคส `THE MATRIX (ADVANCE 4K)` เป๊ะ ๆ
- **ใบที่ `condition_grade` ยังเป็น `NULL` ถูกข้ามพร้อมรายงาน** — เส้นนี้ *แก้* ไม่ใช่
  *เติม* ให้ไปใช้เส้นที่ 3 · **`WITHDRAW` บนใบที่ยังไม่ publish ก็ข้ามด้วยเหตุผลเดียวกัน**
  (ไม่มีอะไรให้ถอน) · นี่คือกลไกที่ทำให้ `value_before` ของสองฟิลด์นี้ไม่มีทางเป็น
  `NULL` — **ยกเว้น `verified_at` ตอนเซ็นรับครั้งแรก** ซึ่งเป็นค่าเดียวในระบบที่
  `value_before` เป็น `NULL` ได้ (การเซ็นครั้งแรกคือการเติมช่องว่างจริง ๆ)
- **ค่าใหม่เท่าค่าเดิม = ไม่ใช่การเขียน** ไม่มีแถว audit (ADR-0010 D8) → รันซ้ำได้ —
  รวมถึง `SIGN` ด้วยเวลาเดิมเป๊ะบนแถวที่เซ็นแล้ว (idempotent) **เว้นแต่**แถวนั้นถูก
  cascade แตะพร้อมกัน ซึ่ง `SIGN` จะเขียนจริงเสมอ (ไม่เช็คค่าเท่าเดิม — cascade
  การันตีว่าแถวเปลี่ยนอยู่แล้ว)
- คอลัมน์ `current_*` เป็น **ช่องช่วยจำของคน** — `correction_entry.py` **ไม่อ่านเลย**
  (มีเทสล็อก · precedent คือ `previous_note` ของเส้นที่ 4) · `current_verified_at`/
  `current_published_at` พิมพ์ `KEEP` หรือว่างเปล่าเท่านั้น **ห้ามพิมพ์วันที่จริง**
  (G7 — ใบงานต้องสอนคำที่พาร์เซอร์ของมันเองอ่านออก)
- audit ลง `poster_attribute_reviews` **1 แถวต่อ 1 ค่าที่ทับจริง** (รวม cascade) ·
  `value_before` ห้ามเป็น `NULL` ยกเว้นกรณีเดียวข้างบน และ `reason` มีครบทุกแถว
  (ของแถว cascade เป็นข้อความที่ประกาศตัวเองว่าเป็นผลอัตโนมัติ ไม่ใช่เหตุผลของคน)
- **ไม่มี assert ด้วย `count(<column>)`** ต่างจากเส้นอื่น — การทับไม่ทำให้ตัวนับขยับ
  เลยสักหน่วย ตัวที่ตรวจคือ `verify_corrections()` ซึ่ง**อ่านค่ากลับมาเทียบความหมาย**
  (ไม่ใช่สตริง — `verified_at` เทียบเป็น instant เพราะ DB คืน timestamptz เป็น UTC
  เสมอ ต่าง offset จาก `--reviewed-at` ที่คนพิมพ์ได้)
- ประวัติราคาอยู่ที่ `poster_attribute_reviews` (`field='price'` · `value_before` ห้าม `NULL` ·
  `value_after` · `reason` · `source` = ชื่อไฟล์ใบงาน) ทรานแซกชันเดียวกับ `posters` ·
  **audit JSONL ของ production ไม่มีราคา** (A5-D3 · A9-D8) — ผูกย้อนทาง `plan_hash` + `file_sha256`
- 🔴 **ใบงานที่สร้างก่อน INF-29 (มีแค่ 2 ช่องกรอก) ถูกปฏิเสธทั้งไฟล์** เพราะคอลัมน์
  ที่บังคับโตขึ้น — ข้อความ error บอกให้ regenerate ด้วย `make_correction_sheet.py`

### เส้นที่ 6 — แตกแถวพ่อที่แทนของหลายชิ้นออกเป็นแถวลูกใหม่ (ADR-0024 · INF-22/INF-25)

```bash
./venv/bin/python scripts/seed/make_split_sheet.py \
    --counts scripts/seed/manual-entry.csv                            # → หยิบใบจริงมากรอกเกรด/ราคา/เหตุผล (--counts ไม่มี default · INF-52)
./venv/bin/python scripts/seed/split_entry.py --counts scripts/seed/manual-entry.csv   # dry-run
./venv/bin/python scripts/seed/split_entry.py --counts scripts/seed/manual-entry.csv --commit \
    --reviewed-by <ชื่อคุณ> \
    --reviewed-at <เวลาที่คุณตัดสิน ISO-8601 พร้อม timezone>
```

🔴 **ค่าในวงเล็บมุมเป็น placeholder ที่ก๊อปแล้วรันไม่ผ่านโดยตั้งใจ** — เหมือนอีกสี่เส้น

🔴 **เส้นเดียวที่ INSERT แถวใหม่ นอกจาก `seed_posters.py`** — เส้นที่ 2–5 ล้วน UPDATE
แถวที่มีอยู่แล้ว เส้นนี้สร้างแถวลูกใหม่ทั้งแถวจากการตัดสินใจว่า "แถวพ่อแทนของมากกว่า
หนึ่งชิ้น ต้องแยกชิ้นนี้ออกมา" (ADR-0019 D1/D2/D8) — จึงไม่มีคอนเซปต์ "ค่าเดิม/ทับค่าเดิม"
เลยในเส้นนี้

🔴 **ใบงานใบเดียวใส่พ่อได้หลายคน — ข้อจำกัดคือ "1 ลูกต่อพ่อ*หนึ่งคน* ต่อรอบ"**
(ADR-0024 **A-D4** · ยืนยันด้วยการรันจริง 2026-08-15)

| ใบงานหน้าตาแบบไหน | ผล |
|---|---|
| พ่อ **ต่างคน** กี่แถวก็ได้ในไฟล์เดียว | ✅ `--commit` รอบเดียวสร้างลูกครบทุกแถว (ทรานแซกชันเดียว) |
| พ่อ **คนเดียวกัน** ซ้ำในไฟล์ | 🔴 **ปฏิเสธทั้งไฟล์ก่อนแตะ DB** |
| พ่อคนเดิมอีกรอบ = **ใบงานใหม่** (regenerate ด้วย `make_split_sheet.py` เพื่อได้ `piece_no` ถัดไป) | ✅ ได้ลูกเพิ่มอีกตัว |

⇒ **จำนวนรอบที่ต้องรัน = จำนวนลูกมากที่สุดที่พ่อ*คนเดียว*ต้องการ ไม่ใช่จำนวนลูกทั้งหมด**
· ตัวอย่างจริง: ลูกที่ต้องสร้าง 38 แถว แต่ไม่มีพ่อคนไหนต้องการเกิน 4 ⇒ **4 รอบ**
🔴 **ห้ามอ่านผิดเป็น "หนึ่งใบงาน = หนึ่งพ่อ"** — เคยเข้าใจผิดแบบนั้นมาแล้วและประเมินงาน
เกินจริงไปสิบเท่า (ADR-0024 A-D4 บันทึกที่มาไว้)

⚠️ **ใบงานที่ generator สร้างวันนี้จะออกมา 0 แถว** และนั่นคือพฤติกรรมที่ถูกต้อง —
`make_split_sheet.py` มีสองด่านที่ทำงานเสมอแม้ใส่ `--all`
(รายละเอียดเต็มอยู่ใน docstring ของสคริปต์ §สองด่านเพิ่มเติมที่ใช้เสมอ):
ต้อง **มีเกรดแล้ว** และต้อง **มีผลนับใน `count_actual` ของ `manual-entry.csv`** ซึ่งวันนี้
ยังว่างทั้งไฟล์ · **ไม่ใช่เครื่องมือพัง** — ปลดล็อกด้วยการนับใบจริงแล้วกรอกช่องนั้น
(ADR-0019 **D10** · ADR-0024 **AC-1** ห้ามรันก่อนมีผลนับ) · สคริปต์พิมพ์บอกเหตุผลไว้ให้แล้ว

🔴 **`split_entry.py` ต้องมีทั้ง `split-entry.csv` และ `manual-entry.csv` อยู่ให้พร้อม**
(ADR-0024 A-D5 · INF-25) — ด่านผลนับ (AC-6) อ่าน `count_actual` จาก `manual-entry.csv`
โดยตรง (`manual_entry.load_count_actual_by_poster()` ผ่าน parser เดียวกับเส้นที่ 3
ทั้งเส้นที่ 5 และเส้นที่ 6 import object เดียวกันนี้) ไม่ใช่แค่ `split-entry.csv`
เหมือนที่เคยพอ

🔴 **รัน `--target sit`: ไม่ต้องก๊อปไฟล์เข้าคอนเทนเนอร์ — แค่ให้ไฟล์อยู่บนเครื่องนี้**
‹แก้ 2026-08-16 · วัดกับคอนเทนเนอร์จริง› ข้อความเดิมตรงนี้สอนว่า *"ต้องก๊อป
`manual-entry.csv` เข้าคอนเทนเนอร์ sit ก่อนเสมอ เพราะ CSV อยู่นอก git"* แล้วให้คำสั่ง
`docker cp …` ไว้ — **ผิดทั้งเหตุผลและคำสั่ง**:

* `docker-compose.sit.yml:23` mount `./scripts:/app/scripts:ro` อยู่แล้ว ⇒ คอนเทนเนอร์
  **เห็นไฟล์ของเครื่องนี้สด ๆ ตลอดเวลา** · `.gitignore` ไม่เกี่ยวเลย — bind mount อ่านจาก
  ดิสก์ ไม่ได้อ่านจาก git (นั่นคือจุดที่เหตุผลเดิมพลาด)
* คำสั่งนั้น **รันไม่ผ่านด้วย** เพราะปลายทางอยู่ใต้ mount ที่ `:ro`

```console
$ md5 scripts/seed/manual-entry.csv                    # บนเครื่อง
8a3745a4ff382fe79c84deadf5af5a7b
$ docker exec posternung-sit-app md5sum /app/scripts/seed/manual-entry.csv
8a3745a4ff382fe79c84deadf5af5a7b   ← ไฟล์เดียวกัน ไม่ได้ก๊อปอะไรเลย

$ docker cp <ไฟล์> posternung-sit-app:/app/scripts/seed/...
Error response from daemon: mounted volume is marked read-only
```

**สิ่งที่ต้องทำจริงก่อนรัน `--target sit`** — ให้ทั้งสองไฟล์อยู่ที่ `scripts/seed/`
**บนเครื่องนี้** แล้วรันได้เลย:

```bash
ls -l scripts/seed/manual-entry.csv scripts/seed/split-entry.csv   # ต้องมีครบทั้งคู่
docker compose -p posternung-sit \
  -f docker-compose.yml -f docker-compose.sit.yml --env-file .env.sit \
  exec app python scripts/seed/split_entry.py --target sit         # dry-run
```

⚠️ **`split-entry.csv` ยังไม่มีบนเครื่องนี้เลยสักไฟล์** (ยืนยัน 2026-08-16) — ต้อง
generate ด้วย `make_split_sheet.py` ก่อน ซึ่งวันนี้ออกมา 0 แถวตามที่อธิบายไว้ข้างบน
· 🔴 **ห้ามถอด `:ro` ออกเพื่อให้ `docker cp` ทำงาน** — เหตุผลอยู่ที่ §2 และการก๊อป
ไม่ได้แก้ปัญหาอะไรตั้งแต่แรกเพราะ mount ทำให้อยู่แล้ว

ใบงาน `split-entry.csv` มี **7 คอลัมน์** — `parent_poster_uuid` · `parent_title` ·
`parent_image_url` · **`piece_no`** · `condition_grade` · `price` · `reason`
🔴 **ใบงานเก่าก่อน INF-25 ใช้ต่อไม่ได้** (6 คอลัมน์ ไม่มี `piece_no`) ต้อง regenerate
ด้วย `make_split_sheet.py` ใหม่เสมอ — วันนี้ใบว่าง 0 แถวอยู่แล้ว ต้นทุน = 0

**3 ช่องที่คนกรอก ต้องกรอกครบพร้อมกันเสมอ** ส่วน `piece_no` เป็นช่องที่ **เครื่อง** เติม
ให้ (อ่าน `max(piece_no)+1` ต่อพ่อจาก DB) คนไม่ต้องพิมพ์เลขชิ้นเอง:

| กรอกอะไร | ผล |
|---|---|
| `condition_grade` + `price` + `reason` | INSERT แถวลูกใหม่ (`title` คัดจากพ่อ) + audit 1 แถวลง `poster_splits` ด้วย `piece_no` ตามที่ generator เติมให้ในไฟล์ |
| กรอกมาไม่ครบทั้งสามช่อง (เช่นมีแค่เกรดกับราคา) | 🔴 **ปฏิเสธทั้งไฟล์** — ไม่มีแนวคิด "เติมทีหลัง" แบบเส้นที่ 3 |
| ไม่กรอกอะไรเลย | ไม่ทำอะไร (สถานะปกติของใบงานที่ทำไปครึ่งเดียว) |
| `piece_no` ในไฟล์ชนกับที่มีอยู่แล้วใน DB | 🔴 **ข้ามเฉพาะแถวนั้น + รายงานดัง — ไม่ปฏิเสธทั้งไฟล์** (ADR-0024 A-D6 — ดูหมายเหตุท้ายส่วนนี้) |

🔴 **exit code ตอนรันไฟล์เดิมซ้ำเปลี่ยนจาก `1` → `0` (ADR-0024 A-D6 · INF-25)** —
ก่อนหน้านี้ชนคีย์ = ปฏิเสธทั้งไฟล์ (`exit 1`) ตอนนี้ชนคีย์ = ข้ามเฉพาะแถวที่ชนแล้ว
**สำเร็จ** (`exit 0`) พร้อมรายงานว่ากี่แถวถูกข้ามและเพราะอะไร **ใครที่เคยอ่าน exit
code เป็นสัญญาณ "รันซ้ำ/ไม่มีอะไรใหม่" จะไม่เห็นสัญญาณนั้นจาก exit code อีกต่อไป —
ต้องอ่านรายงานที่พิมพ์ออกมา (หัวข้อ "piece_no นี้ถูกใช้ไปแล้ว") แทน**

- 🔴 **ไม่มีคำสั่ง UPDATE บน `posters` เลยแม้แต่บรรทัดเดียว** — `price`/`status`/
  `published_at`/`needs_review`/`condition_grade` ของแถวพ่อห้ามถูกแตะทุกกรณี โดยเฉพาะ
  `price` ซึ่ง ADR-0019 **D11 ข้อ 3** ห้ามแก้ย้อนเพราะระบบไม่มีประวัติราคา · มีเทสสามชั้น
  ล็อกไว้ (AST · runtime session ปลอม · อ่านค่าพ่อกลับมาเทียบหลัง commit จริง)
- 🔴 **ไม่เขียน `is_unique` เลยสักบรรทัด ทั้งพ่อและลูก** — ของแถวลูกได้จาก
  `server_default = true` ของคอลัมน์ · **ลำดับบังคับ: แตกลูกก่อน → แก้ `is_unique`
  ของพ่อทีหลังด้วยเส้นที่ 5** (`correction_entry.py`) ไม่ใช่กลับกัน (ADR-0024 D3)
- **แถวลูกได้แค่ `title` (คัดจากพ่อ) + `price`/`condition_grade` (จากใบงาน)** —
  ฟิลด์ระดับงานพิมพ์ทั้งหมด (`tmdb_id`/`year`/`poster_type`/`studio`/`era_decade`/
  `size`/`release_date*`) ปล่อย `NULL` ให้เส้นที่ 3 เติมทีหลัง (OD-2) ·
  `status`/`published_at`/`needs_review`/`is_authenticated` ปล่อยเป็น `server_default`
- **ใบไหนเข้าใบงาน** — ปริยาย = `is_unique = false` และ published (แถวที่รอแตกจริงตาม
  ADR-0019 D1/D2) ต่างจากเส้นที่ 5 ที่กรองด้วย "มีเกรดอยู่แล้ว" เพราะคนละคำถามกัน
- **พ่อยังไม่มี `condition_grade`** (AC-5 — กันกรอบไฟของ BL-82 หลุดเข้ามาจากใบงานที่
  แก้มือ) และ **ยังไม่มีผลนับ (`count_actual` ว่าง/ไม่มีแถวใน `manual-entry.csv`) หรือ
  `piece_no` เกินผลนับ** (AC-6) → **ข้ามเฉพาะแถว พร้อมรายงาน** เช่นเดียวกัน
- **แถวลูกไม่มีรูปตอนสร้าง** จึง publish ไม่ได้จนกว่าจะถ่ายรูป — ด่าน BR-06 ของเส้นที่ 3
  ที่มีอยู่แล้วครอบแถวลูกด้วยโดยไม่ต้องเขียนอะไรใหม่ (มีเทสพิสูจน์)
- 🔴 **คีย์กันรันซ้ำย้ายจาก `(parent, reason)` ไป `(parent, piece_no)` (ADR-0024 A-D5 ·
  INF-25)** — `uq_poster_splits_parent_reason` เดิมผูกด่านไว้กับข้อความที่ workflow
  จริงบังคับให้เปลี่ยนทุกรอบ (~4 รอบต่อพ่อหนึ่งคน — A-D4) ทำให้แก้คำผิดใน `reason`
  แล้วรันไฟล์เดิมซ้ำสร้างลูกเกินมาได้โดยไม่มีอะไรฟ้อง (`screens.yaml` INF-22 G2) ·
  `piece_no` มาจากไฟล์เท่านั้น (applier ห้ามคำนวณเอง) ตรวจซ้ำกับ `poster_splits` ที่
  ระดับสคริปต์ + `uq_poster_splits_parent_piece` ที่ระดับ DB คู่กัน
- **ใบพ่อที่ไม่มีใน DB หรือไม่ใช่ `is_unique=false` แล้ว ณ ตอนรัน** (มีคนแก้ผ่านเส้นที่ 5
  ไปแล้วระหว่างที่ใบงานค้างอยู่) → **ข้ามเฉพาะแถว พร้อมรายงาน** ไม่ทำทั้งไฟล์พัง
  (ต่างจากรูปแบบผิดซึ่งทำทั้งไฟล์พัง — ตัดสินใจตามธรรมเนียมเดิม: ปัญหาที่ตัวไฟล์ =
  ทั้งไฟล์ · ปัญหาที่ต้องรู้สถานะ DB สด ๆ = ข้ามเฉพาะแถว)

#### เส้นที่ 6 บน production + `--counts` (ADR-0015 Amendment 8 · INF-52)

`make_split_sheet.py --target dev|sit` (ปิด BL-165) และ `--counts <path>` **ไม่มี default**
(ปิด BL-168 — เดิมชี้ `manual-entry.csv` ของ dev เงียบ ๆ) · `split_entry.py` ตอนนี้
รับ `--target production` ผ่านด่าน 8 ข้อ (§7) โดย:

- **`--counts` บังคับเมื่อมีแถวที่กรอก** และถูกผูกเข้า plan-hash (④) — เปลี่ยนผลนับ
  แม้ไฟล์ใบงานเท่าเดิม = hash เปลี่ยน · ผ่านด่าน provenance เดียวกับเส้นที่ 5 (ทุก
  `poster_uuid` ที่มีผลนับต้องมีอยู่ใน DB ของ target นี้) · ให้ `--counts` โดยไม่มีแถวที่กรอก = ปฏิเสธ
- `reviewed_by` = อีเมลของ `--actor` (ห้ามส่ง `--reviewed-by` บน production)
- audit สามจังหวะ intent → committed/failed · **id ของแถวลูกที่สร้างพิมพ์ออกจอหลัง commit
  และอยู่ใน record `committed` (`created_poster_ids`)** — plan-hash **ไม่ผูก id ลูก** (uuid4 ออกตอน commit)
- แถวพ่อไม่ถูกแตะ · **พ่อที่ `is_unique = t` ยังถูกข้าม** (ADR-0024 D3 ไม่ขยับ) — ชิ้นเพิ่มของ
  พ่อที่เซ็นแล้วไปเส้นที่ 9 ด้านล่าง

### เส้นที่ 9 — สร้างแถวโปสเตอร์ใหม่ที่ไม่มีแถวใดแทนอยู่ (ADR-0015 Amendment 8 · INF-52)

```bash
# เขียน scripts/seed/create-entry.csv เอง — header: title,price,condition_grade,width_in,height_in
./venv/bin/python scripts/seed/create_entry.py                       # dry-run
./venv/bin/python scripts/seed/create_entry.py --commit \
    --reviewed-at <เวลาที่คุณตัดสิน ISO-8601 พร้อม timezone>
```

ใช้กับ **ของที่ไม่มีแถวแทนอยู่เลย** (เช่น ดีไซน์ที่สองของหนังเรื่องเดียวกัน) · INSERT
`posters` อย่างเดียว — ไม่มีพ่อ ไม่เขียน `poster_splits`/`poster_images` ไม่ UPDATE แถวใด

| | |
|---|---|
| ใบงาน | allowlist ปิด 5 คอลัมน์ `title · price · condition_grade · width_in · height_in` — คอลัมน์อื่น (`id`/`seller_id`/`status`/`is_unique`/`size_format`) ถูกปฏิเสธทั้งไฟล์ · `width_in`/`height_in` ต้องมาคู่กัน |
| `id` | `uuid4()` ออกตอน `--commit` — พิมพ์ออกจอและลงบรรทัด `committed` ของ audit (ส่งต่อให้ INF-59 / เส้นที่ 5) |
| `seller_id` | house seller ตายตัวในโค้ด ไม่ใช่คอลัมน์ในใบงาน |
| `size_format` | derive จาก `width_in`/`height_in` ด้วย `derive_size_format()` ตัวเดียว |
| `approved_at` / `approved_by` | `--reviewed-at` / actor ที่ผ่านด่านบน production (dev/sit: `approved_by` เป็น NULL) |
| ไม่เขียน | `status` · `is_unique` · `needs_review` (server_default) · `verified_at` · `published_at` = NULL ⇒ **แถวใหม่ยังไม่ขึ้นขาย** ต้องผ่านเส้นที่ 5 (เซ็น) และเส้นรูปแยกรอบก่อน |
| กันรันซ้ำ | ถ้าให้ `--audit-log` (บังคับบน production) ปฏิเสธเมื่อมี record `committed` ของ lane `create` บน target เดียวกันที่ `file_sha256` เท่ากัน · ⚠️ พึ่ง audit log — log หาย = ด่านหาย |
| dry-run | พิมพ์จำนวนแถวเดิมใน DB ที่ `title` ตรงกัน (ไม่สนตัวพิมพ์/ช่องว่างหัวท้าย) — **ไม่ใช่เหตุปฏิเสธ** |

production: `poster_ops.py create apply --target production --actor <อีเมล> --audit-log … --backup-ref …`
ตามขั้นของ §7.2 ทุกประการ (ใช้ `--actor` ไม่มี `--reviewed-by`)

### เส้นที่ 7 — บันทึกการขายนอกระบบ (ADR-0025 · INF-24)

```bash
./venv/bin/python scripts/seed/sold_entry.py \
    --poster-uuid <uuid ของใบที่ขายไปแล้ว> \
    --sold-at <เวลาที่ของขายออกไปจริง ISO-8601 พร้อม timezone> \
    --reason <เพราะอะไรถึงบันทึกว่าขายแล้ว>                     # dry-run
./venv/bin/python scripts/seed/sold_entry.py --commit \
    --poster-uuid <uuid> --sold-at <...> --reason <...> \
    --reviewed-by <ชื่อคุณ> \
    --reviewed-at <เวลาที่คุณตัดสิน ISO-8601 พร้อม timezone>
```

🔴 **ค่าในวงเล็บมุมเป็น placeholder ที่ก๊อปแล้วรันไม่ผ่านโดยตั้งใจ** — เหมือนอีกห้าเส้น
ที่รับ `--reviewed-at`

🔴 **เส้นเดียวที่ไม่มีใบงาน CSV** (ADR-0025 OD-3 — argument ต่อใบ ไม่ใช่ไฟล์ batch
เพราะปริมาณจริง 3–5 ใบ/เดือน) และ **เส้นเดียวที่ไม่เขียน ORM/Core เข้า `posters` ตรง**
— เรียก `poster_service.mark_sold()` แทน เพราะ `status` เป็นแกนที่ service คุมแต่
ผู้เดียว (`poster-database` §3 · ADR-0010 D2 · ADR-0019 A-D1)

**เขียนได้แค่สองคอลัมน์: `posters.status` → `sold` และ `posters.sold_at`** ไม่แตะ
`published_at` ไม่แตะ `reservations` เลยสักคอลัมน์ — ปฏิเสธทั้งรายการถ้าใบนั้นมี
reservation ที่ยัง `active` อยู่ (ไม่มี `--force`) หรือ `status` เดิมไม่ใช่ `available`
รายละเอียดครบอยู่ในดอคสตริงของ `sold_entry.py` เอง

`--target dev|sit` เท่านั้น — ไม่มี `production` ให้เลือก (ADR-0015 D8) เหมือนเส้นอื่น
· ไม่มี endpoint เรียกเส้นนี้ได้เลย (Phase 1 ไม่มี admin auth — INF-24 AC-7)

#### 🔎 Runbook — รอบนับของจริงหลังกู้ข้อมูล 2026-08-29

หลังกู้แคตตาล็อกชุดเดิม 117 ใบกลับมาและถอนทั้งชั้นแล้ว (`published_at` เหลือ 1 ใบ)
**เจ้าของต้องเดินนับของจริงทีละใบ** — และระหว่างนั้นจะเจอใบที่ **หยิบของจริงไม่เจอ**
เพราะขายไปช่วง **19–26 ส.ค. 2026** ซึ่งฐานชุดเดิมไม่รู้เรื่องด้วย (ถูก dump ไว้ก่อนหน้านั้น)

**ใบที่หยิบไม่เจอ ให้จดไว้ก่อน อย่าเพิ่งบันทึกกลางรอบ** แล้วบันทึกทีหลังด้วยเส้นนี้:

```bash
./venv/bin/python scripts/seed/sold_entry.py --commit \
    --poster-uuid <uuid ของใบที่หยิบไม่เจอ> \
    --sold-at <เวลาที่คาดว่าขายจริง ISO-8601 พร้อม timezone> \
    --reason "ไม่พบของจริงในรอบนับ YYYY-MM-DD · คาดว่าขายช่วง 19-26 ส.ค." \
    --reviewed-by <ชื่อคุณ> --reviewed-at <เวลาที่คุณตัดสิน>
```

🔴 **ห้าม `UPDATE posters SET status='sold'` ตรงเด็ดขาด** — `status` เป็น closed-world
ของ `poster_service` (ADR-0025 D5 · ADR-0033 D5) และการเขียนตรงจะ **ไม่มีแถว audit**
ซึ่งเป็นสิ่งเดียวที่ทำให้อีกหกเดือนยังตอบได้ว่าใบนี้หายไปไหนและใครตัดสิน

🔴 **`--sold-at` เป็นการคาดการณ์ ไม่ใช่ข้อเท็จจริงที่วัดได้** — ต่างจากใบ `ec3478a8`
ที่เจ้าของยืนยันวันขายได้จริง · เขียน `--reason` ให้บอกตรง ๆ ว่าเป็นการคาด เพื่อไม่ให้
คนอ่านย้อนเข้าใจว่าเป็นวันที่ยืนยันแล้ว (ทรงเดียวกับที่ ADR-0025 D4 แยก `sold_at`
ออกจาก `reviewed_at`)

**ลำดับที่ถูกในรอบนับหนึ่งใบ:**

| หยิบของจริงขึ้นมาแล้ว | ทำอะไร |
|---|---|
| เจอ · ตรงกับที่บันทึก | เส้นที่ 5 `verified_at = SIGN` → แล้วเปิดขายด้วยเส้นที่ 3 (`publish=Y`) |
| เจอ · แต่เกรด/จำนวนไม่ตรง | เส้นที่ 5 แก้ค่า **แล้วจึงเซ็น** (แก้ค่าล้างลายเซ็นเองตาม ADR-0027 D6) |
| **หยิบไม่เจอ** | **เส้นนี้ (`sold_entry.py`) ตามคำสั่งข้างบน** — ไม่ต้องเซ็น ไม่ต้องเปิดขาย |

⚠️ **ใบที่ยังไม่ได้นับ = ยังไม่ขึ้นร้าน โดยอัตโนมัติ** ไม่ต้องทำอะไรเพิ่ม — `published_at`
ถูกถอนไปแล้วทั้งชั้น และด่าน `is_publishable()` บล็อกที่ `verified_at` เป็น NULL อยู่แล้ว
⇒ **ความเสี่ยงขายของที่ไม่มีอยู่จริง ถูกกันด้วยด่าน ไม่ใช่ด้วยความจำของคนนับ**

### เส้นที่ 8 — นำเข้ารูปจากโฟลเดอร์ในเครื่อง (ADR-0015 Amendment 10 · INF-59 · ADR-0026)

**สองขั้นคนละเครื่อง** — ขั้นแรกอยู่บน Mac (ไม่ต่อ DB) ขั้นที่สองอยู่ในคอนเทนเนอร์ app
(ไม่มี Pillow/boto3 และไม่มี credential ของ bucket) · ตัวกลางคือ **ใบรายการ CSV**:

```bash
# ขั้น 1 — บน Mac · dry-run ไม่อัปอะไร ไม่เขียนใบรายการ
./venv/bin/python scripts/seed/photo_upload.py \
  --dir photos --out scripts/seed/photo-manifest.csv --public-base-url <URL สาธารณะของ bucket>
# ขั้น 2 — ในคอนเทนเนอร์ (dev/sit ใช้ --target เหมือนเส้นอื่น · production ดู §เส้นที่ 8 บน production ข้างล่าง)
./venv/bin/python scripts/seed/photo_entry.py --manifest scripts/seed/photo-manifest.csv           # dry-run
./venv/bin/python scripts/seed/photo_entry.py --manifest scripts/seed/photo-manifest.csv --commit
```

**หนึ่งโฟลเดอร์ = หนึ่งใบ · ชื่อโฟลเดอร์คือ `poster_uuid` · ชื่อไฟล์คือชนิดของรูป**

```
photos/3f2a8c91-…/  front.jpg  front-02.jpg  back.jpg  defect-01.jpg  defect-02.jpg
```

🔴 **โฟลเดอร์ = ชุดรูปทั้งหมดของใบนั้น** (A10-D3) — รูปที่อยู่ใน DB แต่ไม่อยู่ในโฟลเดอร์
**ถูกลบ** รูปใหม่ถูกเพิ่ม รูปที่ `storage_key` ตรงและค่าอื่นตรงด้วยถูกคงไว้ · ลบกับเพิ่มเกิดใน
ทรานแซกชันเดียว (ลบก่อนเพิ่ม เพราะ `uq_poster_images_primary` ไม่ deferrable) ผู้อ่านจึงไม่มีวันเห็นใบที่ไม่มี
`FRONT` · **ไม่ลบ object ใน bucket เลย** (ลบรูปที่หน้าร้านอาจยังถือ URL อยู่ = รูปเสีย) ·
แถวที่ key ตรงแต่ค่าอื่นต่าง (ชนิด · ลำดับ · รูปนำ · ขนาด) ถูกแทนที่ ไม่ถูก "คง" เงียบ ๆ ·
เส้นนี้**ไม่เขียนคอลัมน์ใดของ `posters`** — ไม่แตะ `status` · `verified_at` · `published_at`

🔴 **ใบที่ไม่ว่างถูกปฏิเสธทั้งไฟล์** (A10-D5) — ถ้าใบใดในใบรายการมี `status` ไม่ใช่ `available` ·
มีการจองที่ยัง `active` หรือมีออร์เดอร์ที่ยังไม่จบ ⇒ **ไม่เขียนสักใบ** (ไม่ใช่ข้ามใบนั้นแล้วทำที่เหลือ) ·
ตรวจซ้ำอีกรอบใต้ล็อกแถว `posters` (เรียงตาม id) และถ้าแผนเปลี่ยนไประหว่างนั้นก็ปฏิเสธเช่นกัน

🔴 **ชื่อไฟล์อ่านไม่ออก = ปฏิเสธทั้งรอบ ไม่มี default** (ADR-0026 D2) — `IMG_2481.jpg`
ที่ก๊อปจากกล้องมาตรง ๆ จะถูกปฏิเสธพร้อมบอกรูปแบบที่รับ · **ตัวเล็กเท่านั้น** ทั้งชื่อและนามสกุล ·
**ทุกโฟลเดอร์ต้องมี `front*`** (BR-06) · นามสกุลไฟล์ที่รับ `.jpg` `.jpeg` `.png` (ตัวเล็ก · ไฟล์ที่อัปขึ้น bucket เป็น `.jpg`/`.png` เสมอ) · **ชื่อซ้ำลำดับถูกปฏิเสธ** (เช่น `front.jpg` กับ `front-0.jpg` = FRONT ลำดับ 0 ทั้งคู่)

**`sort_order` นับจากต้นแถบของ `kind` ทุกครั้ง** (A10-D3): `FRONT` 0–99 · `BACK` 100–199 ·
`DEFECT` 200–299 — เพราะโฟลเดอร์คือชุดทั้งหมด ไม่มี "นับต่อจากของเดิม"

**key ของ object** = `posters/public/<poster_uuid>/<NN>-<sha256 ของไบต์ที่อัปจริง 32 ตัวแรก><นามสกุล>` —
แฮชของ**ไบต์หลังล้าง EXIF/หมุนแล้ว** ไม่ใช่ของไฟล์ต้นทาง: key ผูกกับเนื้อที่อยู่ใน bucket 1:1
ขั้นเขียนแถวตรวจได้ และเพราะ object ตั้ง `Cache-Control: immutable` ถ้า Pillow เปลี่ยนผลลัพธ์ในอนาคตจะได้ key ใหม่
ไม่ใช่ทับ object ที่ CDN แคชไปแล้ว

**ขั้น 1 (`photo_upload.py`)** — อ่านโฟลเดอร์ · ตรวจชื่อไฟล์ · `exif_transpose` แล้วบันทึกโดยไม่มี EXIF (รูปมือถือมี GPS) ·
`PUT` ผ่าน boto3 · **GET กลับทาง `--public-base-url`** แล้วเทียบ sha256 และตรวจว่าไม่มี EXIF/GPS ·
ผ่านครบจึงเขียนใบรายการ (ปฏิเสธการเขียนทับไฟล์เดิม) · `--public-base-url` **ไม่มี default และไม่เดา** ·
bucket/URL ที่ไม่ใช่ target เดียวกันถูกจับที่ GET กลับ (404) · credential **อ่านจาก shell env เท่านั้น**:
`R2_ENDPOINT_URL` · `R2_ACCESS_KEY_ID` · `R2_SECRET_ACCESS_KEY` · `R2_BUCKET` — ไม่มี flag รับค่าเหล่านี้
และ error แสดงแค่ชื่อชนิดของ exception ไม่แสดงข้อความของ SDK · ต้องมี Pillow + boto3
(`./venv/bin/pip install -r requirements-dev.txt`)

**ขั้น 2 (`photo_entry.py`)** — อ่านใบรายการแบบ fail-closed (header · uuid · ชนิด · แถบ · key ที่สร้างซ้ำได้ ·
FRONT ต่อใบ) · **GET ทุก key ทาง `MEDIA_BASE_URL` ของ target แล้วเทียบ sha256 ทั้ง dry-run และ commit ก่อนล็อก** ·
dry-run พิมพ์ต่อใบ: ชื่อ · status · อยู่บนร้านหรือไม่ · รายการที่จะลบ/เพิ่ม · จำนวนก่อน→หลังต่อชนิด · plan-hash ·
รันซ้ำอ่านสถานะจาก DB จริงทุกครั้ง — ใบที่ตรงกับโฟลเดอร์แล้วได้ "ไม่มีอะไรเปลี่ยน" และไม่เขียนสักแถว

⚠️ **อัปโหลดกับเขียน DB ไม่อยู่ในทรานแซกชันเดียวกัน** — อัปก่อน แล้วค่อยเขียนแถว · ถ้าขั้น 1 ล้มกลางทาง
สคริปต์**พิมพ์ key ที่อัปไปแล้วออก stderr** (object กำพร้าไม่เป็นอันตราย · แถวที่ชี้ object ที่ไม่มีจริงต่างหากที่เสียหน้าร้าน)

#### เส้นที่ 8 บน production — คำสั่งเต็ม (ADR-0015 A10-D1 · INF-59)

ใช้ด่าน 8 ข้อของ §7 และลำดับ dry-run → commit ของ §7.2 ทุกประการ · ไม่มี `--reviewed-at`
(เส้นนี้ไม่เขียนค่าที่ต้องมีเวลาตัดสิน) · ที่ต่างมีแค่ข้อด้านล่าง ทำตามลำดับ **ห้ามข้าม**:

```bash
# P1 — บน Mac (zsh: รัน `setopt interactive_comments` ก่อนถ้าจะก๊อปบล็อกนี้ทั้งก้อน): dry-run (ไม่อัปอะไร · ไม่ต่อ DB) ดูว่าโฟลเดอร์ผ่านกฎชื่อไฟล์
./venv/bin/python scripts/seed/photo_upload.py --dir <โฟลเดอร์รูป> \
  --out scripts/seed/photo-manifest-prod-<รอบ>.csv --public-base-url <URL สาธารณะของ bucket production>

# P2 — บน Mac: อัปจริง · credential ใส่ใน shell เอง ไม่พิมพ์ไม่ใส่ argv (read -s ไม่แสดงค่า)
export R2_ENDPOINT_URL='<…>' R2_ACCESS_KEY_ID='<…>' R2_BUCKET='<ชื่อ bucket production>'
read -rs R2_SECRET_ACCESS_KEY && export R2_SECRET_ACCESS_KEY
./venv/bin/python scripts/seed/photo_upload.py --dir <โฟลเดอร์รูป> \
  --out scripts/seed/photo-manifest-prod-<รอบ>.csv --public-base-url <URL สาธารณะของ bucket production> --commit

# P3 — ส่งใบรายการขึ้น host ครั้งเดียว ไว้ใน mounted directory (ห้าม copy ใหม่ระหว่าง dry-run กับ commit)
# <path-scripts-บน-host> = ต้นทางของ mount /app/scripts (ค่า SCRIPTS_HOST_PATH) — รันบน host เพื่ออ่านค่า:
#   docker inspect posternung-production-app --format '{{range .Mounts}}{{if eq .Destination "/app/scripts"}}{{.Source}}{{end}}{{end}}'
#   ห้ามพิมพ์ชื่อตัวแปรในคำสั่ง scp/ssh เพราะ shell บน Mac ขยายให้เป็นค่าว่างก่อนส่งไป host
scp scripts/seed/photo-manifest-prod-<รอบ>.csv \
  deploy@<prod-host>:<path-scripts-บน-host>/seed/photo-manifest-prod-<รอบ>.csv
ssh deploy@<prod-host> chmod 0600 <path-scripts-บน-host>/seed/photo-manifest-prod-<รอบ>.csv

# P4 — บน host: backup (ต้องมี poster_images — เส้นนี้ลบแถวด้วย)
docker exec posternung-production-db sh -c \
  'pg_dump -Fc -U "$POSTGRES_USER" -d "$POSTGRES_DB" \
   -t posters -t poster_attribute_reviews -t poster_images \
   -f "/backups/$(date -u +%Y%m%dT%H%M%SZ).dump"'
B3=$(docker exec posternung-production-db sh -c 'ls -t /backups | head -1'); echo "$B3"

# P5 — dry-run บน production: อ่านรายการลบ/เพิ่มต่อใบทุกใบ แล้วจด plan-hash (H3)
docker exec -it posternung-production-app \
  python scripts/seed/poster_ops.py photo apply \
  --target production --actor <อีเมลแอดมิน google> \
  --manifest /app/scripts/seed/photo-manifest-prod-<รอบ>.csv \
  --audit-log /app/var/ops/audit/photo.jsonl

# P6 — commit: TOTP รอบใหม่ · ใบรายการเดิมเป๊ะ · H3 จาก P5 · B3 จาก P4
H3='<plan-hash ที่ P5 พิมพ์ออกมา>'
docker exec -it posternung-production-app \
  python scripts/seed/poster_ops.py photo apply --commit \
  --target production --actor <อีเมลแอดมิน google> \
  --manifest /app/scripts/seed/photo-manifest-prod-<รอบ>.csv \
  --audit-log /app/var/ops/audit/photo.jsonl \
  --plan-hash "$H3" --backup-ref "/app/var/ops/backups/$B3"

# P7 — ตรวจบน host: บรรทัด committed ต้องมี removed_keys ต่อใบ (key ที่ถอด — ใช้กู้ได้)
tail -2 /opt/posternung-ops/audit/photo.jsonl

# P8 — เพิกถอน token ของ R2 ที่ใช้อัปทันทีที่จบ (ที่ dashboard ของ R2 · token ตัวนี้เขียน bucket ได้)
unset R2_ENDPOINT_URL R2_ACCESS_KEY_ID R2_SECRET_ACCESS_KEY R2_BUCKET
```

**ซ้อมบน SIT ก่อนเสมอ** — ใช้ bucket และ `--public-base-url` ของ SIT · ใบรายการวางที่
`scripts/seed/` (mount `:ro` เห็นได้ทันที) · `MEDIA_BASE_URL` ของ SIT ต้องชี้ bucket เดียวกัน:

```bash
docker compose -p posternung-sit -f docker-compose.yml -f docker-compose.sit.yml --env-file .env.sit \
  exec app python scripts/seed/photo_entry.py --manifest scripts/seed/photo-manifest-sit.csv --target sit
```

(เพิ่ม `--commit` เมื่ออ่าน dry-run แล้ว) · ใบที่ id ต่างกันระหว่าง SIT กับ production ซ้อมด้วยใบจริงไม่ได้ —
ซ้อมกับใบที่ id เท่ากัน (แถว seed เป็น uuid5 เท่ากันทุก environment)

#### เส้นที่ 8 — ROLLBACK (แยกต่างหาก — ไม่ใช่ขั้นถัดไปของข้างบน)

ใช้เมื่อ commit แล้วพบว่าชุดรูปผิดเท่านั้น · **ห้ามลบ object ใน bucket** ในทุกกรณี ·
แถว `poster_images` ที่ถูกลบกู้ได้จากไฟล์ backup ของ P4 (`pg_restore` เฉพาะตาราง `poster_images` เข้าตารางชั่วคราว
แล้วเลือกแถวของใบที่ผิดกลับมา — ทำด้วยมือโดยเจ้าของ ไม่มีสคริปต์) · รายการ key ที่ถอดต่อใบอยู่ใน
บรรทัด `committed` ของ `photo.jsonl` · อีกทางที่ง่ายกว่า: ทำใบรายการชุดที่ถูกต้องแล้วรันเส้นนี้ซ้ำอีกรอบ

## 6. กติกาที่ใช้ร่วมกันทุกตัว

- **dry-run เป็น default เสมอ** ต้องใส่ `--commit` ถึงเขียนจริง
- ตัวสร้างใบงานทุกตัว **ปฏิเสธที่จะเขียนทับไฟล์ที่มีอยู่แล้ว** — กันทับงานที่กรอกไปครึ่งทาง
  (ลบหรือเปลี่ยนชื่อไฟล์เดิมก่อน) เพราะ CSV ไม่อยู่ใน git จึงกู้ไม่ได้
- 🔴 **`.gitignore` กัน `scripts/seed/*.csv` · `*.bak` · `*.csv.*` ไว้ทั้งหมด** — repo นี้
  เป็น public และ CSV มี object key ของ R2 ครบทุกใบ ซึ่งทำลายเจตนาของ ADR-0006 D2
  · **ห้าม `git add -f` ไฟล์พวกนี้เด็ดขาด**
- `--reviewed-at` **ไม่มี default เป็นเวลาปัจจุบัน** โดยตั้งใจ (ADR-0010 D5) — เวลาที่คน
  ตัดสินกับเวลาที่รันสคริปต์เป็นคนละเวลากันได้มาก การเดาให้คือการกรอกข้อมูลแทนคน
  · 🔴 **แต่ค่าที่อยู่ในอนาคตถูกปฏิเสธ** — ‹แก้ 2026-08-09› บรรทัดนี้เคยเขียนว่า
  *"`reference_entry.py` เท่านั้นในตอนนี้"* ซึ่ง**ไม่จริงตั้งแต่ด่านถูกยกไป `_shared.py`**:
  ทั้งหกเส้นที่รับ `--reviewed-at` ใช้ `assert_not_in_the_future()` **object เดียวกัน**
  และมีเทส parametrize ล็อกไว้ทุกเส้น —
  `reviewed_at` แปลว่า *เวลาที่คนตัดสิน* อนาคตจึงผิดโดยนิยาม ไม่มีเคสที่ถูกต้อง ·
  อ่านนาฬิกาเพื่อ**ปฏิเสธ**คนละเรื่องกับอ่านเพื่อ**จ่ายค่า** — D5 ห้ามอย่างหลังเท่านั้น
  · ข้อความ error บอกว่าล้ำหน้าไปกี่ชั่วโมงกี่นาที เพราะสาเหตุที่พบจริงคือ timezone ผิด
  หรือก๊อปตัวอย่างมาทั้งบรรทัด
- 🔴 **ยกงานเดิมขึ้นปลายทางที่สอง (`dev` → `sit` ตาม ADR-0010 D7) ไม่ใช่การตรวจรอบใหม่**
  — `--reviewed-by` และ `--reviewed-at` ของรอบ SIT ต้องเป็น **ค่าเดิมของรอบ dev เป๊ะ**
  ไม่ใช่เวลาที่ไปรัน · และ **หนึ่งรอบเซ็นรับ = หนึ่งการรันต่อปลายทาง** — SIT ตามหลังอยู่
  กี่รอบ ต้องรันเท่านั้นครั้ง ครั้งละค่าของรอบนั้น
  · **กฎเต็ม เหตุผล และสามอย่างที่ต้องพิสูจน์หลังยก (dry-run รอบสองได้ 0 · checksum ของ
  *ค่า* ตรงกันสองปลายทาง · audit ตรงกัน) อยู่ที่ ADR-0010 §Amendment 2026-08-13
  (A-D5–A-D7) — ที่นี่ไม่เขียนซ้ำ**

  **หาค่าที่ต้องใส่จาก audit ของปลายทางต้นทาง ไม่ใช่จากความจำ** — จำนวนแถวที่ได้ =
  จำนวนครั้งที่ต้องรันที่ปลายทางที่สอง:

  ```bash
  docker exec posternung-backend-db-1 psql -U poster_nung_app -d poster_nung_db -c \
    "select reviewed_by, reviewed_at, count(*) from poster_attribute_reviews \
     where source='<ชื่อใบงาน>.csv' group by 1,2 order by 2;"
  ```

  🔴 **ยังไม่มีด่านในสคริปต์บังคับสองข้อนี้เลย — พึ่งคนที่รันล้วน ๆ** (งานทำด่านคือ
  **BL-133**) · เคสที่พลาดมาแล้วจริง: การยก `correction-entry.csv` ขึ้น SIT เมื่อ
  2026-08-11 **ยุบสองรอบเป็นรันเดียว** ทำให้ 5 แถวบน SIT ถือเวลาเซ็นรับช้ากว่าที่คน
  ตัดสินจริง 55 นาที และ **แก้ย้อนไม่ได้** เพราะ `poster_attribute_reviews` เป็น append-only
- 🔴 **`production` เปิดแล้วตาม ADR-0015 Amendment 3 (INF-44 · 2026-09-21)** —
  ‹แก้ 2026-09-21 · เดิมบรรทัดนี้เขียนว่า "production ไม่มีให้เลือกในสคริปต์ตัวไหนเลย"
  ซึ่งไม่จริงแล้ว› `TARGETS = ("dev", "sit", "production")` ประกาศที่
  `scripts/_production_gate.py` ที่เดียว (`manual_entry.py` re-export object เดียวกัน
  · ทุกเส้นที่มี `--target` import ทูเพิลนี้) — **เฉพาะเส้นใน `PRODUCTION_LANES`**
  (วันนี้ `manual` · `correction` · `seller` · `admin` · `split` · `create` · `photo`) ผ่านด่านจริงได้
  เส้นอื่นถูกปฏิเสธที่ `production_gate()` เสมอ (ดู §7)

## 7. `--target production` — ด่าน 8 ข้อของ ADR-0015 Amendment 3 (INF-44)

🔴 **เปิดแล้วเฉพาะ `manual_entry.py` · `correction_entry.py` · `split_entry.py` · `create_entry.py`
(สองตัวหลัง: ADR-0015 Amendment 8 / INF-52 — §5 เส้นที่ 6 และ 9) · `photo_entry.py`
(ADR-0015 Amendment 10 / INF-59 — §5 เส้นที่ 8) · `scripts/sellers/seller_ops.py` ·
`scripts/admins/admin_ops.py` · `scripts/orders/order_ops.py`** (เซตจริงอ่านจาก `PRODUCTION_LANES` ใน `scripts/_production_gate.py` ·
lane `seller` เปิดโดย ADR-0015 Amendment 6 / INF-47 — คำสั่งอยู่ที่ `scripts/sellers/README.md` · lane `admin`
เปิดโดย ADR-0015 Amendment 7 / INF-55 — คำสั่งอยู่ที่ `scripts/admins/README.md` · lane `order_ops` เปิดโดย ADR-0015 Amendment 12 / SCR-08 — คำสั่งอยู่ที่ `scripts/orders/README.md` · ทั้งสามไม่ใช่ §7.2) — เส้นอื่นรับ `--target production` ผ่าน argparse
ได้เหมือนเดิม แต่ถูกปฏิเสธทันทีที่ `run()` เรียก `production_gate()` เพราะชื่อเส้นไม่อยู่
ใน `PRODUCTION_LANES` เปิดเส้นถัดไป = เพิ่มชื่อเข้าเซตนั้นบรรทัดเดียว **พร้อม AC ของ
ตัวเอง** (`reference`/`sold` → เปิดทีละเส้น
เมื่อมี AC)

**ด่าน 8 ข้อ (บังคับทั้ง dry-run และ commit เว้นที่ระบุ commit เท่านั้น):**

1. `--actor <email>` ต้องเป็นบัญชี `is_admin` ที่ provider = `{google}` พอดี
2. TOTP 6 หลักจากแอป authenticator (prompt เท่านั้น — ต้องมี TTY) — enroll ครั้งเดียว
   ด้วย `./venv/bin/python scripts/ops_totp.py enroll` (ต้องตั้ง env
   `OPS_TOTP_SECRET_PATH` ก่อน)
3. `--allow-overwrite` ต้องว่างเสมอ
4. **(commit)** `--plan-hash` ต้องตรงกับ plan-hash ที่ dry-run รอบล่าสุดพิมพ์ออกมา
5. **(commit)** พิมพ์ `production` ซ้ำที่ prompt ยืนยัน — ไม่มี `--yes`
6. `--audit-log` ต้องเป็น path ใต้ `OPS_AUDIT_DIR`
7. **(commit)** `--backup-ref` ต้องเป็นไฟล์ `pg_dump -Fc` สด (header `PGDMP` · mtime
   ≤ 60 นาที) ใต้ `OPS_BACKUP_DIR`
8. `scripts/` ที่ mount เข้ามาต้อง sha เดียวกับ `IMAGE_TAG` ของ image ที่กำลังรัน
   (`deploy.sh` เป็นคนเขียน `scripts/.deployed-sha` ให้หลัง deploy สำเร็จ)

### 7.1 enroll TOTP — **ครั้งเดียว ก่อน `compose up` ครั้งแรกของ production**

🔴 **ต้องทำบน host ไม่ใช่ในคอนเทนเนอร์** — `docker-compose.production.yml` mount
`OPS_TOTP_SECRET_PATH` เข้าคอนเทนเนอร์เป็น `:ro` (อ่านอย่างเดียว) ตั้งใจ ⇒ `enroll`
จากในคอนเทนเนอร์ **จะเขียนไฟล์ไม่ได้เลย** ต้องรันบน host ที่ path ซึ่งจะถูก mount
เข้ามาทีหลัง (`$OPS_HOST_DIR/totp/ops-totp.secret`) — ถ้า host ไม่มี Python 3.13
ให้ยืมจาก image ชั่วคราวแทนการติดตั้งบน host จริง (`scripts/_totp.py` เป็น
stdlib ล้วน จึงรันข้ามเวอร์ชัน/อิมเมจไหนก็ได้ที่มี Python 3.13):

```bash
ssh deploy@<prod-host>
mkdir -p /opt/posternung-ops/totp && chmod 750 /opt/posternung-ops/totp
docker run --rm -it \
  -v /opt/posternung-ops/totp:/totp \
  -e OPS_TOTP_SECRET_PATH=/totp/ops-totp.secret \
  -v /opt/posternung/scripts:/scripts:ro \
  -w / python:3.13-slim \
  python /scripts/ops_totp.py enroll
```

สแกน URI ที่พิมพ์ออกมาด้วยแอป authenticator **ทันที** — ไม่มีที่ไหนบันทึกค่านี้ซ้ำอีก
แล้วค่อย `docker compose ... up -d` รอบแรกของ production (mount `:ro` จะเห็นไฟล์ที่
เพิ่งสร้างนี้พอดี)

### 7.2 รันจริงต่อรอบ

**ขั้นตอนจริงบน production host** (`ssh deploy@<prod-host>` แล้วรันในคอนเทนเนอร์
`posternung-production-app` เท่านั้น — DB ไม่ publish port ออกมา):

```bash
# 1. backup ก่อนเสมอ (ครั้งต่อรอบ — ไม่มีอัตโนมัติ เพราะ image app ไม่มี pg_dump)
# 🔴 ต้องเป็น sh -c '...' (single-quoted) ไม่ใช่ปล่อยให้ $POSTGRES_USER/$POSTGRES_DB
# ขยายบน host — ตัวแปรเหล่านี้อยู่ในสภาพแวดล้อมของ**คอนเทนเนอร์ db** เท่านั้น
# host shell ไม่มีค่านี้ (หรือมีค่าอื่นที่ไม่เกี่ยวกัน) ขยายฝั่ง host จะได้ url ว่าง/ผิด
docker exec posternung-production-db sh -c \
  'pg_dump -Fc -U "$POSTGRES_USER" -d "$POSTGRES_DB" \
   -t posters -t poster_attribute_reviews -t poster_images \
   -f "/backups/$(date -u +%Y%m%dT%H%M%SZ).dump"'
# 🔴 เส้นที่ 6 (split) เขียน `poster_splits` ด้วย — รอบ split ต้องเพิ่ม `-t poster_splits`
# ไม่งั้น backup ไม่ครอบแถวที่จะเกิด (ดู §7.4) · เส้นที่ 9 (create) เขียนแค่ `posters`

# 2. dry-run — จด plan-hash ที่พิมพ์ออกมา (พิมพ์ก็ต่อเมื่อผ่านด่าน ①②③⑥⑧ แล้วเท่านั้น
# — ถ้า TOTP/actor ผิด จะไม่เห็น plan-hash เลย)
docker exec -it posternung-production-app \
  python scripts/seed/poster_ops.py manual apply \
  --target production --actor <อีเมลแอดมิน google> \
  --reviewed-at <เวลาที่ตัดสินใจ ISO-8601 พร้อม timezone> \
  --audit-log /app/var/ops/audit/manual.jsonl

# 3. commit — ใส่ plan-hash จากขั้น 2 + path ของไฟล์ backup จากขั้น 1
# 🔴 --reviewed-at ต้องเป็นค่า**เดียวกันเป๊ะ**กับขั้น 2 (ไม่ใช่เวลาปัจจุบันตอนนี้) —
# มันเป็นส่วนหนึ่งของแผนที่ plan-hash ผูกไว้ ถ้าเปลี่ยนแม้แต่ตัวเดียว hash จะไม่ตรง
# และ **เส้นที่ 5 (correction) เข้มกว่านี้อีก**: ค่านี้กลายเป็น verified_at ที่เขียน
# ลง DB จริง ถ้าใส่เวลาปัจจุบันแทนเวลาที่ตัดสินใจจริง = ปลอมประวัติว่าใครเซ็นเมื่อไหร่
# 🔴 TOTP ที่ใช้ผ่านตอน dry-run (ขั้น 2) ถูก "เผา" ไปแล้ว (กัน replay) — ขั้นนี้ต้อง
# กรอกรหัสจากแอป authenticator **รอบใหม่** ไม่ใช่รหัสเดิม (รออย่างน้อยจนวินาทีเปลี่ยน
# ช่วง 30 วินาทีถัดไป) ถ้า commit ล้มด้วยเหตุผลอื่นแล้วรันซ้ำ ก็ต้องรอรหัสใหม่อีกรอบ
docker exec -it posternung-production-app \
  python scripts/seed/poster_ops.py manual apply --commit \
  --target production --actor <อีเมลแอดมิน google> \
  --reviewed-at <เวลาที่ตัดสินใจ ISO-8601 พร้อม timezone — เท่ากับขั้น 2 เป๊ะ> \
  --plan-hash <จากขั้น 2> \
  --backup-ref /app/var/ops/backups/<ไฟล์จากขั้น 1> \
  --audit-log /app/var/ops/audit/manual.jsonl

# 4. ตรวจ audit บน host (ไม่ใช่ในคอนเทนเนอร์ — bind-mount ถาวร)
tail -1 /opt/posternung-ops/audit/manual.jsonl
```

**สร้าง docker context จาก laptop** (ทางเลือกแทน SSH ตรง — ยังต้อง SSH key เดียวกัน):

```bash
docker context create posternung-prod --docker "host=ssh://deploy@<prod-host>"
docker --context posternung-prod exec -it posternung-production-app \
  python scripts/seed/poster_ops.py manual apply --target production …
```

🔴 **ข้อจำกัดที่ยอมรับ (A3-D6)** — ด่านทั้ง 8 กัน *ความผิดพลาด/อ้างชื่อผิด/laptop-SSH
key หลุด* เท่านั้น **ไม่กัน**คนที่มี shell + docker บน host เอง (ถือ credential DB
อยู่แล้ว ทำผ่าน `psql` ตรง ๆ ได้) — ทางที่แข็งกว่าคือ endpoint ที่มี token (`SCR-15`)
ยอมรับได้สำหรับ Beta ที่มีแอดมินคนเดียว

🔴 ‹แก้ 2026-09-27 · INF-51 (BL-167)› **ป้าย "ปลายทาง :" ที่พิมพ์ตอนรันบน production
อาจเป็น `<url ที่แยกส่วนไม่ได้>` แทน `db/poster_db` — ไม่ใช่ error** เกิดขึ้นเมื่อ
`DATABASE_URL` จริงของ production มีอักขระ `/` `?` `#` อยู่ในช่องรหัสผ่านโดยไม่ได้
percent-encode (รหัสผ่านจริงมีโอกาสมีอักขระพิเศษสูงกว่ารหัสผ่านทดสอบใน dev/sit) —
ด่านทุกด่าน (①②③⑥⑧) ยังตัดสินถูกต้องเหมือนเดิมทุกกรณีเพราะใช้ `DATABASE_URL` ดิบ
เทียบ ไม่ได้ใช้ป้ายนี้ตัดสินอะไรเลย สิ่งที่เปลี่ยนแค่ **สิ่งที่พิมพ์ให้คนอ่าน** — ถ้าเจอ
ป้ายนี้ระหว่างรันจริง ให้ตรวจสอบด้วยความยาว/ส่วนอื่นของ url แทน อย่าพยายามแก้ให้ป้าย
"สวย" ขึ้นด้วยการ log DATABASE_URL ดิบ (security-baseline §2)

### 7.4 เส้นที่ 6 (split) และเส้นที่ 9 (create) บน production (ADR-0015 Amendment 8 · INF-52)

ใช้ด่าน 8 ข้อและลำดับ dry-run → commit ของ §7.2 ทุกประการ — ที่ต่างมีแค่ข้อด้านล่าง

0. **เตรียมใบงาน — generator ไม่เปิด `production`** (`make_manual_sheet.py` · `make_split_sheet.py`
   รับ `--target dev|sit` เท่านั้น) ‹เพิ่ม 2026-12-21 หลังซ้อม SIT ของ INF-52 AC-7›
   - **`--counts` ของ split** = ใบงาน manual **header เต็ม** (`make_manual_sheet.py --target sit --all`)
     — ไฟล์ที่มีแค่ `poster_uuid,count_actual` ถูกปฏิเสธ ("ใบงานขาดคอลัมน์") · id ของแถว seed เป็น
     uuid5 เท่ากันทุก environment จึงใช้ไฟล์จาก SIT ได้ (แถวที่เกิดจาก split/create เป็น uuid4 —
     ใช้ข้าม environment ไม่ได้ · BL-162) · `count_actual` = **จำนวนชิ้นทั้งหมดของดีไซน์** รวมชิ้นของพ่อ
     (A8 OD-2) เช่นมี 2 ใบ = `2` → ได้ลูก 1 แถว
   - **ใบงาน split** — `piece_no` ต้องเป็น max(piece_no)+1 **ของ production** · 🔴 ห้ามสร้างจาก SIT
     หลังซ้อมแล้ว: SIT มีลูกชิ้นที่ 2 อยู่แล้ว generator จะเติม `3` · เขียนเองได้ 7 คอลัมน์
     (`parent_poster_uuid,parent_title,parent_image_url,piece_no,condition_grade,price,reason` ·
     สองคอลัมน์ `parent_*` เว้นว่างได้) · พ่อที่ยังไม่ publish ต้องใส่ `--all` ตอนสร้างจาก generator
   - **`--counts` ของเส้นที่ 5 เป็นคนละไฟล์กับของ split** — ตอนจะ `SIGN` แถวลูก/แถว create
     `count_actual` ของแถวนั้น = `1` (ใช้ไฟล์ของ split ⇒ `UNKNOWN_COUNT`) · และแถวใหม่ **เซ็นไม่ได้จนกว่าจะมีรูป
     FRONT** (`NO_FRONT_IMAGE` — INF-59) · ลูกจาก split ได้ `width_in`/`height_in`/`size_format` เป็น NULL
     (OD-2) — เติมด้วยเส้นที่ 3 ก่อนเปิดขาย
   - audit ของ split เขียนเฉพาะ `--target production` — ซ้อมบน SIT ไม่ได้ · create เขียน audit
     บน dev/sit ด้วยเมื่อให้ `--audit-log` (ใช้ซ้อม replay guard ได้)

1. **วางไฟล์ใน mounted directory เดียวกัน** — ใบงานทุกใบ (`split-entry-prod-*.csv`,
   `create-entry-prod-*.csv`) และไฟล์ `--counts` ของ split ไว้ที่
   **`${SCRIPTS_HOST_PATH}/seed/` บน host** แล้วอ้างด้วย path ฝั่งคอนเทนเนอร์
   `/app/scripts/seed/<ชื่อ>.csv` (เหตุผลเดียวกับ §7.3 ข้อ 3 — `/app/var/ops/` ไม่ใช่ทางเลือก)
   · `chmod 0600` ไฟล์ `--counts` · ห้าม copy ใหม่ระหว่าง dry-run กับ commit
2. **backup**: split ใช้ `-t posters -t poster_splits -t poster_attribute_reviews -t poster_images`
   (ต้องมี `poster_splits`) · create ใช้ชุดเดิมของ §7.2 ก็พอ — คำสั่งเต็มของ split:

   ```bash
   docker exec posternung-production-db sh -c \
     'pg_dump -Fc -U "$POSTGRES_USER" -d "$POSTGRES_DB" \
      -t posters -t poster_splits -t poster_attribute_reviews -t poster_images \
      -f "/backups/$(date -u +%Y%m%dT%H%M%SZ).dump"'
   B1=$(docker exec posternung-production-db sh -c 'ls -t /backups | head -1'); echo "$B1"
   ```
3. **ก่อนทำใบงาน split — ตรวจ `is_unique` ของพ่อ (อ่านอย่างเดียว)**: พ่อที่ `is_unique = t`
   (เซ็นแล้ว) ถูกข้ามเสมอ (ADR-0024 D3) ชิ้นเพิ่มของพ่อแบบนั้นต้องไปเส้นที่ 9 ไม่ใช่เส้นที่ 6:

   ```bash
   docker exec -i posternung-production-db sh -c \
     'PGPASSWORD="$POSTGRES_PASSWORD" psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -At -v ON_ERROR_STOP=1' <<'SQL'
   SET default_transaction_read_only = on;
   SELECT id, title, is_unique, condition_grade
     FROM posters WHERE id IN ('<parent-uuid-1>', '<parent-uuid-2>');
   SQL
   ```

4. **split — dry-run แล้ว commit** (`--counts` บังคับเมื่อมีแถวที่กรอก และถูกผูกเข้า plan-hash ·
   ไม่ใส่ `--reviewed-by` — `reviewed_by` คืออีเมลของ `--actor`):

   ```bash
   docker exec -it posternung-production-app \
     python scripts/seed/poster_ops.py split apply \
     --target production --actor <อีเมลแอดมิน google> \
     --file /app/scripts/seed/split-entry-prod-<รอบ>.csv \
     --counts /app/scripts/seed/manual-entry-prod-<รอบ>.csv \
     --audit-log /app/var/ops/audit/split.jsonl
   # commit (TOTP รอบใหม่ · --file/--counts เดิมเป๊ะ · H1 = plan-hash จาก dry-run · B1 จากข้อ 2):
   docker exec -it posternung-production-app \
     python scripts/seed/poster_ops.py split apply \
     --target production --actor <อีเมลแอดมิน google> \
     --file /app/scripts/seed/split-entry-prod-<รอบ>.csv \
     --counts /app/scripts/seed/manual-entry-prod-<รอบ>.csv \
     --audit-log /app/var/ops/audit/split.jsonl \
     --commit --plan-hash "$H1" --backup-ref "/app/var/ops/backups/$B1" \
     --reviewed-at <เวลาที่ตัดสิน ISO-8601 +07:00 — ต้องไม่อยู่ในอนาคต>
   ```

5. **create — dry-run แล้ว commit** (เขียน `create-entry-prod-<รอบ>.csv` เอง 5 คอลัมน์ ·
   dry-run บอกจำนวนแถวเดิมที่ `title` ตรง — อ่านก่อน commit · ไม่มี `--counts`):

   ```bash
   docker exec -it posternung-production-app \
     python scripts/seed/poster_ops.py create apply \
     --target production --actor <อีเมลแอดมิน google> \
     --file /app/scripts/seed/create-entry-prod-<รอบ>.csv \
     --audit-log /app/var/ops/audit/create.jsonl
   # commit — create ไม่มี --reviewed-by และไม่มี --counts (ใส่แล้ว argparse ปฏิเสธ):
   docker exec -it posternung-production-app \
     python scripts/seed/poster_ops.py create apply \
     --target production --actor <อีเมลแอดมิน google> \
     --file /app/scripts/seed/create-entry-prod-<รอบ>.csv \
     --audit-log /app/var/ops/audit/create.jsonl \
     --commit --plan-hash "$H2" --backup-ref "/app/var/ops/backups/$B2" \
     --reviewed-at <เวลาที่ตัดสิน ISO-8601 +07:00>
   ```

   ถ้า audit log มี `intent` ของไฟล์นี้ที่ไม่มี `committed`/`failed` ตามหลัง create จะ
   **เตือนที่ stderr** — ตรวจ `posters` ว่าแถวถูกสร้างไปแล้วหรือยังก่อนรันซ้ำ
6. **เก็บ id ที่สร้างไว้ส่ง INF-59 / เส้นที่ 5** — ทั้งสองเส้นพิมพ์ id ของทุกแถวใหม่ออกจอหลัง commit
   และเก็บไว้ใน record `committed` ของ audit (`created_poster_ids`) — อ่านบน host:

   ```bash
   tail -1 /opt/posternung-ops/audit/create.jsonl | python3 -c \
     'import json,sys; print("\n".join(json.load(sys.stdin)["created_poster_ids"]))'
   ```

   ถ้าบรรทัด `committed` เขียนไม่สำเร็จ (สคริปต์คืน 1 พร้อมข้อความ "ห้ามรันซ้ำ") ให้คัดลอก id
   จากจอทันที — แถวถูกสร้างจริงแล้ว

### 7.3 เส้นที่ 5 (correction) บน production — `--counts` เพิ่มไฟล์ที่สอง (ADR-0015 Amendment 5 · INF-50)

digest ④ ของเส้นที่ 5 (`plan-hash`) **ผูกกับเนื้อไฟล์ `--counts` ด้วย** เมื่อใบงาน
correction มีแถวสั่ง `SIGN` (ไม่มีแถว SIGN = digest เหมือนเดิมทุกไบต์ ไม่ได้รับผล) —
สลับ/แก้ไฟล์ `--counts` ระหว่าง dry-run กับ `--commit` (แม้ไม่เปลี่ยนผล SIGN เลยสัก
แถว) ทำให้ plan-hash ไม่ตรงและถูกปฏิเสธที่ ④ เหมือนสลับ `--file`

**กฎที่ต้องทำตามทุกรอบที่ล็อต 1 เซ็นบน production (A5-D4):**

1. **deploy image ที่มี Amendment 5 ก่อนเซ็น** — `_production_gate.py` เปลี่ยน ⇒
   ต้อง deploy ก่อนอย่างน้อยหนึ่งครั้ง (เจ้าของ approve deploy)
2. **dry-run กับ `--commit` ของรอบเดียวกันต้องรันบน `IMAGE_TAG` เดียวกันหลัง deploy**
   — ห้าม dry-run ก่อน deploy แล้ว commit หลัง deploy (รอบที่มีแถว SIGN จะได้ hash
   คนละค่าและถูกปฏิเสธที่ ④ — fail-closed ถูกทางแต่เสียรอบเปล่า ๆ)
3. **วางไฟล์ `--counts` ใน mounted directory เดียวกับ `--file`** — mount เดียวที่
   `docker-compose.production.yml` ให้กับสองไฟล์นี้คือ
   `${SCRIPTS_HOST_PATH}:/app/scripts:ro` (`.env.production`) ⇒ วางทั้งใบงาน
   correction (เช่น `correction-entry-prod-lot1.csv`) และไฟล์ counts (เช่น
   `manual-entry-v3.csv`) ไว้ที่ **`${SCRIPTS_HOST_PATH}/seed/` บน host** แล้วอ้าง
   ด้วย **path ฝั่งคอนเทนเนอร์** `/app/scripts/seed/<ชื่อไฟล์>.csv` ตอนสั่งรัน — 🔴
   **`/app/var/ops/` ไม่ใช่ทางเลือก** เพราะ mount ที่มีอยู่ใต้นั้นมีแค่ `audit/`
   (อ่าน-เขียนได้) กับ `backups/` (`:ro`) เท่านั้น ไม่มี mount สำหรับใบงาน/counts เลย
4. `chmod 0600` ไฟล์ `--counts` — **ห้ามพิมพ์เนื้อไฟล์ออก stdout เด็ดขาด**
5. **ใบงานของ dry-run กับ commit ต้องเป็นไฟล์เดียวกันจริง ๆ** ทั้ง `--file` และ
   `--counts` — ห้าม copy ใหม่ระหว่างสองรอบแม้เนื้อจะเหมือนกันเป๊ะ

‹เพิ่ม 2026-10-20 หลังล็อต 1 บน production — สามข้อแรกเจอจริงระหว่างรอบ ไม่มีข้อไหน
กระทบข้อมูล แต่เสียรอบ/เสียรหัส TOTP · บันทึกเต็มอยู่ที่ workspace
`docs/status/lots/lot1-production.md`›

6. **query ตรวจสภาพ (ก่อน/หลังรอบ) ใช้ heredoc + read-only เท่านั้น** — อย่าฝัง SQL
   ใน `sh -c '…'` แล้ว escape quote ด้วย `\x27` (sh ไม่แปล escape ใน single quote
   ⇒ psql ได้ `\x27` ดิบแล้ว syntax error) · ใช้ทรงนี้ ซึ่ง quote ของ SQL ไม่ต้อง escape
   และ DB ปฏิเสธการเขียนทุกคำสั่งในเซสชันนั้น:

   ```bash
   docker exec -i posternung-production-db sh -c \
     'PGPASSWORD="$POSTGRES_PASSWORD" psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -At -v ON_ERROR_STOP=1' <<'SQL'
   SET default_transaction_read_only = on;
   SELECT left(id::text, 8), condition_grade, is_unique, status
     FROM posters WHERE left(id::text, 8) IN ('e85247b1', '726d0327');
   SQL
   ```

   (`-i` ไม่ใช่ `-it` — stdin มาจาก heredoc · `<<'SQL'` มี quote ⇒ host ไม่ขยาย `$` ใน SQL)
7. **ค่าที่ได้ระหว่างรอบ (ชื่อไฟล์ backup · plan-hash) เก็บในตัวแปร shell ไม่ใช่
   `<placeholder>`** — `<B1>` ที่ลอกจากเอกสารไปวางตรง ๆ bash อ่านเป็น input redirect
   (`< B1`) · ทรงที่ใช้:

   ```bash
   B1=$(docker exec posternung-production-db sh -c 'ls -t /backups | head -1'); echo "$B1"
   H1='...'   # แทน ... ด้วย plan-hash จาก dry-run (อยู่ใน quote) · ตรวจด้วย echo "$H1" ก่อนใช้
   … --plan-hash "$H1" --backup-ref "/app/var/ops/backups/$B1"
   ```
8. **backup ใหม่ก่อนทุก `--commit`** (คำสั่ง pg_dump ของ §7.2 ข้อ 1) — ไม่ใช้ไฟล์ของ
   beat ก่อนซ้ำ แม้ยังไม่เกิน 60 นาทีของด่าน ⑦ · แต่ละ commit จึงมีจุดย้อนที่สะท้อนสภาพ
   *ก่อน beat นั้นพอดี* · ตรวจ header ก่อนส่ง: `head -c5 /backups/$B1` ต้องได้ `PGDMP`
9. **สลับแป้นเป็นภาษาอังกฤษก่อนพิมพ์ TOTP ทุกครั้ง** — ตัวเลขที่พิมพ์ขณะแป้นไทยเป็น
   อักขระไทย ⇒ ถูกปฏิเสธด้วย `PrecheckError` "รหัส TOTP ต้องเป็นตัวเลข 0-9 หกหลัก — ตรวจว่าแป้น
   เป็นภาษาอังกฤษ" (BL-174 · เดิมเป็น `TypeError` traceback) · fail-closed เหมือนเดิม: ไม่แปลงเลขไทย
   เป็นเลขอารบิก · ไม่เขียนอะไร · audit ไม่มีบรรทัด · ไฟล์ replay ไม่ถูกแตะ (รหัสที่ถูกยังใช้ได้) —
   แต่ต้องรันทั้งคำสั่งใหม่

```bash
docker exec -it posternung-production-app \
  python scripts/seed/poster_ops.py correction apply \
  --target production --actor <อีเมลแอดมิน google> \
  --reviewed-at <เวลาที่ตัดสินใจ ISO-8601 พร้อม timezone> \
  --file /app/scripts/seed/correction-entry-prod-lot1.csv \
  --counts /app/scripts/seed/manual-entry-v3.csv \
  --audit-log /app/var/ops/audit/correction.jsonl
# … --commit ตามข้อ 2–3 ของ §7.2 ทุกประการ + --file/--counts เดิมเป๊ะ (ข้อ 5 ข้างบน)
```

### 7.3a เส้นที่ 5 (correction) แก้ราคาบน production — ใบงานเขียนมือ (ADR-0015 Amendment 9 · INF-60)

`make_correction_sheet.py` **ไม่เปิด production** (INF-49 AC-7(ค) · A3-D1 ข้อ 3 — ไม่เปลี่ยนใน
INF-60) ⇒ ใบงานของรอบนี้ **เขียนมือ** (ทรงเดียวกับ A8 OD-5) · **ไม่มีไฟล์ใบงาน CSV ของ production
ใน git** — วางที่ `${SCRIPTS_HOST_PATH}/seed/` บน host ตามข้อ 3 ของ §7.3 ข้างบน แล้วอ้างด้วย
path ฝั่งคอนเทนเนอร์ `/app/scripts/seed/<ชื่อไฟล์>.csv`

**header ขั้นต่ำ** = คอลัมน์บังคับของเส้นที่ 5 (`REQUIRED_COLUMNS` — `poster_uuid` + คู่ ค่า/เหตุผล
ของทั้งห้าฟิลด์) · ช่องที่ไม่แก้ **เว้นว่างทั้งคู่** · คอลัมน์ช่วยจำ (`title` · `image_url` · `current_*`)
ไม่บังคับ และสคริปต์ **ไม่อ่าน** อยู่แล้ว:

```csv
poster_uuid,condition_grade,condition_grade_reason,is_unique,is_unique_reason,price,price_reason,verified_at,verified_at_reason,published_at,published_at_reason
<uuid เต็ม 36 ตัว>,,,,,1490,"ลดตามเกรด very_fine ขั้นละ 400 จากฐาน mint 1,890",,,,
```

- `uuid` คัดลอกจาก stdout / audit ของรอบก่อนเป็น **uuid เต็ม** (ไม่ใช่ 8 ตัวแรก — ชื่อเรื่องซ้ำกันได้
  `c384ff0f` กับลูก `008cdc60` ชื่อเหมือนกัน) · **ตัวตนของแถวยืนยันจาก dry-run** ที่พิมพ์ title ·
  เกรดหลังรอบนี้ · status · อยู่บนร้านไหม · ราคาเดิม → ใหม่ (อ่านจาก DB ไม่ใช่จากใบงาน) —
  **อ่านทุกบรรทัดก่อนใส่ `--commit`**
- ราคา = จำนวนเต็มบาท ตัวเลข 0-9 ล้วน (ไม่มี `,` `฿` ทศนิยม) · ต้องไม่เกิน 5 เท่า/ต่ำกว่า 1/5 ของราคาเดิม
- ถ้าใช้ `--field` จำกัดฟิลด์ แล้วใบงานมีช่องที่กรอกแต่ถูกตัดออก dry-run จะพิมพ์
  `⚠️ มีช่องที่กรอกไว้แต่ถูก --field ตัดออก` พร้อมบรรทัด/ชื่อช่อง — ไม่ใช่ error แต่ช่องเหล่านั้นไม่ถูกเขียน
- แถวที่แก้ **เฉพาะราคา** อยู่บนร้านต่อ (A9-D2) ไม่ต้องทำอะไรเพิ่ม · แถวที่แก้ **เกรด** (หรือ
  `is_unique`) หลุดร้านตาม D6 — ดู "ขั้น 5" ข้างล่าง

**ลำดับต่อรอบ** (ตัวแปรเหล่านี้แทน placeholder — ตั้งค่าครั้งเดียวต่อ shell session บน host แล้ว
ตรวจด้วย `echo` ก่อนใช้ · `<…>` ลอกไปวางตรง ๆ ใน bash จะถูกอ่านเป็น redirect ดูข้อ 7 ของ §7.3):

```bash
ACTOR='admin@example.com'                      # แทนด้วยอีเมลแอดมิน google ของคุณ
REVIEWED_AT='...'                              # แทน ... ด้วยเวลาที่ตัดสินใจจริง ISO-8601 พร้อม timezone · ห้ามอยู่ในอนาคต · ค่าเดียวกันทั้ง dry-run และ commit (ไม่ใส่ตัวอย่างเวลาที่ก๊อปรันได้ — ADR-0010 D5)
FILE=/app/scripts/seed/correction-entry-prod-price.csv
echo "$ACTOR" "$REVIEWED_AT" "$FILE"

# 1. backup ใหม่ก่อน commit ทุกครั้ง (ชุดเดียวกับ §7.2 ข้อ 1 — ครอบ posters + poster_attribute_reviews
#    ซึ่งคือสองตารางที่รอบนี้เขียน)
docker exec posternung-production-db sh -c \
  'pg_dump -Fc -U "$POSTGRES_USER" -d "$POSTGRES_DB" \
   -t posters -t poster_attribute_reviews -t poster_images \
   -f "/backups/$(date -u +%Y%m%dT%H%M%SZ).dump"'
B1=$(docker exec posternung-production-db sh -c 'ls -t /backups | head -1'); echo "$B1"
docker exec posternung-production-db sh -c "head -c5 /backups/$B1"; echo   # ต้องได้ PGDMP

# 2. dry-run — อ่านบล็อก "แถวที่จะแก้ราคา" และ "แถวที่จะหลุดร้าน" ทุกบรรทัด แล้วจด plan-hash
docker exec -it posternung-production-app \
  python scripts/seed/poster_ops.py correction apply \
  --target production --actor "$ACTOR" --reviewed-at "$REVIEWED_AT" \
  --file "$FILE" \
  --audit-log /app/var/ops/audit/correction.jsonl
H1='...'   # แทน ... ด้วย plan-hash ที่พิมพ์ (ใส่ใน quote) · ตรวจด้วย echo "$H1"

# 3. commit — TOTP รหัสรอบใหม่ (รอบ dry-run ถูกเผาแล้ว) · พิมพ์ production ซ้ำเมื่อถูกถาม
docker exec -it posternung-production-app \
  python scripts/seed/poster_ops.py correction apply \
  --target production --actor "$ACTOR" --reviewed-at "$REVIEWED_AT" \
  --file "$FILE" \
  --audit-log /app/var/ops/audit/correction.jsonl \
  --commit --plan-hash "$H1" --backup-ref "/app/var/ops/backups/$B1"
# (รูปแบบนี้ไม่มีแถว SIGN จึงไม่ใส่ --counts — ถ้ามีแถว SIGN ดู "รูปที่มีแถว SIGN" ข้างล่าง)

# 4. ตรวจ audit บน host — ไม่มีราคาอยู่ในนี้โดยตั้งใจ (A9-D8) ประวัติราคาอยู่ที่ poster_attribute_reviews
tail -2 /opt/posternung-ops/audit/correction.jsonl
```

**รูปที่มีแถว SIGN (ใช้เมื่อใบงานเส้นที่ 5 มีแถวที่สั่ง `SIGN` — เช่น แก้เกรดแล้วเซ็นรับใหม่ในรอบเดียว)**
ต้องใส่ `--counts` ทั้ง dry-run และ commit และต้องเป็นไฟล์เดียวกันเป๊ะทั้งสองรอบ (ผูกอยู่ใน plan-hash —
ดู §7.3) · ไฟล์ `--counts` คือใบงานเส้นที่ 3 (`manual`) ที่มีคอลัมน์ `count_actual` ของใบนั้น —
**ใบงานเส้นที่ 3 ของขั้น 5 ข้างล่างใช้เป็น `--counts` ได้เลย** (พิสูจน์โดย critic รอบ 2) · ไม่มีแถว SIGN
= ห้ามใส่ `--counts` (ใส่เกินถูกปฏิเสธ):

```bash
# ตัวแปรชุดเดียวกับข้างบน (ACTOR REVIEWED_AT FILE B1 H1) + ไฟล์ counts
COUNTS=/app/scripts/seed/manual-entry-prod-republish.csv   # ไฟล์เดียวกับ FILE3 ของขั้น 5 ได้
echo "$COUNTS"
# dry-run
docker exec -it posternung-production-app \
  python scripts/seed/poster_ops.py correction apply \
  --target production --actor "$ACTOR" --reviewed-at "$REVIEWED_AT" \
  --file "$FILE" --counts "$COUNTS" \
  --audit-log /app/var/ops/audit/correction.jsonl
H1='...'   # plan-hash ของรอบนี้ (ผูกกับ --file และ --counts) · ตรวจด้วย echo "$H1"
# commit (backup ใหม่ → B1 ตามขั้น 1 ก่อน · TOTP รอบใหม่)
docker exec -it posternung-production-app \
  python scripts/seed/poster_ops.py correction apply \
  --target production --actor "$ACTOR" --reviewed-at "$REVIEWED_AT" \
  --file "$FILE" --counts "$COUNTS" \
  --audit-log /app/var/ops/audit/correction.jsonl \
  --commit --plan-hash "$H1" --backup-ref "/app/var/ops/backups/$B1"
```

**ขั้น 5 — แถวที่แก้เกรดแล้วหลุดร้าน ต้องตามด้วยเส้นที่ 3 `publish=Y` (ไม่งั้นของไม่กลับขึ้นร้าน)**
`SIGN` ในเส้นที่ 5 คืนลายเซ็น (`verified_at`) แต่ **ไม่คืน `published_at`** — การ *เปิดขาย* เป็นของ
เส้นที่ 3 ที่เดียว:

```
เส้นที่ 5  แก้เกรด + ราคา + SIGN (แถวเดียวกันได้ · ต้อง --counts)  →  เส้นที่ 3  publish=Y
```

ใบงานเส้นที่ 3 เขียนมือ — header ขั้นต่ำ = `REQUIRED_COLUMNS` ของ `manual_entry.py` + `count_actual`
(ว่าง = `UNKNOWN_COUNT` ⇒ publish ไม่ผ่าน) · ช่องที่ไม่เกี่ยวเว้นว่าง:

```csv
poster_uuid,condition_grade,year,poster_type,restoration_status,tmdb_id,width_in,height_in,count_actual,publish
<uuid เต็ม 36 ตัว>,,,,,,,,1,Y
```

เงื่อนไขที่ด่านของเส้นที่ 3 ตรวจ (ปฏิเสธทั้งไฟล์ถ้าไม่ผ่าน): ใบมี `condition_grade` ใน DB อยู่แล้ว
(ไม่ต้องกรอกซ้ำ) · มี `verified_at` (ได้จากการ SIGN ข้างบน) · มีรูป FRONT · `count_actual` ไม่ว่าง
และไม่ใช่ 0 (ผลนับใบจริง · ≥2 ผ่านได้เฉพาะเกรด mint) · `is_unique = true` · `--reviewed-at` ของรอบนี้
ถูกเขียนเป็น `published_at` ด้วย (ไม่อยู่ในอนาคต) — ทำรอบ backup ใหม่ → dry-run → commit อีกหนึ่งรอบ
ด้วย **lane `manual`** (flag ชุดเดียวกับ §7.2 — ไม่มี `--counts` ของเส้นนี้ เพราะ `count_actual`
อยู่ในใบงานเอง) — บล็อกเต็ม ตัวแปรประกาศก่อนใช้ทุกตัว:

```bash
ACTOR='admin@example.com'               # แทนด้วยอีเมลแอดมิน google (ถ้าอยู่ shell เดิมไม่ต้องตั้งซ้ำ)
REVIEWED_AT3='...'                      # เวลาที่ตัดสินใจเปิดขาย ISO-8601 พร้อม timezone · ห้ามอยู่ในอนาคต · จะกลายเป็น published_at
FILE3=/app/scripts/seed/manual-entry-prod-republish.csv
echo "$ACTOR" "$REVIEWED_AT3" "$FILE3"

# 1. backup ใหม่ (ไม่ใช้ไฟล์ของรอบก่อน)
docker exec posternung-production-db sh -c \
  'pg_dump -Fc -U "$POSTGRES_USER" -d "$POSTGRES_DB" \
   -t posters -t poster_attribute_reviews -t poster_images \
   -f "/backups/$(date -u +%Y%m%dT%H%M%SZ).dump"'
B3=$(docker exec posternung-production-db sh -c 'ls -t /backups | head -1'); echo "$B3"
docker exec posternung-production-db sh -c "head -c5 /backups/$B3"; echo   # ต้องได้ PGDMP

# 2. dry-run — จด plan-hash
docker exec -it posternung-production-app \
  python scripts/seed/poster_ops.py manual apply \
  --target production --actor "$ACTOR" --reviewed-at "$REVIEWED_AT3" \
  --file "$FILE3" \
  --audit-log /app/var/ops/audit/manual.jsonl
H3='...'   # แทน ... ด้วย plan-hash ที่พิมพ์ · ตรวจด้วย echo "$H3"

# 3. commit — TOTP รอบใหม่ · --reviewed-at เท่ากับ dry-run เป๊ะ
docker exec -it posternung-production-app \
  python scripts/seed/poster_ops.py manual apply \
  --target production --actor "$ACTOR" --reviewed-at "$REVIEWED_AT3" \
  --file "$FILE3" \
  --audit-log /app/var/ops/audit/manual.jsonl \
  --commit --plan-hash "$H3" --backup-ref "/app/var/ops/backups/$B3"
```

dry-run ของเส้นที่ 5 พิมพ์รายการ "แถวที่จะหลุดร้านหลังรอบนี้" ให้อยู่แล้ว — ใช้รายการนั้นเป็นรายการ
uuid ของใบงานเส้นที่ 3 · ลืมขั้นนี้ = ของหายจากหน้าร้านเงียบ ๆ

🔴 **catalog bootstrap (ย้ายแคตตาล็อกจาก SIT เข้า production หนึ่งครั้ง — ADR-0015
Amendment 4 · INF-48) ไม่ได้อยู่ในโฟลเดอร์นี้** — อยู่ที่ `scripts/ops/catalog_bootstrap.py`
เพราะไม่ใช่ lane ที่รันซ้ำได้ตามใบงาน (เป็น one-shot ปิดถาวรด้วย marker) จึงไม่เข้า
`poster_ops.py`/`PRODUCTION_LANES` ข้างบน — ยืมด่านของ `_production_gate.py` เป็นราย
ฟังก์ชันแทน ดูรายละเอียดที่ docstring ของไฟล์นั้นและ runbook `production-catalog-bootstrap.md`

กฎเรื่อง lint/test/PR ของ repo นี้อยู่ใน `CLAUDE.md` + สกิล `ship-backend-change`
— ไม่เขียนซ้ำที่นี่
