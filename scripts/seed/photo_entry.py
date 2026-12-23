#!/usr/bin/env python3
"""เส้นที่ 8 ขั้นที่ 2 — เขียนแถว `poster_images` จากใบรายการ (ADR-0015 Amendment 10 · INF-59)

    ./venv/bin/python scripts/seed/photo_entry.py --manifest <ใบรายการ.csv>            # dry-run
    ./venv/bin/python scripts/seed/photo_entry.py --manifest <ใบรายการ.csv> --commit

ใบรายการมาจาก `photo_upload.py` (ขั้นที่ 1 — อัปรูปจากเครื่องผู้ดูแล) · ขั้นตอนเต็มต่อ target
(dev · sit · production) อยู่ที่ `scripts/seed/README.md` §เส้นที่ 8 — **ไม่เขียนซ้ำที่นี่**

🔴 **ขั้นนี้ไม่มี Pillow/boto3 และไม่มี credential ของ bucket** (`ADR-0006` A1-D2) — ห้าม import
สองไลบรารีนั้นที่ไหนในไฟล์นี้ (มีเทส) · ตรวจว่า object มีจริงด้วยการ GET ทาง `MEDIA_BASE_URL`
ของ target แล้วเทียบ sha256 เท่านั้น

## โหมดเดียว: โฟลเดอร์ของใบ = รูปทั้งหมดของใบนั้นหลังรอบนี้ (A10-D3)

ต่อใบ เทียบ `storage_key` ในใบรายการกับแถวที่มีอยู่ใน DB:

| กรณี | ทำ |
|---|---|
| key อยู่ในใบรายการ ไม่มีแถว | **เพิ่ม** |
| มีแถว ไม่อยู่ในใบรายการ | **ลบ** (แถวเท่านั้น — ไม่ลบ object ใน bucket) |
| key ตรงและค่าอื่นตรงทั้งหมด (kind · sort_order · is_primary · กว้าง · สูง) | **คงเดิม** — รันซ้ำ = ไม่เขียนอะไร |
| key ตรงแต่ค่าอื่นต่าง | **แทนที่** = ลบแล้วเพิ่มแถวใหม่ (ไม่มีทางที่ "คงเดิม" เงียบ ๆ ทั้งที่ค่าไม่ตรง) |

ลบก่อนเพิ่ม ทั้งไฟล์ในทรานแซกชันเดียว (`uq_poster_images_primary` ไม่ deferrable · ผู้อ่านเห็นชุดเดิม
หรือชุดใหม่ ไม่มีจังหวะที่ใบเหลือ `FRONT` 0 รูป) · **เขียนได้แค่ตาราง `poster_images`** — ไม่แตะ `posters`
(ไม่ขยับ `status`/`verified_at`/`published_at` · A10-D7)

## ลำดับ (กติกาล็อก/ด่านสถานะอยู่ที่ skill `stock-integrity` · A10-D5 ทรง A9-D6)

อ่านใบรายการ (fail-closed) → GET ทุก key เทียบ sha256 → อ่านสถานะ → แผน → ปฏิเสธทั้งไฟล์ถ้าใบใด
ไม่ใช่ `available` / มี reservation `active` / มีออร์เดอร์ที่ยังไม่จบ → (production) ด่าน ①–⑧ → `intent`
→ ล็อก `posters` เรียง id → คำนวณแผนและสถานะซ้ำ ต้องเท่าเดิม → ลบ → เพิ่ม → commit → `committed`
"""

from __future__ import annotations

import argparse
import os
import sys
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

SEED_DIR = Path(__file__).resolve().parent
REPO_ROOT = SEED_DIR.parents[1]
sys.path.insert(0, str(REPO_ROOT))

from scripts.seed._photo_manifest import (  # noqa: E402
    BANDS,
    ManifestEntry,
    fetch,
    parse_manifest,
)
from scripts.seed._shared import PrecheckError  # noqa: E402
from scripts.seed.apply_suggestions import _load_env  # noqa: E402

# 🔴 import **object เดียวกัน ไม่ก๊อป** — `assert_target`/`TARGETS`/`SIT_ENV_FILE`
# เป็นตัวเดียวกับทุกเส้นที่มี `--target` (มีเทส identity ล็อกที่
# tests/unit/test_seed_lane_shared_rules.py)
from scripts.seed.manual_entry import (  # noqa: E402
    SIT_ENV_FILE,
    TARGETS,
    assert_target,
)

LANE = "photo"


@dataclass(frozen=True)
class ExistingImage:
    id: uuid.UUID
    storage_key: str
    kind: str
    sort_order: int
    is_primary: bool
    width_px: int | None
    height_px: int | None


@dataclass(frozen=True)
class PosterState:
    """ทุกอย่างที่แผนของใบหนึ่งขึ้นกับ — อ่านจาก DB ทั้งหมด (AC-7: ไม่ป้อนค่าเอง)"""

    exists: bool
    title: str
    status: Any
    on_shop: bool
    has_active_reservation: bool
    has_live_order: bool
    images: tuple[ExistingImage, ...]


@dataclass(frozen=True)
class PosterPlan:
    """แผนของใบหนึ่ง · เทียบด้วย `==` ตอนตรวจซ้ำใต้ล็อก — **สถานะอยู่ในแผน** จึงจับทั้งรูปที่ขยับ
    และสถานะที่ขยับ (reserve/ออร์เดอร์เข้ามาระหว่างรอ) ในการเทียบเดียว"""

    poster_id: uuid.UUID
    title: str = field(compare=False)
    status: Any
    on_shop: bool
    has_active_reservation: bool
    has_live_order: bool
    remove: tuple[ExistingImage, ...]
    add: tuple[ManifestEntry, ...]
    keep: tuple[str, ...]
    # จำนวนรูปแยกชนิด ก่อน → หลัง (รายงานอย่างเดียว · derive จากสองข้างบนอยู่แล้ว)
    before: tuple[tuple[str, int], ...] = field(compare=False)
    after: tuple[tuple[str, int], ...] = field(compare=False)

    @property
    def replaced(self) -> tuple[str, ...]:
        return tuple(
            sorted(
                {r.storage_key for r in self.remove} & {a.storage_key for a in self.add}
            )
        )

    @property
    def changes(self) -> int:
        return len(self.remove) + len(self.add)


def _same_row(existing: ExistingImage, entry: ManifestEntry) -> bool:
    return (
        existing.kind == entry.kind
        and existing.sort_order == entry.sort_order
        and existing.is_primary == entry.is_primary
        and existing.width_px == entry.width_px
        and existing.height_px == entry.height_px
    )


def plan_poster(
    poster_id: uuid.UUID, entries: list[ManifestEntry], state: PosterState
) -> PosterPlan:
    """🔴 pure — ลบ/เพิ่ม/คง ของใบเดียว"""
    if not state.exists:
        raise PrecheckError(
            f"`{poster_id}` — ไม่มีใบนี้ในตาราง posters (เส้นนี้ไม่สร้างใบ)"
        )
    wanted = {e.storage_key: e for e in entries}
    have = {i.storage_key: i for i in state.images}
    remove: list[ExistingImage] = []
    add: list[ManifestEntry] = []
    keep: list[str] = []
    for key, image in have.items():
        if key not in wanted:
            remove.append(image)
        elif _same_row(image, wanted[key]):
            keep.append(key)
        else:
            remove.append(image)
            add.append(wanted[key])
    add.extend(entry for key, entry in wanted.items() if key not in have)
    before = {kind: 0 for kind in BANDS}
    for image in state.images:
        before[image.kind] = before.get(image.kind, 0) + 1
    after = {kind: 0 for kind in BANDS}
    for entry in entries:
        after[entry.kind] += 1
    return PosterPlan(
        poster_id=poster_id,
        title=state.title,
        status=state.status,
        on_shop=state.on_shop,
        has_active_reservation=state.has_active_reservation,
        has_live_order=state.has_live_order,
        remove=tuple(sorted(remove, key=lambda r: r.storage_key)),
        add=tuple(sorted(add, key=lambda a: a.storage_key)),
        keep=tuple(sorted(keep)),
        before=tuple(sorted(before.items())),
        after=tuple(sorted(after.items())),
    )


def plan_all(
    by_poster: dict[uuid.UUID, list[ManifestEntry]],
    states: dict[uuid.UUID, PosterState],
) -> list[PosterPlan]:
    return [
        plan_poster(poster_id, by_poster[poster_id], states[poster_id])
        for poster_id in sorted(by_poster, key=str)
    ]


def assert_nobody_holds_these_posters(plans: list[PosterPlan]) -> None:
    """A10-D5 — ปฏิเสธ**ทั้งไฟล์**ถ้าใบใดไม่ใช่ `available` · มี reservation `active` (ไม่ว่าหมดเวลา
    แล้วหรือยัง) · มีออร์เดอร์ที่ยังไม่จบ · อ่านอย่างเดียว ไม่พลิกสถานะของใคร (กติกา: skill `stock-integrity`)
    """
    from app.models.enums import PosterStatus

    offenders: list[str] = []
    for plan in plans:
        reasons: list[str] = []
        if plan.status is not PosterStatus.available:
            reasons.append(f"status = {getattr(plan.status, 'value', plan.status)}")
        if plan.has_active_reservation:
            reasons.append("มี reservation active")
        if plan.has_live_order:
            reasons.append("มีออร์เดอร์ที่ยังไม่จบ")
        if reasons:
            offenders.append(f"{plan.poster_id}: " + " · ".join(reasons))
    if offenders:
        raise PrecheckError(
            "เปลี่ยนรูปไม่ได้ — มีใบที่ไม่ได้อยู่ในสภาพที่ไม่มีใครถือของ ปฏิเสธทั้งไฟล์ "
            "ไม่เขียนอะไรเลยแม้ใบอื่นจะถูกต้อง (ADR-0015 A10-D5):\n  "
            + "\n  ".join(offenders)
            + "\n\nรอให้จอง/ออร์เดอร์จบก่อน แล้ว dry-run ใหม่ — เส้นนี้ไม่พลิกสถานะของใคร"
        )


def verify_objects(entries: list[ManifestEntry]) -> None:
    """A10-D2 — GET ทุก key ทาง `MEDIA_BASE_URL` ของ target แล้วเทียบ sha256 กับใบรายการ

    ทั้ง dry-run และ commit · **ก่อนล็อก/ก่อนเขียนอะไรทั้งสิ้น** · รวบความผิดทั้งหมดแล้ว raise
    ครั้งเดียว (หาย/sha ไม่ตรง/ขนาดผิด) ⇒ ไม่เขียนสักแถว · อัปผิด bucket = หาไม่เจอที่นี่
    """
    import hashlib

    from app.core.media import build_media_url

    problems: list[str] = []
    for entry in entries:
        try:
            body = fetch(build_media_url(entry.storage_key), limit=entry.size_bytes)
        except PrecheckError as exc:
            problems.append(f"{entry.storage_key}: {exc}")
            continue
        if hashlib.sha256(body).hexdigest() != entry.sha256:
            problems.append(f"{entry.storage_key}: sha256 ไม่ตรงกับใบรายการ")
        elif len(body) != entry.size_bytes:
            problems.append(f"{entry.storage_key}: ขนาดไม่ตรงกับใบรายการ")
    if problems:
        raise PrecheckError(
            "object ใน bucket ของ target นี้ไม่ตรงกับใบรายการ — ไม่เขียนอะไรเลย "
            "(อัปผิด bucket / อัปไม่ครบ / ไฟล์ถูกเปลี่ยน):\n  " + "\n  ".join(problems)
        )


async def load_states(
    session: Any, poster_ids: list[uuid.UUID]
) -> dict[uuid.UUID, PosterState]:
    from types import SimpleNamespace

    from sqlalchemy import select

    from app.models.poster import Poster, PosterImage
    from app.repositories import order_repository, reservation_repository
    from app.services.poster_service import is_published

    posters = {
        row.id: row
        for row in (
            await session.execute(
                select(
                    Poster.id, Poster.title, Poster.status, Poster.published_at
                ).where(Poster.id.in_(poster_ids))
            )
        ).all()
    }
    images = (
        await session.execute(
            select(
                PosterImage.id,
                PosterImage.poster_id,
                PosterImage.storage_key,
                PosterImage.kind,
                PosterImage.sort_order,
                PosterImage.is_primary,
                PosterImage.width_px,
                PosterImage.height_px,
            ).where(PosterImage.poster_id.in_(poster_ids))
        )
    ).all()
    states: dict[uuid.UUID, PosterState] = {}
    for poster_id in poster_ids:
        row = posters.get(poster_id)
        if row is None:
            states[poster_id] = PosterState(False, "", None, False, False, False, ())
            continue
        mine = tuple(
            sorted(
                (
                    ExistingImage(
                        id=i.id,
                        storage_key=i.storage_key,
                        kind=getattr(i.kind, "value", str(i.kind)),
                        sort_order=i.sort_order,
                        is_primary=i.is_primary,
                        width_px=i.width_px,
                        height_px=i.height_px,
                    )
                    for i in images
                    if i.poster_id == poster_id
                ),
                key=lambda image: image.storage_key,
            )
        )
        states[poster_id] = PosterState(
            exists=True,
            title=row.title,
            status=row.status,
            on_shop=is_published(
                SimpleNamespace(published_at=row.published_at, status=row.status)  # type: ignore[arg-type]
            ),
            has_active_reservation=bool(
                await reservation_repository.get_active_reservation(session, poster_id)
            ),
            has_live_order=bool(
                await order_repository.get_live_for_poster(session, poster_id)
            ),
            images=mine,
        )
    return states


def _plan_digest_input(plans: list[PosterPlan]) -> str:
    """A10-D4 — แผนผูกทุกแถวที่จะลบ (id + key) · เพิ่ม (ค่าทุกคอลัมน์ที่เขียน) · คง · และสถานะ

    ไม่ผูก `title` (ไม่ใช่สิ่งที่เขียน) · เรียงตาม id ⇒ ลำดับใบรายการไม่มีผล
    """
    parts = []
    for plan in sorted(plans, key=lambda p: str(p.poster_id)):
        parts.append(
            (
                str(plan.poster_id),
                getattr(plan.status, "value", str(plan.status)),
                plan.on_shop,
                plan.has_active_reservation,
                plan.has_live_order,
                tuple(sorted((str(r.id), r.storage_key) for r in plan.remove)),
                tuple(
                    sorted(
                        (
                            a.storage_key,
                            a.kind,
                            a.sort_order,
                            a.is_primary,
                            a.width_px,
                            a.height_px,
                        )
                        for a in plan.add
                    )
                ),
                plan.keep,
            )
        )
    return repr(parts)


def _report(plans: list[PosterPlan], target_label: str, *, committed: bool) -> None:
    print("=" * 72)
    print("เส้นที่ 8 ขั้นเขียนแถว — โฟลเดอร์ = รูปทั้งหมดของใบ (ADR-0015 A10)")
    print(
        f"target       : {target_label}  (mode={'COMMIT' if committed else 'DRY-RUN'})"
    )
    for plan in plans:
        before, after = dict(plan.before), dict(plan.after)
        kept = set(plan.keep)
        shop = "อยู่บนร้าน" if plan.on_shop else "ไม่อยู่บนร้าน"
        print(
            f"\n{plan.poster_id}  {plan.title}\n"
            f"  status={getattr(plan.status, 'value', plan.status)} · {shop}"
        )
        print(
            "  รูปก่อน→หลัง : "
            + " · ".join(f"{k} {before.get(k, 0)}→{after.get(k, 0)}" for k in BANDS)
        )
        if not plan.changes:
            print("  ไม่มีอะไรเปลี่ยน (รันซ้ำ)")
        for image in plan.remove:
            tag = "แทนที่(ลบ)" if image.storage_key in plan.replaced else "ลบ"
            print(
                f"  - {tag:<10} {image.kind:<6} {image.sort_order:>3} {image.storage_key}"
            )
        for entry in plan.add:
            tag = "แทนที่(เพิ่ม)" if entry.storage_key in plan.replaced else "เพิ่ม"
            print(
                f"  + {tag:<13} {entry.kind:<6} {entry.sort_order:>3} {entry.storage_key}"
            )
        print(f"  = คงเดิม {len(kept)} รูป")
    total_remove = sum(len(p.remove) for p in plans)
    total_add = sum(len(p.add) for p in plans)
    print(f"\nรวม {len(plans)} ใบ · ลบ {total_remove} แถว · เพิ่ม {total_add} แถว")
    print("🔴 ไม่ลบ object ใน bucket — แถวที่ลบหายจากใบแต่ไฟล์ยังอยู่")
    if not committed:
        print("\nDRY-RUN — ยังไม่เขียน DB · ใส่ --commit เมื่อพร้อม")
    print("=" * 72)


class PlanChangedUnderLock(PrecheckError):
    """แผนที่คำนวณใหม่ใต้ล็อกไม่เท่าแผนที่ผ่านด่านมา (A10-D5) — DB ขยับระหว่างรอคน · ไม่เขียนอะไร"""


async def _lock_and_recheck(
    session: Any,
    plans: list[PosterPlan],
    by_poster: dict[uuid.UUID, list[ManifestEntry]],
) -> None:
    """A10-D5 — ล็อก `posters` ทุกใบในใบรายการ **เรียงตาม id** (ลำดับเดียวทั้งระบบ) แล้วอ่านสถานะ
    และคำนวณแผนซ้ำ ต้องเท่าเดิมทุกตัวอักษร · สถานะอยู่ในแผนจึงไม่มีด่านสถานะแยกอีกชั้น
    """
    from app.repositories import poster_repository

    ids = sorted(by_poster, key=str)
    for poster_id in ids:
        if await poster_repository.get_for_update(session, poster_id) is None:
            raise PlanChangedUnderLock(
                f"ใบ {poster_id} หายไประหว่างรอ — ไม่เขียนอะไร รัน dry-run ใหม่"
            )
    fresh = plan_all(by_poster, await load_states(session, ids))
    if fresh != plans:
        changed = [
            str(old.poster_id)
            for old, new in zip(plans, fresh, strict=True)
            if old != new
        ]
        raise PlanChangedUnderLock(
            "สถานะหรือรูปใน DB ขยับหลังผ่านด่านและก่อนเขียน — แผนที่คำนวณใหม่ใต้ล็อกไม่ตรงกับ"
            "แผนที่ผ่านด่านมา ไม่เขียนอะไรเลย (ADR-0015 A10-D5) · รัน dry-run ใหม่:\n  "
            + "\n  ".join(changed)
        )


def _removed_keys(plans: list[PosterPlan]) -> dict[str, list[str]]:
    """A10-D6 — key ที่ถูกถอดต่อใบ (เฉพาะใบที่มีถอด) — ใส่ที่ระดับ record ของ lane ไม่เพิ่มคีย์ใน
    `audit_record()` (A5-D3 · ทรง A8-D6)"""
    return {
        str(p.poster_id): [r.storage_key for r in p.remove] for p in plans if p.remove
    }


async def run(args: argparse.Namespace, target_label: str, *, now: datetime) -> int:
    from sqlalchemy import delete

    from app.core.database import async_session_maker
    from app.models.enums import PosterImageKind
    from app.models.poster import PosterImage
    from scripts import _production_gate
    from scripts._audit import AuditWriteFailed, append_audit_line

    try:
        manifest_bytes = args.manifest.read_bytes()
    except OSError as exc:
        raise PrecheckError(f"อ่านใบรายการไม่ได้ ({type(exc).__name__})") from None
    entries = parse_manifest(manifest_bytes)
    by_poster: dict[uuid.UUID, list[ManifestEntry]] = {}
    for entry in entries:
        by_poster.setdefault(entry.poster_id, []).append(entry)

    # A10-D2 — object ต้องมีจริงก่อนอ่าน DB/ล็อกอะไรทั้งสิ้น (ทั้ง dry-run และ commit)
    verify_objects(entries)

    async with async_session_maker() as session:
        ids = sorted(by_poster, key=str)
        plans = plan_all(by_poster, await load_states(session, ids))
        assert_nobody_holds_these_posters(plans)

        digest = _production_gate.plan_digest(manifest_bytes, _plan_digest_input(plans))
        gate_result = None
        is_production = getattr(args, "target", "dev") == "production"
        if is_production:
            gate_result = await _production_gate.production_gate(
                session, args, lane=LANE, plans_digest=digest, now=now
            )
        # 🔴 พิมพ์ plan-hash **หลัง** ผ่านด่านเสมอ (production ไม่ให้เห็น hash ถ้าด่านไม่ผ่าน)
        print(f"\nplan-hash (ใช้กับ --plan-hash ตอน --commit): {digest}")

        _report(plans, target_label, committed=args.commit)
        if not args.commit:
            return 0

        audit_path: Path | None = None
        audit_kwargs: dict[str, Any] = {}
        if is_production:
            audit_path = Path(args.audit_log)
            audit_kwargs = dict(
                lane=LANE,
                target=args.target,
                file_name=args.manifest.name,
                file_sha256=_sha256(manifest_bytes),
                plan_hash=digest,
                rows_planned=sum(p.changes for p in plans),
                actor_user_id=gate_result.actor_user_id,
                reviewed_at=now,
                ran_at=now,
                backup_ref=args.backup_ref,
                image_tag=gate_result.image_tag,
            )
            try:
                intent = _production_gate.audit_record(
                    phase="intent", rows_written=0, **audit_kwargs
                )
                intent["removed_keys"] = _removed_keys(plans)
                append_audit_line(audit_path, intent)
            except AuditWriteFailed as exc:
                print(
                    f"เขียน audit ไม่สำเร็จ ({exc}) — ไม่เขียนอะไรลง DB",
                    file=sys.stderr,
                )
                return 1

        written = 0
        try:
            await _lock_and_recheck(session, plans, by_poster)
            # ลบก่อนเพิ่ม (A10-D3) — `uq_poster_images_primary` ไม่ deferrable
            remove_ids = [image.id for p in plans for image in p.remove]
            if remove_ids:
                await session.execute(
                    delete(PosterImage).where(PosterImage.id.in_(remove_ids))
                )
                await session.flush()
            for plan in plans:
                for entry in plan.add:
                    session.add(
                        PosterImage(
                            poster_id=entry.poster_id,
                            storage_key=entry.storage_key,
                            kind=PosterImageKind(entry.kind),
                            sort_order=entry.sort_order,
                            is_primary=entry.is_primary,
                            width_px=entry.width_px,
                            height_px=entry.height_px,
                        )
                    )
            await session.flush()
            written = len(remove_ids) + sum(len(p.add) for p in plans)
            await session.commit()
        except Exception as exc:
            await session.rollback()
            if audit_path is not None:
                try:
                    append_audit_line(
                        audit_path,
                        _production_gate.audit_record(
                            phase="failed",
                            rows_written=0,
                            error=type(exc).__name__,
                            **audit_kwargs,
                        ),
                    )
                except AuditWriteFailed:
                    pass
            raise

        if audit_path is not None:
            committed = _production_gate.audit_record(
                phase="committed", rows_written=written, **audit_kwargs
            )
            committed["removed_keys"] = _removed_keys(plans)
            try:
                append_audit_line(audit_path, committed)
            except AuditWriteFailed as exc:
                print(
                    f"🔴 เขียน DB สำเร็จแล้วแต่เขียน audit committed ไม่สำเร็จ ({exc}) — "
                    "ห้ามรันซ้ำ · เก็บรายการ key ที่ถอดจากจอรอบ dry-run ไว้",
                    file=sys.stderr,
                )
                return 1
    print(f"\nเขียนแล้ว {written} แถว (ลบ+เพิ่ม) ใน {len(plans)} ใบ")
    return 0


def _sha256(raw: bytes) -> str:
    import hashlib

    return hashlib.sha256(raw).hexdigest()


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument(
        "--manifest",
        type=Path,
        required=True,
        help="ใบรายการจาก photo_upload.py — ไม่มี default · production ต้องอยู่ใต้โฟลเดอร์ที่ "
        "mount เข้าคอนเทนเนอร์ (README §เส้นที่ 8)",
    )
    parser.add_argument(
        "--commit",
        action="store_true",
        help="เขียน database จริง (ไม่ใส่ = dry-run วางแผนอย่างเดียว · GET ตรวจ object ทั้งสองโหมด)",
    )
    parser.add_argument(
        "--target",
        choices=TARGETS,
        default="dev",
        help="ปลายทาง — sit ต้องรันข้างในคอนเทนเนอร์ sit และ DATABASE_URL ต้องตรงกับ "
        f"{SIT_ENV_FILE} เป๊ะ · production เปิดแล้ว (ADR-0015 A10-D1) ต้องรันในคอนเทนเนอร์ "
        "production และผ่านด่าน 8 ข้อ (--actor · TOTP · --plan-hash · --audit-log · --backup-ref)",
    )
    parser.add_argument(
        "--actor",
        default=None,
        metavar="<อีเมลแอดมิน google-only>",
        help="บังคับเมื่อ --target production (A3-D3 ①)",
    )
    parser.add_argument(
        "--plan-hash",
        default=None,
        metavar="<sha256>",
        help="บังคับตอน --commit บน production (A3-D3 ④)",
    )
    parser.add_argument(
        "--audit-log",
        default=None,
        metavar="<path ใต้ OPS_AUDIT_DIR>",
        help="บังคับเมื่อ --target production (A3-D3 ⑥)",
    )
    parser.add_argument(
        "--backup-ref",
        default=None,
        metavar="<path ใต้ OPS_BACKUP_DIR>",
        help="บังคับตอน --commit บน production (A3-D3 ⑦) — ต้องครอบตาราง poster_images",
    )
    args = parser.parse_args()
    now = datetime.now(timezone.utc)

    if args.target == "production" and not args.actor:
        parser.error("--target production ต้องระบุ --actor ด้วย (A3-D3 ①)")

    # ‹INF-39 · code-critic M-1› `_load_env()` โยน `PrecheckError` ได้ (A2-D1) — ไม่ครอบ =
    # traceback ดิบแทนข้อความ precheck
    try:
        _load_env(args.target)
    except PrecheckError as exc:
        print(f"precheck ไม่ผ่าน: {exc}", file=sys.stderr)
        return 1
    database_url = os.environ.get("DATABASE_URL", "")
    if not database_url:
        print(f"ไม่พบ DATABASE_URL (target={args.target})", file=sys.stderr)
        return 1

    try:
        target_label = (
            f"{assert_target(database_url, args.target)}  [--target {args.target}]"
        )
    except PrecheckError as exc:
        print(f"precheck ไม่ผ่าน: {exc}", file=sys.stderr)
        return 1

    import asyncio

    from asyncpg.exceptions import PostgresError
    from sqlalchemy.exc import IntegrityError, SQLAlchemyError

    try:
        return asyncio.run(run(args, target_label, now=now))
    except PrecheckError as exc:
        print(f"precheck ไม่ผ่าน: {exc}", file=sys.stderr)
        return 1
    except OSError as exc:
        print(f"ต่อ database ไม่ได้ (target={args.target}): {exc}", file=sys.stderr)
        return 1
    except IntegrityError as exc:
        # ต่อ DB ได้แล้ว — ชนข้อจำกัด (เช่น key ซ้ำกับใบอื่น) · ทรานแซกชัน rollback ทั้งก้อนแล้ว
        print(
            f"เขียนไม่สำเร็จ ({type(exc).__name__}) — rollback แล้ว ไม่มีแถวถูกเปลี่ยน "
            "(เช่น storage_key ชนกับรูปของใบอื่น) · ตรวจใบรายการแล้ว dry-run ใหม่",
            file=sys.stderr,
        )
        return 1
    except (PostgresError, SQLAlchemyError) as exc:
        # ‹INF-51 · มติ 2 GATE 1› ดู manual_entry.py — พิมพ์แค่ชื่อ exception เพราะ error
        # ตอน connect อาจฝัง username/connection string
        print(
            f"ต่อ database ไม่ได้ (target={args.target}): {type(exc).__name__}",
            file=sys.stderr,
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
