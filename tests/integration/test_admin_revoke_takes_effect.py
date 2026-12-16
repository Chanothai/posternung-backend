"""INF-55 AC-7 — ถอนสิทธิ์แล้วมีผลที่ request ถัดไปด้วย token เดิม (ADR-0031 D1 · A2 Consequences)

ผ่าน `require_admin` จริง (`GET /api/v1/admin/me`) และถอนจริงผ่าน `admin_ops.dispatch(--commit)`
(ไม่ UPDATE เอง) ⇒ mutation ที่ไม่เขียน `is_admin` หรือถอดผิดคน (actor แทน subject) ทำให้เทสนี้แดง

token ของทั้งสองคนออก **ก่อน** ถอน และใช้ซ้ำหลังถอน · `db_session` ใช้ `expire_on_commit=False`
และใช้ร่วมกับ `client` ⇒ object `User` ที่ค้างใน identity map อาจให้ค่าเก่า — จึง `expire_all()`
หลังถอนเพื่อจำลองสิ่งที่ production ทำจริง (session ใหม่ต่อ request) ให้ผลลัพธ์มาจาก DB ไม่ใช่จาก cache
อีเมลเป็น `@example.test`
"""

from __future__ import annotations

import argparse
import uuid
from datetime import datetime, timezone
from pathlib import Path

from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import security
from app.models.enums import OAuthProvider
from app.models.user import OAuthIdentity, User
from scripts.admins import admin_ops

ADMIN_ME = "/api/v1/admin/me"
RUN_AT = datetime(2026, 12, 16, 10, 0, tzinfo=timezone.utc)


async def _admin(session: AsyncSession, label: str) -> User:
    user = User(
        email=f"{label}-{uuid.uuid4().hex[:8]}@example.test",
        is_verified=True,
        is_admin=True,
    )
    session.add(user)
    await session.flush()
    session.add(
        OAuthIdentity(
            user_id=user.id,
            provider=OAuthProvider.google,
            provider_user_id=f"g-{user.id}",
            email=user.email,
        )
    )
    await session.flush()
    return user


def _bearer(user: User) -> dict[str, str]:
    return {"Authorization": f"Bearer {security.create_access_token(str(user.id))}"}


async def test_after_revoke_the_old_token_is_403_and_the_other_admin_is_still_200(
    client: AsyncClient, db_session: AsyncSession, tmp_path: Path
) -> None:
    actor = await _admin(db_session, "actor")
    revoked = await _admin(db_session, "revoked")
    actor_headers, revoked_headers = _bearer(actor), _bearer(revoked)

    # ก่อนถอน — ทั้งคู่เข้าได้ด้วย token ที่ออกไว้แล้ว
    for headers, user in ((actor_headers, actor), (revoked_headers, revoked)):
        res = await client.get(ADMIN_ME, headers=headers)
        assert res.status_code == 200, res.text
        assert res.json()["user_id"] == str(user.id)

    rc = await admin_ops.dispatch(
        db_session,
        argparse.Namespace(
            command="revoke",
            user_email=revoked.email,
            actor=actor.email,
            target="dev",
            commit=True,
            audit_log=str(tmp_path / "a.jsonl"),
            plan_hash=None,
            backup_ref=None,
        ),
        "test",
        now=RUN_AT,
    )
    assert rc == 0
    db_session.expire_all()  # ดูหัวไฟล์ — บังคับให้อ่านจาก DB

    res = await client.get(ADMIN_ME, headers=revoked_headers)  # token เดิม ไม่ออกใหม่
    assert res.status_code == 403, res.text
    assert res.json()["error_code"] == "ADMIN_REQUIRED"

    res = await client.get(ADMIN_ME, headers=actor_headers)
    assert res.status_code == 200, res.text
    assert res.json()["user_id"] == str(actor.id)
