"""ใบรายการของเส้นที่ 8 — `parse_manifest()` fail-closed ทั้งไฟล์ (ADR-0015 A10-D2 · INF-59 AC-3)

ใบรายการที่คนแก้มือหรือก๊อปผิดต้องถูกปฏิเสธ**ก่อน**แตะเครือข่ายหรือ DB — ทุกเคสข้างล่างประกอบ
จากใบที่ถูกต้องแล้วแก้ทีละจุด (ไม่ใช่เขียนใบเสียทั้งใบ) เพื่อให้ข้อความที่ได้มาจากจุดที่แก้จริง
"""

from __future__ import annotations

import ast
import csv
import io
import uuid
from pathlib import Path

import pytest

from scripts.seed import _photo_manifest as mod
from scripts.seed._photo_manifest import (
    MANIFEST_COLUMNS,
    ManifestEntry,
    build_storage_key,
    parse_manifest,
    write_manifest,
)
from scripts.seed._shared import PrecheckError

PID = uuid.UUID("3f2a8c91-1111-2222-3333-444455556666")
SHA_A = "a" * 64
SHA_B = "b" * 64
SHA_C = "c" * 64


def _entry(
    kind: str = "FRONT",
    sort_order: int = 0,
    *,
    sha: str = SHA_A,
    primary: bool | None = None,
    poster_id: uuid.UUID = PID,
    ext: str = ".jpg",
) -> ManifestEntry:
    return ManifestEntry(
        poster_id=poster_id,
        kind=kind,
        sort_order=sort_order,
        is_primary=(
            (kind == "FRONT" and sort_order == 0) if primary is None else primary
        ),
        storage_key=build_storage_key(poster_id, sort_order, sha, ext),
        sha256=sha,
        size_bytes=1234,
        width_px=40,
        height_px=30,
    )


def _csv(rows: list[list[str]]) -> bytes:
    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(MANIFEST_COLUMNS)
    writer.writerows(rows)
    return buffer.getvalue().encode()


def _cells(entry: ManifestEntry, **over: str) -> list[str]:
    row = {
        "poster_uuid": str(entry.poster_id),
        "kind": entry.kind,
        "sort_order": str(entry.sort_order),
        "is_primary": "true" if entry.is_primary else "false",
        "storage_key": entry.storage_key,
        "sha256": entry.sha256,
        "bytes": str(entry.size_bytes),
        "width_px": str(entry.width_px),
        "height_px": str(entry.height_px),
    }
    row.update(over)
    return [row[c] for c in MANIFEST_COLUMNS]


def _good() -> list[ManifestEntry]:
    return [
        _entry("FRONT", 0, sha=SHA_A),
        _entry("FRONT", 1, sha=SHA_B),
        _entry("BACK", 100, sha=SHA_C),
    ]


def test_a_manifest_written_by_the_upload_step_round_trips(tmp_path: Path) -> None:
    path = tmp_path / "m.csv"
    write_manifest(path, _good())
    assert parse_manifest(path.read_bytes()) == _good()


def test_the_manifest_is_never_overwritten(tmp_path: Path) -> None:
    path = tmp_path / "m.csv"
    write_manifest(path, _good())
    before = path.read_bytes()
    with pytest.raises(PrecheckError, match="ไม่เขียนทับ"):
        write_manifest(path, [_entry()])
    assert path.read_bytes() == before


def test_the_key_is_built_from_the_hash_of_the_uploaded_bytes_and_the_position() -> (
    None
):
    key = build_storage_key(PID, 101, SHA_A, ".png")
    assert key == f"posters/public/{PID}/101-{'a' * 32}.png"
    assert (
        build_storage_key(PID, 3, SHA_A, ".jpg").split("/")[-1] == f"03-{'a' * 32}.jpg"
    )


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (lambda e: _cells(e, poster_uuid=str(PID).upper()), "ตัวพิมพ์เล็ก"),
        (lambda e: _cells(e, poster_uuid="not-a-uuid"), "ไม่ใช่ UUID"),
        (lambda e: _cells(e, kind="front"), "kind ต้องเป็น"),
        (lambda e: _cells(e, kind="SIZE"), "kind ต้องเป็น"),
        (lambda e: _cells(e, sort_order="100"), "นอกแถบ"),  # FRONT ที่ 100
        (lambda e: _cells(e, sort_order="x"), "ไม่ใช่จำนวนเต็ม"),
        (lambda e: _cells(e, sort_order="๑"), "ไม่ใช่จำนวนเต็ม"),
        (lambda e: _cells(e, is_primary="yes"), "is_primary"),
        (lambda e: _cells(e, sha256="A" * 64), "sha256"),
        (lambda e: _cells(e, sha256="a" * 63), "sha256"),
        (lambda e: _cells(e, bytes="0"), "bytes"),
        (lambda e: _cells(e, width_px="-3"), "width_px"),
        (lambda e: _cells(e, height_px="3.5"), "height_px"),
        (
            lambda e: _cells(e, storage_key=e.storage_key.replace(".jpg", ".heic")),
            "ลงท้าย",
        ),
        # key ต้องตรงกับ (uuid, ลำดับ, sha) ของแถวเดียวกันทุกส่วน
        (
            lambda e: _cells(
                e, storage_key=e.storage_key.replace(str(PID), str(uuid.uuid4()))
            ),
            "ไม่ตรงกับ",
        ),
        (
            lambda e: _cells(e, storage_key=e.storage_key.replace("/00-", "/05-")),
            "ไม่ตรงกับ",
        ),
        (
            lambda e: _cells(e, storage_key=e.storage_key.replace("a" * 32, "b" * 32)),
            "ไม่ตรงกับ",
        ),
        (
            lambda e: _cells(
                e,
                storage_key=e.storage_key.replace("posters/public", "posters/internal"),
            ),
            "ไม่ตรงกับ",
        ),
    ],
)
def test_one_bad_cell_rejects_the_whole_file(change, message: str) -> None:
    good = _good()
    rows = [change(good[0]), _cells(good[1]), _cells(good[2])]
    with pytest.raises(PrecheckError, match=message):
        parse_manifest(_csv(rows))


def test_the_error_names_the_line_of_the_bad_row() -> None:
    good = _good()
    rows = [_cells(good[0]), _cells(good[1], kind="x"), _cells(good[2])]
    with pytest.raises(PrecheckError, match="บรรทัด 3"):
        parse_manifest(_csv(rows))


def test_wrong_header_extra_or_missing_columns_are_rejected() -> None:
    with pytest.raises(PrecheckError, match="header"):
        parse_manifest(b"poster_uuid,kind\n")
    good = _good()
    with pytest.raises(PrecheckError, match="คอลัมน์"):
        parse_manifest(_csv([[*_cells(good[0]), "extra"]]))
    with pytest.raises(PrecheckError, match="คอลัมน์"):
        parse_manifest(_csv([_cells(good[0])[:-1]]))


def test_an_empty_or_non_utf8_file_is_rejected() -> None:
    with pytest.raises(PrecheckError, match="ไม่มีแถวข้อมูล"):
        parse_manifest(_csv([]))
    with pytest.raises(PrecheckError, match="UTF-8"):
        parse_manifest(b"\xff\xfe\x00")


def test_a_duplicate_key_is_rejected() -> None:
    good = _good()
    with pytest.raises(PrecheckError, match="ซ้ำ"):
        parse_manifest(_csv([_cells(good[0]), _cells(good[0]), _cells(good[2])]))


def test_a_poster_without_a_front_photo_is_rejected_even_if_it_has_other_kinds() -> (
    None
):
    back = _entry("BACK", 100, sha=SHA_A)
    with pytest.raises(PrecheckError, match="ไม่มีรูป FRONT"):
        parse_manifest(_csv([_cells(back)]))


def test_the_front_requirement_is_per_poster_not_per_file() -> None:
    """ใบ A มี FRONT ใบ B ไม่มี — ไฟล์โดยรวมมี FRONT แต่ต้องปฏิเสธ"""
    other = uuid.UUID(int=7)
    rows = [_cells(_entry()), _cells(_entry("BACK", 100, sha=SHA_B, poster_id=other))]
    with pytest.raises(PrecheckError, match=str(other)):
        parse_manifest(_csv(rows))


@pytest.mark.parametrize(
    "orders",
    [
        (1, 2),  # ไม่เริ่มต้นแถบ
        (0, 2),  # ข้ามเลข
    ],
)
def test_sort_order_must_count_from_the_start_of_each_band(orders) -> None:
    shas = [SHA_A, SHA_B]
    entries = [
        _entry("FRONT", o, sha=s, primary=(o == orders[0]))
        for o, s in zip(orders, shas)
    ]
    with pytest.raises(PrecheckError, match="นับจากต้นแถบ"):
        parse_manifest(_csv([_cells(e) for e in entries]))


def test_the_back_band_must_also_start_at_its_own_first_slot() -> None:
    good = _good()
    late_back = _entry("BACK", 101, sha=SHA_C)
    with pytest.raises(PrecheckError, match="BACK"):
        parse_manifest(_csv([_cells(good[0]), _cells(good[1]), _cells(late_back)]))


@pytest.mark.parametrize(
    "primaries",
    [
        (False, False, False),  # ไม่มีรูปนำ
        (True, True, False),  # สองรูป
        (False, True, False),  # ไม่ใช่ FRONT ตัวแรก
        (True, False, True),  # รูปนำอยู่บน BACK
    ],
)
def test_exactly_one_primary_and_it_is_the_first_front(primaries) -> None:
    good = _good()
    rows = [
        _cells(e, is_primary="true" if p else "false") for e, p in zip(good, primaries)
    ]
    with pytest.raises(PrecheckError, match="รูปนำ"):
        parse_manifest(_csv(rows))


def test_blank_lines_are_ignored_not_read_as_rows() -> None:
    good = _good()
    raw = _csv(
        [
            _cells(good[0]),
            [""] * len(MANIFEST_COLUMNS),
            _cells(good[1]),
            _cells(good[2]),
        ]
    )
    assert parse_manifest(raw) == good


# --------------------------------------------------------------------------
# โมดูลนี้ต้องใช้ได้ทั้งบนเครื่องผู้ดูแลและในคอนเทนเนอร์ — stdlib ล้วน
# --------------------------------------------------------------------------


def test_the_manifest_module_imports_nothing_that_one_side_lacks() -> None:
    tree = ast.parse(Path(mod.__file__).read_text(encoding="utf-8"))
    roots = {
        (node.module or "").split(".")[0]
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom)
    } | {
        alias.name.split(".")[0]
        for node in ast.walk(tree)
        if isinstance(node, ast.Import)
        for alias in node.names
    }
    assert roots <= {
        "__future__",
        "csv",
        "io",
        "re",
        "urllib",
        "uuid",
        "dataclasses",
        "pathlib",
        "scripts",
    }, roots
