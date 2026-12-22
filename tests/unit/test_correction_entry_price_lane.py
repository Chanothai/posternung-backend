"""`price` เส้นที่ 5 ระดับ `run()` กับ DB จริง — INF-60 · ADR-0015 Amendment 9

harness เดียวกับ `test_correction_entry_run_harness.py` (เรียก `run()` ตัวจริง · `db_session`
จริง · assert ที่ผลใน DB ไม่ใช่ที่ข้อความรายงาน) — สิ่งที่ไฟล์นี้ล็อก:

- A9-D2 ราคาอย่างเดียวไม่ล้างลายเซ็น / เกรดล้าง (สองทิศ ผ่าน DB จริง)
- A9-D7 ปฏิเสธทั้งไฟล์รายเงื่อนไข (status · reservation active รวมที่หมดเวลา · ออร์เดอร์ค้าง)
  พร้อมยืนยันว่า **ไม่มีแถวใดถูกเขียน** (รวมแถวที่ดีอยู่ข้าง ๆ)
- A9-D4 เกณฑ์ 5 เท่า ทั้ง dry-run และ commit
- A9-D6 ล็อกเรียงตาม id · ตรวจแผนซ้ำใต้ล็อก · ล็อกเกิดหลังด่านผู้คนทั้งหมด · rollback + `failed`

⚠️ การชนกันข้าม connection จริง (reserve พร้อม commit ราคา) อยู่ที่
`tests/integration/test_correction_price_race.py` — ไฟล์นี้ใช้ session เดียวของ `db_session`
จึงพิสูจน์การล็อกข้าม connection ไม่ได้ (`conftest.py` §`client`)
"""

from __future__ import annotations

import json
import uuid
from datetime import timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.enums import (
    OrderStatus,
    PosterCondition,
    PosterStatus,
    ReservationStatus,
)
from app.models.order import Order
from app.models.poster import Poster
from app.models.poster_attribute_review import PosterAttributeReview
from app.models.reservation import Reservation
from app.models.user import User
from scripts import _production_gate as gate
from scripts.seed import correction_entry as mod
from scripts.seed._shared import PrecheckError
from scripts.seed.correction_entry import PlanChangedUnderLock, run
from tests.support import HOUSE_SELLER_ID
from tests.unit.test_correction_entry_run_harness import (  # noqa: F401
    PAST_SIGNED_AT,
    PRODUCTION_ACTOR_EMAIL,
    REVIEWED_AT,
    _advance_totp,
    _args,
    _audit_fields,
    _extract_plan_hash,
    _manual_csv,
    _make_poster,
    _make_production_admin,
    _refresh,
    _row,
    _SessionHandle,
    _setup_production_environment,
    _sheet,
)


@pytest.fixture
def use_test_session(monkeypatch: pytest.MonkeyPatch, db_session: AsyncSession) -> None:
    """เหมือน fixture ชื่อเดียวกันใน `test_correction_entry_run_harness.py` ทุกประการ — นิยามซ้ำ
    ที่นี่แทนการ import ตัว fixture (ruff F811 ทุกจุดที่ใช้เป็นพารามิเตอร์)"""
    import app.core.database as db_mod

    monkeypatch.setattr(
        db_mod, "async_session_maker", lambda: _SessionHandle(db_session)
    )


WHY_PRICE = "ลดตามเกรดจริงของชิ้นนี้ (ขั้นละ 200 จากฐาน mint)"
WHY_GRADE = "ดูใบจริงซ้ำ พบรอยพับที่มุมล่างขวา"


async def _shelf_poster(
    session: AsyncSession,
    *,
    price: str = "1890.00",
    title: str | None = None,
    **kwargs: object,
) -> Poster:
    """ใบที่ publish และเซ็นแล้ว (อยู่บนร้าน) — เคสปกติของ production ไม่ใช่ใบว่าง"""
    kwargs.setdefault("verified_at", PAST_SIGNED_AT)
    kwargs.setdefault("published_at", PAST_SIGNED_AT)
    poster = await _make_poster(session, **kwargs)  # type: ignore[arg-type]
    poster.price = Decimal(price)
    if title is not None:
        poster.title = title
    await session.flush()
    return poster


async def _price_of(session: AsyncSession, poster_id: uuid.UUID) -> Decimal:
    return await session.scalar(select(Poster.price).where(Poster.id == poster_id))


async def _all_audit_rows(
    session: AsyncSession, poster_ids: list[uuid.UUID]
) -> list[PosterAttributeReview]:
    result = await session.execute(
        select(PosterAttributeReview)
        .where(PosterAttributeReview.poster_id.in_(poster_ids))
        .order_by(PosterAttributeReview.field)
    )
    return list(result.scalars().all())


def _price(poster: Poster, new: str, reason: str = WHY_PRICE) -> dict[str, str]:
    return _row(poster, price=new, price_reason=reason)


AUDIT_KEYS = {
    "phase",
    "lane",
    "target",
    "file_name",
    "file_sha256",
    "plan_hash",
    "rows_planned",
    "rows_written",
    "actor_user_id",
    "reviewed_at",
    "ran_at",
    "hostname",
    "image_tag",
    "backup_ref",
}
PRICE_SPELLINGS = {
    f"{amount}{tail}"
    for amount in ("890", "1290", "1490", "1890", "1990")
    for tail in ("", ".0", ".00")
}


def _assert_audit_lines_carry_no_price(
    audit_log: Path, *, expected_phases: list[str]
) -> list[dict]:
    """audit JSONL ถาวร (A5-D3 · A9-D8) ไม่มีราคา — ตรวจสองชั้นแบบโครงสร้าง:
    (1) ชุดคีย์ของทุกบรรทัดต้องเป็น `AUDIT_KEYS` (+ `error` เฉพาะบรรทัด `failed`) ⇒ ไม่มีคีย์
    ใหม่แบบ `price`/`value_before`/`value_after` โผล่มา (2) ไม่มีค่ารายฟิลด์ที่เท่ากับราคาใดเลย
    — เทียบ "ทั้งค่า" ไม่ใช่ substring จึงไม่ชนกับ sha/uuid/path"""
    lines = [json.loads(line) for line in audit_log.read_text().splitlines()]
    assert [line["phase"] for line in lines] == expected_phases
    for line in lines:
        allowed = AUDIT_KEYS | ({"error"} if line["phase"] == "failed" else set())
        assert set(line) == allowed
        for key, value in line.items():
            assert str(value) not in PRICE_SPELLINGS, (key, value)
    return lines


async def _buyer(session: AsyncSession) -> User:
    user = User(email=f"buyer-{uuid.uuid4().hex[:8]}@example.test", is_verified=True)
    session.add(user)
    await session.flush()
    return user


# --------------------------------------------------------------------------
# A9-D2 — สองทิศ ผ่าน DB จริง
# --------------------------------------------------------------------------


async def test_a_price_only_commit_keeps_the_poster_signed_and_on_the_shelf(
    db_session: AsyncSession, tmp_path: Path, use_test_session: None
) -> None:
    """🔴 positive control ของไฟล์ — ถ้าไม่มีตัวนี้ ชุดเชิงลบข้างล่างเขียวได้ด้วย `run()`
    ที่ปฏิเสธทุกกรณี"""
    poster = await _shelf_poster(db_session)
    path = _sheet(tmp_path, [_price(poster, "1490")])

    rc = await run(_args(path, commit=True), "test", now=REVIEWED_AT)

    assert rc == 0
    refreshed = await _refresh(db_session, poster.id)
    await db_session.refresh(refreshed)
    assert refreshed.price == Decimal("1490.00")
    assert refreshed.verified_at == PAST_SIGNED_AT
    assert refreshed.published_at == PAST_SIGNED_AT
    assert refreshed.status is PosterStatus.available
    (audit,) = await _all_audit_rows(db_session, [poster.id])
    assert (audit.field, audit.value_before, audit.value_after) == (
        "price",
        "1890.00",
        "1490.00",
    )
    assert audit.reason == WHY_PRICE
    assert audit.source == path.name


async def test_a_grade_commit_still_clears_the_shelf_in_the_same_transaction(
    db_session: AsyncSession, tmp_path: Path, use_test_session: None
) -> None:
    poster = await _shelf_poster(db_session, condition_grade=PosterCondition.very_fine)
    path = _sheet(
        tmp_path,
        [_row(poster, condition_grade="fine", condition_grade_reason=WHY_GRADE)],
    )

    assert await run(_args(path, commit=True), "test", now=REVIEWED_AT) == 0

    refreshed = await _refresh(db_session, poster.id)
    await db_session.refresh(refreshed)
    assert refreshed.verified_at is None
    assert refreshed.published_at is None


async def test_grade_and_price_in_one_row_land_together_and_leave_the_shelf(
    db_session: AsyncSession, tmp_path: Path, use_test_session: None
) -> None:
    """RAGNAROK `641dd653` ของจริง — เกรดกับราคาคู่กัน หนึ่งแถว หนึ่งทรานแซกชัน (A9-D1 ค)"""
    poster = await _shelf_poster(db_session, condition_grade=PosterCondition.very_fine)
    path = _sheet(
        tmp_path,
        [
            _row(
                poster,
                condition_grade="fine",
                condition_grade_reason=WHY_GRADE,
                price="1290",
                price_reason=WHY_PRICE,
            )
        ],
    )

    assert await run(_args(path, commit=True), "test", now=REVIEWED_AT) == 0

    refreshed = await _refresh(db_session, poster.id)
    await db_session.refresh(refreshed)
    assert refreshed.condition_grade is PosterCondition.fine
    assert refreshed.price == Decimal("1290.00")
    assert refreshed.verified_at is None and refreshed.published_at is None
    assert await _audit_fields(db_session, poster.id) == [
        "condition_grade",
        "price",
        "published_at",
        "verified_at",
    ]


async def test_the_same_price_in_another_spelling_writes_nothing_and_leaves_no_history(
    db_session: AsyncSession, tmp_path: Path, use_test_session: None
) -> None:
    poster = await _shelf_poster(db_session, price="890.00")
    path = _sheet(tmp_path, [_price(poster, "890")])

    assert await run(_args(path, commit=True), "test", now=REVIEWED_AT) == 0

    assert await _all_audit_rows(db_session, [poster.id]) == []
    assert await _price_of(db_session, poster.id) == Decimal("890.00")


# --------------------------------------------------------------------------
# A9-D7 — ไม่มีใครถือของอยู่ (รายเงื่อนไข · ทั้งไฟล์ · ไม่มีแถวใดถูกเขียน)
# --------------------------------------------------------------------------


async def _hold_by_status(session: AsyncSession, poster: Poster) -> None:
    poster.status = PosterStatus.reserved
    await session.flush()


async def _hold_by_active_reservation(session: AsyncSession, poster: Poster) -> None:
    """status ยังเป็น `available` — แยกเงื่อนไข (b) ออกจาก (a) ให้เห็นว่าตัวไหนจับ"""
    buyer = await _buyer(session)
    session.add(
        Reservation(
            poster_id=poster.id,
            user_id=buyer.id,
            status=ReservationStatus.active,
            expires_at=REVIEWED_AT + timedelta(minutes=30),
        )
    )
    await session.flush()


async def _hold_by_expired_but_unflipped_reservation(
    session: AsyncSession, poster: Poster
) -> None:
    """หมดเวลาไปแล้วแต่ยังไม่มีใครพลิก (`status` ยัง `active`) — A9-D7 ปฏิเสธเหมือนกัน"""
    buyer = await _buyer(session)
    session.add(
        Reservation(
            poster_id=poster.id,
            user_id=buyer.id,
            status=ReservationStatus.active,
            expires_at=REVIEWED_AT - timedelta(days=3),
        )
    )
    await session.flush()


async def _hold_by_live_order(session: AsyncSession, poster: Poster) -> None:
    """ออร์เดอร์ที่ยังไม่จบ โดย status ยัง `available` และไม่มี reservation active —
    แยกเงื่อนไข (c) ออกจาก (a)/(b)"""
    buyer = await _buyer(session)
    reservation = Reservation(
        poster_id=poster.id,
        user_id=buyer.id,
        status=ReservationStatus.converted,
        expires_at=REVIEWED_AT + timedelta(minutes=30),
    )
    session.add(reservation)
    await session.flush()
    session.add(
        Order(
            order_no=f"PN-261222-{uuid.uuid4().int % 10**9:09d}"[:20],
            poster_id=poster.id,
            buyer_id=buyer.id,
            seller_id=HOUSE_SELLER_ID,
            reservation_id=reservation.id,
            status=OrderStatus.AWAITING_PAYMENT,
            item_price=Decimal("1890.00"),
            shipping_fee=Decimal("0.00"),
            total_amount=Decimal("1890.00"),
            commission_rate_bps=1000,
            commission_amount=Decimal("189.00"),
            seller_payout_amount=Decimal("1701.00"),
            item_title="held",
            item_image_urls={},
        )
    )
    await session.flush()


HOLDS = {
    "status_is_not_available": _hold_by_status,
    "active_reservation": _hold_by_active_reservation,
    "active_reservation_past_its_expiry": _hold_by_expired_but_unflipped_reservation,
    "live_order": _hold_by_live_order,
}


@pytest.mark.parametrize("commit", [False, True], ids=["dry_run", "commit"])
@pytest.mark.parametrize("hold", HOLDS)
async def test_one_held_row_refuses_the_whole_file_and_writes_nothing(
    hold: str,
    commit: bool,
    db_session: AsyncSession,
    tmp_path: Path,
    use_test_session: None,
) -> None:
    clean = await _shelf_poster(db_session, title="CLEAN NEIGHBOUR")
    held = await _shelf_poster(db_session, title="HELD")
    await HOLDS[hold](db_session, held)
    path = _sheet(tmp_path, [_price(clean, "1490"), _price(held, "1490")])

    with pytest.raises(PrecheckError, match="A9-D7") as exc:
        await run(_args(path, commit=commit), "test", now=REVIEWED_AT)

    assert str(held.id) in str(exc.value)
    assert str(clean.id) not in str(exc.value)  # ชี้เฉพาะแถวที่ผิด
    # ทั้งไฟล์ — แถวที่ดีอยู่ข้าง ๆ ก็ไม่ถูกเขียน และไม่มีประวัติเลยสักแถว
    assert await _price_of(db_session, clean.id) == Decimal("1890.00")
    assert await _price_of(db_session, held.id) == Decimal("1890.00")
    assert await _all_audit_rows(db_session, [clean.id, held.id]) == []


async def test_a_held_row_does_not_block_a_file_that_only_changes_its_grade(
    db_session: AsyncSession, tmp_path: Path, use_test_session: None
) -> None:
    """ขอบเขตของ A9-D7 = แถวที่เขียน `price` เท่านั้น (แถวแก้เกรดบนของที่ถูกจอง = BL-204)
    — พิสูจน์ว่าด่านไม่ถูกขยายไปครอบพฤติกรรมเดิม"""
    held = await _shelf_poster(db_session, condition_grade=PosterCondition.very_fine)
    await _hold_by_status(db_session, held)
    path = _sheet(
        tmp_path, [_row(held, condition_grade="fine", condition_grade_reason=WHY_GRADE)]
    )

    assert await run(_args(path, commit=True), "test", now=REVIEWED_AT) == 0

    refreshed = await _refresh(db_session, held.id)
    await db_session.refresh(refreshed)
    assert refreshed.condition_grade is PosterCondition.fine


async def test_a_same_price_row_on_a_held_poster_is_not_a_price_write(
    db_session: AsyncSession, tmp_path: Path, use_test_session: None
) -> None:
    held = await _shelf_poster(db_session, price="890.00")
    await _hold_by_active_reservation(db_session, held)
    path = _sheet(tmp_path, [_price(held, "890")])

    assert await run(_args(path, commit=True), "test", now=REVIEWED_AT) == 0


async def test_the_sheet_never_flips_an_expired_reservation_or_touches_status(
    db_session: AsyncSession, tmp_path: Path, use_test_session: None
) -> None:
    """A9-D7 · ADR-0025 D5 — เส้นนี้ไม่พลิก reservation ที่หมดเวลา และไม่เขียน `status`"""
    held = await _shelf_poster(db_session)
    await _hold_by_expired_but_unflipped_reservation(db_session, held)
    path = _sheet(tmp_path, [_price(held, "1490")])

    with pytest.raises(PrecheckError):
        await run(_args(path, commit=True), "test", now=REVIEWED_AT)

    statuses = (
        await db_session.scalars(
            select(Reservation.status).where(Reservation.poster_id == held.id)
        )
    ).all()
    assert statuses == [ReservationStatus.active]
    assert (await _refresh(db_session, held.id)).status is PosterStatus.available


# --------------------------------------------------------------------------
# A9-D4 — เกณฑ์ 5 เท่าทั้ง dry-run และ commit
# --------------------------------------------------------------------------


@pytest.mark.parametrize("commit", [False, True], ids=["dry_run", "commit"])
@pytest.mark.parametrize("new", ["9451", "377"])
async def test_a_price_beyond_five_times_either_way_refuses_the_whole_file(
    new: str,
    commit: bool,
    db_session: AsyncSession,
    tmp_path: Path,
    use_test_session: None,
) -> None:
    fine = await _shelf_poster(db_session)
    wild = await _shelf_poster(db_session)
    path = _sheet(tmp_path, [_price(fine, "1490"), _price(wild, new)])

    with pytest.raises(PrecheckError, match="เกิน 5 เท่า"):
        await run(_args(path, commit=commit), "test", now=REVIEWED_AT)

    assert await _price_of(db_session, fine.id) == Decimal("1890.00")
    assert await _all_audit_rows(db_session, [fine.id, wild.id]) == []


@pytest.mark.parametrize("new", ["9450", "378"])
async def test_the_exact_five_times_boundary_is_still_allowed(
    new: str, db_session: AsyncSession, tmp_path: Path, use_test_session: None
) -> None:
    poster = await _shelf_poster(db_session)
    path = _sheet(tmp_path, [_price(poster, new)])

    assert await run(_args(path, commit=True), "test", now=REVIEWED_AT) == 0
    assert await _price_of(db_session, poster.id) == Decimal(new)


# --------------------------------------------------------------------------
# AC-7 — dry-run พิมพ์จาก DB (ไม่ใช่จากใบงาน)
# --------------------------------------------------------------------------


async def test_dry_run_prints_what_the_database_says_not_what_the_sheet_says(
    db_session: AsyncSession,
    tmp_path: Path,
    use_test_session: None,
    capsys: pytest.CaptureFixture[str],
) -> None:
    stays = await _shelf_poster(db_session, title="ONLY PRICE", price="1890.00")
    leaves = await _shelf_poster(
        db_session,
        title="GRADE AND PRICE",
        price="1890.00",
        condition_grade=PosterCondition.very_fine,
    )
    path = _sheet(
        tmp_path,
        [
            # ช่อง current_* ในใบงานเป็นของคน อาจเก่า/ผิด — รายงานต้องไม่อ่านมัน
            _row(
                stays,
                price="1490",
                price_reason=WHY_PRICE,
                current_price="999",
                title="WRONG TITLE FROM THE SHEET",
            ),
            _row(
                leaves,
                price="1290",
                price_reason=WHY_PRICE,
                condition_grade="fine",
                condition_grade_reason=WHY_GRADE,
            ),
        ],
    )

    assert await run(_args(path, commit=False), "test", now=REVIEWED_AT) == 0
    out = capsys.readouterr().out

    assert "'ONLY PRICE'" in out and "'GRADE AND PRICE'" in out
    assert "WRONG TITLE FROM THE SHEET" not in out
    assert "ราคา 1890.00 → 1490.00  ส่วนต่าง -400.00 บาท (-21.2%)" in out
    assert "ราคา 1890.00 → 1290.00  ส่วนต่าง -600.00 บาท (-31.7%)" in out
    assert "เกรดหลังรอบนี้ : fine" in out and "เกรดหลังรอบนี้ : very_good" in out
    assert "status : available" in out
    # ค้น "999" ในผลลัพธ์ทั้งก้อนไม่ได้ — uuid ที่พิมพ์ในรายการหลุดร้านสุ่มเลขมาตรงได้ (M-2)
    # ดึงเฉพาะบรรทัดราคาแล้วเทียบทั้งชุด
    import re

    price_lines = re.findall(r"ราคา (\S+) → (\S+)", out)
    assert sorted(price_lines) == [("1890.00", "1290.00"), ("1890.00", "1490.00")]
    leaving = out.split("แถวที่จะหลุดร้านหลังรอบนี้ 1 แถว")[1]
    assert "GRADE AND PRICE" in leaving
    assert "ONLY PRICE" not in leaving  # ราคาอย่างเดียวไม่หลุดร้าน
    # dry-run ไม่เขียนอะไร
    assert await _price_of(db_session, stays.id) == Decimal("1890.00")


# --------------------------------------------------------------------------
# A9-D6 — ล็อกเรียงตาม id · ตรวจแผนซ้ำใต้ล็อก
# --------------------------------------------------------------------------


def _record_locks(monkeypatch: pytest.MonkeyPatch) -> list[uuid.UUID]:
    calls: list[uuid.UUID] = []
    original = mod.poster_repository.get_for_update

    async def spy(session, poster_id):
        calls.append(poster_id)
        return await original(session, poster_id)

    monkeypatch.setattr(mod.poster_repository, "get_for_update", spy)
    return calls


async def test_rows_are_locked_in_id_order_whatever_order_the_sheet_lists_them(
    db_session: AsyncSession,
    tmp_path: Path,
    use_test_session: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    posters = [await _shelf_poster(db_session) for _ in range(4)]
    by_id_desc = sorted(posters, key=lambda p: p.id, reverse=True)
    path = _sheet(tmp_path, [_price(p, "1490") for p in by_id_desc])
    calls = _record_locks(monkeypatch)

    assert await run(_args(path, commit=True), "test", now=REVIEWED_AT) == 0

    assert calls == sorted(p.id for p in posters)
    assert calls != [p.id for p in by_id_desc]  # ใบงานเรียงสวนทาง — ไม่ใช่ฟลุ๊ค


async def test_only_rows_the_plan_writes_are_locked(
    db_session: AsyncSession,
    tmp_path: Path,
    use_test_session: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    writes = await _shelf_poster(db_session)
    same = await _shelf_poster(db_session, price="890.00")
    blank = await _shelf_poster(db_session)
    path = _sheet(tmp_path, [_price(writes, "1490"), _price(same, "890"), _row(blank)])
    calls = _record_locks(monkeypatch)

    assert await run(_args(path, commit=True), "test", now=REVIEWED_AT) == 0

    assert calls == [writes.id]


async def test_a_dry_run_takes_no_lock_at_all(
    db_session: AsyncSession,
    tmp_path: Path,
    use_test_session: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    poster = await _shelf_poster(db_session)
    path = _sheet(tmp_path, [_price(poster, "1490")])
    calls = _record_locks(monkeypatch)

    assert await run(_args(path, commit=False), "test", now=REVIEWED_AT) == 0

    assert calls == []


def _change_price_just_after_the_lock(
    monkeypatch: pytest.MonkeyPatch, session: AsyncSession, new: str
) -> None:
    """จำลอง "ใครสักคนแก้ราคาแล้ว commit" ในช่องว่างระหว่างผ่านด่านกับได้ล็อก — เกิดหลัง
    ล็อกได้ทันที (ก่อนที่ตัวแก้ราคาจะอ่านสถานะซ้ำ) เพื่อให้เทสคุมเวลาได้เป๊ะ"""
    original = mod.poster_repository.get_for_update

    async def lock_then_someone_else_wins(sess, poster_id):
        poster = await original(sess, poster_id)
        await sess.execute(
            update(Poster).where(Poster.id == poster_id).values(price=Decimal(new))
        )
        return poster

    monkeypatch.setattr(
        mod.poster_repository, "get_for_update", lock_then_someone_else_wins
    )


async def test_a_price_that_moved_before_the_lock_was_taken_stops_the_write(
    db_session: AsyncSession,
    tmp_path: Path,
    use_test_session: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bystander = await _shelf_poster(db_session)
    poster = await _shelf_poster(db_session)
    path = _sheet(tmp_path, [_price(bystander, "1490"), _price(poster, "1490")])
    # ข้อมูลตั้งต้นต้อง "commit แล้ว" ก่อน — ไม่งั้น rollback ของ `run()` ลบทั้งแถวที่เพิ่ง
    # seed ในทรานแซกชันเดียวกัน (ของจริงบน production ข้อมูลถูก commit มานานแล้ว)
    poster_id, bystander_id = poster.id, bystander.id  # commit แล้ว attribute หมดอายุ
    await db_session.commit()
    _change_price_just_after_the_lock(monkeypatch, db_session, "1990.00")

    with pytest.raises(PlanChangedUnderLock, match="dry-run ใหม่") as exc:
        await run(_args(path, commit=True), "test", now=REVIEWED_AT)

    assert "A9-D6" in str(exc.value)
    # ไม่เขียนอะไรเลย — ทั้งแถวที่ขยับและแถวข้าง ๆ (ราคา 1990 ที่ "คนอื่น" จำลองเขียนอยู่ใน
    # ทรานแซกชันเดียวกับเทส จึงถูก rollback ไปด้วย — สิ่งที่พิสูจน์ได้คือ *ไม่มี 1490 ของเรา*)
    assert await _price_of(db_session, poster_id) == Decimal("1890.00")
    assert await _price_of(db_session, bystander_id) == Decimal("1890.00")
    assert await _all_audit_rows(db_session, [poster_id, bystander_id]) == []


async def test_a_poster_reserved_between_the_gate_and_the_lock_is_refused_under_the_lock(
    db_session: AsyncSession,
    tmp_path: Path,
    use_test_session: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """แผนไม่เปลี่ยน (ราคาเดิม/ค่าใหม่เท่าเดิม) แต่ `status` ขยับ — เทียบแผนอย่างเดียวจับ
    ไม่ได้ ต้องเป็นด่าน A9-D7 ที่รันซ้ำใต้ล็อก (ข้อ 4 ของ D6)"""
    poster = await _shelf_poster(db_session)
    path = _sheet(tmp_path, [_price(poster, "1490")])
    poster_id = poster.id
    await db_session.commit()
    original = mod.poster_repository.get_for_update

    async def lock_then_get_reserved(sess, poster_id):
        locked = await original(sess, poster_id)
        await sess.execute(
            update(Poster)
            .where(Poster.id == poster_id)
            .values(status=PosterStatus.reserved)
        )
        return locked

    monkeypatch.setattr(mod.poster_repository, "get_for_update", lock_then_get_reserved)

    with pytest.raises(PrecheckError, match="A9-D7"):
        await run(_args(path, commit=True), "test", now=REVIEWED_AT)

    assert await _price_of(db_session, poster_id) == Decimal("1890.00")
    assert await _all_audit_rows(db_session, [poster_id]) == []


# --------------------------------------------------------------------------
# production — ล็อกเกิด **หลัง** ด่านผู้คน · ล้มใต้ล็อก = audit `failed`
# --------------------------------------------------------------------------


def _production_args(path: Path, tmp_path: Path, **overrides):
    base = dict(
        commit=False,
        target="production",
        actor=PRODUCTION_ACTOR_EMAIL,
        audit_log=str(tmp_path / "audit" / "correction.jsonl"),
    )
    base.update(overrides)
    return _args(path, **base)


async def test_on_production_the_lock_is_taken_only_after_every_human_gate(
    db_session: AsyncSession,
    tmp_path: Path,
    use_test_session: None,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A9-D6 ข้อ 1 — ห้ามถือล็อกระหว่างรอคนกรอก TOTP/พิมพ์ชื่อ target"""
    await _make_production_admin(db_session)
    _setup_production_environment(monkeypatch, tmp_path, at=REVIEWED_AT)
    poster = await _shelf_poster(db_session)
    path = _sheet(tmp_path, [_price(poster, "1490")])

    await run(
        _production_args(path, tmp_path), "test  [--target production]", now=REVIEWED_AT
    )
    plan_hash = _extract_plan_hash(capsys.readouterr().out)

    events: list[str] = []
    code_prompt = gate.getpass.getpass
    monkeypatch.setattr(
        gate.getpass,
        "getpass",
        lambda prompt="": events.append("totp") or code_prompt(prompt),
    )
    typed = __import__("builtins").input
    monkeypatch.setattr(
        "builtins.input", lambda prompt="": events.append("typed") or typed(prompt)
    )
    original = mod.poster_repository.get_for_update

    async def spy(session, poster_id):
        events.append("lock")
        return await original(session, poster_id)

    monkeypatch.setattr(mod.poster_repository, "get_for_update", spy)
    _advance_totp(monkeypatch, at=REVIEWED_AT + timedelta(seconds=30))
    # _advance_totp แทนที่ getpass/input ด้วยของมันเอง — ห่อซ้ำเพื่อให้บันทึกลำดับได้
    code_prompt = gate.getpass.getpass
    monkeypatch.setattr(
        gate.getpass,
        "getpass",
        lambda prompt="": events.append("totp") or code_prompt(prompt),
    )

    rc = await run(
        _production_args(
            path,
            tmp_path,
            commit=True,
            plan_hash=plan_hash,
            backup_ref=str(tmp_path / "backups" / "prod.dump"),
        ),
        "test  [--target production]",
        now=REVIEWED_AT,
    )

    assert rc == 0
    assert events.count("lock") == 1
    assert "totp" in events and "typed" in events
    assert events.index("lock") > max(
        i for i, e in enumerate(events) if e in ("totp", "typed")
    )
    assert await _price_of(db_session, poster.id) == Decimal("1490.00")


async def test_on_production_a_change_found_under_the_lock_is_audited_as_failed(
    db_session: AsyncSession,
    tmp_path: Path,
    use_test_session: None,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    await _make_production_admin(db_session)
    _setup_production_environment(monkeypatch, tmp_path, at=REVIEWED_AT)
    poster = await _shelf_poster(db_session)
    path = _sheet(tmp_path, [_price(poster, "1490")])
    audit_log = tmp_path / "audit" / "correction.jsonl"

    await run(
        _production_args(path, tmp_path), "test  [--target production]", now=REVIEWED_AT
    )
    plan_hash = _extract_plan_hash(capsys.readouterr().out)
    assert not audit_log.exists()  # dry-run ไม่ทิ้ง intent

    _advance_totp(monkeypatch, at=REVIEWED_AT + timedelta(seconds=30))
    _change_price_just_after_the_lock(monkeypatch, db_session, "1990.00")

    with pytest.raises(PlanChangedUnderLock):
        await run(
            _production_args(
                path,
                tmp_path,
                commit=True,
                plan_hash=plan_hash,
                backup_ref=str(tmp_path / "backups" / "prod.dump"),
            ),
            "test  [--target production]",
            now=REVIEWED_AT,
        )

    phases = [json.loads(line)["phase"] for line in audit_log.read_text().splitlines()]
    assert phases == ["intent", "failed"]
    assert "committed" not in phases
    failed = json.loads(audit_log.read_text().splitlines()[-1])
    assert failed["error"] == "PlanChangedUnderLock"
    assert failed["rows_written"] == 0
    # audit JSONL ไม่มีราคา (A5-D3 · A9-D8) — ตรวจโครงสร้าง (ชุดคีย์ + ค่ารายฟิลด์) ไม่ใช่ค้น
    # สตริงในไฟล์ดิบ: ไฟล์ดิบมี sha256/uuid/ชื่อ tmp path ที่สุ่มเลขออกมาตรงกับ "1490" ได้เอง
    # (INF-60 critic M-2 — แดง 2/250 รอบ)
    _assert_audit_lines_carry_no_price(audit_log, expected_phases=["intent", "failed"])
    assert await _all_audit_rows(db_session, [poster.id]) == []


async def test_a_failed_commit_releases_the_transaction_on_every_target(
    db_session: AsyncSession,
    tmp_path: Path,
    use_test_session: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A9-D6 — rollback ไม่ได้อยู่แค่ในสาขา production (dev/sit ก็ถือล็อกค้างไม่ได้)"""
    poster = await _shelf_poster(db_session)
    path = _sheet(tmp_path, [_price(poster, "1490")])
    rolled_back: list[bool] = []
    original_rollback = db_session.rollback

    async def spy_rollback():
        rolled_back.append(True)
        # ไม่ rollback จริง — ทรานแซกชันของ fixture ห่อทั้งเทสไว้ (savepoint)
        return None

    monkeypatch.setattr(db_session, "rollback", spy_rollback)
    _change_price_just_after_the_lock(monkeypatch, db_session, "1990.00")

    with pytest.raises(PlanChangedUnderLock):
        await run(_args(path, commit=True), "test", now=REVIEWED_AT)

    assert rolled_back == [True]
    assert original_rollback is not None


# --------------------------------------------------------------------------
# INF-60 critic L-1 — ด่าน sold และด่านก่อนเซ็น "รันซ้ำใต้ล็อก" (A9-D6 ข้อ 4)
# แผนไม่เปลี่ยน (status/รูปไม่อยู่ใน `PlannedWrite`) ⇒ เทียบแผนจับไม่ได้ ต้องเป็นด่านเอง
# --------------------------------------------------------------------------


def _after_the_lock(monkeypatch: pytest.MonkeyPatch, change) -> None:
    original = mod.poster_repository.get_for_update

    async def lock_then_change(sess, poster_id):
        locked = await original(sess, poster_id)
        await change(sess, poster_id)
        return locked

    monkeypatch.setattr(mod.poster_repository, "get_for_update", lock_then_change)


async def test_a_poster_sold_after_the_gate_is_refused_by_the_sold_gate_under_the_lock(
    db_session: AsyncSession,
    tmp_path: Path,
    use_test_session: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    poster = await _shelf_poster(db_session)
    path = _sheet(tmp_path, [_price(poster, "1490")])
    poster_id = poster.id
    await db_session.commit()

    async def become_sold(sess, pid):
        await sess.execute(
            update(Poster)
            .where(Poster.id == pid)
            .values(status=PosterStatus.sold, sold_at=PAST_SIGNED_AT)
        )

    _after_the_lock(monkeypatch, become_sold)

    # match ด่าน sold โดยเฉพาะ — ถ้าถอดด่านนี้ใต้ล็อก ด่าน A9-D7 จะปฏิเสธแทนด้วยข้อความอื่น
    # (status != available) ⇒ เทสต้องแดง ไม่ใช่ผ่านเพราะด่านข้าง ๆ รับช่วง
    with pytest.raises(PrecheckError, match="A-D11"):
        await run(_args(path, commit=True), "test", now=REVIEWED_AT)

    assert await _price_of(db_session, poster_id) == Decimal("1890.00")
    assert await _all_audit_rows(db_session, [poster_id]) == []


async def test_a_front_photo_gone_after_the_gate_stops_the_signature_under_the_lock(
    db_session: AsyncSession,
    tmp_path: Path,
    use_test_session: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from sqlalchemy import delete

    from app.models.poster import PosterImage

    poster = await _make_poster(db_session, verified_at=None)
    counts_path = _manual_csv(tmp_path, {poster.id: "1"})
    path = _sheet(
        tmp_path,
        [_row(poster, verified_at="SIGN", verified_at_reason="ตรวจครบทุกมิติแล้ว")],
    )
    poster_id = poster.id
    await db_session.commit()

    async def lose_the_front_photo(sess, pid):
        await sess.execute(delete(PosterImage).where(PosterImage.poster_id == pid))

    _after_the_lock(monkeypatch, lose_the_front_photo)

    with pytest.raises(PrecheckError, match="เซ็นรับไม่ได้"):
        await run(_args(path, commit=True, counts=counts_path), "test", now=REVIEWED_AT)

    refreshed = await _refresh(db_session, poster_id)
    assert refreshed.verified_at is None
    assert await _all_audit_rows(db_session, [poster_id]) == []


# --------------------------------------------------------------------------
# INF-60 critic L-3 — plan-hash จับราคาที่ขยับหลัง dry-run · audit JSONL เส้นสำเร็จไม่มีราคา
# --------------------------------------------------------------------------


async def test_a_price_that_moves_after_the_dry_run_is_refused_by_the_plan_hash(
    db_session: AsyncSession,
    tmp_path: Path,
    use_test_session: None,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    await _make_production_admin(db_session)
    _setup_production_environment(monkeypatch, tmp_path, at=REVIEWED_AT)
    poster = await _shelf_poster(db_session)
    path = _sheet(tmp_path, [_price(poster, "1490")])
    audit_log = tmp_path / "audit" / "correction.jsonl"

    await run(
        _production_args(path, tmp_path), "test  [--target production]", now=REVIEWED_AT
    )
    plan_hash = _extract_plan_hash(capsys.readouterr().out)

    # คนอื่นแก้ราคาหลัง dry-run (ค่าใหม่ 1990 ยังอยู่ในช่วง 5 เท่าของ 1490 → ด่านอื่นไม่ขวาง)
    await db_session.execute(
        update(Poster).where(Poster.id == poster.id).values(price=Decimal("1990.00"))
    )
    _advance_totp(monkeypatch, at=REVIEWED_AT + timedelta(seconds=30))

    with pytest.raises(PrecheckError, match="plan-hash"):
        await run(
            _production_args(
                path,
                tmp_path,
                commit=True,
                plan_hash=plan_hash,
                backup_ref=str(tmp_path / "backups" / "prod.dump"),
            ),
            "test  [--target production]",
            now=REVIEWED_AT,
        )

    assert await _price_of(db_session, poster.id) == Decimal("1990.00")  # ไม่ถูกเรา
    assert not audit_log.exists()  # ถูกปฏิเสธก่อน intent
    assert await _all_audit_rows(db_session, [poster.id]) == []


async def test_a_successful_production_commit_leaves_intent_and_committed_without_a_price(
    db_session: AsyncSession,
    tmp_path: Path,
    use_test_session: None,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    await _make_production_admin(db_session)
    _setup_production_environment(monkeypatch, tmp_path, at=REVIEWED_AT)
    poster = await _shelf_poster(db_session)
    path = _sheet(tmp_path, [_price(poster, "1490")])
    audit_log = tmp_path / "audit" / "correction.jsonl"

    await run(
        _production_args(path, tmp_path), "test  [--target production]", now=REVIEWED_AT
    )
    plan_hash = _extract_plan_hash(capsys.readouterr().out)
    _advance_totp(monkeypatch, at=REVIEWED_AT + timedelta(seconds=30))

    rc = await run(
        _production_args(
            path,
            tmp_path,
            commit=True,
            plan_hash=plan_hash,
            backup_ref=str(tmp_path / "backups" / "prod.dump"),
        ),
        "test  [--target production]",
        now=REVIEWED_AT,
    )

    assert rc == 0
    assert await _price_of(db_session, poster.id) == Decimal("1490.00")
    lines = _assert_audit_lines_carry_no_price(
        audit_log, expected_phases=["intent", "committed"]
    )
    assert lines[-1]["rows_written"] == 1
    assert lines[-1]["plan_hash"] == plan_hash
    # ประวัติราคาอยู่ที่ตาราง ไม่ใช่ไฟล์ (A9-D8)
    history = await _all_audit_rows(db_session, [poster.id])
    assert [(r.field, r.value_before, r.value_after) for r in history] == [
        ("price", "1890.00", "1490.00")
    ]


# --------------------------------------------------------------------------
# INF-60 critic M-1 — `--field price` บนใบงานที่มีเกรดด้วย
# --------------------------------------------------------------------------


async def test_field_price_on_a_sheet_that_also_has_a_grade_reports_and_writes_only_the_price(
    db_session: AsyncSession,
    tmp_path: Path,
    use_test_session: None,
    capsys: pytest.CaptureFixture[str],
) -> None:
    poster = await _shelf_poster(db_session)  # เกรดใน DB = very_good
    path = _sheet(
        tmp_path,
        [
            _row(
                poster,
                price="1490",
                price_reason=WHY_PRICE,
                condition_grade="fine",
                condition_grade_reason=WHY_GRADE,
            )
        ],
    )
    poster_id = poster.id
    await db_session.commit()

    assert (
        await run(_args(path, commit=False, field=["price"]), "test", now=REVIEWED_AT)
        == 0
    )
    out = capsys.readouterr().out
    assert "เกรดหลังรอบนี้ : very_good" in out
    assert "เกรดหลังรอบนี้ : fine" not in out
    assert "แถวที่จะหลุดร้านหลังรอบนี้" not in out  # ไม่มีเกรดเขียน ⇒ ไม่ cascade
    assert "ถูก --field ตัดออก 1 ช่อง" in out
    assert "condition_grade" in out.split("ถูก --field ตัดออก")[1].split("แยกทีละ")[0]

    assert (
        await run(_args(path, commit=True, field=["price"]), "test", now=REVIEWED_AT)
        == 0
    )
    refreshed = await _refresh(db_session, poster_id)
    assert refreshed.price == Decimal("1490.00")
    assert refreshed.condition_grade is PosterCondition.very_good
    assert refreshed.published_at == PAST_SIGNED_AT
    assert await _audit_fields(db_session, poster_id) == ["price"]


# --------------------------------------------------------------------------
# INF-60 critic รอบ 2 N-1 — `--field verified_at` กับใบงานที่กรอกค่าที่แฟล็กปิดไว้
# ค่าที่ไม่ถูกเขียนต้องไม่ทำให้ด่านก่อนเซ็นผ่าน (ทั้ง dry-run และ commit)
# --------------------------------------------------------------------------


@pytest.mark.parametrize("commit", [False, True], ids=["dry_run", "commit"])
async def test_sign_is_refused_when_only_a_closed_grade_in_the_sheet_would_satisfy_the_gate(
    commit: bool,
    db_session: AsyncSession,
    tmp_path: Path,
    use_test_session: None,
) -> None:
    poster = await _make_poster(db_session, condition_grade=None, verified_at=None)
    counts = _manual_csv(tmp_path, {poster.id: "1"})
    path = _sheet(
        tmp_path,
        [
            _row(
                poster,
                condition_grade="fine",
                condition_grade_reason=WHY_GRADE,
                verified_at="SIGN",
                verified_at_reason="ตรวจครบทุกมิติแล้ว",
            )
        ],
    )
    poster_id = poster.id
    await db_session.commit()

    with pytest.raises(PrecheckError, match="เซ็นรับไม่ได้"):
        await run(
            _args(path, commit=commit, field=["verified_at"], counts=counts),
            "test",
            now=REVIEWED_AT,
        )

    refreshed = await _refresh(db_session, poster_id)
    assert refreshed.verified_at is None
    assert refreshed.condition_grade is None  # เกรดในใบงานไม่ถูกเขียนด้วย
    assert await _all_audit_rows(db_session, [poster_id]) == []


@pytest.mark.parametrize("commit", [False, True], ids=["dry_run", "commit"])
async def test_sign_is_refused_when_only_a_closed_is_unique_in_the_sheet_would_satisfy_the_gate(
    commit: bool,
    db_session: AsyncSession,
    tmp_path: Path,
    use_test_session: None,
) -> None:
    poster = await _make_poster(db_session, is_unique=False, verified_at=None)
    counts = _manual_csv(tmp_path, {poster.id: "1"})
    path = _sheet(
        tmp_path,
        [
            _row(
                poster,
                is_unique="Y",
                is_unique_reason="นับแล้วมีใบเดียว",
                verified_at="SIGN",
                verified_at_reason="ตรวจครบทุกมิติแล้ว",
            )
        ],
    )
    poster_id = poster.id
    await db_session.commit()

    with pytest.raises(PrecheckError, match="เซ็นรับไม่ได้"):
        await run(
            _args(path, commit=commit, field=["verified_at"], counts=counts),
            "test",
            now=REVIEWED_AT,
        )

    refreshed = await _refresh(db_session, poster_id)
    assert refreshed.verified_at is None
    assert refreshed.is_unique is False
    assert await _all_audit_rows(db_session, [poster_id]) == []


async def test_the_same_sheet_signs_when_the_flag_opens_the_fields_it_fills(
    db_session: AsyncSession,
    tmp_path: Path,
    use_test_session: None,
) -> None:
    """positive control — เปิดฟิลด์ที่กรอกด้วย ใบเดียวกันเซ็นได้จริง (เทสข้างบนจึงแดงเพราะ
    แฟล็กปิด ไม่ใช่เพราะข้อมูลชุดนี้เซ็นไม่ได้อยู่แล้ว) · ใช้ `is_unique` เพราะเส้นนี้เติมเกรด
    ที่ยังเป็น NULL ไม่ได้ (SKIP_NO_TARGET — เส้นที่ 3 เป็นเจ้าของ)"""
    poster = await _make_poster(db_session, is_unique=False, verified_at=None)
    counts = _manual_csv(tmp_path, {poster.id: "1"})
    path = _sheet(
        tmp_path,
        [
            _row(
                poster,
                is_unique="Y",
                is_unique_reason="นับแล้วมีใบเดียว",
                verified_at="SIGN",
                verified_at_reason="ตรวจครบทุกมิติแล้ว",
            )
        ],
    )
    assert (
        await run(
            _args(path, commit=True, field=["is_unique", "verified_at"], counts=counts),
            "test",
            now=REVIEWED_AT,
        )
        == 0
    )
    refreshed = await _refresh(db_session, poster.id)
    assert refreshed.is_unique is True
    assert refreshed.verified_at == REVIEWED_AT
