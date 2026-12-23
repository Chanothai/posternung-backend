"""ของปลอมในเครื่องของเส้นที่ 8 (INF-59) — bucket ปลอม + URL สาธารณะปลอม + ใบรายการที่ผ่านขั้นอัปจริง

🔴 **ห้ามยิงเน็ตจริง** — ทั้งสองฝั่งของ "bucket" เป็นของในเครื่อง:

* `FakeObjectServer` = เซิร์ฟเวอร์ HTTP จริงบน `127.0.0.1` พอร์ตสุ่ม เสิร์ฟไบต์จาก dict ·
  โค้ดจริง (`urllib` ใน `_photo_manifest.fetch`) เดินผ่านซ็อกเก็ตจริง ไม่ใช่ถูก patch ทิ้ง
* `FakeR2Client` = แทน boto3 client (`put_object` ตัวเดียวที่โค้ดเรียก) เขียนลง dict ของเซิร์ฟเวอร์

`published_manifest()` สร้างใบรายการด้วย **โค้ดขั้นอัปจริง** (`prepare` → `upload_and_verify` →
`write_manifest`) ไม่ได้ประกอบแถวด้วยมือ ⇒ เทสของขั้นเขียนแถวยืนบนใบรายการที่ขั้นอัปเขียนจริง
"""

from __future__ import annotations

import io
import threading
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from scripts.seed import photo_upload
from scripts.seed._photo_manifest import ManifestEntry, parse_manifest, write_manifest


def make_image(
    width: int = 40,
    height: int = 30,
    *,
    seed: int = 0,
    fmt: str = "JPEG",
    orientation: int | None = None,
    gps: bool = False,
) -> bytes:
    """รูปที่ Pillow สร้างเอง — `seed` ทำให้ไบต์ต่างกัน · `gps=True` ฝัง GPS จริงลง EXIF"""
    from PIL import Image

    image = Image.new("RGB", (width, height), (seed % 256, (seed * 7) % 256, 90))
    # บล็อกสีแดงเฉพาะมุมซ้ายบน — ใช้พิสูจน์ว่ารูปถูกหมุนจริง (ไม่ใช่แค่เลขกว้าง/สูงสลับ)
    # (พิกเซลเดียวหายไปกับการบีบ JPEG)
    image.paste((250, 0, 0), (0, 0, 10, 10))
    buffer = io.BytesIO()
    if fmt == "PNG":
        image.save(buffer, format="PNG")
        return buffer.getvalue()
    exif = Image.Exif()
    if orientation is not None:
        exif[0x0112] = orientation
    if gps:
        exif[0x8825] = {1: "N", 2: (13.0, 45.0, 0.0), 3: "E", 4: (100.0, 30.0, 0.0)}
    image.save(buffer, format="JPEG", exif=exif)
    return buffer.getvalue()


class FakeObjectServer:
    """bucket ปลอม + URL สาธารณะปลอมของมัน · `objects` = {key: bytes} · `requests` = path ที่ถูก GET"""

    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}
        self.requests: list[str] = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802 — ชื่อที่ http.server กำหนด
                key = self.path.lstrip("/")
                outer.requests.append(key)
                # Cloudflare จริงตอบ 403 (error 1010) ให้ UA ของ urllib เปล่า ๆ — ทุกเทสต้องเจอพฤติกรรมนี้
                if self.headers.get("User-Agent", "").startswith("Python-urllib"):
                    self.send_response(403)
                    self.end_headers()
                    return
                body = outer.objects.get(key)
                if body is None:
                    self.send_response(404)
                    self.end_headers()
                    return
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args: Any) -> None:  # เงียบ
                return

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self._server.server_address[1]}"

    def __enter__(self) -> "FakeObjectServer":
        self._thread.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self._server.shutdown()
        self._server.server_close()


class FakeR2Client:
    """แทน boto3 — เก็บทุกคำสั่ง PUT · `store=False` = รับแล้วไม่เก็บ (จำลองอัปผิด bucket) ·
    `corrupt` = แปลงไบต์ก่อนเก็บ (จำลองไฟล์เสียระหว่างทาง)"""

    def __init__(
        self,
        server: FakeObjectServer,
        *,
        store: bool = True,
        corrupt: Any = None,
        fail_with: Exception | None = None,
    ) -> None:
        self.server = server
        self.store = store
        self.corrupt = corrupt
        self.fail_with = fail_with
        self.puts: list[dict[str, Any]] = []

    def put_object(self, **kwargs: Any) -> None:
        if self.fail_with is not None:
            raise self.fail_with
        self.puts.append(kwargs)
        if self.store:
            body = kwargs["Body"]
            self.server.objects[kwargs["Key"]] = (
                self.corrupt(body) if self.corrupt else body
            )


def write_folders(root: Path, spec: dict[uuid.UUID, dict[str, bytes]]) -> Path:
    """{poster_uuid: {ชื่อไฟล์: ไบต์}} → โฟลเดอร์ตามที่ขั้นอัปรับ"""
    for poster_id, files in spec.items():
        folder = root / str(poster_id)
        folder.mkdir(parents=True)
        for name, data in files.items():
            (folder / name).write_bytes(data)
    return root


def published_manifest(
    tmp_path: Path,
    server: FakeObjectServer,
    spec: dict[uuid.UUID, dict[str, bytes]],
    *,
    name: str = "photo-manifest.csv",
) -> tuple[Path, list[ManifestEntry]]:
    """รันขั้นอัปจริงกับ bucket ปลอม → (path ของใบรายการ, แถวที่อ่านกลับมาจากไฟล์)"""
    root = write_folders(tmp_path / f"photos-{name}", spec)
    prepared = photo_upload.prepare(root)
    photo_upload.upload_and_verify(
        prepared,
        client=FakeR2Client(server),
        bucket="fake",
        base_url=server.base_url,
        uploaded=[],
    )
    out = tmp_path / name
    write_manifest(out, [entry for _, _, entry in prepared])
    return out, parse_manifest(out.read_bytes())
