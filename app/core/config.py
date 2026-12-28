"""Application settings — อ่านค่าจาก .env / environment variables ผ่าน pydantic-settings.

12-Factor: config มาจาก environment เท่านั้น — build ครั้งเดียว deploy ได้ทุก env
ห้ามใส่ค่า default ที่ดูใช้งานได้จริงสำหรับ secret (JWT_SECRET ฯลฯ) — ต้องมาจาก env
"""

from typing import Annotated, Literal

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # ---- Environment (required — fail fast ถ้าขาด/ผิดค่า) ----
    ENVIRONMENT: Literal["sit", "uat", "production"]

    # ---- Database ----
    DATABASE_URL: str

    # ---- JWT / Auth ----
    JWT_SECRET: str
    JWT_ALGORITHM: str = "HS256"
    JWT_ACCESS_EXPIRE_MINUTES: int = 30
    JWT_REFRESH_EXPIRE_DAYS: int = 7

    # ---- Reservation (F3 — ยังไม่มี consumer, เตรียม config ไว้) ----
    RESERVE_TTL_MINUTES: int = 15

    # ---- ตัวปล่อยการจองที่หมดเวลา (ADR-0034 Amendment 1 A1-D3 · INF-61) ----
    # คาบเป็นวินาที · `0` = ปิด (default ในโค้ด) · compose ของ SIT/production ให้ค่าเริ่ม 60
    # ความถูกต้องไม่ขึ้นกับคาบ — คาบกำหนดแค่ว่าป้าย "จองอยู่" ค้างเกินเวลาได้นานเท่าไร
    RESERVATION_RELEASE_INTERVAL_SECONDS: int = Field(default=0, ge=0)

    # ---- ยกเลิกออร์เดอร์ที่ไม่ชำระ (ADR-0034 Amendment 2 A2-D2 · INF-62) ----
    # ช่วงรอเป็นนาทีนับจากกำหนดชำระ · 🔴 `0` = **ปิดขั้นยกเลิก ไม่ใช่ยกเลิกทันที** (default ในโค้ด)
    # · compose ของ SIT/production ให้ค่าเริ่ม 60 · รันในลูปของตัวปล่อยการจอง ⇒
    # `RESERVATION_RELEASE_INTERVAL_SECONDS=0` ปิดขั้นนี้ด้วย
    UNPAID_ORDER_CANCEL_GRACE_MINUTES: int = Field(default=0, ge=0)

    # ---- Rate limit ของเส้นจอง (ADR-0037 D3 · D6 · มติเจ้าของ 2026-09-15 ที่ GATE 3) ----
    # 🔴 **นี่คือบ้านเดียวของตัวเลขนี้** — ห้ามก๊อปไปเขียนซ้ำใน decorator หรือในเทส
    # (รอบแรกของ SCR-07 เลข `10` ถูกก๊อปไว้ 3 ที่ และ `code-critic` จับได้ว่าถ้าปรับอัตรา
    # วันหน้า เทสจะเขียวหลอกหรือแดงโดยไม่มีใครรู้ว่าทำไม)
    #
    # 🔴 **rate limit กัน "รัว" ไม่ได้กัน "ล็อกค้าง" — ห้ามให้ใครอ่านว่ามันปิดช่องล็อกฟรีได้**
    # ‹มติเจ้าของ 2026-09-15› ของที่กันการยึดโปสเตอร์จริงคือ **เพดาน active reservation
    # ต่อผู้ใช้ (3 ใบ) + TTL 60 นาที** ซึ่งอ่านจาก `platform_settings` และเป็นกติกาธุรกิจ
    # · ส่วนการที่คนคนเดียวล็อกใบไหนก็ได้ซ้ำไม่จำกัดโดยไม่เสียอะไร คือ **BR-B4
    # (ล็อก 24 ชม.) ซึ่งเป็นเงื่อนไข Launch ของ `ADR-0035` D7 ข้อ 3 ไม่ใช่ของตัวนี้**
    # ⇒ ปรับเลขสองตัวข้างล่างให้สูงหรือต่ำแค่ไหนก็ไม่ปิดช่องนั้น
    #
    # **ทำไม 5/minute + 30/hour** — ผู้ซื้อจริงไม่จอง 5 ใบต่างกันภายในนาทีเดียว
    # เพดานรายชั่วโมงกันการยิงช้า ๆ ยาว ๆ ที่ลอดเพดานรายนาทีไปได้
    # · ทั้งคู่คีย์ด้วย `user_id` ไม่ใช่ IP (ADR-0037 **D6**)
    RESERVE_RATE_LIMIT_PER_MINUTE: int = 5
    RESERVE_RATE_LIMIT_PER_HOUR: int = 30

    @property
    def reserve_rate_limit(self) -> str:
        """สตริงอัตราที่ `slowapi` กิน — สองเพดานคั่นด้วย `;` ต้องผ่านทั้งคู่."""
        return (
            f"{self.RESERVE_RATE_LIMIT_PER_MINUTE}/minute;"
            f"{self.RESERVE_RATE_LIMIT_PER_HOUR}/hour"
        )

    # ---- Rate limit ของเส้นแจ้งโอน (ADR-0035 A12-D5 · ADR-0037 D3/D6) ----
    # 🔴 บ้านเดียวของตัวเลขนี้ ‹ห้ามก๊อปไปที่ decorator หรือเทส› · คีย์ราย `user_id` ไม่ใช่ IP
    # · เหตุผลที่ rate limit กัน "รัว" ไม่ได้กัน "ล็อกค้าง" อ่านที่ comment ของ `RESERVE_*` ข้างบน
    # (เส้นนี้กดซ้ำได้ผลเดิมอยู่แล้ว ตัวนับจึงกันแค่การยิงรัว ไม่ได้กันความถูกต้อง)
    PAYMENT_CLAIM_RATE_LIMIT_PER_MINUTE: int = 5
    PAYMENT_CLAIM_RATE_LIMIT_PER_HOUR: int = 20

    @property
    def payment_claim_rate_limit(self) -> str:
        """สตริงอัตราที่ `slowapi` กิน — สองเพดานคั่นด้วย `;` ต้องผ่านทั้งคู่."""
        return (
            f"{self.PAYMENT_CLAIM_RATE_LIMIT_PER_MINUTE}/minute;"
            f"{self.PAYMENT_CLAIM_RATE_LIMIT_PER_HOUR}/hour"
        )

    # ---- เงื่อนไขการซื้อขาย (ADR-0038 D3 · SCR-08 AC-19) ----
    # 🔴 **บ้านเดียวของ "ฉบับปัจจุบัน"** — แอปส่งฉบับของเนื้อความที่ตัวเองแสดงมากับ `POST /orders`
    # ไม่ตรง = 409 `TERMS_VERSION_MISMATCH` · เปลี่ยนฉบับ = ปล่อยแอปก่อน แล้วค่อยเปลี่ยนค่านี้
    # (ADR-0038 §Consequences) · เนื้อความอยู่ในแอป ไม่ใช่ที่นี่ (D4)
    TERMS_VERSION: str = Field(default="beta-1", min_length=1, max_length=32)

    # ---- Media (ADR-0006) ----
    # CDN/โดเมนสำหรับประกอบ URL รูปจาก poster_images.storage_key (ดู app/core/media.py)
    # ไม่ใช่ secret แต่ required — misconfig ต้อง fail fast ตอน boot ไม่ใช่ส่ง URL พังเงียบๆ
    # (ค่าว่างหรือไม่มี scheme ต้อง reject ตอน boot — ดู _validate_media_base_url ด้านล่าง
    # และ ADR-0006 Alternative 7 ที่ปฏิเสธ optional default ว่างไว้ด้วยเหตุผลนี้)
    MEDIA_BASE_URL: str

    # ---- Firebase / Social login ----
    # Firebase project id ที่ mobile ใช้ (project เดียวทุก env) — เป็น audience ของ
    # Firebase ID token ที่ verify. ไม่ใช่ secret (public) แต่ต้องตั้งให้ตรง; ว่าง →
    # endpoint คืน 503 ชัดเจนแทนที่จะข้าม audience check เงียบๆ (ดู auth_service.google_login)
    FIREBASE_PROJECT_ID: str = ""

    # Firebase service account credential (เนื้อ JSON ทั้งก้อนเป็น string) — **secret**
    # ได้จาก Firebase console → Project settings → Service accounts → Generate new
    # private key. firebase-admin ใช้ init app เพื่อ verify_id_token (+ check_revoked)
    # ว่าง → firebase_login คืน 503 OAUTH_PROVIDER_NOT_CONFIGURED (เหมือน FIREBASE_PROJECT_ID)
    # ใช้เป็น fallback สำหรับ dev/test เป็นหลัก — prod แนะนำ ..._PATH ข้างล่างแทน
    FIREBASE_SERVICE_ACCOUNT_JSON: str = ""

    # Path ไปยังไฟล์ service account JSON (best practice ฝั่ง prod) — key ไม่อยู่ใน env
    # จึงไม่โผล่ใน `docker inspect .Config.Env`/env dump. ตั้งค่านี้คู่กับ read-only
    # bind-mount ไฟล์เข้า container (ดู docker-compose.production.yml). ถ้าตั้ง PATH นี้
    # จะถูกใช้ก่อน ..._JSON เสมอ (ดู auth_service._ensure_firebase_app)
    FIREBASE_SERVICE_ACCOUNT_PATH: str = ""

    # ---- CORS ----
    # NoDecode = ข้าม JSON-decode ของ pydantic-settings ให้ raw string ถึง validator
    # (env var เป็น comma-separated ไม่ใช่ JSON)
    CORS_ORIGINS: Annotated[list[str], NoDecode] = []

    # ---- App ----
    DEBUG: bool = False
    DOCS_ENABLED: bool = True

    @field_validator("MEDIA_BASE_URL")
    @classmethod
    def _validate_media_base_url(cls, v: str) -> str:
        """ค่าว่างหรือไม่มี scheme http(s):// ต้อง fail fast ตอน boot — ไม่งั้น
        `build_media_url()` (app/core/media.py) ต่อ URL relative หรือขยะพังเงียบๆ
        ออกไปตอน serialize (ขัดกับ `format: uri` ที่ contract ประกาศไว้). นี่คือฉากที่
        ADR-0006 Alternative 7 ปฏิเสธไปแล้ว (boot ผ่านแล้วส่ง URL พังเงียบๆ)."""
        if not v.startswith(("http://", "https://")):
            raise ValueError(
                "MEDIA_BASE_URL ต้องเป็น URL ที่มี scheme http:// หรือ https:// "
                f"(ได้ค่า: {v!r})"
            )
        return v

    @field_validator("CORS_ORIGINS", mode="before")
    @classmethod
    def _split_cors_origins(cls, v: object) -> object:
        """รองรับค่าจาก env เป็น comma-separated string (pydantic-settings default
        บังคับ JSON สำหรับ list ซึ่งไม่สะดวกกับ env var)."""
        if isinstance(v, str):
            return [origin.strip() for origin in v.split(",") if origin.strip()]
        return v

    @model_validator(mode="after")
    def _enforce_production_safety(self) -> "Settings":
        """Guardrail รวมศูนย์ที่ config layer (ไม่ใช่ if env==production กระจายใน
        business logic): production ห้ามเปิด debug/docs — misconfig ต้อง fail fast
        ตอน boot ไม่ใช่หลุดขึ้น production เงียบๆ."""
        if self.ENVIRONMENT == "production":
            if self.DEBUG:
                raise ValueError("DEBUG ต้องเป็น false ใน production")
            if self.DOCS_ENABLED:
                raise ValueError("DOCS_ENABLED ต้องเป็น false ใน production")
        return self


settings = Settings()
