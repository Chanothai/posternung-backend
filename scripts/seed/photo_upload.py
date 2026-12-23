#!/usr/bin/env python3
"""เส้นที่ 8 ขั้นที่ 1 — อัปรูปขึ้น bucket แล้วเขียนใบรายการ (ADR-0015 Amendment 10 · INF-59)

    # รันบนเครื่องผู้ดูแล · ไม่ต่อ DB · ต้อง Pillow + boto3 (requirements-dev.txt)
    ./venv/bin/python scripts/seed/photo_upload.py \
        --dir <โฟลเดอร์รูป> --out <ใบรายการ.csv> --public-base-url <URL สาธารณะของ bucket>
    # เพิ่ม --commit เมื่อพร้อมอัปจริง (ต้องตั้ง R2_* ใน shell — ไม่รับทาง argv/ไฟล์)

ขั้นที่ 2 (เขียนแถวลง DB) คือ `photo_entry.py` — ขั้นตอนเต็มต่อ target อยู่ที่
`scripts/seed/README.md` §เส้นที่ 8

**หนึ่งโฟลเดอร์ = หนึ่งใบ ชื่อโฟลเดอร์คือ `poster_uuid` · ชื่อไฟล์คือชนิดของรูป** (รูปแบบที่รับ
ดู `parse_kind()`) · 🔴 **โฟลเดอร์ = รูปทั้งหมดของใบนั้นหลังรอบนี้** (A10-D3) — รูปเดิมที่ไฟล์
ไม่อยู่ในโฟลเดอร์จะถูกถอดออกจากใบตอนขั้นที่ 2

## ทำอะไรตามลำดับ (ทุกอย่างก่อน PUT ไม่แตะเครือข่าย)

1. อ่านโฟลเดอร์ → ด่านชื่อไฟล์ (fail-closed ทั้งรอบ · ไม่มี default) → ทุกใบต้องมี `front*`
2. หมุนตาม EXIF orientation แล้วล้าง EXIF/GPS ทุกไฟล์ (A10-D8 · ไม่มีโหมดข้าม) →
   `sha256` ของ**ไบต์ที่จะอัป** → key (เหตุผลที่ใช้ sha ของไบต์ที่อัป: `build_storage_key()`)
3. (เฉพาะ `--commit`) PUT → **GET กลับทาง `--public-base-url`** → sha256 ต้องตรงกับที่อัป ·
   ต้องไม่มี EXIF/GPS · กว้าง/สูงต้องตรง → ครบทุกไฟล์แล้วจึงเขียนใบรายการ
4. ล้มข้อใด = **ไม่เขียนใบรายการ** · พิมพ์ key ที่อัปไปแล้วเพื่อให้ตามเก็บได้ (ไม่มีตัวลบอัตโนมัติ)

## ตั้งใจให้ไม่มี

* ไม่มีแฟล็กเลือก target — ขั้นนี้ไม่ต่อ DB จึงไม่มีอะไรให้ตรวจ · bucket ผิด/base URL ผิดถูกจับที่ขั้น 3
  (GET ไม่เจอ) และซ้ำอีกครั้งที่ขั้นเขียนแถวทาง `MEDIA_BASE_URL` ของ target นั้น
* ไม่มี default ของ `--public-base-url` — เดา URL = ตรวจกับ CDN ผิดตัวแล้วเขียวหลอก
* ไม่มีโหมดต่อท้าย ไม่ลบ object ใน bucket

🔴 ค่า `R2_*` ไม่ถูกพิมพ์ ไม่อยู่ใน argv และไม่อยู่ในข้อความ error ที่ไหนเลย (security-baseline §2)
"""

from __future__ import annotations

import argparse
import hashlib
import io
import os
import re
import sys
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

SEED_DIR = Path(__file__).resolve().parent
REPO_ROOT = SEED_DIR.parents[1]
sys.path.insert(0, str(REPO_ROOT))

from scripts.seed._photo_manifest import (  # noqa: E402
    BANDS,
    ManifestEntry,
    build_storage_key,
    fetch,
    write_manifest,
)
from scripts.seed._shared import PrecheckError  # noqa: E402

# นามสกุลที่รับ — ตัวเล็กเท่านั้น (ADR-0026 D2: ฝั่งชื่อไฟล์เป็น lowercase)
ALLOWED_SUFFIXES = (".jpg", ".jpeg", ".png")

# ชื่อไฟล์ → kind · **lowercase เท่านั้น** และนี่คือจุดแปลงที่เดียวของทั้งระบบ (ADR-0026 D2)
_STEM = re.compile(r"^(?P<kind>front|back|defect)(?:-(?P<seq>\d{1,2}))?$")

R2_ENV = ("R2_ENDPOINT_URL", "R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY", "R2_BUCKET")
CACHE_CONTROL = "public, max-age=31536000, immutable"


def parse_kind(filename: str) -> tuple[str, int]:
    """ชื่อไฟล์ → (`kind` แบบ UPPERCASE, ลำดับในกลุ่ม) · 🔴 fail-closed ไม่มี default

    `front.jpg` → `("FRONT", 0)` · `defect-02.jpg` → `("DEFECT", 2)` · `FRONT.JPG` ไม่ผ่านโดย
    ตั้งใจ (ADR-0026 D2) · เดาผิดแปลว่ารูปตำหนิไปโผล่หน้า Home เป็นรูปหน้าใบ (D9)
    """
    path = Path(filename)
    if path.suffix not in ALLOWED_SUFFIXES:
        raise PrecheckError(
            f"`{filename}` — นามสกุลไม่รองรับ · รับเฉพาะ "
            f"{' · '.join(ALLOWED_SUFFIXES)} (ตัวเล็ก)"
        )
    matched = _STEM.match(path.stem)
    if matched is None:
        raise PrecheckError(
            f"`{filename}` — อ่านชนิดของรูปจากชื่อไฟล์ไม่ได้\n"
            "  รับเฉพาะ: front.jpg · front-NN.jpg · back.jpg · back-NN.jpg · defect-NN.jpg\n"
            "  (ตัวเล็กเท่านั้น · NN เป็นเลข 1–2 หลัก)\n"
            "  🔴 ไม่มีค่า default โดยตั้งใจ — เดาผิดแปลว่ารูปตำหนิไปโผล่หน้า Home "
            "ในฐานะรูปหน้าใบ (ADR-0026 D9) ซึ่งผู้ซื้อเห็นทันที"
        )
    return matched.group("kind").upper(), int(matched.group("seq") or 0)


def read_folders(root: Path) -> dict[uuid.UUID, list[Path]]:
    """โครงโฟลเดอร์ → {poster_uuid: [ไฟล์...]} · ชื่อโฟลเดอร์ที่ไม่ใช่ UUID/โฟลเดอร์ว่าง = ปฏิเสธ"""
    if not root.is_dir():
        raise PrecheckError(f"ไม่พบโฟลเดอร์ {root}")
    folders: dict[uuid.UUID, list[Path]] = {}
    for child in sorted(root.iterdir()):
        if child.name.startswith(".") or not child.is_dir():
            continue
        try:
            poster_id = uuid.UUID(child.name)
        except ValueError:
            raise PrecheckError(
                f"`{child.name}` — ชื่อโฟลเดอร์ไม่ใช่ UUID\n"
                "  หนึ่งโฟลเดอร์ = หนึ่งใบ และชื่อต้องเป็น poster_uuid ของใบนั้น"
            ) from None
        if str(poster_id) != child.name:
            raise PrecheckError(
                f"`{child.name}` — UUID ต้องเป็นรูปแบบมาตรฐานตัวพิมพ์เล็ก"
            )
        files = [
            f
            for f in sorted(child.iterdir())
            if f.is_file() and not f.name.startswith(".")
        ]
        if not files:
            raise PrecheckError(f"`{child.name}` — โฟลเดอร์ว่าง")
        folders[poster_id] = files
    if not folders:
        raise PrecheckError(f"ไม่มีโฟลเดอร์ของใบไหนเลยใน {root}")
    return folders


@dataclass(frozen=True)
class PlannedFile:
    poster_id: uuid.UUID
    path: Path
    kind: str
    sort_order: int
    is_primary: bool


def plan_folder(poster_id: uuid.UUID, files: list[Path]) -> list[PlannedFile]:
    """🔴 pure — วางลำดับของใบเดียว · `sort_order` นับจาก**ต้นแถบ**ของแต่ละชนิดเสมอ

    เรียงตาม (แถบ, ลำดับในชื่อไฟล์, ชื่อไฟล์) ⇒ ผลคงที่ทุกรอบ · รูปนำ = `FRONT` ตัวแรก ·
    ไม่มี `front*` = ปฏิเสธทั้งโฟลเดอร์ (ไม่ดูว่า DB มีอยู่แล้วหรือไม่ — A10-D3) · (kind, ลำดับ) ซ้ำ = ปฏิเสธ (เลขในชื่อ 0–99 ⇒ แถบไม่มีทางล้น)
    """
    parsed = [(*parse_kind(path.name), path) for path in files]
    if not any(kind == "FRONT" for kind, _, _ in parsed):
        raise PrecheckError(
            f"`{poster_id}` — โฟลเดอร์นี้ไม่มีไฟล์ `front*`\n"
            "  ขัด BR-06 (ADR-0026 D8) — โฟลเดอร์ = รูปทั้งหมดของใบหลังรอบนี้ (A10-D3) "
            "ทุกใบต้องมีรูปหน้าในโฟลเดอร์เองเสมอ"
        )
    names: dict[tuple[str, int], str] = {}
    for kind, seq, path in parsed:
        if (kind, seq) in names:
            raise PrecheckError(
                f"`{poster_id}` — `{path.name}` ซ้ำลำดับกับ `{names[(kind, seq)]}` "
                f"({kind} ลำดับ {seq}) · ตั้งชื่อให้ (ชนิด, ลำดับ) ไม่ซ้ำกัน"
            )
        names[(kind, seq)] = path.name
    planned: list[PlannedFile] = []
    next_in_band = dict(BANDS)
    for kind, _seq, path in sorted(
        parsed, key=lambda r: (BANDS[r[0]], r[1], r[2].name)
    ):
        sort_order = next_in_band[kind]
        next_in_band[kind] = sort_order + 1
        planned.append(
            PlannedFile(
                poster_id=poster_id,
                path=path,
                kind=kind,
                sort_order=sort_order,
                is_primary=kind == "FRONT" and sort_order == BANDS["FRONT"],
            )
        )
    return planned


@dataclass(frozen=True)
class CleanImage:
    data: bytes
    extension: str
    content_type: str
    width: int
    height: int


def normalize_image(raw: bytes) -> CleanImage:
    """หมุนตาม EXIF orientation → ล้าง EXIF/GPS → (ไบต์ที่จะอัป, นามสกุล, กว้าง, สูง)

    🔴 **ไม่มีโหมดข้ามการล้าง** — รูปมือถือมี GPS ของบ้านคนขายติดมา · Pillow raise ถ้าไม่ใช่รูป
    (ตรวจเนื้อไฟล์ ไม่เชื่อนามสกุล) · รับเฉพาะ JPEG/PNG · กว้าง/สูงวัด**หลังหมุน** (A10-D8)
    · Pillow ไม่ copy EXIF ให้ตอน save เว้นแต่ส่ง `exif=` เอง — จึงไม่ส่ง
    """
    try:
        from PIL import Image, ImageOps
    except ModuleNotFoundError:
        raise PrecheckError(
            "ไม่มี Pillow — ./venv/bin/pip install -r requirements-dev.txt\n"
            "  🔴 ไม่มีโหมดอัปโดยไม่ล้าง EXIF"
        ) from None
    try:
        Image.open(io.BytesIO(raw)).verify()
        image = Image.open(io.BytesIO(raw))
        fmt = (image.format or "").upper()
        if fmt not in ("JPEG", "PNG"):
            raise PrecheckError(
                f"รับเฉพาะรูป JPEG/PNG (ไฟล์นี้เป็น {fmt or 'ไม่ทราบ'})"
            )
        image = ImageOps.exif_transpose(image)
        if fmt == "JPEG" and image.mode not in ("RGB", "L", "CMYK"):
            image = image.convert("RGB")
        buffer = io.BytesIO()
        if fmt == "JPEG":
            image.save(buffer, format="JPEG", quality=95, optimize=True, comment=b"")
        else:
            image.save(buffer, format="PNG", optimize=True)
    except PrecheckError:
        raise
    except Exception as exc:
        raise PrecheckError(
            f"ไฟล์นี้ไม่ใช่รูปที่เปิดได้ ({type(exc).__name__})"
        ) from None
    width, height = image.size
    return CleanImage(
        data=buffer.getvalue(),
        extension=".jpg" if fmt == "JPEG" else ".png",
        content_type="image/jpeg" if fmt == "JPEG" else "image/png",
        width=width,
        height=height,
    )


def assert_clean_and_sized(data: bytes, *, width: int, height: int) -> None:
    """ไบต์ที่ได้กลับมาจาก URL สาธารณะ ต้องไม่มี EXIF/GPS/XMP และกว้าง/สูงตรง (AC-3 · AC-9)"""
    from PIL import Image

    if b"Exif\x00\x00" in data or b"http://ns.adobe.com/xap" in data:
        raise PrecheckError("พบ EXIF/XMP ในไบต์ที่ดาวน์โหลดกลับมา")
    image = Image.open(io.BytesIO(data))
    if (
        len(image.getexif())
        or image.info.get("exif")
        or image.info.get("xmp")
        or image.info.get("comment")
    ):
        raise PrecheckError("พบ EXIF/XMP/comment ในไบต์ที่ดาวน์โหลดกลับมา")
    if image.size != (width, height):
        raise PrecheckError(
            f"กว้าง/สูงจริง {image.size[0]}×{image.size[1]} ไม่ตรงที่บันทึก {width}×{height}"
        )


def normalize_base_url(raw: str) -> str:
    parts = urlsplit(raw)
    if (
        parts.scheme not in ("http", "https")
        or not parts.netloc
        or parts.query
        or parts.fragment
    ):
        raise PrecheckError(
            "--public-base-url ต้องเป็น URL ที่มี scheme http(s):// และไม่มี query/fragment"
        )
    return raw.rstrip("/")


def r2_client() -> Any:  # pragma: no cover — ต้องมี credential จริง
    """client ของ R2 · ต้องมี env ครบ 4 ตัวจาก shell เท่านั้น — ไม่ครบ = หยุด (พิมพ์แค่ชื่อ)"""
    missing = [name for name in R2_ENV if not os.environ.get(name)]
    if missing:
        raise PrecheckError(
            f"ต้องตั้ง env ก่อน --commit: {', '.join(missing)}\n"
            "  🔴 ค่าพวกนี้ไม่อยู่ใน repo/.env โดยตั้งใจ (credential ของ bucket)"
        )
    try:
        import boto3
        from botocore.client import Config
    except ModuleNotFoundError:
        raise PrecheckError(
            "ไม่มี boto3 — ./venv/bin/pip install -r requirements-dev.txt"
        ) from None
    return boto3.client(
        "s3",
        endpoint_url=os.environ["R2_ENDPOINT_URL"],
        aws_access_key_id=os.environ["R2_ACCESS_KEY_ID"],
        aws_secret_access_key=os.environ["R2_SECRET_ACCESS_KEY"],
        region_name="auto",
        config=Config(signature_version="s3v4"),
    )


def prepare(root: Path) -> list[tuple[PlannedFile, CleanImage, ManifestEntry]]:
    """ทุกอย่างที่ไม่แตะเครือข่าย: อ่านโฟลเดอร์ → ด่านชื่อ → ล้าง → sha → key"""
    folders = read_folders(root)
    # ด่านชื่อของ**ทุกใบ**ก่อนเริ่มอ่านรูปใด ๆ — ชื่อผิดไฟล์เดียว = ปฏิเสธทั้งรอบ
    planned = {
        poster_id: plan_folder(poster_id, files) for poster_id, files in folders.items()
    }
    prepared: list[tuple[PlannedFile, CleanImage, ManifestEntry]] = []
    for poster_id, files in planned.items():
        seen: dict[str, str] = {}
        for item in files:
            try:
                clean = normalize_image(item.path.read_bytes())
            except PrecheckError as exc:
                raise PrecheckError(f"`{poster_id}/{item.path.name}` — {exc}") from None
            # ตรวจไบต์ที่จะอัปก่อน PUT ใด ๆ ทั้งชุด — ไฟล์ที่ล้างไม่สะอาดต้องไม่ถึง bucket สักไฟล์
            try:
                assert_clean_and_sized(
                    clean.data, width=clean.width, height=clean.height
                )
            except PrecheckError as exc:
                raise PrecheckError(
                    f"`{poster_id}/{item.path.name}` — ก่อนอัป: {exc}"
                ) from None
            sha256 = hashlib.sha256(clean.data).hexdigest()
            if sha256 in seen:
                raise PrecheckError(
                    f"`{poster_id}` — `{item.path.name}` เนื้อหาซ้ำกับ `{seen[sha256]}` "
                    "(รูปเดียวกันสองไฟล์ในใบเดียว)"
                )
            seen[sha256] = item.path.name
            entry = ManifestEntry(
                poster_id=poster_id,
                kind=item.kind,
                sort_order=item.sort_order,
                is_primary=item.is_primary,
                storage_key=build_storage_key(
                    poster_id, item.sort_order, sha256, clean.extension
                ),
                sha256=sha256,
                size_bytes=len(clean.data),
                width_px=clean.width,
                height_px=clean.height,
            )
            prepared.append((item, clean, entry))
    return prepared


def _error_name(exc: Exception) -> str:
    """ชนิดของ exception + รหัสสั้นของ S3 (`AccessDenied` · `NoSuchBucket`) ถ้ามี

    พิมพ์เฉพาะรหัสที่เป็นตัวอักษร/เลขล้วน — ข้อความเต็มของ SDK อาจมี access key หรือ URL
    """
    response = getattr(exc, "response", None)
    error = response.get("Error") if isinstance(response, dict) else None
    code = error.get("Code") if isinstance(error, dict) else None
    if isinstance(code, str) and re.fullmatch(r"[A-Za-z0-9]{1,40}", code):
        return f"{type(exc).__name__} [{code}]"
    return type(exc).__name__


def upload_and_verify(
    prepared: list[tuple[PlannedFile, CleanImage, ManifestEntry]],
    *,
    client: Any,
    bucket: str,
    base_url: str,
    uploaded: list[str],
) -> None:
    """PUT ทีละไฟล์ แล้ว GET กลับทาง URL สาธารณะและตรวจ — ล้มไฟล์ไหน = raise ทันที"""
    for item, clean, entry in prepared:
        label = f"{entry.poster_id}/{item.path.name} ({entry.storage_key})"
        try:
            client.put_object(
                Bucket=bucket,
                Key=entry.storage_key,
                Body=clean.data,
                ContentType=clean.content_type,
                CacheControl=CACHE_CONTROL,
            )
        except Exception as exc:  # noqa: BLE001 — พิมพ์แค่ชนิด ไม่พิมพ์ข้อความของ SDK
            raise PrecheckError(f"PUT ล้มเหลว {label}: {_error_name(exc)}") from None
        uploaded.append(entry.storage_key)
        try:
            body = fetch(f"{base_url}/{entry.storage_key}", limit=entry.size_bytes)
            if hashlib.sha256(body).hexdigest() != entry.sha256:
                raise PrecheckError("sha256 ของไบต์ที่ดาวน์โหลดกลับมาไม่ตรงกับที่อัป")
            assert_clean_and_sized(body, width=entry.width_px, height=entry.height_px)
        except PrecheckError as exc:
            raise PrecheckError(f"ตรวจกลับไม่ผ่าน {label}: {exc}") from None


def run(args: argparse.Namespace) -> int:
    base_url = normalize_base_url(args.public_base_url)
    if args.out.exists():
        raise PrecheckError(f"`{args.out}` มีอยู่แล้ว — ไม่เขียนทับใบรายการ")
    prepared = prepare(args.dir)
    entries = [entry for _, _, entry in prepared]

    print("=" * 72)
    print(f"เส้นที่ 8 ขั้นอัป — mode={'COMMIT' if args.commit else 'DRY-RUN'}")
    print(f"ตรวจกลับทาง : {base_url}")
    for poster_id in sorted({e.poster_id for e in entries}, key=str):
        mine = [e for e in entries if e.poster_id == poster_id]
        counts = " · ".join(
            f"{kind} {sum(1 for e in mine if e.kind == kind)}" for kind in BANDS
        )
        print(f"  {poster_id}  {counts}")
        for item, _clean, entry in prepared:
            if entry.poster_id == poster_id:
                mark = " ★รูปนำ" if entry.is_primary else ""
                print(
                    f"    {entry.sort_order:>3} {entry.kind:<6} {item.path.name:<16}"
                    f" {entry.width_px}x{entry.height_px} {entry.sha256[:12]}{mark}"
                )
    print(f"รวม {len(entries)} รูป · {len({e.poster_id for e in entries})} ใบ")

    if not args.commit:
        print("\nDRY-RUN — ยังไม่อัปและยังไม่เขียนใบรายการ · ใส่ --commit เมื่อพร้อม")
        print("=" * 72)
        return 0

    client = r2_client()
    bucket = os.environ["R2_BUCKET"]
    uploaded: list[str] = []
    try:
        upload_and_verify(
            prepared, client=client, bucket=bucket, base_url=base_url, uploaded=uploaded
        )
        write_manifest(args.out, entries)
    except PrecheckError:
        if uploaded:
            print(
                "\n🔴 อัปไปแล้วบางส่วนแต่ไม่ได้เขียนใบรายการ — object ที่ค้างใน bucket "
                "(ไม่มีตัวลบอัตโนมัติ):",
                file=sys.stderr,
            )
            for key in uploaded:
                print(f"  {key}", file=sys.stderr)
        raise
    print(f"\nอัปและตรวจกลับครบแล้ว — เขียนใบรายการ {args.out}")
    print("=" * 72)
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument(
        "--dir",
        type=Path,
        required=True,
        help="โฟลเดอร์รูป (โฟลเดอร์ย่อยชื่อ poster_uuid)",
    )
    parser.add_argument(
        "--out",
        type=Path,
        required=True,
        help="ใบรายการที่จะเขียน — ไม่เขียนทับไฟล์ที่มีอยู่ · วางใน scripts/seed/*.csv (gitignored)",
    )
    parser.add_argument(
        "--public-base-url",
        required=True,
        help="URL สาธารณะของ bucket ที่จะอัปเข้า (ใช้ GET ตรวจกลับ) — ไม่มี default",
    )
    parser.add_argument(
        "--commit",
        action="store_true",
        help="อัปขึ้น bucket จริงและเขียนใบรายการ (ไม่ใส่ = dry-run ไม่แตะเครือข่าย)",
    )
    args = parser.parse_args()
    try:
        return run(args)
    except PrecheckError as exc:
        print(f"precheck ไม่ผ่าน: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
