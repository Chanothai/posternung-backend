---
name: docker-environments
description: >
  Docker/container operational reference สำหรับ Poster Nung backend ต่อ environment
  (dev, sit local, production) — gotchas ที่เกิดจริงและ best practice ตอนรัน,
  debug, หรือ deploy. ใช้ skill นี้เสมอเมื่อผู้ใช้จะรัน/สตาร์ท stack ด้วย docker
  compose, container ไม่ขึ้นหรือ restart วน, ต่อ localhost/LAN ไม่ได้, port ชนกัน,
  เจอ 503 ที่ดูเหมือน credential ไม่โหลด, ต้องแก้ `.env.sit`/`.env.production`,
  จะ deploy ขึ้น production, หรือต้องตรวจสุขภาพ production ผ่าน SSH — ใช้แม้ผู้ใช้
  จะพูดแค่ "รัน container", "test บน sit", "เช็ค prod" โดยไม่พูดคำว่า docker ตรงๆ
---

# Docker environments (Poster Nung)

ไฟล์นี้เก็บ **สิ่งที่เกิดจริงตอนรัน container ต่อ environment** เท่านั้น

- 12-factor, config field table, secrets policy, เหตุผลเรื่อง base+override, รูปร่าง
  CI/CD pipeline → `.claude/rules/environments.md` (path-scoped rule, โหลดเองตอน
  แตะ `docker-compose*.yml`)
- workflow เขียนโค้ด/เทส/PR → skill `ship-backend-change`
- ไฟล์นี้ไม่ทวนสิ่งเหล่านั้นซ้ำ

## แผนที่ 3 environment

| | dev | sit (local) | production |
|---|---|---|---|
| ใช้ทำอะไร | เขียนโค้ด/`pytest` ประจำวัน | ทดสอบ image จริงก่อน deploy | ของจริง |
| วิธีรัน | `docker compose up -d db` + uvicorn บน host | `docker compose -p posternung-sit -f docker-compose.yml -f docker-compose.sit.yml --env-file .env.sit up -d --build` | CI เท่านั้น (ดู §5) |
| compose project | default (`posternung-backend`) | **`posternung-sit`** (ต้องระบุ `-p`) | `posternung` (ตั้งใน `deploy.sh`) |
| container app/db | — / `posternung-backend-db-1` | `posternung-sit-app` / `posternung-sit-db` | `posternung-production-app` / `-db` |
| port app | — (uvicorn บน host `:8000`) | `8000:8000` | `8000:8000` (หลัง cloudflared) |
| port db | `5432:5432` (publish) | ไม่ publish (`ports: !reset []`) | ไม่ publish |
| env file | `.env` | `.env.sit` | `.env.production` (อยู่บน host เท่านั้น) |
| Firebase project | ปิด (หรือ dummy สำหรับ mock test) | `posternung-sit` | `posternung` |

## รัน stack

```bash
# dev — ถ้า pytest ต่อ DB ไม่ได้ทั้งที่ docker ps ดูปกติ ให้ up ใหม่ผ่าน compose เสมอ
docker compose -f docker-compose.yml up -d db

# sit — ต้องมี -p แยก project เสมอ
docker compose -p posternung-sit \
  -f docker-compose.yml -f docker-compose.sit.yml \
  --env-file .env.sit up -d --build --force-recreate app
```

**ทำไมต้อง `-p`:** compose ไม่ได้ตั้งชื่อ project ให้เองอัตโนมัติต่างกันตาม override
file ที่ใช้ — ถ้าไม่ระบุ `dev` กับ `sit` จะกลายเป็น project เดียวกัน (default มาจาก
ชื่อ working directory) แล้ว compose มองว่า service `db`/`app` ของทั้งสอง env เป็น
**ตัวเดียวกัน** → รอบไหนสั่ง `up` ทีหลังจะไป recreate/แย่ง container ของอีกฝั่ง โดย
ไม่มี error เตือนล่วงหน้า

🔴 **ผลจริงคือ compose ทำ `Recreate` = ลบ container `db` ของ dev ทิ้งก่อน แล้วสร้างใหม่
ไม่สำเร็จเพราะชื่อชน — ข้อมูลรอดเพราะอยู่ใน volume แต่ container หายและต้องกู้เอง**

ลำดับที่เกิดขึ้นจริง: compose เห็น service `db` ของ project `posternung-backend` มีอยู่แล้ว
แต่ config ต่างไป (override ของ sit ตั้ง `container_name: posternung-sit-db`) → ตัดสินใจ
recreate → **ลบตัวเดิมสำเร็จ** → สร้างตัวใหม่ **ล้ม** ด้วย `Conflict. The container name
"/posternung-sit-db" is already in use` เพราะ container sit เดิมถืออยู่ · ผลลัพธ์คือ
**dev ไม่เหลือ container db เลย** ส่วนคำสั่งจบด้วย error ที่พูดถึงแต่ชื่อ container ของ sit
ทำให้อ่านผ่าน ๆ แล้วนึกว่า "แค่สร้าง sit ไม่สำเร็จ" ไม่มีบรรทัดไหนบอกว่า dev หายไปแล้ว

**กู้กลับ:** ลบ container ค้างที่ compose สร้างไว้ครึ่งทาง (ชื่อขึ้นต้นด้วย hash เช่น
`93c64507a0ba_posternung-sit-db` สถานะ `created`) ด้วย `docker rm <id>` — **ห้ามใส่ `-v`**
— แล้ว `docker compose -f docker-compose.yml up -d db` ตามปกติ · ตรวจว่าข้อมูลครบด้วย
`SELECT count(*)` จากตารางจริง ไม่ใช่ดูแค่ว่า container `healthy`

⚠️ ที่ข้อมูลรอดเป็นเพราะ **volume ไม่ได้ถูกแตะ** ไม่ใช่เพราะ compose ระวังให้ — ถ้าคำสั่ง
นั้นมี `-v` หรือ `down -v` ติดไปด้วย ข้อมูล dev จะหายจริงและกู้ไม่ได้

*หลักฐาน:* 25 ส.ค. 2026 · `/feature INF-35` ตอนจะ migrate SIT · สั่ง
`docker compose -f docker-compose.yml -f docker-compose.sit.yml --env-file .env.sit up -d db`
(ลืม `-p posternung-sit`) · output ที่ได้คือ `Container posternung-backend-db-1 Recreate`
แล้วตามด้วย error เรื่องชื่อชน · ตรวจแล้วพบว่า `posternung-backend-db-1` **ไม่มีอยู่แล้ว**
ทั้งที่ก่อนหน้านั้น `Up 28 hours (healthy)` · กู้กลับได้ครบ (`users=1` · `posters=113` ·
`poster_nung_test` ยังอยู่ · `pytest` 1277 เขียวเหมือนเดิม)
· สาเหตุต้นทาง: **รันคำสั่งก่อนอ่านสกิลนี้** ทั้งที่ย่อหน้าข้างบนเขียนเตือนไว้แล้ว

## กับดักตอนรัน

| อาการ | สาเหตุ | ทางแก้ |
|---|---|---|
| `docker compose up -d --build` แล้วโค้ดยังเป็นเวอร์ชันเก่า | `--build` build image ใหม่เสมอ แต่**ไม่ recreate container ที่รันอยู่**ถ้า compose config ไม่เปลี่ยน | เติม `--force-recreate` · ยืนยันก่อนเชื่อผล: `docker exec <container> grep -c "<marker ที่เพิ่งเขียน>" <file>` — ได้ `0` แปลว่ายังรันโค้ดเก่า |
| start db ของ sit แล้ว error `port is already allocated` | dev db ถือ `5432` อยู่ก่อนแล้ว, sit override ไม่ได้ reset ports | เช็คว่า `docker-compose.sit.yml` มี `ports: !reset []` ที่ service `db` จริง (อาจอยู่คนละ branch ที่ยังไม่ merge) |
| `docker ps` เห็น container รันปกติ แต่ต่อ DB จาก host ไม่ได้ | ใช้ `docker start` แทน compose — คืน container เดิมได้แต่ไม่รับประกันว่า port ยัง publish (เจอตอน Docker Desktop restart) | เปิด container กลับด้วย `docker compose ... up -d <service>` เสมอ ไม่ใช่ `docker start` เฉยๆ · เช็คด้วย `docker port <container>` ว่ามี mapping จริง |
| bind-mount credential แล้ว container error แบบงงๆ (เช่น `IsADirectoryError`) | source path บน host **ยังไม่มีไฟล์อยู่** ตอน `up` — Docker เห็น path ที่ยังไม่มีจะสร้างเป็น**โฟลเดอร์เปล่า**ให้เงียบๆ แทนที่จะ error ทันที | สร้างไฟล์ credential บน host **ให้เสร็จก่อน** รัน `up` เสมอ ไม่ใช่หลัง |
| เปลี่ยน `POSTGRES_PASSWORD` ใน `.env.sit` แล้ว container ต่อ DB ไม่ได้ | Postgres image ตั้ง user/password จาก env **เฉพาะตอน init data directory ที่ยังว่างเปล่า** — ถ้า volume (`pgdata-sit`) มีข้อมูลจากรอบก่อนอยู่แล้ว password ใหม่จะไม่มีผล | ลบ volume เดิมด้วย `down -v` ถ้าต้องเปลี่ยน password จริงๆ (ข้อมูล test ใน sit หายได้ ไม่ใช่ปัญหา) |

## ตัวรันเบื้องหลัง: ปล่อยการจอง + ยกเลิกออร์เดอร์ไม่ชำระ — ดู log และปิด (ADR-0034 A1 · A2)

รันเป็น background task **ใน container `app` เดิม** (ไม่มี container เพิ่ม) · คาบมาจาก
`RESERVATION_RELEASE_INTERVAL_SECONDS` (SIT/production ได้ค่าเริ่ม 60 จาก compose · `0` = ปิด**ทั้งสองขั้น**) ·
ช่วงรอก่อนยกเลิกออร์เดอร์มาจาก `UNPAID_ORDER_CANCEL_GRACE_MINUTES` (ค่าเริ่ม 60 นาที · `0` = ปิดเฉพาะขั้นยกเลิก)
🔴 **ออร์เดอร์ที่ถูกยกเลิกแล้วย้อนไม่ได้** — SQL ดูรายการก่อนเปิดอยู่ใน `scripts/orders/README.md`

```bash
# ดู log — ทุกบรรทัดมี `app.jobs.<ชื่อไฟล์ job>:` ต่อจากระดับ (INFO/WARNING/ERROR)
docker logs <container> 2>&1 | grep app.jobs
#   ... reservation release loop started interval_seconds=60   ← ตอน container เริ่ม
#   ... released poster_id=<uuid> reservation_id=<uuid>        ← ทุกครั้งที่ปล่อยจริง
#   ... release failed poster_id=<uuid> error_class=<ชื่อคลาส>  ← ใบที่ล้ม (ไม่มีข้อความ exception)
#   ... release round finished released=N failed=M              ← สรุป เฉพาะรอบที่มีใบล้ม
#   ... release round failed error_class=<ชื่อคลาส>             ← ทั้งรอบล้ม เช่น DB หลุด
#   ... unpaid order cancel step enabled grace_minutes=60      ← ตอนเริ่ม · ไม่เห็น = ขั้นยกเลิกปิดอยู่
#   ... unpaid order cancelled order_id=<uuid> poster_id=<uuid>
#   ... unpaid order not cancelled, payment row exists ...     ← ผิดปกติ ต้องดู · ครั้งเดียวต่อการรันของ process
#   ... unpaid order cancel failed order_id=<uuid> error_class=<ชื่อคลาส>
#   ... unpaid cancel round finished cancelled=N failed=M      ← เฉพาะรอบที่มีใบล้ม
#   ... unpaid cancel round failed error_class=<ชื่อคลาส>
# รอบที่ไม่มีอะไรทำเงียบสนิท — ไม่เห็นบรรทัดไม่ได้แปลว่าลูปตาย (ดู "started" หลัง restart)

# ปิดเฉพาะการยกเลิก: UNPAID_ORDER_CANCEL_GRACE_MINUTES=0 · ปิดทั้งหมด: RESERVATION_RELEASE_INTERVAL_SECONDS=0
#   ตั้งใน .env.<env> แล้ว recreate
#   production → re-run job deploy ใน GitHub Actions (IMAGE_TAG ต้องมาจาก deploy.sh)
#   sit → ต้องมี -p เสมอ:
docker compose -p posternung-sit -f docker-compose.yml -f docker-compose.sit.yml --env-file .env.sit up -d app
```

🔴 compose ขยายทั้งสองคีย์ (`${...:-60}`) จากไฟล์ที่ **`--env-file`** ชี้
(`environment:` ชนะ `env_file:`) ⇒ ลืม `--env-file` = ค่าใน env file ถูกมองข้ามเงียบ ๆ ·
ตรวจก่อนเชื่อ: `docker compose ... --env-file .env.<env> config | grep -E 'RESERVATION_RELEASE|UNPAID_ORDER'`
(ห้ามรัน `config` เปล่า ๆ แล้วพิมพ์ทั้งก้อน — มี secret) · ถ้าลูปค้างเฉย ๆ **ไม่มีอะไรแจ้ง**
(ยอมรับใน A1-D1) ผลคือป้าย "จองอยู่" ค้าง แต่ยังจองทับได้

## อะไรอยู่ใน image · อะไร bind-mount

`Dockerfile` COPY แค่ **`app/` · `alembic/` · `alembic.ini`** — โฟลเดอร์อื่นในรีโป
(`scripts/`, `tests/`, `docs/`) **ไม่มีอยู่ในคอนเทนเนอร์เลยทุก env**

**เส้นแบ่ง:** ต้องรันตอนให้บริการ = อยู่ใน image (เช่น `alembic`) ·
tooling/seed = bind-mount เฉพาะ env ที่ใช้ 🔴 **ห้ามเพิ่ม `COPY scripts/` ใน Dockerfile**
image เดียวถูก promote ข้าม env (build once, deploy many) → เพิ่มที่นั่นคือติดไป
production image ด้วยเสมอ · เหตุผลเต็ม + หลักฐานอยู่ที่ skill `project-gotchas` §7

**สถานะปัจจุบัน** (`f95a839`, 5 ส.ค. 2026 · ขยาย INF-44 · ADR-0015 Amendment 3 ·
2026-09-21) — หมายเหตุเก่าที่บอกให้ `docker cp` เข้าไปเองตกยุคแล้ว:

| env | mount ที่ service `app` | จำนวน volume ทั้งหมดของ `app` |
|---|---|---|
| dev | `./app` · `./alembic` · `./alembic.ini` (rw) + **`./scripts:/app/scripts:ro`** | 4 |
| sit | firebase-sa.json (ro) + **`./scripts:/app/scripts:ro`** | 2 |
| uat | firebase-sa.json (ro) เท่านั้น — **ไม่มี `scripts`** | 1 |
| production | firebase-sa.json (ro) + **`scripts` (ro)** + `.env.production` (ro) + audit (rw) + backups (ro) + TOTP secret (ro) | **6** |

🔴 **`production` เปลี่ยนจาก "ไม่มี `scripts` เลย" เป็น "มี `scripts` แบบ ro" ตั้งแต่
INF-44 (ADR-0015 Amendment 3 A3-D5)** — เดิมข้อความตรงนี้เขียนว่า *"uat/production
firebase-sa เท่านั้น ไม่มี scripts"* ซึ่งใช้ได้กับ `uat` เท่านั้นแล้ว ไม่ใช่ `production`
· เหตุผลที่ยอมเปิดคือเส้นเขียน production ต้องรันในคอนเทนเนอร์ production เท่านั้น
(DB ไม่ publish port ออกมา) และด่าน ⑧ ของ `scripts/_production_gate.py` ตรวจว่า
`scripts/` ที่ mount เข้ามาตรง sha กับ `IMAGE_TAG` เสมอ (กันการันจาก branch อื่น) —
`project-gotchas` §7 ยังห้าม `COPY scripts/` เข้า Dockerfile เหมือนเดิม (เหตุผลข้อ
"สคริปต์ปฏิเสธจะรันบน production อยู่แล้ว" ไม่จริงแล้ว แต่ "build once · CSV ข้อมูล
จริง" ยังจริง — ดูสกิลนั้น)

🔴 **`IMAGE_TAG` ในคอนเทนเนอร์มาจาก `environment:` ของ compose ไม่ใช่จาก `env_file`
(`.env.production` บน host)** — critic รอบ 1 ของ INF-44 (H-3) จับได้ว่าไฟล์
`.env.production` บน host ถือค่า `IMAGE_TAG` เก่าที่เขียนไว้ครั้งก่อน (เช่น SIT ที่
เป็น short sha 9 ตัว) ซึ่งไม่ตรงกับ sha ที่กำลัง deploy รอบนี้เลย ถ้าปล่อยให้มาจาก
`env_file:` เฉย ๆ ด่าน ⑧ จะปฏิเสธทุกครั้งหลัง CI deploy จริง (เทียบ sha ผิดตัว) —
`docker-compose.production.yml` จึงประกาศ `environment: { IMAGE_TAG: ${IMAGE_TAG:?} }`
ตรง ๆ (ชนะ `env_file:` เสมอตาม compose precedence) ให้ `export IMAGE_TAG` ของ
`deploy.sh` (= full git sha) เป็นค่าจริงที่คอนเทนเนอร์เห็น · ตรวจซ้ำ:
`rendered["services"]["app"]["environment"]["IMAGE_TAG"]` ต้องเท่ากับค่าที่ส่งเข้า
`--env-file` ตอน render (`tests/unit/test_compose_production.py::test_image_tag_comes_from_deploy_env_not_env_file`)

`:ro` ตั้งใจสำหรับ `scripts` เสมอทุก env — สคริปต์ที่ *เขียน* ไฟล์ (`make_review_sheet.py`)
ต้องรันบน host เท่านั้น ที่ mount เข้าไปคือฝั่งที่เขียน DB (`apply_suggestions.py`)
ซึ่งรันในคอนเทนเนอร์ได้เลย:
`docker compose -p posternung-sit ... exec app python scripts/seed/apply_suggestions.py --target sit`

**ตรวจซ้ำว่า production mount ครบตามตารางข้างบน** (ทำทุกครั้งที่แตะ volume ของ compose):

```bash
docker compose -f docker-compose.yml -f docker-compose.production.yml \
  --env-file <env-ปลอมใน-scratchpad> config --format json \
  | python3 -c "import sys,json;v=json.load(sys.stdin)['services']['app']['volumes'];print(len(v),sum('scripts' in str(x) for x in v))"
# ต้องได้ "6 1" — 6 volume ทั้งหมด มี scripts อยู่ 1 ตัว (ทดสอบจริงด้วย
# tests/unit/test_compose_production.py — เทสนั้น render จริงผ่าน docker compose config
# ไม่ได้เดาตัวเลข ถ้าตัวเลขในสกิลนี้กับเทสไม่ตรงกัน ให้เชื่อเทส แล้วมาแก้ที่นี่)
```

🔴 **อย่าเชื่อ `... config | grep -c scripts` เฉย ๆ** — บนเครื่อง dev คำสั่ง `config` ของ
production ล้มที่ตัวแรกของ `:?` guard ที่ไม่มีค่า (`FIREBASE_SA_HOST_PATH` เดิม ·
ตั้งแต่ INF-44 เพิ่ม `SCRIPTS_HOST_PATH` · `ENV_FILE_HOST_PATH` · `OPS_HOST_DIR` ·
`OPS_TOTP_SECRET_PATH` ที่ต้องมีค่าด้วยเช่นกัน) และของ uat ล้มที่ `.env.uat not found`
(ไฟล์อยู่บน host เท่านั้น) → `grep -c` ได้ `0` เท่ากับตอนที่ "ไม่มีจริง" ทุกประการ
ต้องดู exit code/stderr ก่อนค่อยเชื่อตัวเลข · เติมค่าปลอมของตัวแปรทั้งหมดข้างต้น
ลง env file **สำเนาใน scratchpad** เพื่อให้ render ผ่าน **ห้ามแก้ `.env.production`
จริง** (`tests/unit/test_compose_production.py` ทำแบบนี้อยู่แล้ว — ใช้เป็น reference)
· uat พิสูจน์แบบ static พอ (ไฟล์ `docker-compose.uat.yml` ไม่มีคำว่า `scripts` และ
base ไม่ประกาศ `volumes` ให้ `app`)

## 🔴 image เก่ากว่า migration = ล้มเงียบ · ต้องรันด่านนี้เสมอ

`Dockerfile` COPY `alembic/` เข้า image **ตอน build** → image ที่ deploy ไปแล้วรู้จัก
revision เท่าที่ตอนนั้นมี · ถ้าโค้ดมี migration ใหม่กว่า แล้วสั่ง

```bash
docker exec posternung-sit-app alembic upgrade head    # ← exit 0 เสมอ
```

**มันจะจบเงียบ ๆ สำเร็จ** เพราะ alembic ในคอนเทนเนอร์ *ไม่เห็นไฟล์ revision ใหม่*
จึงถือว่าถึง head แล้วจริง ๆ — ไม่มี error ไม่มี warning

⚠️ **ซ้ำร้าย `CMD` ของ image รัน `alembic upgrade head` ตอน start อยู่แล้ว** คำสั่ง
ที่คนสั่งตามทีหลังจึงเป็น no-op เสมอ → **"migrate ไปแล้ว" กับ "image ไม่รู้จัก
migration ใหม่" มี output เหมือนกันเป๊ะ แยกจากกันไม่ได้เลย**

```bash
./venv/bin/python scripts/check_container_migrations.py posternung-sit-app
```

## ด่านคู่กัน — แอดมินต้องเข้าได้ทางเดียวคือ google

```bash
./venv/bin/python scripts/check_admin_providers.py posternung-sit-app
```

**รันคู่กับด่าน migration ข้างบนทุกครั้งที่ deploy** — สองข้อนี้ตอบคนละคำถามแต่ต้อง
เขียวคู่กันถึงจะถือว่า environment นั้นอยู่ในสภาพที่ตั้งใจ

สิทธิ์แอดมินถูกคุ้มครองด้วย **Google 2-Step Verification** ของบัญชีเจ้าของ ซึ่งครอบ
**เฉพาะเส้น `google`** · backend รับ 3 provider และผูก provider ใหม่เข้า user row เดิม
เมื่อ uid ตรงหรือ email ที่ verified แล้วตรงกัน ⇒ วันที่บัญชีแอดมินมีทางเข้าที่สอง
การป้องกันเสื่อมลง **โดยไม่มี error ไม่มีเทสแดง ไม่มีอะไรเปลี่ยนบนหน้าจอ**
เหตุผลเต็มอยู่ที่ **ADR-0031 Amendment 1** — ห้ามเล่าซ้ำที่นี่

| exit | แปลว่า |
|---|---|
| `0` | ทุกแอดมินมี provider = `{google}` พอดี (หรือยังไม่มีแอดมินเลย ซึ่งถูกต้องก่อน `grant_admin.py`) |
| `1` | พบแอดมินที่มีทางเข้าอื่น หรือไม่มี provider เลย |
| `2` | **ตรวจไม่ได้** — ห้ามอ่านว่าผ่าน (ทรงเดียวกับ `check-contract-drift.py` ของ INF-31) |

🔴 **รันบน GitHub CI ไม่ได้** — CI คลาวด์เข้าถึง DB ของ sit/production ที่อยู่ใน docker
บนเครื่องเจ้าของไม่ได้ · ใส่ไว้ใน workflow = ได้ด่านที่ดูเหมือนมีแต่ไม่เคยทำงาน
⚠️ และมันเป็น **ตัวตรวจจับ ไม่ใช่ตัวป้องกัน** — ตัวป้องกันคือด่านใน `grant_admin.py`
ที่รันทุกครั้งที่ให้สิทธิ์ (exit 4) · ช่วงระหว่าง deploy สองครั้งไม่มีใครเฝ้า **ยอมรับ
ข้อจำกัดนี้อย่างรู้ตัว ไม่ใช่มองข้าม**

เทียบสามฝั่ง — โค้ดบน host · image ในคอนเทนเนอร์ · `alembic_version` ของ DB —
ต้องตรงกันหมดถึง exit 0 · **เทียบด้วยรายชื่อ revision ทั้งชุด ไม่ใช่แค่ head**
เพราะ head เป็นค่าที่ *เปลี่ยน* ไม่ใช่ค่าที่ *สะสม* การเทียบเฉพาะ head บอกได้แค่ว่า
"ต่างกัน" ไม่ได้บอกว่า image **เก่ากว่า** หรือ **คนละสาย** ซึ่งคนละทางแก้

| exit | อาการ | ทางแก้ |
|---|---|---|
| `IMAGE_BEHIND_CODE` | image เก่ากว่าโค้ด — **เคสที่ BL-88 มีไว้จับ** | build ใหม่ + `up -d --force-recreate` · **ห้ามสั่ง upgrade ซ้ำแล้วเชื่อว่าผ่าน** |
| `IMAGE_AHEAD_OF_CODE` | กำลัง deploy ของเก่าทับของใหม่ / checkout ผิด branch | หยุดก่อน |
| `DIVERGED` | rebase/merge เขียน migration ทับกัน | ดูด้วยมือ |
| `DB_AHEAD_OF_IMAGE` | DB ถูก migrate ด้วยโค้ดใหม่กว่า | deploy image ที่ตรงกับ DB · **ห้าม downgrade** |
| `DB_NOT_MIGRATED` / `DB_BEHIND_IMAGE` | `CMD` ล้ม | `docker logs` |
| `IMAGE_HAS_NO_MIGRATIONS` | ชี้คอนเทนเนอร์ผิดตัว หรือ image build ผิด | — |

✅ **`.github/scripts/deploy.sh` เรียกด่านนี้ให้เองหลัง `up -d` ทุก env** (`--wait 90`
รอ `CMD` migrate ให้จบก่อนตัดสิน) — deploy ผ่าน CI จึงไม่ต้องพึ่งว่าใครจำได้
· รันมือเองยังจำเป็นตอนแตะคอนเทนเนอร์นอกเส้นทาง deploy

## Firebase credential ต่อ environment

โค้ด (`_ensure_firebase_app()`) รองรับ 2 ทาง — เข้าใจผิดกันบ่อยว่าเป็นตัวเดียวกัน:

| ตัวแปร | อยู่ที่ไหน | ความหมาย |
|---|---|---|
| `FIREBASE_SERVICE_ACCOUNT_PATH` | ใน `.env.<env>`, ไปโผล่เป็น env ของ **container** | path **ในคอนเทนเนอร์** ที่แอปอ่านไฟล์ credential (เช่น `/run/secrets/firebase-sa.json`) |
| `FIREBASE_SA_HOST_PATH` | ใน `.env.<env>` เช่นกัน แต่ใช้ตอน **interpolate compose file** (ไม่ใช่ env ของ container) | path **บน host** ที่มีไฟล์จริง ให้ compose เอาไป bind-mount |

ตั้งแค่ 2 ตัวนี้ไม่พอ — ต้องมี **`FIREBASE_PROJECT_ID`** ด้วย ไม่งั้น guard ใน
`firebase_login()` เห็นว่า project ID ว่างแล้วคืน 503 ทั้งที่ mount ไฟล์ credential
ถูกต้องแล้ว (503 กับ "mount ไม่ครบ" หน้าตาเหมือนกันจากมุมมอง client แต่คนละสาเหตุ)

**สัญญาณตรวจเร็วว่า credential โหลดสำเร็จ** — ยิง `/auth/firebase` ด้วย token มั่ว:
- **`401 OAUTH_TOKEN_INVALID`** = credential โหลดสำเร็จ (verify แล้วปฏิเสธ token ปลอม)
- **`503 OAUTH_PROVIDER_NOT_CONFIGURED`** = ยังไม่เห็น credential หรือ `FIREBASE_PROJECT_ID`

**production ใช้ Firebase project `posternung`, sit local ใช้ `posternung-sit`** —
คนละ project แยกกันตั้งใจ **ห้ามเอา credential ของ production มาทดสอบที่อื่นเด็ดขาด**

## Production: topology จริง (ตรวจจาก server แล้ว)

Deploy ไม่ได้ใช้ compose file ที่วางอยู่บน production host — CI checkout โค้ดสดบน
runner แล้วสั่ง `docker compose` ผ่าน **docker context ที่ชี้ไป SSH** เข้า
production daemon (`DOCKER_CONTEXT` ใน `.github/scripts/deploy.sh`) compose file
และ logic ที่ใช้จริงมาจาก runner ทั้งหมด

**ผลที่ตามมา: แก้ compose file ที่วางอยู่บน `/opt/posternung` (host) ไม่มีผลต่อ
deploy รอบถัดไปเลย** — โฟลเดอร์นั้นเป็นแค่ checkout เก่าที่ค้างไว้ ใช้เก็บ
`.env.production` (ที่ CI `scp` ไปอ่านตอน deploy) กับ `secrets/` เท่านั้น

🔴 **กลับด้านกัน: `.env.production` มีทางเดียวคือมาจาก host** — ไม่มีอยู่ในรีโป
ไม่เคยถูก push ขึ้นไป และไฟล์ชื่อเดียวกันบนเครื่อง dev เป็นของ local ล้วน ๆ
→ **เพิ่ม required setting ตัวใหม่เมื่อไหร่ ต้อง SSH ไปเติมใน
`/opt/posternung/.env.production` เองก่อน merge เข้า `master`**
การเห็นค่านั้นอยู่ใน `.env.production` บนเครื่องตัวเอง **พิสูจน์อะไรไม่ได้เลย**
และไม่มี CI ตัวไหนจับให้ (`develop` ไม่ผูก deploy job · job `test` ใช้ `env:`
ของตัวเองคนละชุด) ลืมแล้วจะรู้ตอน container crash-loop หลัง merge

`deploy.sh` มี guard เช็คว่ามีบรรทัด `MEDIA_BASE_URL=` ที่ไม่ว่างในไฟล์ที่ `scp`
มาแล้ว ก่อนสั่ง `docker compose up` — ล้ม **ก่อน** deploy พร้อมข้อความชัดแทนที่จะ
crash หลัง deploy · **เป็นการเช็ครายคีย์แบบ hardcode ไม่ใช่ลิสต์ที่อ่านอัตโนมัติ**
เพิ่ม required setting ตัวใหม่เมื่อไหร่ ต้องเพิ่ม `grep` อีกอันเองที่นั่น
· guard นี้เช็คแค่ "มีบรรทัดไม่ว่าง" ไม่ได้ตรวจว่าค่าถูกรูปแบบ (`KEY=""` ยังหลุด) —
ตัว validate เต็มอยู่ที่ `app/core/config.py` ตอน boot

`deploy.sh` ตั้ง `export COMPOSE_PROJECT_NAME="posternung"` เองเสมอ — ถ้าจะรัน
สคริปต์นี้ด้วยมือ (ไม่ผ่าน CI) ต้อง export ตัวแปรนี้ก่อนเรียก ไม่งั้น compose
project name จะมาจาก basename ของ working directory แทน แล้ว deploy จะมองว่าเป็น
คนละ stack กับที่รันอยู่จริง → พยายามสร้าง container ชื่อซ้ำ →
`Conflict. The container name "..." is already in use`

Traffic เข้าถึง production ผ่าน Cloudflare Tunnel (`cloudflared`, systemd service
บน host) ไป `api.posternung.com` — ไม่ได้ expose port ตรงจาก droplet

`deploy-production` job ค้างที่ `waiting` จนกว่าจะมีคนกด approve ใน GitHub Actions
UI (required reviewer) — **ห้ามพยายามข้ามหรือ approve แทนผู้ใช้**

### Media bucket ของ production ‹2026-10-27 · `INF-54` · ADR-0006 Amendment 1›

- production มี R2 bucket **ของตัวเอง** แยกจาก SIT · `MEDIA_BASE_URL=https://media.posternung.com`
  (ก่อน 27 ต.ค. production ชี้ `media-sit` = bucket ของ SIT) · SIT ยังเป็น `media-sit.posternung.com`
- **`.env.production` มีแค่ `MEDIA_BASE_URL` — ไม่มี `R2_*`** (A1-D2) · app อ่านรูปผ่าน URL เท่านั้น
  ไม่ได้เขียน bucket · ตรวจได้ด้วย `docker exec posternung-production-app printenv | grep -c '^R2_'` ต้องได้ `0`
  · lane photo อัปรูปจากเครื่องผู้ดูแล credential ไม่ขึ้น host เลย (ADR-0015 A10 · `scripts/seed/README.md` §เส้นที่ 8)
- **เปลี่ยน `MEDIA_BASE_URL` = แก้ไฟล์บน host แล้ว re-run job `deploy-production` ของ release ที่ deploy อยู่**
  (job `scp` ไฟล์ใหม่มาทุก attempt → `compose up -d` recreate app) · `docker restart` **ไม่พอ** เพราะ env
  อ่านตอน create · ลำดับเต็ม (backup → sed → diff → re-run → ตรวจ · ROLLBACK แยก section) อยู่ใน workspace
  `docs/runbooks/production-media-bucket.md`
- ยืนยันว่า app ถูกสร้างใหม่จริงจาก `docker inspect -f '{{.Created}}' posternung-production-app` ไม่ใช่จาก
  job เขียว · re-run รอบหนึ่งของวันนั้น recreate `db` ด้วยโดยยังไม่รู้สาเหตุ (workspace `BL-179`)

## ตรวจสุขภาพ production แบบปลอดภัย

SSH เข้า production host ได้เพื่ออ่านสถานะ (read-only) — ห้ามแก้อะไรโดยไม่ถามก่อน
และห้าม dump ค่า secret ออกมาแสดง:

```bash
ssh deploy@<prod-host> 'docker ps --format "{{.Names}}\t{{.Status}}"'
ssh deploy@<prod-host> 'docker inspect posternung-production-app --format "{{.Config.Image}}"'
# เช็คว่ามี key credential ตั้งไว้ — เช็คแค่ "มีบรรทัดนี้ไหม" ไม่ cat ค่า:
ssh deploy@<prod-host> 'grep -c "^FIREBASE_SERVICE_ACCOUNT_PATH=" /opt/posternung/.env.production'
curl -s -o /dev/null -w "%{http_code}\n" https://api.posternung.com/health
```

ถ้าจำเป็นต้องยิง `/auth/firebase` จริงเพื่อยืนยัน credential (ดู §Firebase ด้านบน)
ใช้ **token มั่วเท่านั้น** — อย่าใช้ token จริงของ user ผ่าน production API โดยไม่มี
เหตุผลชัดเจน
