from collections.abc import AsyncGenerator

import pytest
import pytest_asyncio
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.admin import router as admin_router
from app.api.chat import router as chat_router
from app.api.deps import get_current_user
from app.db.feedback_schema import ensure_message_feedback_table_and_backfill
from app.db.session import get_db
from app.models.chat import ChatSession, Message, MessageFeedback
from app.models.user import User


@pytest_asyncio.fixture()
async def feedback_env(db_session: AsyncSession):
    regular_user = User(
        email="user@example.com",
        full_name="Regular User",
        hashed_password="x",
        is_active=True,
        is_superuser=False,
        consent_given=True,
    )
    other_user = User(
        email="other@example.com",
        full_name="Other User",
        hashed_password="x",
        is_active=True,
        is_superuser=False,
        consent_given=True,
    )
    admin_user = User(
        email="admin@example.com",
        full_name="Admin User",
        hashed_password="x",
        is_active=True,
        is_superuser=True,
        consent_given=True,
    )
    db_session.add_all([regular_user, other_user, admin_user])
    await db_session.commit()
    await db_session.refresh(regular_user)
    await db_session.refresh(other_user)
    await db_session.refresh(admin_user)

    chat = ChatSession(title="Аренда квартиры", user_id=regular_user.id)
    other_chat = ChatSession(title="Чужой чат", user_id=other_user.id)
    db_session.add_all([chat, other_chat])
    await db_session.commit()
    await db_session.refresh(chat)
    await db_session.refresh(other_chat)

    assistant_msg = Message(
        chat_id=chat.id,
        role="assistant",
        content="Договор аренды заключается в письменной форме.",
    )
    other_msg = Message(
        chat_id=other_chat.id,
        role="assistant",
        content="Чужой ответ ассистента.",
    )
    db_session.add_all([assistant_msg, other_msg])
    await db_session.commit()
    await db_session.refresh(assistant_msg)
    await db_session.refresh(other_msg)

    app = FastAPI(title="Feedback Test API")
    app.include_router(chat_router)
    app.include_router(admin_router)

    current = {"user": regular_user}

    async def override_get_db() -> AsyncGenerator[AsyncSession, None]:
        yield db_session

    async def override_current_user() -> User:
        return current["user"]

    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[get_current_user] = override_current_user

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as client:
        yield {
            "client": client,
            "db": db_session,
            "current": current,
            "regular_user": regular_user,
            "admin_user": admin_user,
            "chat": chat,
            "assistant_msg": assistant_msg,
            "other_msg": other_msg,
        }


@pytest.mark.asyncio
async def test_submit_and_update_feedback_persists_to_db_and_admin_endpoint(feedback_env):
    client = feedback_env["client"]
    db = feedback_env["db"]
    msg = feedback_env["assistant_msg"]
    chat = feedback_env["chat"]

    # 1. Ставим лайк
    resp = await client.post("/chat/feedback", json={"message_id": msg.id, "rating": "up"})
    assert resp.status_code == 200

    rows = (await db.execute(select(MessageFeedback).where(MessageFeedback.message_id == msg.id))).scalars().all()
    assert len(rows) == 1
    assert rows[0].rating == "up"
    assert rows[0].user_id == feedback_env["regular_user"].id
    assert rows[0].chat_id == chat.id

    # 2. Меняем оценку на дизлайк с комментарием — должна обновиться та же строка, без дубля
    resp2 = await client.post(
        "/chat/feedback",
        json={"message_id": msg.id, "rating": "down", "comment": "Нужно больше деталей"},
    )
    assert resp2.status_code == 200

    await db.refresh(msg)
    assert msg.rating == "down"
    rows = (await db.execute(select(MessageFeedback).where(MessageFeedback.message_id == msg.id))).scalars().all()
    assert len(rows) == 1
    assert rows[0].rating == "down"
    assert rows[0].comment == "Нужно больше деталей"

    # 3. История чата по-прежнему отдаёт rating
    history_resp = await client.get(f"/chat/{chat.id}/history")
    assert history_resp.status_code == 200
    assert history_resp.json()[0]["rating"] == "down"

    # 4. Чужое сообщение оценивать нельзя
    other_resp = await client.post("/chat/feedback", json={"message_id": feedback_env["other_msg"].id, "rating": "up"})
    assert other_resp.status_code == 404

    # 5. Обычному пользователю /admin/feedback запрещён
    forbidden = await client.get("/admin/feedback")
    assert forbidden.status_code == 403

    # 6. Админу /admin/feedback доступен и фильтрует по rating
    feedback_env["current"]["user"] = feedback_env["admin_user"]
    admin_resp = await client.get("/admin/feedback")
    assert admin_resp.status_code == 200
    items = admin_resp.json()
    assert len(items) == 1
    assert items[0]["message_id"] == str(msg.id)
    assert items[0]["user_email"] == "user@example.com"
    assert items[0]["rating"] == "down"

    up_only = await client.get("/admin/feedback", params={"rating": "up"})
    assert up_only.status_code == 200
    assert up_only.json() == []


@pytest.mark.asyncio
async def test_backfill_migrates_legacy_message_ratings(db_session: AsyncSession):
    user = User(email="legacy@example.com", full_name="Legacy", hashed_password="x", consent_given=True)
    db_session.add(user)
    await db_session.commit()
    await db_session.refresh(user)

    chat = ChatSession(title="Legacy chat", user_id=user.id)
    db_session.add(chat)
    await db_session.commit()
    await db_session.refresh(chat)

    legacy_msg = Message(chat_id=chat.id, role="assistant", content="Старый ответ", rating="up")
    db_session.add(legacy_msg)
    await db_session.commit()
    await db_session.refresh(legacy_msg)

    conn = await db_session.connection()
    await conn.run_sync(ensure_message_feedback_table_and_backfill)

    rows = (await db_session.execute(select(MessageFeedback).where(MessageFeedback.message_id == legacy_msg.id))).scalars().all()
    assert len(rows) == 1
    assert rows[0].rating == "up"
    assert rows[0].user_id == user.id
    