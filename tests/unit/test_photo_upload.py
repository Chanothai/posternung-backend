"""เส้นที่ 8 ขั้นอัป — `photo_upload.py` (ADR-0015 A10-D2/D3/D8 · INF-59 AC-3 · AC-9)

bucket กับ URL สาธารณะเป็นของปลอมในเครื่อง (`tests/photo_support.py`) — HTTP ผ่านซ็อกเก็ตจริงไปที่
`127.0.0.1` ไม่มีการยิงเน็ตจริง · Pillow เป็นของจริง (รูปที่เทสสร้างมี EXIF/GPS จริง)

🔴 สิ่งที่เทสนี้พิสูจน์ไม่ได้ (บอกไว้ตาม `test-quality` §5): การ PUT ไป R2 จริง (credential/เครือข่าย) ·
พฤติกรรมของ CDN จริง (แคช 404 เก่า · ETag) · ICC profile ของรูปมือถือจริง
"""

from __future__ import annotations

import argparse
import io
import uuid
from pathlib import Path

import pytest

from scripts.seed import photo_upload as up
from scripts.seed._photo_manifest import parse_manifest
from scripts.seed._shared import PrecheckError
from tests.photo_support import (
    FakeObjectServer,
    FakeR2Client,
    make_image,
    published_manifest,
    write_folders,
)

PID = uuid.UUID("3f2a8c91-1111-2222-3333-444455556666")
PID2 = uuid.UUID("0a0a0a0a-1111-2222-3333-444455556666")


@pytest.fixture(autouse=True)
def _no_proxy(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    monkeypatch.setenv("no_proxy", "127.0.0.1")


@pytest.fixture
def server():
    with FakeObjectServer() as srv:
        yield srv


# ── ด่านชื่อไฟล์ (ADR-0026 D2) ───────────────────────────────────────────────


@pytest.mark.parametrize(
    ("filename", "expected"),
    [
        ("front.jpg", ("FRONT", 0)),
        ("front-02.jpg", ("FRONT", 2)),
        ("back.jpg", ("BACK", 0)),
        ("back-01.jpeg", ("BACK", 1)),
        ("defect-01.jpg", ("DEFECT", 1)),
        ("defect-12.png", ("DEFECT", 12)),
    ],
)
def test_filenames_map_to_the_kind_they_name(filename: str, expected) -> None:
    assert up.parse_kind(filename) == expected


@pytest.mark.parametrize(
    "filename",
    [
        "FRONT.jpg",
        "Front.jpg",
        "front.JPG",
        "cover.jpg",
        "front_02.jpg",
        "front-002.jpg",
        "IMG_2481.jpg",
        "size.jpg",
        "detail.jpg",
        "front.heic",
        "front.webp",
        "front",
        "manifest.csv",
    ],
)
def test_a_filename_that_does_not_name_its_kind_is_rejected(filename: str) -> None:
    with pytest.raises(PrecheckError):
        up.parse_kind(filename)


def test_the_rejection_names_the_shapes_it_accepts_and_why_there_is_no_default() -> (
    None
):
    with pytest.raises(PrecheckError) as exc:
        up.parse_kind("IMG_2481.jpg")
    assert "front-NN.jpg" in str(exc.value) and "ไม่มีค่า default" in str(exc.value)


# ── ลำดับ: นับจากต้นแถบทุกครั้ง · front บังคับทุกโฟลเดอร์ ──────────────────────────


def _names(planned) -> list[tuple[str, int, bool]]:
    return [(p.path.name, p.sort_order, p.is_primary) for p in planned]


def test_each_kind_counts_from_the_start_of_its_own_band() -> None:
    planned = up.plan_folder(
        PID,
        [Path(n) for n in ("front.jpg", "back.jpg", "defect-01.jpg", "defect-02.jpg")],
    )
    assert _names(planned) == [
        ("front.jpg", 0, True),
        ("back.jpg", 100, False),
        ("defect-01.jpg", 200, False),
        ("defect-02.jpg", 201, False),
    ]


def test_numbers_in_the_filename_decide_order_not_the_value_of_the_gap() -> None:
    """front-02 / front-05 → 0 / 1 (ไม่ใช่ 2 / 5) · ลำดับในชื่อไฟล์เท่านั้นที่ใช้ตัดสิน"""
    planned = up.plan_folder(PID, [Path("front-05.jpg"), Path("front-02.jpg")])
    assert _names(planned) == [("front-02.jpg", 0, True), ("front-05.jpg", 1, False)]


def test_the_first_front_is_primary_whatever_order_the_files_arrive_in() -> None:
    planned = up.plan_folder(
        PID, [Path("back.jpg"), Path("front-03.jpg"), Path("front.jpg")]
    )
    assert [p.path.name for p in planned if p.is_primary] == ["front.jpg"]


def test_a_folder_without_a_front_photo_is_rejected_whatever_else_it_holds() -> None:
    with pytest.raises(PrecheckError, match="front"):
        up.plan_folder(PID, [Path("back.jpg"), Path("defect-01.jpg")])


def test_a_band_holds_exactly_one_hundred_and_a_three_digit_sequence_cannot_be_named() -> (
    None
):
    """ชื่อรับเลข 1–2 หลัก (0–99) + ห้ามซ้ำลำดับ ⇒ แถบล้นไม่มีทางเกิดจากชื่อไฟล์ — เพดานอยู่ที่ชื่อ"""
    full = [Path("front.jpg"), Path("back.jpg")] + [
        Path(f"back-{i:02d}.jpg") for i in range(1, 100)
    ]
    planned = up.plan_folder(PID, full)
    assert [p.sort_order for p in planned if p.kind == "BACK"] == list(range(100, 200))
    with pytest.raises(PrecheckError, match="อ่านชนิด"):
        up.plan_folder(PID, [Path("front.jpg"), Path("back-100.jpg")])


@pytest.mark.parametrize(
    "names",
    [
        ["front.jpg", "front-0.jpg"],
        ["front.jpg", "front-00.png"],
        ["front.jpg", "front.png"],
        ["front.jpg", "back-1.jpg", "back-01.jpg"],
    ],
)
def test_two_files_with_the_same_kind_and_sequence_are_rejected(
    names: list[str],
) -> None:
    with pytest.raises(PrecheckError, match="ซ้ำลำดับ"):
        up.plan_folder(PID, [Path(n) for n in names])


def test_a_folder_name_that_is_not_a_uuid_is_rejected(tmp_path: Path) -> None:
    (tmp_path / "not-a-uuid").mkdir()
    (tmp_path / "not-a-uuid" / "front.jpg").write_bytes(b"x")
    with pytest.raises(PrecheckError, match="ไม่ใช่ UUID"):
        up.read_folders(tmp_path)


def test_an_empty_folder_and_a_missing_root_are_rejected(tmp_path: Path) -> None:
    (tmp_path / str(PID)).mkdir()
    with pytest.raises(PrecheckError, match="โฟลเดอร์ว่าง"):
        up.read_folders(tmp_path)
    with pytest.raises(PrecheckError, match="ไม่พบโฟลเดอร์"):
        up.read_folders(tmp_path / "nope")


def test_hidden_files_are_ignored(tmp_path: Path) -> None:
    folder = tmp_path / str(PID)
    folder.mkdir()
    (folder / "front.jpg").write_bytes(b"x")
    (folder / ".DS_Store").write_bytes(b"x")
    assert [p.name for p in up.read_folders(tmp_path)[PID]] == ["front.jpg"]


# ── ล้าง EXIF · หมุน (A10-D8 · AC-9) ──────────────────────────────────────────


def test_gps_and_exif_are_gone_from_the_bytes_that_would_be_uploaded() -> None:
    from PIL import Image

    raw = make_image(40, 30, gps=True)
    assert Image.open(io.BytesIO(raw)).getexif().get_ifd(0x8825)  # ต้นทางมี GPS จริง
    clean = up.normalize_image(raw)
    assert b"Exif\x00\x00" not in clean.data
    assert len(Image.open(io.BytesIO(clean.data)).getexif()) == 0


def test_an_orientation_tag_yields_an_upright_image_with_the_dimensions_after_rotation() -> (
    None
):
    """orientation 6 = ต้องหมุน 90° ตามเข็ม: 40×20 → 20×40 และบล็อกแดงมุมซ้ายบนไปอยู่มุมขวาบน"""
    from PIL import Image

    clean = up.normalize_image(make_image(40, 20, orientation=6))
    assert (clean.width, clean.height) == (20, 40)
    out = Image.open(io.BytesIO(clean.data)).convert("RGB")
    assert out.size == (20, 40)
    assert (
        out.getpixel((16, 3))[0] > 200 > out.getpixel((3, 3))[0]
    )  # แดงอยู่ขวาบน ไม่ใช่ซ้ายบน
    assert len(out.getexif()) == 0  # tag orientation ไม่ค้าง (ไม่หมุนซ้ำตอนแสดง)


def test_png_is_kept_as_png_and_other_formats_are_rejected() -> None:
    png = up.normalize_image(make_image(10, 10, fmt="PNG"))
    assert png.extension == ".png" and png.content_type == "image/png"
    from PIL import Image

    buffer = io.BytesIO()
    Image.new("RGB", (4, 4)).save(buffer, format="BMP")
    with pytest.raises(PrecheckError, match="JPEG/PNG"):
        up.normalize_image(buffer.getvalue())


def test_a_file_that_is_not_an_image_is_rejected() -> None:
    with pytest.raises(PrecheckError, match="ไม่ใช่รูป"):
        up.normalize_image(b"this is not an image")


def test_identical_content_twice_in_one_folder_is_rejected(tmp_path: Path) -> None:
    same = make_image(seed=3)
    root = write_folders(tmp_path / "p", {PID: {"front.jpg": same, "back.jpg": same}})
    with pytest.raises(PrecheckError, match="ซ้ำ"):
        up.prepare(root)


# ── key: ซ้ำรอบ = key เดิม · ผูกกับไบต์ที่อัป ──────────────────────────────────


def test_the_same_folder_prepared_twice_gives_the_same_keys_and_hashes(
    tmp_path: Path,
) -> None:
    spec = {
        PID: {"front.jpg": make_image(seed=1, gps=True), "back.jpg": make_image(seed=2)}
    }
    first = up.prepare(write_folders(tmp_path / "a", spec))
    second = up.prepare(write_folders(tmp_path / "b", spec))
    assert [e.storage_key for _, _, e in first] == [e.storage_key for _, _, e in second]
    assert [e.sha256 for _, _, e in first] == [e.sha256 for _, _, e in second]


def test_the_key_hash_is_of_the_uploaded_bytes_not_of_the_source_file(
    tmp_path: Path,
) -> None:
    import hashlib

    raw = make_image(seed=5, gps=True)
    ((_, clean, entry),) = up.prepare(
        write_folders(tmp_path / "a", {PID: {"front.jpg": raw}})
    )
    assert (
        entry.sha256
        == hashlib.sha256(clean.data).hexdigest()
        != hashlib.sha256(raw).hexdigest()
    )
    assert entry.storage_key == f"posters/public/{PID}/00-{entry.sha256[:32]}.jpg"
    assert entry.size_bytes == len(clean.data)


def test_one_bad_filename_in_any_folder_stops_the_run_before_any_image_is_read(
    tmp_path: Path, server: FakeObjectServer
) -> None:
    root = write_folders(
        tmp_path / "p",
        {
            PID: {"front.jpg": make_image()},
            PID2: {"front.jpg": make_image(seed=9), "IMG_1.jpg": b"x"},
        },
    )
    with pytest.raises(PrecheckError, match="IMG_1"):
        up.prepare(root)


# ── run(): dry-run ไม่อัป · commit อัปแล้วตรวจกลับ ────────────────────────────


def _args(
    tmp_path: Path,
    root: Path,
    server: FakeObjectServer,
    *,
    commit: bool,
    out: str = "m.csv",
):
    return argparse.Namespace(
        dir=root, out=tmp_path / out, public_base_url=server.base_url, commit=commit
    )


def _forbid_client(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom():
        raise AssertionError("dry-run ต้องไม่สร้าง client ของ bucket")

    monkeypatch.setattr(up, "r2_client", boom)


def test_dry_run_uploads_nothing_touches_no_network_and_writes_no_manifest(
    tmp_path: Path, server: FakeObjectServer, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    _forbid_client(monkeypatch)
    root = write_folders(
        tmp_path / "p",
        {PID: {"front.jpg": make_image(), "back.jpg": make_image(seed=2)}},
    )
    rc = up.run(_args(tmp_path, root, server, commit=False))
    assert rc == 0
    assert server.requests == [] and server.objects == {}
    assert not (tmp_path / "m.csv").exists()
    out = capsys.readouterr().out
    assert "DRY-RUN" in out and str(PID) in out and "★รูปนำ" in out


def test_commit_uploads_each_file_verifies_it_back_and_writes_a_manifest_that_matches(
    tmp_path: Path, server: FakeObjectServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    import hashlib

    client = FakeR2Client(server)
    monkeypatch.setattr(up, "r2_client", lambda: client)
    monkeypatch.setenv("R2_BUCKET", "bucket-x")
    root = write_folders(
        tmp_path / "p",
        {PID: {"front.jpg": make_image(gps=True), "defect-01.jpg": make_image(seed=2)}},
    )
    assert up.run(_args(tmp_path, root, server, commit=True)) == 0

    entries = parse_manifest((tmp_path / "m.csv").read_bytes())
    assert len(entries) == 2 == len(client.puts)
    for entry in entries:
        assert (
            hashlib.sha256(server.objects[entry.storage_key]).hexdigest()
            == entry.sha256
        )
        assert entry.storage_key in server.requests  # ตรวจกลับทาง URL สาธารณะจริง
    put = client.puts[0]
    assert put["Bucket"] == "bucket-x"
    assert put["CacheControl"] == "public, max-age=31536000, immutable"
    assert put["ContentType"] == "image/jpeg"


def test_a_second_commit_of_the_same_folder_produces_the_same_manifest_bytes(
    tmp_path: Path, server: FakeObjectServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(up, "r2_client", lambda: FakeR2Client(server))
    monkeypatch.setenv("R2_BUCKET", "b")
    root = write_folders(
        tmp_path / "p",
        {PID: {"front.jpg": make_image(gps=True), "back.jpg": make_image(seed=4)}},
    )
    up.run(_args(tmp_path, root, server, commit=True, out="one.csv"))
    up.run(_args(tmp_path, root, server, commit=True, out="two.csv"))
    assert (tmp_path / "one.csv").read_bytes() == (tmp_path / "two.csv").read_bytes()


def test_an_existing_manifest_is_never_overwritten_even_in_dry_run(
    tmp_path: Path, server: FakeObjectServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    _forbid_client(monkeypatch)
    root = write_folders(tmp_path / "p", {PID: {"front.jpg": make_image()}})
    (tmp_path / "m.csv").write_text("keep")
    with pytest.raises(PrecheckError, match="มีอยู่แล้ว"):
        up.run(_args(tmp_path, root, server, commit=False))
    assert (tmp_path / "m.csv").read_text() == "keep"


@pytest.mark.parametrize(
    ("client_kwargs", "message"),
    [
        ({"store": False}, "HTTP 404"),  # อัปผิด bucket: GET ทาง URL ของอีกที่หาไม่เจอ
        ({"corrupt": lambda body: body[:-1] + b"\x00"}, "sha256"),  # ไบต์เสียระหว่างทาง
        ({"corrupt": lambda body: body + b"xxxx"}, "sha256"),  # ใหญ่เกินที่บันทึก
    ],
    ids=["wrong_bucket_object_missing", "bytes_differ", "bytes_longer"],
)
def test_a_failed_check_back_writes_no_manifest_and_lists_what_was_left_behind(
    client_kwargs,
    message: str,
    tmp_path: Path,
    server: FakeObjectServer,
    monkeypatch,
    capsys,
) -> None:
    monkeypatch.setattr(up, "r2_client", lambda: FakeR2Client(server, **client_kwargs))
    monkeypatch.setenv("R2_BUCKET", "b")
    root = write_folders(tmp_path / "p", {PID: {"front.jpg": make_image()}})
    with pytest.raises(PrecheckError, match=message):
        up.run(_args(tmp_path, root, server, commit=True))
    assert not (tmp_path / "m.csv").exists()
    assert str(PID) in capsys.readouterr().err  # พิมพ์ key ที่อัปไปแล้วให้ตามเก็บ


def test_the_downloaded_bytes_must_be_free_of_exif_even_when_the_hash_matches(
    tmp_path: Path, server: FakeObjectServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ถ้าขั้นล้างพลาด (ปล่อย EXIF/GPS ติดไป) sha จะ "ตรง" เพราะอัปไบต์นั้นเอง — ด่านตรวจเนื้อ
    ของไบต์ที่ได้กลับมาคือตัวเดียวที่จับ (AC-3)"""
    leaky = up.CleanImage(
        data=make_image(gps=True),
        extension=".jpg",
        content_type="image/jpeg",
        width=40,
        height=30,
    )
    monkeypatch.setattr(up, "normalize_image", lambda raw: leaky)
    monkeypatch.setattr(up, "r2_client", lambda: FakeR2Client(server))
    monkeypatch.setenv("R2_BUCKET", "b")
    root = write_folders(tmp_path / "p", {PID: {"front.jpg": make_image()}})
    with pytest.raises(PrecheckError, match="EXIF"):
        up.run(_args(tmp_path, root, server, commit=True))
    assert not (tmp_path / "m.csv").exists()


def test_the_recorded_dimensions_must_match_the_image_that_came_back(
    tmp_path: Path, server: FakeObjectServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """AC-9 — กว้าง/สูงที่บันทึกต้องเป็นของภาพหลังหมุน · ตัวเลขผิดถูกจับตอนตรวจกลับ"""
    real = up.normalize_image(make_image(40, 20, orientation=6))
    lying = up.CleanImage(real.data, real.extension, real.content_type, 40, 20)
    monkeypatch.setattr(up, "normalize_image", lambda raw: lying)
    monkeypatch.setattr(up, "r2_client", lambda: FakeR2Client(server))
    monkeypatch.setenv("R2_BUCKET", "b")
    root = write_folders(tmp_path / "p", {PID: {"front.jpg": make_image()}})
    with pytest.raises(PrecheckError, match="ไม่ตรงที่บันทึก"):
        up.run(_args(tmp_path, root, server, commit=True))


def test_an_orientation_tagged_photo_ends_up_in_the_manifest_with_post_rotation_dimensions(
    tmp_path: Path, server: FakeObjectServer
) -> None:
    path, entries = published_manifest(
        tmp_path, server, {PID: {"front.jpg": make_image(40, 20, orientation=6)}}
    )
    assert (entries[0].width_px, entries[0].height_px) == (20, 40)


def test_a_put_failure_prints_the_exception_type_only_never_the_message_or_credentials(
    tmp_path: Path, server: FakeObjectServer, monkeypatch, capsys
) -> None:
    secret = "AKIA-SENTINEL-SECRET-VALUE"
    client = FakeR2Client(server, fail_with=RuntimeError(f"denied for {secret}"))
    monkeypatch.setattr(up, "r2_client", lambda: client)
    monkeypatch.setenv("R2_BUCKET", "b")
    monkeypatch.setenv("R2_SECRET_ACCESS_KEY", secret)
    root = write_folders(tmp_path / "p", {PID: {"front.jpg": make_image()}})
    with pytest.raises(PrecheckError) as exc:
        up.run(_args(tmp_path, root, server, commit=True))
    assert "RuntimeError" in str(exc.value)
    assert secret not in str(exc.value) and secret not in capsys.readouterr().err


def test_missing_credentials_name_the_variables_but_print_no_values(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in up.R2_ENV:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("R2_ACCESS_KEY_ID", "SENTINEL-KEY-ID")
    with pytest.raises(PrecheckError) as exc:
        up.r2_client()
    text = str(exc.value)
    assert (
        "R2_ENDPOINT_URL" in text
        and "R2_SECRET_ACCESS_KEY" in text
        and "R2_BUCKET" in text
    )
    assert "SENTINEL-KEY-ID" not in text and "R2_ACCESS_KEY_ID" not in text


# ── URL สาธารณะ: ไม่มี default · ต้องระบุ ──────────────────────────────────────


@pytest.mark.parametrize(
    "bad", ["", "cdn.example.com", "ftp://x/y", "https://x/y?a=1", "https://x/#f"]
)
def test_a_public_base_url_that_is_not_a_clean_http_url_is_rejected(bad: str) -> None:
    with pytest.raises(PrecheckError, match="public-base-url"):
        up.normalize_base_url(bad)


def test_a_trailing_slash_is_trimmed() -> None:
    assert (
        up.normalize_base_url("https://media.example.test/")
        == "https://media.example.test"
    )


def test_the_cli_refuses_to_run_without_a_public_base_url(monkeypatch, capsys) -> None:
    monkeypatch.setattr("sys.argv", ["photo_upload.py", "--dir", "x", "--out", "y.csv"])
    with pytest.raises(SystemExit) as exc:
        up.main()
    assert exc.value.code == 2
    assert "--public-base-url" in capsys.readouterr().err


def test_the_cli_has_no_target_flag_and_no_default_for_dir_or_out() -> None:
    source = Path(up.__file__).read_text(encoding="utf-8")
    assert '"--target"' not in source
    assert '"--dir"' in source and "required=True" in source


# ── INF-59 critic รอบ 1 ────────────────────────────────────────────────────


def test_a_jpeg_comment_is_removed_from_the_uploaded_bytes() -> None:
    import io

    from PIL import Image

    source = io.BytesIO()
    Image.new("RGB", (40, 30), (9, 9, 9)).save(
        source, format="JPEG", comment=b"secret-comment"
    )
    assert b"secret-comment" in source.getvalue()
    clean = up.normalize_image(source.getvalue())
    assert b"secret-comment" not in clean.data
    assert not Image.open(io.BytesIO(clean.data)).info.get("comment")


def test_a_comment_in_downloaded_bytes_fails_the_check() -> None:
    import io

    from PIL import Image

    buffer = io.BytesIO()
    Image.new("RGB", (40, 30)).save(buffer, format="JPEG", comment=b"x")
    with pytest.raises(PrecheckError, match="comment"):
        up.assert_clean_and_sized(buffer.getvalue(), width=40, height=30)


def test_dirty_bytes_are_caught_before_any_object_is_put(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ไฟล์ที่ 2 ล้างไม่สะอาด ⇒ ไม่มี PUT แม้ไฟล์แรกจะดี — ตรวจทั้งชุดก่อนแตะ bucket"""
    import dataclasses

    from tests.photo_support import (
        FakeObjectServer,
        FakeR2Client,
        make_image,
        write_folders,
    )

    pid = uuid.UUID("3f2a8c91-1111-2222-3333-444455556666")
    root = write_folders(
        tmp_path / "p",
        {pid: {"front.jpg": make_image(), "back.jpg": make_image(seed=2)}},
    )
    real = up.normalize_image
    calls = {"n": 0}

    def second_one_keeps_its_gps(raw: bytes):
        calls["n"] += 1
        return (
            dataclasses.replace(real(raw), data=make_image(gps=True))
            if calls["n"] == 2
            else real(raw)
        )

    monkeypatch.setattr(up, "normalize_image", second_one_keeps_its_gps)
    with FakeObjectServer() as server:
        client = FakeR2Client(server)
        monkeypatch.setattr(up, "r2_client", lambda: client)
        monkeypatch.setenv("R2_BUCKET", "b")
        args = argparse.Namespace(
            dir=root,
            out=tmp_path / "m.csv",
            public_base_url=server.base_url,
            commit=True,
        )
        with pytest.raises(PrecheckError, match="ก่อนอัป"):
            up.run(args)
        assert client.puts == [] and not (tmp_path / "m.csv").exists()


@pytest.mark.parametrize(
    ("code", "expected"),
    [
        ("AccessDenied", "ClientError [AccessDenied]"),
        ("AKIA secret/url?x=1", "ClientError"),
        ("A" * 41, "ClientError"),
        (None, "ClientError"),
    ],
)
def test_a_failed_put_names_the_s3_code_but_never_the_sdk_message(code, expected):
    class ClientError(Exception):
        """ทรงเดียวกับ botocore — เทสไม่ต้องมี boto3"""

        def __init__(self, response):
            super().__init__(response["Error"]["Message"])
            self.response = response

    error = {"Message": "access key AKIASECRET at https://account.example"}
    if code is not None:
        error["Code"] = code
    exc = ClientError({"Error": error})

    assert up._error_name(exc) == expected
