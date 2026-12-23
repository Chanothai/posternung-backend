"""ใบรายการของเส้นที่ 8 (รูป) — รูปแบบไฟล์ที่ **ขั้นอัป** เขียนและ **ขั้นเขียนแถว** อ่าน

ADR-0015 **Amendment 10 (A10-D2)** · INF-59 · เส้นที่ 8 แยกเป็นสองขั้นคนละเครื่อง:
`photo_upload.py` (เครื่องผู้ดูแล · Pillow + boto3 · ไม่ต่อ DB) → ไฟล์นี้ → `photo_entry.py`
(ในคอนเทนเนอร์ app · ไม่มี Pillow/boto3 · ต่อ DB)

🔴 **stdlib ล้วน ห้าม import `app.*` / Pillow / boto3** — สองฝั่งต้อง import ไฟล์นี้ได้ในที่ที่
อีกฝั่งไม่มีของ (เครื่องผู้ดูแลไม่มี Settings ของ app · คอนเทนเนอร์ไม่มี Pillow) · มีเทสล็อก

`parse_manifest()` **fail-closed ทั้งไฟล์** — ใบรายการที่คนแก้มือ/ก๊อปผิดต้องถูกปฏิเสธก่อนแตะ
เครือข่ายหรือ DB ไม่ใช่เขียนครึ่งทาง · ความหมายของ key และแถบ `sort_order` ไม่เขียนซ้ำที่นี่
→ `ADR-0006` D2 · `ADR-0026` D5
"""

from __future__ import annotations

import csv
import io
import re
import urllib.error
import urllib.request
import uuid
from dataclasses import dataclass
from pathlib import Path

from scripts.seed._shared import PrecheckError

# ADR-0026 D5 — แถบของ sort_order ต่อ kind · ต้องตรง `ck_poster_images_sort_order_band`
# (app/models/poster.py) เป๊ะ — ถ้าไม่ตรง แถวถูก DB ปฏิเสธตอน INSERT (พังดังดีกว่าเรียงผิดเงียบ ๆ)
BAND_SIZE = 100
BANDS: dict[str, int] = {"FRONT": 0, "BACK": 100, "DEFECT": 200}

KEY_EXTENSIONS = (".jpg", ".png")

MANIFEST_COLUMNS = (
    "poster_uuid",
    "kind",
    "sort_order",
    "is_primary",
    "storage_key",
    "sha256",
    "bytes",
    "width_px",
    "height_px",
)

_SHA256 = re.compile(r"^[0-9a-f]{64}$")

USER_AGENT = "posternung-photo-lane"
FETCH_TIMEOUT_SECONDS = 30


def build_storage_key(
    poster_id: uuid.UUID, sort_order: int, sha256: str, extension: str
) -> str:
    """`posters/public/{uuid}/{NN}-{sha256[:32]}{ext}` — ADR-0006 **D2**

    `sha256` = hash ของ **ไบต์ที่อัปขึ้น bucket จริง** (หลังล้าง EXIF/หมุนแล้ว) ไม่ใช่ของไฟล์
    ต้นทาง · เหตุผล: (1) key กับเนื้อ object ผูกกันหนึ่งต่อหนึ่ง ขั้นเขียนแถวจึงตรวจได้เองว่า
    key ตรงกับ sha256 ในใบรายการ (2) `Cache-Control: immutable` — ถ้า Pillow เวอร์ชันใหม่
    encode ไบต์ต่างไป ไฟล์เดิมจะได้ key ใหม่ ไม่ใช่เขียนทับ object ที่ CDN แคชไว้ถาวรแล้ว
    (dry-run เห็นเป็นลบ+เพิ่ม ไม่เงียบ) · Pillow เวอร์ชันเดิม + ไฟล์เดิม = ไบต์เดิม = key เดิม
    """
    return f"posters/public/{poster_id}/{sort_order:02d}-{sha256[:32]}{extension}"


@dataclass(frozen=True)
class ManifestEntry:
    poster_id: uuid.UUID
    kind: str
    sort_order: int
    is_primary: bool
    storage_key: str
    sha256: str
    size_bytes: int
    width_px: int
    height_px: int


def write_manifest(path: Path, entries: list[ManifestEntry]) -> None:
    """เขียนใบรายการ — **ไม่เขียนทับไฟล์ที่มีอยู่** (`x`) · ใบที่คนตรวจแล้วหายเงียบไม่ได้"""
    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(MANIFEST_COLUMNS)
    for entry in sorted(entries, key=lambda e: (str(e.poster_id), e.sort_order)):
        writer.writerow(
            [
                str(entry.poster_id),
                entry.kind,
                entry.sort_order,
                "true" if entry.is_primary else "false",
                entry.storage_key,
                entry.sha256,
                entry.size_bytes,
                entry.width_px,
                entry.height_px,
            ]
        )
    try:
        with path.open("x", encoding="utf-8", newline="") as fh:
            fh.write(buffer.getvalue())
    except FileExistsError:
        raise PrecheckError(
            f"`{path}` มีอยู่แล้ว — ไม่เขียนทับใบรายการ (ลบเองถ้าตั้งใจทำรอบใหม่)"
        ) from None


def _fail(lineno: int, message: str) -> PrecheckError:
    return PrecheckError(f"ใบรายการ บรรทัด {lineno}: {message}")


def _positive_int(raw: str, lineno: int, column: str) -> int:
    if not raw.isascii() or not raw.isdigit() or int(raw) <= 0:
        raise _fail(lineno, f"`{column}` ต้องเป็นจำนวนเต็มบวก (ได้ {raw!r})")
    return int(raw)


def parse_manifest(raw: bytes) -> list[ManifestEntry]:
    """อ่านใบรายการ → รายการที่ตรวจครบแล้ว · ผิดข้อใดข้อหนึ่ง = `PrecheckError` ทั้งไฟล์

    ตรวจ: header ตรงเป๊ะ · uuid รูปแบบมาตรฐาน · kind ∈ แถบ · sort_order อยู่ในแถบของ kind ·
    key = สิ่งที่ `build_storage_key()` ประกอบจาก (uuid, sort_order, sha256, นามสกุล) ·
    ไม่มี key/ลำดับซ้ำ · ต่อใบ: มี FRONT · ลำดับในแถบนับจากต้นแถบต่อเนื่อง ·
    รูปนำมีหนึ่งรูปและเป็น FRONT ตัวแรก (sort_order ต่ำสุด)
    """
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise PrecheckError("ใบรายการไม่ใช่ UTF-8") from None
    reader = csv.reader(io.StringIO(text, newline=""))
    rows = list(reader)
    if not rows or tuple(rows[0]) != MANIFEST_COLUMNS:
        raise PrecheckError(
            "ใบรายการ header ไม่ตรง — ต้องเป็น: " + ",".join(MANIFEST_COLUMNS)
        )
    entries: list[ManifestEntry] = []
    for lineno, cells in enumerate(rows[1:], start=2):
        if not any(cell.strip() for cell in cells):
            continue
        if len(cells) != len(MANIFEST_COLUMNS):
            raise _fail(
                lineno, f"ต้องมี {len(MANIFEST_COLUMNS)} คอลัมน์ (ได้ {len(cells)})"
            )
        row = dict(zip(MANIFEST_COLUMNS, cells, strict=True))
        try:
            poster_id = uuid.UUID(row["poster_uuid"])
        except ValueError:
            raise _fail(
                lineno, f"poster_uuid ไม่ใช่ UUID ({row['poster_uuid']!r})"
            ) from None
        if str(poster_id) != row["poster_uuid"]:
            raise _fail(lineno, "poster_uuid ต้องเป็นรูปแบบมาตรฐานตัวพิมพ์เล็ก")
        kind = row["kind"]
        if kind not in BANDS:
            raise _fail(lineno, f"kind ต้องเป็น {' · '.join(BANDS)} (ได้ {kind!r})")
        sort_order_raw = row["sort_order"]
        if not sort_order_raw.isascii() or not sort_order_raw.isdigit():
            raise _fail(lineno, f"sort_order ไม่ใช่จำนวนเต็ม ({sort_order_raw!r})")
        sort_order = int(sort_order_raw)
        if not BANDS[kind] <= sort_order < BANDS[kind] + BAND_SIZE:
            raise _fail(lineno, f"sort_order {sort_order} อยู่นอกแถบของ {kind}")
        if row["is_primary"] not in ("true", "false"):
            raise _fail(lineno, "is_primary ต้องเป็น true หรือ false")
        sha256 = row["sha256"]
        if not _SHA256.match(sha256):
            raise _fail(lineno, "sha256 ต้องเป็น hex ตัวพิมพ์เล็ก 64 ตัว")
        key = row["storage_key"]
        extension = Path(key).suffix
        if extension not in KEY_EXTENSIONS:
            raise _fail(lineno, f"storage_key ต้องลงท้าย {' · '.join(KEY_EXTENSIONS)}")
        if key != build_storage_key(poster_id, sort_order, sha256, extension):
            raise _fail(
                lineno,
                "storage_key ไม่ตรงกับ (poster_uuid, sort_order, sha256) ของแถวเดียวกัน",
            )
        entries.append(
            ManifestEntry(
                poster_id=poster_id,
                kind=kind,
                sort_order=sort_order,
                is_primary=row["is_primary"] == "true",
                storage_key=key,
                sha256=sha256,
                size_bytes=_positive_int(row["bytes"], lineno, "bytes"),
                width_px=_positive_int(row["width_px"], lineno, "width_px"),
                height_px=_positive_int(row["height_px"], lineno, "height_px"),
            )
        )
    if not entries:
        raise PrecheckError("ใบรายการไม่มีแถวข้อมูล")
    _check_per_poster(entries)
    return entries


def _check_per_poster(entries: list[ManifestEntry]) -> None:
    by_poster: dict[uuid.UUID, list[ManifestEntry]] = {}
    for entry in entries:
        by_poster.setdefault(entry.poster_id, []).append(entry)
    for poster_id, group in by_poster.items():
        fronts = sorted(e.sort_order for e in group if e.kind == "FRONT")
        if not fronts:
            raise PrecheckError(
                f"ใบ {poster_id}: ไม่มีรูป FRONT — ทุกใบต้องมีรูปหน้าอย่างน้อยหนึ่งรูป "
                "(BR-06 · ADR-0026 D8)"
            )
        for kind, start in BANDS.items():
            orders = sorted(e.sort_order for e in group if e.kind == kind)
            if orders != list(range(start, start + len(orders))):
                raise PrecheckError(
                    f"ใบ {poster_id}: sort_order ของ {kind} ต้องนับจากต้นแถบ ({start}) "
                    f"ต่อเนื่องไม่ซ้ำ (ได้ {orders})"
                )
        primaries = [e for e in group if e.is_primary]
        if (
            len(primaries) != 1
            or primaries[0].kind != "FRONT"
            or primaries[0].sort_order != fronts[0]
        ):
            raise PrecheckError(
                f"ใบ {poster_id}: รูปนำต้องมีหนึ่งรูปและเป็น FRONT ตัวแรก (sort_order {fronts[0]})"
            )


def fetch(url: str, *, limit: int) -> bytes:
    """GET ทาง URL สาธารณะ (stdlib — image ของ app ไม่มี httpx) · อ่านไม่เกิน `limit`+1 ไบต์

    กัน object ผิดตัวที่ใหญ่ผิดปกติไม่ให้ถูกโหลดทั้งก้อน · ผู้เรียกเทียบ sha256 เอง (เกิน limit
    = ไม่มีทางตรง) · ข้อความ error ไม่ใส่ข้อความของ library (อาจมี URL เต็ม)
    """
    # 🔴 ต้องตั้ง User-Agent เอง — Cloudflare หน้า media ตอบ 403 (error 1010) ให้ `Python-urllib/*`
    request = urllib.request.Request(
        url, headers={"Cache-Control": "no-cache", "User-Agent": USER_AGENT}
    )
    try:
        with urllib.request.urlopen(
            request, timeout=FETCH_TIMEOUT_SECONDS
        ) as response:  # noqa: S310
            return response.read(limit + 1)
    except urllib.error.HTTPError as exc:
        raise PrecheckError(f"GET ได้ HTTP {exc.code}") from None
    except (urllib.error.URLError, OSError) as exc:
        raise PrecheckError(f"GET ไม่สำเร็จ ({type(exc).__name__})") from None
