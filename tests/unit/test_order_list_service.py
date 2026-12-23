"""`order_service.list_my_orders()` — SCR-09 สไลซ์ A (ADR-0035 Amendment 7)

ออร์เดอร์ถูก seed ตรงเข้าตาราง (ไม่ผ่าน `create_order()`) เพราะเทสต้องคุม `created_at` ·
`status` · `expires_at` ทีละใบ — ทรานแซกชันเดียวทำให้ `now()` ของ DB คงที่ทั้งเทส
เรียงลำดับจึงต้องตั้ง `created_at` เองเสมอ
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.media import build_media_url
from app.models.enums import (
    OrderStatus,
    PaymentStatus,
    PosterCondition,
    PosterImageKind,
    PosterStatus,
    ReservationStatus,
)
from app.models.order import Order
from app.models.payment import Payment
from app.models.poster import Poster, PosterImage
from app.models.reservation import Reservation
from app.models.seller import SellerProfile
from app.models.user import User
from app.schemas import order as schema_order
from app.services import order_service
from tests.unit.test_order_service import NOW, _a_listing, _reserve_and_order
from tests.unit.test_order_service import _a_seller as _a_seller_real
from tests.unit.test_order_service_admin_lanes import _an_admin, _rejectable_order

AT = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
BASE = datetime(2026, 11, 1, tzinfo=UTC)


async def _a_user(session: AsyncSession, label: str) -> User:
    user = User(email=f"{label}-{uuid.uuid4().hex[:8]}@example.test", is_verified=True)
    session.add(user)
    await session.flush()
    return user


async def _a_seller(session: AsyncSession) -> SellerProfile:
    owner = await _a_user(session, "seller")
    seller = SellerProfile(
        user_id=owner.id,
        display_name="ร้านทดสอบ",
        real_name="ผู้ขายทดสอบ",
        bank_name="ธนาคารทดสอบ",
        bank_account_name="ผู้ขายทดสอบ",
        bank_account_no="0000000000",
    )
    session.add(seller)
    await session.flush()
    return seller


async def _seed_order(
    session: AsyncSession,
    seller: SellerProfile,
    buyer: User,
    *,
    status: OrderStatus = OrderStatus.AWAITING_PAYMENT,
    created_at: datetime = BASE,
    expires_at: datetime | None = AT + timedelta(minutes=30),
    images: dict | None = None,
    **extra: object,
) -> Order:
    """`expires_at=None` = ออร์เดอร์ไม่มี `reservation_id`"""
    poster = Poster(
        seller_id=seller.id,
        approved_at=BASE,
        title="The Matrix",
        price=Decimal("4500.00"),
        shipping_fee=Decimal("0.00"),
        condition_grade=PosterCondition.very_fine,
        status=PosterStatus.available,
        published_at=BASE,
        verified_at=BASE,
    )
    session.add(poster)
    await session.flush()
    reservation_id = None
    if expires_at is not None:
        reservation = Reservation(
            poster_id=poster.id,
            user_id=buyer.id,
            status=ReservationStatus.converted,
            expires_at=expires_at,
        )
        session.add(reservation)
        await session.flush()
        reservation_id = reservation.id
    if status in (OrderStatus.CANCELLED, OrderStatus.REFUNDED):
        extra.setdefault("cancellation_reason", "เหตุผลทดสอบ")
    order = Order(
        order_no=f"PN-261201-{uuid.uuid4().int % 10**9:09d}"[:20],
        poster_id=poster.id,
        buyer_id=buyer.id,
        seller_id=seller.id,
        reservation_id=reservation_id,
        status=status,
        item_price=Decimal("4500.00"),
        shipping_fee=Decimal("0.00"),
        total_amount=Decimal("4500.00"),
        commission_rate_bps=1000,
        commission_amount=Decimal("450.00"),
        seller_payout_amount=Decimal("4050.00"),
        item_title="The Matrix",
        item_image_urls=images,
        created_at=created_at,
        **extra,
    )
    session.add(order)
    await session.flush()
    return order


async def _list(session, buyer, *, limit=20, offset=0, at=AT):
    return await order_service.list_my_orders(
        session, buyer.id, limit=limit, offset=offset, at=at
    )


async def test_returns_only_the_callers_orders_as_an_exact_id_set(
    db_session: AsyncSession,
) -> None:
    seller = await _a_seller(db_session)
    me = await _a_user(db_session, "me")
    other = await _a_user(db_session, "other")
    mine = {
        (await _seed_order(db_session, seller, me)).id,
        (await _seed_order(db_session, seller, me)).id,
    }
    theirs = {(await _seed_order(db_session, seller, other)).id}

    items, total = await _list(db_session, me)

    assert {i.id for i in items} == mine
    assert not ({i.id for i in items} & theirs)
    assert total == 2
    other_items, other_total = await _list(db_session, other)
    assert {i.id for i in other_items} == theirs
    assert other_total == 1


async def test_newest_first_with_id_as_tiebreak_and_paging(
    db_session: AsyncSession,
) -> None:
    seller = await _a_seller(db_session)
    me = await _a_user(db_session, "me")
    o_old = await _seed_order(db_session, seller, me, created_at=BASE)
    o_new = await _seed_order(
        db_session, seller, me, created_at=BASE + timedelta(days=2)
    )
    # ห้าแถว created_at เท่ากันเป๊ะ — ถอด `Order.id.desc()` แล้วลำดับตรง id desc
    # โดยบังเอิญได้แค่ 1/120 ต่อรอบ
    tied = [
        await _seed_order(db_session, seller, me, created_at=BASE + timedelta(days=1))
        for _ in range(5)
    ]
    tied_desc = sorted((o.id for o in tied), reverse=True)
    expected = [o_new.id, *tied_desc, o_old.id]

    items, total = await _list(db_session, me)
    assert [i.id for i in items] == expected
    assert total == 7

    page, total = await _list(db_session, me, limit=3, offset=2)
    assert [i.id for i in page] == expected[2:5]
    assert total == 7  # total ไม่ขึ้นกับ limit/offset

    beyond, total = await _list(db_session, me, limit=2, offset=10)
    assert beyond == []
    assert total == 7


async def test_overdue_boundary_is_inclusive_and_one_microsecond_earlier_is_not(
    db_session: AsyncSession,
) -> None:
    seller = await _a_seller(db_session)
    me = await _a_user(db_session, "me")
    order = await _seed_order(db_session, seller, me, expires_at=AT)

    (at_edge,), _ = await _list(db_session, me, at=AT)
    (just_before,), _ = await _list(db_session, me, at=AT - timedelta(microseconds=1))

    assert at_edge.id == order.id
    assert at_edge.payment_due_at == AT
    assert at_edge.is_payment_overdue is True
    assert just_before.is_payment_overdue is False


async def test_overdue_is_false_for_every_status_but_awaiting_payment(
    db_session: AsyncSession,
) -> None:
    seller = await _a_seller(db_session)
    me = await _a_user(db_session, "me")
    expired = AT - timedelta(hours=5)
    by_status = {}
    for st in OrderStatus:
        by_status[st] = (
            await _seed_order(db_session, seller, me, status=st, expires_at=expired)
        ).id

    items, _ = await _list(db_session, me)
    overdue = {i.status.value: i.is_payment_overdue for i in items}

    assert overdue["AWAITING_PAYMENT"] is True
    assert {k for k, v in overdue.items() if v} == {"AWAITING_PAYMENT"}
    assert len(items) == len(OrderStatus)


async def test_no_reservation_means_no_due_date_and_never_overdue(
    db_session: AsyncSession,
) -> None:
    seller = await _a_seller(db_session)
    me = await _a_user(db_session, "me")
    await _seed_order(db_session, seller, me, expires_at=None)

    (item,), _ = await _list(db_session, me)

    assert item.payment_due_at is None
    assert item.is_payment_overdue is False


async def test_payment_status_is_null_without_payment_rows_and_latest_wins(
    db_session: AsyncSession,
) -> None:
    seller = await _a_seller(db_session)
    me = await _a_user(db_session, "me")
    admin = await _a_user(db_session, "admin")
    bare = await _seed_order(db_session, seller, me, created_at=BASE)
    multi = await _seed_order(
        db_session, seller, me, created_at=BASE + timedelta(days=1)
    )
    for status, when, extra in (
        (
            PaymentStatus.REJECTED,
            BASE,
            {"rejection_reason": "ยอดไม่ตรง", "verified_by": admin.id},
        ),
        (PaymentStatus.CLAIMED, BASE + timedelta(hours=1), {}),
    ):
        db_session.add(
            Payment(
                order_id=multi.id,
                status=status,
                amount_expected=Decimal("4500.00"),
                created_at=when,
                **extra,
            )
        )
    await db_session.flush()

    items, _ = await _list(db_session, me)
    by_id = {i.id: i for i in items}

    assert by_id[bare.id].payment_status is None
    assert by_id[multi.id].payment_status is not None
    assert by_id[multi.id].payment_status.value == "CLAIMED"  # ไม่ใช่ REJECTED แถวแรก


async def test_rejected_order_carries_the_reason_and_shipped_order_the_tracking(
    db_session: AsyncSession,
) -> None:
    seller = await _a_seller(db_session)
    me = await _a_user(db_session, "me")
    shipped_at = BASE + timedelta(days=3)
    rejected = await _seed_order(
        db_session,
        seller,
        me,
        status=OrderStatus.CANCELLED,
        cancellation_reason="สลิปไม่ตรงกับยอด",
        created_at=BASE,
    )
    shipped = await _seed_order(
        db_session,
        seller,
        me,
        status=OrderStatus.SHIPPED,
        carrier="Kerry",
        tracking_no="KE123456",
        shipped_at=shipped_at,
        created_at=BASE + timedelta(days=1),
    )

    items, _ = await _list(db_session, me)
    by_id = {i.id: i for i in items}

    assert by_id[rejected.id].cancellation_reason == "สลิปไม่ตรงกับยอด"
    assert by_id[shipped.id].carrier == "Kerry"
    assert by_id[shipped.id].tracking_no == "KE123456"
    assert by_id[shipped.id].shipped_at == shipped_at
    assert by_id[shipped.id].cancellation_reason is None


async def test_thumbnail_is_the_first_snapshot_image_or_none(
    db_session: AsyncSession,
) -> None:
    seller = await _a_seller(db_session)
    me = await _a_user(db_session, "me")
    with_imgs = await _seed_order(
        db_session,
        seller,
        me,
        images={"urls": ["https://m.test/a.jpg", "https://m.test/b.jpg"]},
        created_at=BASE,
    )
    empty = await _seed_order(
        db_session,
        seller,
        me,
        images={"urls": []},
        created_at=BASE + timedelta(days=1),
    )
    null = await _seed_order(
        db_session, seller, me, images=None, created_at=BASE + timedelta(days=2)
    )

    items, _ = await _list(db_session, me)
    by_id = {i.id: i for i in items}

    assert by_id[with_imgs.id].item_thumbnail_url == "https://m.test/a.jpg"
    assert by_id[empty.id].item_thumbnail_url is None
    assert by_id[null.id].item_thumbnail_url is None


async def test_latest_payment_ties_on_created_at_are_broken_by_id_desc(
    db_session: AsyncSession,
) -> None:
    """แปดออร์เดอร์ × สอง payment `created_at` เท่ากัน สถานะต่างกัน — ผู้ชนะต้องเป็น
    แถวที่ `id` มากกว่า · สลับลำดับ insert ครึ่งหนึ่งไม่ให้ลำดับกายภาพบังเอิญตรง"""
    seller = await _a_seller(db_session)
    me = await _a_user(db_session, "me")
    admin = await _a_user(db_session, "admin")
    expected: dict[uuid.UUID, str] = {}
    for n in range(8):
        order = await _seed_order(
            db_session, seller, me, created_at=BASE + timedelta(days=n)
        )
        # ผู้ชนะสลับทุกสองออร์เดอร์ (ไม่ผูกกับลำดับ insert ที่สลับทุกใบ) — ปล่อยให้ uuid4
        # สุ่มผู้ชนะเอง ทั้งแปดใบจะออกสถานะเดียวกันได้ 1 ใน 128 รอบ แล้วเทสแดงเอง
        low, high = sorted((uuid.uuid4(), uuid.uuid4()))
        claimed_id, rejected_id = (high, low) if n // 2 % 2 else (low, high)
        rows = [
            Payment(
                id=claimed_id,
                order_id=order.id,
                status=PaymentStatus.CLAIMED,
                amount_expected=Decimal("4500.00"),
                created_at=BASE,
            ),
            Payment(
                id=rejected_id,
                order_id=order.id,
                status=PaymentStatus.REJECTED,
                amount_expected=Decimal("4500.00"),
                created_at=BASE,
                rejection_reason="ยอดไม่ตรง",
                verified_by=admin.id,
            ),
        ]
        expected[order.id] = max(rows, key=lambda r: r.id).status.value
        for row in rows if n % 2 else reversed(rows):
            db_session.add(row)
            await db_session.flush()

    items, _ = await _list(db_session, me)

    assert {i.id: i.payment_status.value for i in items} == expected
    assert set(expected.values()) == {"CLAIMED", "REJECTED"}  # เทสไม่โมฆะ


# ══════════════════════════════════════════════════════════════════════════
# เส้นเขียนจริงของ INF-41 / create_order() → ผู้อ่านของ GET /orders (M-2 · M-3)
# ออร์เดอร์ในส่วนนี้ **ไม่ได้ seed ตรง** — ถ้าผู้เขียนเปลี่ยนสิ่งที่เขียน ผู้อ่านต้องแดง
# ══════════════════════════════════════════════════════════════════════════


async def test_a_rejected_payment_reads_back_as_cancelled_rejected_with_the_exact_reason(
    db_session: AsyncSession,
) -> None:
    order, _ = await _rejectable_order(db_session)
    admin = await _an_admin(db_session)
    reason = "ยอดโอนไม่ตรงกับยอดสั่งซื้อ กรุณาจองและสั่งซื้อใหม่ผ่านแอป"

    await order_service.reject_payment(
        db_session, order.id, actor_user_id=admin.id, reason=reason, at=NOW
    )
    items, total = await order_service.list_my_orders(
        db_session, order.buyer_id, limit=20, offset=0, at=NOW
    )

    assert total == 1
    (item,) = items
    assert item.id == order.id
    assert item.status.value == "CANCELLED"
    assert item.payment_status is not None
    assert item.payment_status.value == "REJECTED"
    assert item.cancellation_reason == reason
    assert item.is_payment_overdue is False


async def test_a_verified_payment_reads_back_as_awaiting_shipment_verified(
    db_session: AsyncSession,
) -> None:
    order, _ = await _rejectable_order(db_session)
    admin = await _an_admin(db_session)

    await order_service.verify_payment(
        db_session,
        order.id,
        actor_user_id=admin.id,
        bank_statement_checked=True,
        at=NOW,
    )
    (item,), _ = await order_service.list_my_orders(
        db_session, order.buyer_id, limit=20, offset=0, at=NOW
    )

    assert item.status.value == "AWAITING_SHIPMENT"
    assert item.payment_status is not None
    assert item.payment_status.value == "VERIFIED"
    assert item.cancellation_reason is None


async def test_a_claimed_payment_under_review_reads_back_as_review_claimed(
    db_session: AsyncSession,
) -> None:
    order, _ = await _rejectable_order(db_session)  # PAYMENT_REVIEW + CLAIMED

    (item,), _ = await order_service.list_my_orders(
        db_session, order.buyer_id, limit=20, offset=0, at=NOW
    )

    assert item.status.value == "PAYMENT_REVIEW"
    assert item.payment_status is not None
    assert item.payment_status.value == "CLAIMED"
    assert item.cancellation_reason is None


def test_schema_enums_carry_exactly_the_model_enum_values() -> None:
    """ผูก `schemas.order` กับ `models.enums` — schema ตัดค่าไปหนึ่งตัวแล้วเทสนี้แดง
    ก่อนที่ผู้ซื้อจะเจอ 500 ตอนอ่านออร์เดอร์ที่อยู่สถานะนั้น"""
    assert {m.value for m in schema_order.PaymentStatus} == {
        m.value for m in PaymentStatus
    }
    assert {m.value for m in schema_order.OrderStatus} == {m.value for m in OrderStatus}


async def test_the_snapshot_create_order_writes_is_the_one_the_list_reads(
    db_session: AsyncSession,
) -> None:
    seller = await _a_seller_real(db_session)
    poster = await _a_listing(db_session, seller)
    keys = [f"posters/public/{poster.id}/{n}.jpg" for n in range(2)]
    for n, key in enumerate(keys):
        db_session.add(
            PosterImage(
                poster_id=poster.id,
                storage_key=key,
                kind=PosterImageKind.FRONT,
                is_primary=n == 0,
                sort_order=n,
            )
        )
    await db_session.flush()
    buyer = await _a_user(db_session, "buyer")

    order = await _reserve_and_order(db_session, poster, buyer)
    (item,), _ = await order_service.list_my_orders(
        db_session, buyer.id, limit=20, offset=0, at=NOW
    )

    assert item.id == order.id
    assert item.item_thumbnail_url == build_media_url(keys[0])
    assert item.item_thumbnail_url is not None
