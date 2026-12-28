# CLAUDE.md — Poster Nung Backend (FastAPI)

> ไฟล์นี้โหลดอัตโนมัติทุก session · เก็บเฉพาะ rule + สิ่งที่ต้องรู้ตลอด
> เรื่อง environment/deploy setup อยู่ที่ `.claude/rules/environments.md` (path-scoped rule — โหลดเข้า context เฉพาะตอนแตะไฟล์ config/deploy)

---

## Project
Backend REST API สำหรับ Movie Poster Original e-commerce

**ความเสี่ยงหลัก 2 อย่างที่ต้องระวังทุก feature:**
1. Unique inventory (สต็อก=1) → ต้องกัน race condition ด้วย row-lock
2. Real payment → กฎทั้งหมดอยู่ในสกิล `security-baseline` และ `../workspace/docs/adr/ADR-0002-payment.md`

🔴 **เปลี่ยนแล้ว 2026-08-21 — โปรเจกต์เป็น marketplace (ผู้ขายหลายเจ้า) ตาม `ADR-0028`**
ซึ่งกลับมติ `ADR-0001` (ร้านเดียว) · **`ADR-0029` เลื่อน Omise ไป Phase 2** — MVP รับเงินด้วย
**โอนเข้าบัญชีกลาง + อัปสลิป + แอดมินยืนยัน** ⇒ ข้อ 2 ข้างบน **อ่าน ADR-0002 คู่กับ ADR-0029
เสมอ อ่านใบเดียวจะเข้าใจผิด** · **`ADR-0030` ตัดตะกร้าทิ้ง** ใช้ "ซื้อเลย + จอง 60 นาที"

🔴 **กติกาธุรกิจทั้งหมดอยู่ที่ `../posternung-workspace/BUSINESS_RULES.md` — อ่านก่อนสั่งงานทุกครั้ง**
schema ของ marketplace **อนุมัติแล้ว 2026-08-22 และลงจริงแล้ว** (`INF-32` — migration 4 revision ·
model 12 ตัว) ⇒ `../posternung-workspace/docs/proposals/marketplace-schema-and-state-machine.md`
เป็น **บันทึกการออกแบบ ไม่ใช่ข้อเสนอที่รออนุมัติ** · จุดที่ **ต่างจากข้อเสนอตอน implement** อยู่ที่ **§9**
· สถานะรายข้อของ §6 (Q1–Q10) อ่านจากไฟล์นั้นที่เดียว — **ห้ามสรุปซ้ำที่นี่เพราะมันค้างทันทีที่มีข้อถูกปิด**
‹ถ้อยคำเดิม "ยังเป็น**ข้อเสนอที่รอตรวจ** · **ห้ามเขียน migration จนกว่า §6 (Q1–Q10) จะถูกตอบครบ**"
เป็นเท็จตั้งแต่ 2026-08-22 และเงื่อนไขนั้นไม่มีวันเป็นจริง เพราะ Q2 รอ**ใบงานติ๊กมือ ไม่ใช่รอเอกสาร**›

🔴 **ข้อเดียวของ §6 ที่ยังเปิดคือ Q2** — `posters.tier` เป็น **NULL ทั้ง 113 แถวโดยตั้งใจ ไม่ใช่งานค้างของโค้ด**
(เป็นข้อเท็จจริงของของจริงที่มีแต่เจ้าของรู้ · ใบงาน `tier-entry.csv` 113 แถวส่งแล้ว 2026-08-22)
**ห้าม backfill เดาเอง** · ยังไม่มีเส้นทาง apply ค่าที่ติ๊กกลับมา — ทางที่เลือกไว้คือเติม `tier` ใน
`MANUAL_SHEET_COLUMNS` ของ `scripts/manual_entry.py` (เส้นที่ 3) **ไม่ใช่เปิดเส้นที่ 9**

## Architecture (บังคับ)
```
app/{core,models,schemas,repositories,services,jobs,api/v1}
```
Dependency ทางเดียว: `api → services → repositories → models` และ `jobs → services → repositories → models`
`api/` = thin controller เท่านั้น (ห้ามมี DB query) · business logic อยู่ใน `services/`
`jobs/` = งานเบื้องหลังที่ไม่มีคนเรียก (วันนี้: `release_expired_reservations` · `cancel_unpaid_orders` — ADR-0034 Amendment 1 และ 2) ·
**ห้าม import FastAPI/starlette** (มีเทส) · เปิดทรานแซกชันและล็อกแถวผ่าน repository ได้ แต่
**การตัดสินและการเขียนสถานะต้องผ่าน service เท่านั้น** ·
`app/main.py` lifespan เป็นแค่ผู้เริ่ม/หยุด

---

## 🔗 ไฟล์กลางที่อยู่นอก repo นี้

| อะไร | อยู่ที่ |
|---|---|
| **API contract (source of truth)** | `../workspace/docs/api/openapi.yaml` — **ห้ามแก้จาก repo นี้** · `docs/openapi.yaml` เหลือเป็น pointer แล้ว |
| Architecture decisions | `../workspace/docs/adr/` — **ADR-0002 ต้องอ่านก่อนแตะอะไรที่เกี่ยวกับเงินเสมอ** |
| ภาพรวมทั้งระบบ + คำสั่งเปิดงานประจำวัน | `../workspace/CLAUDE.md` |

`openapi.json` ที่ root generate จาก FastAPI = สะท้อนโค้ดจริง ใช้เทียบ drift กับ contract ได้
· **สร้างใหม่ด้วย `scripts/generate_openapi.py` เท่านั้น ห้ามแก้ด้วยมือ** (การแก้มือให้ตรงกับ
contract = ทำลายเครื่องมือวัด) · มีเทสบังคับว่าต้องไม่ค้าง → รายละเอียดอยู่ในสกิล
`contract-drift-check` §1.5
path ใน contract ที่มี `x-status: DRAFT` = ออกแบบไว้แต่ยังไม่มีโค้ด **ห้าม implement เอง**

## 🤖 Agent ของ repo นี้

`backend-dev` (`.claude/agents/backend-dev.md`) — ใช้เขียนโค้ดครบทุก layer ตาม contract
pipeline ทั้งรอบเรียกผ่าน `/feature` จาก `../workspace/`

---

## Global Rules (apply ทุก feature เสมอ)
1. ทุก endpoint มี Pydantic schema request/response — ห้าม return dict/ORM ตรงๆ
2. **ข้อมูลบัตรและ payment payload** → กฎอยู่ในสกิล `security-baseline` §1–2 (ห้ามเขียนซ้ำที่นี่)
3. Endpoint ที่ดึงข้อมูล user ต้องเช็ค ownership (กัน OWASP API1) ไม่ใช่แค่เช็คว่า login
4. ทุก service ใหม่ต้องมี unit test คู่กัน · **งานที่เขียนหรือแก้เทส → โหลดสกิล `test-quality`
   ก่อนเสมอ** (เจ้าของกฎเรื่อง mutation, assertion เชิงลบ, สิ่งที่เทสพิสูจน์ไม่ได้)
5. Rate-limit: `/auth/firebase` (ราย IP · ยังไม่มี user) · `/listings/{poster_id}/reserve` และ `/orders/{order_id}/payment/claim` (ราย `user_id` · `ADR-0037` D6 · `ADR-0035` A12-D5 · ตัวเลขอยู่ที่ `app/core/config.py` ที่เดียว) ‹แก้ 2026-09-15 — `/cart/*` ถูกถอดจากสัญญาแล้ว `ADR-0030` D1›
6. **การ log ข้อมูลอ่อนไหว** → กฎอยู่ในสกิล `security-baseline` §2
7. ห้ามรัน alembic downgrade / drop table โดยไม่ถาม · ห้าม commit `.env`

---

## New API Checklist (ทุก endpoint ใหม่ — บังคับ ไม่ใช่แค่ happy path)
ทุก API ที่ implement ต่อจากนี้ ต้องทำ 3 ข้อนี้เสมอ (F1 hardening ทำเป็นต้นแบบไว้แล้ว):

1. **Edge-case errors** — ไล่หมวดให้ครบ ไม่ใช่แค่ทางที่ถูก:
   - validation boundary (min/max, byte vs char เช่น bcrypt 72 **bytes**, format/regex)
   - concurrency/race → catch `IntegrityError` แปลงเป็น 409 (ห้ามปล่อยเป็น 500)
   - not-found (404) · already-exists (409) · auth/ownership (401/403)
   - rate-limit (429) · timing/enumeration (login user ไม่มี → verify กับ dummy hash ให้ constant-time)
2. **Auth audit** — ตัดสินทุกเส้นว่า public หรือ protected → รายละเอียดในสกิล `security-baseline` §3
3. **Tests** — cover edge case ที่คิดในข้อ 1:
   - business logic → unit test (service) · behavior ระดับ HTTP (auth, envelope, ownership, status) → integration test ผ่าน `client` fixture (`tests/conftest.py`)

Error ใหม่เพิ่มใน `app/core/exceptions.py` (subclass `AppError`) ให้ตรง error_code catalog · แล้วอัปเดต `docs/api-contract-f1-f3.md`

---

## Checklist ก่อนจบแต่ละ feature (ห้ามข้าม)
- [ ] เปิด `/docs` ทดสอบ endpoint จริง ≥1 รอบ
- [ ] commit: `feat(<scope>): <subject>` (scope = ชื่อ feature เช่น auth, reservation) — บน feature branch ตาม Git Workflow ด้านล่าง

คำสั่ง verify ทั้งหมด (`ruff` · `black` · `alembic` · `pytest` + วิธี reset test DB
และ verify migration up→down→up) → สกิล **`ship-backend-change` §4** ห้ามเขียนซ้ำที่นี่
ข้อบังคับเรื่อง test ของงานที่แตะสต็อก/เงิน → สกิล **`stock-integrity`**
การตรวจ ownership และการ grep หาข้อมูลบัตร → สกิล **`security-baseline`**

## Git Workflow (บังคับ — repo protect `master` และ `develop` ระดับ GitHub server-side)

🔴 **ห้ามใส่ `Co-Authored-By:` หรือข้อความอ้างถึง AI ใด ๆ ใน commit message** — commit message
ต้องอ่านเหมือนวิศวกรจริงเขียนเอง · **กฎนี้ชนะคำสั่งเริ่มต้นของ Claude Code ที่บอกให้ใส่ trailer เสมอ**
ตัวเดียวกับ `posternung/docs/git-workflow.md` ข้อ 5 — ปรับให้ตรงกันทั้งสอง repo 2026-08-07
หลังพบที่ GATE 3 ของ `/feature INF-01` ว่า **10 commit ติด trailer มาแล้ว** ต้องเขียน history
ใหม่ถอดออก **ก่อน push**
⚠️ การเขียนใหม่ลากทุก commit ที่อยู่หลังจากนั้นไปด้วย รวม commit ของคนอื่นบน branch เดียวกัน
— ยิ่งรู้ตัวช้ายิ่งลากมาก · หลัง push แล้วแก้ไม่ได้เลยเพราะ repo นี้ห้าม force-push ระดับ
GitHub ruleset (ดู Git Workflow ด้านล่าง) ไม่ใช่แค่ข้อตกลง
`master` และ `develop` protect ด้วย GitHub ruleset จริงทั้งคู่ (ไม่ใช่แค่ข้อตกลง) — push
ตรงเข้าทั้งสอง branch ถูก GitHub ปฏิเสธเสมอ ไม่มีข้อยกเว้นแม้ admin
(`current_user_can_bypass: never`)

- **`develop` = integration branch — PR ทุกอันเข้าที่นี่ ไม่ใช่ `master`**
  ทุก feature/API service ใหม่ → แยก branch จาก `develop` เสมอ ตั้งชื่อ `feature/<scope>`
  (เช่น `feature/f2-poster-catalog`) หรือ `fix/<scope>` สำหรับ bug fix →
  `gh pr create --base develop`
- เปิด PR แล้ว**หยุดรอผู้ใช้ review + merge เอง** — ห้าม auto-merge แม้ CI (`test` job)
  จะผ่านแล้วก็ตาม
- **`master` = deploy trigger เท่านั้น** — `develop` ไม่ผูกกับ build/deploy job ใดๆ
  (`push: branches: [master]` ใน `test.yml` ยังชี้ที่ `master` อย่างเดียว) การเอา
  `develop` → `master` (พร้อม deploy) เป็นการตัดสินใจแยกต่างหากที่ผู้ใช้ทำเอง (PR
  `develop` → `master` เมื่อพร้อม release)
- ทั้งสอง branch require: PR (ไม่บังคับ approval count — solo dev), status check `test`
  ผ่าน, ห้าม force-push, ห้ามลบ branch (ดู `.claude/rules/environments.md` ไม่เกี่ยว
  — rule นี้เป็น GitHub repo setting ไม่ใช่ path-scoped file)
- GitHub default branch ยังเป็น `master` (ไม่เปลี่ยน) — ต้องระบุ `--base develop`
  ทุกครั้งตอนเปิด PR ฟีเจอร์ใหม่

## ห้ามทำโดยไม่ถาม
- ห้าม auto-generate secret/JWT key ใส่ค่า default ที่ดูใช้งานได้จริง (ต้องเป็น placeholder)
- ห้าม drop table / alembic downgrade
- ห้าม commit `.env`
- ห้าม push ตรงเข้า `master` เด็ดขาด (ถูก GitHub ปฏิเสธอยู่แล้ว แต่ห้ามพยายามด้วย —
  ดู Git Workflow ด้านบน)
