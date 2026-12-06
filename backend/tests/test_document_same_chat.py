"""Document preparation retains its chat and isolates each document lifecycle."""
from copy import deepcopy
import json
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select

from app.models.chat import ChatSession, Message
from app.models.document import Document
from app.services.llm_cost import TokenUsage


@pytest.fixture
def interview_stub(monkeypatch):
    calls = []

    async def turn(state, message, **kwargs):
        calls.append((deepcopy(state), message, deepcopy(kwargs)))
        state = deepcopy(state)
        state.update(phase="collecting", scenario=None)
        return state, "Уточните недостающие сведения.", TokenUsage(0, 0, 0, False)

    monkeypatch.setattr("app.services.document_conversation.conversational_interview_turn", turn)
    return calls


async def messages(db, chat_id):
    return list((await db.execute(select(Message).where(Message.chat_id == chat_id)
                                 .order_by(Message.id.asc()))).scalars())


async def chats(db):
    return list((await db.execute(select(ChatSession).order_by(ChatSession.id.asc()))).scalars())


async def saved_chat(db, *, workflow=None, title="Мой спор с продавцом", user_id=1):
    chat = ChatSession(user_id=user_id, title=title, document_workflow=deepcopy(workflow))
    db.add(chat)
    await db.flush()
    return chat


def old_workflow(*, phase="ready", start_request_id=None):
    return {
        "version": 2, "controller_version": 3, "workflow_id": str(uuid4()),
        "phase": phase, "scenario": "pretense_debt_loan", "revision": 7,
        "request": "Подготовь претензию о возврате займа", "context": "Старый случай",
        "fields": {"amount": {"status": "filled", "value": "150000.00", "evidence": "150000 рублей"}},
        "last_questions": ["sender"] if phase != "ready" else [],
        "start_request_id": start_request_id or str(uuid4()),
        "generated_document": {"document_id": str(uuid4()), "filename": "previous.docx", "digest": "old"},
    }


@pytest.mark.asyncio
async def test_start_uses_existing_chat_and_preserves_history_and_title(client, db_session, interview_stub):
    chat = await saved_chat(db_session)
    history = [
        Message(chat_id=chat.id, role="user", content="Я купил холодильник за 40000 рублей."),
        Message(chat_id=chat.id, role="assistant", content="Например, продавцом могло быть ООО Пример."),
        Message(chat_id=chat.id, role="user", content="Продавец — ООО Реальный продавец."),
    ]
    db_session.add_all(history)
    await db_session.commit()
    before = [(item.id, item.role, item.content) for item in history]
    prompt = "Составь претензию о возврате предоплаты"

    response = await client.post("/documents/interviews", json={"chat_id": chat.id, "prompt": prompt})

    assert response.status_code == 201, response.text
    assert response.json()["chat_id"] == chat.id
    assert len(await chats(db_session)) == 1
    await db_session.refresh(chat)
    assert chat.title == "Мой спор с продавцом"
    stored = await messages(db_session, chat.id)
    assert [(item.id, item.role, item.content) for item in stored[:3]] == before
    assert [(item.role, item.content) for item in stored[3:]] == [
        ("user", prompt), ("assistant", "Уточните недостающие сведения."),
    ]
    assert len(interview_stub) == 1
    incoming = interview_stub[0][0]
    assert history[0].content in incoming["context"]
    assert history[2].content in incoming["context"]
    assert history[1].content not in incoming["context"]
    assert {"role": "assistant", "content": history[1].content, "id": history[1].id} in incoming["source_messages"]
    UUID(chat.document_workflow["workflow_id"])


@pytest.mark.asyncio
@pytest.mark.parametrize("phase", ["classifying", "collecting"])
async def test_active_start_is_idempotent_without_touching_facts_or_messages(client, db_session, interview_stub, phase):
    state = old_workflow(phase=phase)
    chat = await saved_chat(db_session, workflow=state)
    db_session.add(Message(chat_id=chat.id, role="user", content="150000 рублей"))
    await db_session.commit()
    before = [(item.id, item.content) for item in await messages(db_session, chat.id)]
    payload = {"chat_id": chat.id, "prompt": "Составь иск о возврате займа", "start_request_id": str(uuid4())}

    for _ in range(2):
        response = await client.post("/documents/interviews", json=payload)
        assert response.status_code == 201, response.text
        assert response.json()["chat_id"] == chat.id
        assert response.json()["resumed"] is True

    await db_session.refresh(chat)
    assert chat.document_workflow == state
    assert [(item.id, item.content) for item in await messages(db_session, chat.id)] == before
    assert len(await chats(db_session)) == 1
    assert interview_stub == []


@pytest.mark.asyncio
async def test_new_case_cannot_silently_replace_an_active_interview(client, db_session, interview_stub):
    state = old_workflow(phase="collecting")
    chat = await saved_chat(db_session, workflow=state)
    await db_session.commit()

    response = await client.post("/documents/interviews", json={
        "chat_id": chat.id, "prompt": "Составь иск по другому делу", "new_case": True,
        "start_request_id": str(uuid4()),
    })

    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "document_interview_active"
    await db_session.refresh(chat)
    assert chat.document_workflow == state
    assert await messages(db_session, chat.id) == []
    assert interview_stub == []


@pytest.mark.asyncio
async def test_ready_document_is_archived_and_its_saved_file_remains_available(client, db_session, interview_stub, tmp_path):
    prior = old_workflow()
    earlier = old_workflow(phase="cancelled")
    prior["previous_document_workflows"] = [earlier]
    chat = await saved_chat(db_session, workflow=prior)
    file_path = tmp_path / "previous.docx"
    file_content = b"preserved document fixture"
    file_path.write_bytes(file_content)
    document = Document(
        id=prior["generated_document"]["document_id"], user_id=1, title="previous.docx",
        type="generated", status="ready", file_path=str(file_path), file_size=len(file_content),
        mime_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        generation_meta={"chat_id": chat.id, "workflow_id": prior["workflow_id"], "fields": deepcopy(prior["fields"])},
    )
    db_session.add(document)
    await db_session.commit()

    response = await client.post("/documents/interviews", json={
        "chat_id": chat.id, "prompt": "Составь иск о возврате займа", "start_request_id": str(uuid4()),
    })

    assert response.status_code == 201, response.text
    assert response.json()["chat_id"] == chat.id
    await db_session.refresh(chat)
    state = chat.document_workflow
    assert state["workflow_id"] != prior["workflow_id"]
    assert state["fields"] == {}
    assert not state.get("generated_document")
    archived = state["previous_document_workflows"]
    assert [item["workflow_id"] for item in archived] == [earlier["workflow_id"], prior["workflow_id"]]
    assert all("previous_document_workflows" not in item for item in archived)
    assert archived[-1]["fields"] == prior["fields"]
    assert archived[-1]["generated_document"] == prior["generated_document"]
    await db_session.refresh(document)
    assert document.generation_meta["workflow_id"] == prior["workflow_id"]
    assert document.generation_meta["fields"] == prior["fields"]
    assert file_path.read_bytes() == file_content
    download = await client.get(f"/documents/{document.id}/download")
    assert download.status_code == 200
    assert download.content == file_content
    assert len(interview_stub) == 1


@pytest.mark.asyncio
async def test_foreign_context_does_not_create_a_chat_or_read_its_facts(client, db_session, interview_stub):
    chat = await saved_chat(db_session, user_id=2)
    db_session.add(Message(chat_id=chat.id, role="user", content="Чужие закрытые сведения"))
    await db_session.commit()

    response = await client.post("/documents/interviews", json={"chat_id": chat.id, "prompt": "Составь претензию о возврате займа"})

    assert response.status_code == 404
    assert response.json()["detail"]["code"] == "chat_context_unavailable"
    assert len(await chats(db_session)) == 1
    assert len(await messages(db_session, chat.id)) == 1
    assert interview_stub == []


@pytest.mark.asyncio
@pytest.mark.parametrize("in_archive", [False, True])
async def test_repeated_request_id_cannot_replace_a_ready_or_newer_document(client, db_session, interview_stub, in_archive):
    request_id = str(uuid4())
    state = old_workflow(start_request_id=request_id)
    if in_archive:
        prior = deepcopy(state)
        state = old_workflow()
        state["previous_document_workflows"] = [prior]
    chat = await saved_chat(db_session, workflow=state)
    await db_session.commit()

    response = await client.post("/documents/interviews", json={
        "chat_id": chat.id, "prompt": "Составь иск о возврате займа", "start_request_id": request_id,
    })

    assert response.status_code == 201, response.text
    assert response.json()["chat_id"] == chat.id
    assert response.json()["resumed"] is True
    await db_session.refresh(chat)
    assert chat.document_workflow == state
    assert await messages(db_session, chat.id) == []
    assert interview_stub == []


@pytest.mark.asyncio
async def test_short_document_request_can_start_in_the_current_chat(client, db_session, interview_stub):
    chat = await saved_chat(db_session)
    await db_session.commit()

    response = await client.post("/documents/interviews", json={"chat_id": chat.id, "prompt": "иск"})

    assert response.status_code == 201, response.text
    assert response.json()["chat_id"] == chat.id
    assert interview_stub[0][1] == "иск"


@pytest.mark.asyncio
async def test_failed_start_keeps_the_previous_document_and_history(client, db_session, monkeypatch):
    state = old_workflow()
    chat = await saved_chat(db_session, workflow=state)
    db_session.add(Message(chat_id=chat.id, role="user", content="Данные предыдущего документа"))
    await db_session.commit()
    before = [(item.id, item.role, item.content) for item in await messages(db_session, chat.id)]

    async def unavailable(*args, **kwargs):
        raise RuntimeError("offline provider unavailable")

    monkeypatch.setattr("app.services.document_conversation.conversational_interview_turn", unavailable)
    response = await client.post("/documents/interviews", json={
        "chat_id": chat.id, "prompt": "Составь иск по этому спору", "start_request_id": str(uuid4()),
    })

    assert response.status_code == 502
    await db_session.refresh(chat)
    assert chat.document_workflow == state
    assert [(item.id, item.role, item.content) for item in await messages(db_session, chat.id)] == before
    assert len(await chats(db_session)) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("prompt", [
    "Это не другое дело. Составь иск по прежнему спору",
    "Составь иск не по другому делу, а по этому спору",
    "Клиент сказал: другое дело. Составь иск по этому спору",
])
async def test_mentioning_another_case_does_not_discard_context(client, db_session, interview_stub, prompt):
    chat = await saved_chat(db_session, workflow=old_workflow())
    fact = "Долг по расписке — 150000 рублей."
    db_session.add(Message(chat_id=chat.id, role="user", content=fact))
    await db_session.commit()
    response = await client.post("/documents/interviews", json={"chat_id": chat.id, "prompt": prompt})
    assert response.status_code == 201, response.text
    assert fact in interview_stub[0][0]["context"]
    assert interview_stub[0][0]["context_start_message_id"] == 0


@pytest.mark.asyncio
async def test_real_interview_reuses_a_short_answer_from_the_chat(client, db_session, monkeypatch):
    from app.services.document_scenarios import SCENARIOS

    # API, context builder and real controller together, with no model.
    monkeypatch.setattr("app.services.document_workflow.get_gigachat_client",
                        AsyncMock(side_effect=RuntimeError("offline extractor")))
    question = next(field.question for field in SCENARIOS["claim_debt_loan"].fields if field.key == "amount")
    chat = await saved_chat(db_session)
    db_session.add_all([
        Message(chat_id=chat.id, role="user", content="Мне должны деньги по расписке."),
        Message(chat_id=chat.id, role="assistant", content=question),
        Message(chat_id=chat.id, role="user", content="40000"),
    ])
    await db_session.commit()

    response = await client.post("/documents/interviews", json={"chat_id": chat.id, "prompt": "Составь иск"})

    assert response.status_code == 201, response.text
    assert response.json()["chat_id"] == chat.id
    await db_session.refresh(chat)
    assert chat.document_workflow["scenario"] == "claim_debt_loan"
    assert chat.document_workflow["fields"]["amount"]["value"] == "40000.00"
    assert "amount" not in chat.document_workflow["last_questions"]
    assert len(await chats(db_session)) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("explicit_flag", [True, False])
async def test_new_case_has_a_persistent_history_boundary(client, db_session, interview_stub, explicit_flag):
    chat = await saved_chat(db_session, workflow=old_workflow())
    previous = Message(chat_id=chat.id, role="user", content="Старый долг — 150000 рублей, должник Иванов Иван Иванович.")
    db_session.add(previous)
    await db_session.commit()
    first_prompt = "Теперь другой случай: составь претензию о возврате оплаты за холодильник"

    response = await client.post("/documents/interviews", json={
        "chat_id": chat.id, "prompt": first_prompt, "new_case": explicit_flag, "start_request_id": str(uuid4()),
    })

    assert response.status_code == 201, response.text
    await db_session.refresh(chat)
    state = chat.document_workflow
    boundary = state["context_start_message_id"]
    first_message = next(item for item in await messages(db_session, chat.id) if item.content == first_prompt)
    assert previous.id < boundary <= first_message.id
    assert previous.content not in state.get("context", "")
    assert previous.content not in str(state.get("source_messages", []))
    assert previous.content not in str(state.get("user_turns", []))
    assert state["fields"] == {}

    chat.document_workflow = {**deepcopy(state), "phase": "ready"}
    db_session.add(Message(chat_id=chat.id, role="user", content="По новому случаю уплачено 40000 рублей."))
    await db_session.commit()
    response = await client.post("/documents/interviews", json={
        "chat_id": chat.id, "prompt": "Составь иск по этому спору", "start_request_id": str(uuid4()),
    })

    assert response.status_code == 201, response.text
    await db_session.refresh(chat)
    assert chat.document_workflow["context_start_message_id"] == boundary
    incoming = interview_stub[-1][0]
    assert previous.content not in incoming.get("context", "")
    assert "40000 рублей" in incoming["context"]
    assert len(await chats(db_session)) == 1


@pytest.mark.asyncio
async def test_chat_stream_scopes_history_to_current_workflow_and_current_message(
    client, db_session, test_user, interview_stub, monkeypatch,
):
    from fastapi import FastAPI
    from httpx import ASGITransport, AsyncClient
    from app.api import chat as chat_api
    from app.api.deps import get_current_user
    from app.db.session import get_db

    chat = await saved_chat(db_session, workflow=old_workflow())
    old_text = "Старый спор: должник Иванов, сумма 150000 рублей."
    db_session.add(Message(chat_id=chat.id, role="user", content=old_text))
    await db_session.commit()
    prompt = "Другой случай: составь претензию к продавцу холодильника"
    response = await client.post("/documents/interviews", json={
        "chat_id": chat.id, "prompt": prompt, "new_case": True,
    })
    assert response.status_code == 201, response.text

    future_text = "Позднее сообщение из параллельного запроса"

    async def concurrent_later_turn(db, **kwargs):
        # Emulate another committed message after this request's user row but
        # before its streaming callback reads history.
        db.add(Message(chat_id=chat.id, role="user", content=future_text))
        await db.commit()

    monkeypatch.setattr(chat_api, "sync_user_interests_from_message", concurrent_later_turn)
    monkeypatch.setattr(chat_api, "build_rag_bundle", lambda _: ("", []))
    monkeypatch.setattr(chat_api, "get_relevant_law_changes_for_user", AsyncMock(return_value=[]))
    monkeypatch.setattr(chat_api._law_change_crud, "get_multi", AsyncMock(return_value=[]))
    monkeypatch.setattr(chat_api._law_change_crud, "count", AsyncMock(return_value=0))
    monkeypatch.setattr(chat_api, "save_chat_law_references", AsyncMock())
    general_model = AsyncMock(side_effect=AssertionError("document turn must not use general model"))
    monkeypatch.setattr(chat_api._nlp_service, "generate_response", general_model)
    app = FastAPI()
    app.include_router(chat_api.router)

    async def current_db():
        yield db_session

    app.dependency_overrides[get_db] = current_db
    app.dependency_overrides[get_current_user] = lambda: test_user
    reply = "Цена холодильника — 40000 рублей."
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver") as stream_client:
        response = await stream_client.post(f"/chat/{chat.id}/send_stream", json={"content": reply})

    assert response.status_code == 200
    assert "[DONE]" in response.text
    assert len(interview_stub) == 2
    incoming, incoming_message, kwargs = interview_stub[-1]
    assert incoming_message == reply
    assert kwargs["prior_user_turns"] == [prompt, reply]
    assert old_text not in incoming.get("context", "")
    assert old_text not in str(incoming.get("source_messages", []))
    assert future_text not in kwargs["prior_user_turns"]
    stored = await messages(db_session, chat.id)
    assistant_id = json.loads(response.text.splitlines()[0].removeprefix("data: "))["message_id"]
    position = next(i for i, row in enumerate(stored) if row.id == assistant_id)
    assert stored[position - 1].content == reply
    assert stored[position].role == "assistant" and stored[position].content == "Уточните недостающие сведения."
    assert stored[position + 1].content == future_text
    general_model.assert_not_called()


@pytest.fixture
def isolated_stream_app(db_session, test_user, monkeypatch):
    from fastapi import FastAPI
    from app.api import chat as chat_api
    from app.api.deps import get_current_user
    from app.db.session import get_db

    monkeypatch.setattr(chat_api, "sync_user_interests_from_message", AsyncMock())
    monkeypatch.setattr(chat_api, "build_rag_bundle", lambda _: ("", []))
    monkeypatch.setattr(chat_api, "get_relevant_law_changes_for_user", AsyncMock(return_value=[]))
    monkeypatch.setattr(chat_api._law_change_crud, "get_multi", AsyncMock(return_value=[]))
    monkeypatch.setattr(chat_api._law_change_crud, "count", AsyncMock(return_value=0))
    monkeypatch.setattr(chat_api, "save_chat_law_references", AsyncMock())
    general_model = AsyncMock(side_effect=AssertionError("guard must not call a model"))
    monkeypatch.setattr(chat_api._nlp_service, "generate_response", general_model)
    app = FastAPI()
    app.include_router(chat_api.router)

    async def current_db():
        yield db_session

    app.dependency_overrides[get_db] = current_db
    app.dependency_overrides[get_current_user] = lambda: test_user
    return app, chat_api, general_model


@pytest.mark.asyncio
async def test_queued_old_answer_cannot_modify_a_newly_started_document(
    db_session, interview_stub, monkeypatch, isolated_stream_app,
):
    from httpx import ASGITransport, AsyncClient

    app, chat_api, general_model = isolated_stream_app
    chat = await saved_chat(db_session, workflow=old_workflow(phase="collecting"))
    await db_session.commit()
    replacement = old_workflow(phase="collecting")
    replacement["fields"]["amount"]["value"] = "60000.00"
    replacement["last_questions"] = ["amount"]

    async def complete_concurrent_document_start(db, **kwargs):
        # The current request's user message is already committed. A newer
        # POST has completed before this request can lock the chat row.
        newer_start = Message(chat_id=chat.id, role="user", content="Начало другого документа")
        db.add(newer_start)
        await db.flush()
        replacement.update(workflow_start_message_id=newer_start.id, context_start_message_id=newer_start.id)
        chat.document_workflow = deepcopy(replacement)
        await db.commit()

    monkeypatch.setattr(chat_api, "sync_user_interests_from_message", complete_concurrent_document_start)
    answer_from_old_document = "150000 рублей"
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver") as stream_client:
        response = await stream_client.post(f"/chat/{chat.id}/send_stream", json={"content": answer_from_old_document})

    assert response.status_code == 200
    assert "[DONE]" in response.text
    await db_session.refresh(chat)
    assert chat.document_workflow == replacement
    assert interview_stub == []
    general_model.assert_not_called()
    stored = await messages(db_session, chat.id)
    assistant_id = json.loads(response.text.splitlines()[0].removeprefix("data: "))["message_id"]
    position = next(i for i, row in enumerate(stored) if row.id == assistant_id)
    assert stored[position - 1].role == "user" and stored[position - 1].content == answer_from_old_document
    assert stored[position].role == "assistant" and "подготов" in stored[position].content.lower()
    assert stored[position + 1].id == replacement["workflow_start_message_id"]


@pytest.mark.asyncio
async def test_direct_stream_new_case_does_not_fill_an_active_documents_fields(
    db_session, interview_stub, isolated_stream_app,
):
    from httpx import ASGITransport, AsyncClient

    app, _, general_model = isolated_stream_app
    state = old_workflow(phase="collecting")
    state["last_questions"] = ["amount"]
    chat = await saved_chat(db_session, workflow=state)
    await db_session.commit()
    message = "Теперь другой случай: составь претензию, долг 60000 руб"

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver") as stream_client:
        response = await stream_client.post(f"/chat/{chat.id}/send_stream", json={"content": message})

    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "document_interview_active"
    await db_session.refresh(chat)
    assert chat.document_workflow == state
    assert interview_stub == []
    general_model.assert_not_called()
    stored = await messages(db_session, chat.id)
    assert stored == []
