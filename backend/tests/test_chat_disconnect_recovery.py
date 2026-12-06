from datetime import datetime, timezone, timedelta
from io import BytesIO
import asyncio
import json
import re

import pytest
from docx import Document

from app.api.chat import _INTERRUPTED_STREAM_REPLY, _interrupted_document_answer, _message_for_history
from app.models.chat import ChatSession, Message
from complete_form_cases import make_state
from test_split_document_interviews_api import interview_api


@pytest.mark.asyncio
async def test_document_stream_keeps_connection_alive_while_waiting():
    from app.api.chat import _document_stream_with_keepalive

    ready = asyncio.Event()

    async def delayed_response():
        await ready.wait()
        yield 'data: [DONE]\n\n'

    stream = _document_stream_with_keepalive(delayed_response(), interval=0.01)
    assert await anext(stream) == ': keep-alive\n\n'
    ready.set()
    assert [part async for part in stream] == ['data: [DONE]\n\n']


def assistant_message(*, age_seconds: int) -> Message:
    return Message(
        id=1,
        chat_id=1,
        role='assistant',
        content='',
        created_at=datetime.now(timezone.utc) - timedelta(seconds=age_seconds),
    )


def test_stale_empty_assistant_reply_is_presented_as_resumable():
    result = _message_for_history(assistant_message(age_seconds=120))
    assert result.content == _INTERRUPTED_STREAM_REPLY
    assert 'повтори' in result.content


def test_recent_empty_assistant_reply_is_left_for_active_stream():
    result = _message_for_history(assistant_message(age_seconds=5))
    assert result.content == ''


@pytest.mark.asyncio
@pytest.mark.parametrize('interrupted_reply', ['', _INTERRUPTED_STREAM_REPLY])
async def test_retry_finishes_previous_evening_and_downloads_correctly_dated_file(
    interview_api, db_session, test_user, monkeypatch, interrupted_reply,
):
    from app.services import document_conversation
    from app.services.document_scenarios import SCENARIOS
    client, _ = interview_api
    state = make_state('pretense_consumer_defective_goods')
    state['fields'].pop('date')
    state.update(phase='collecting', last_questions=['date'])
    question = next(f.question for f in SCENARIOS[state['scenario']].fields if f.key == 'date')
    state['conversation'] = [{'role': 'assistant', 'content': question}]
    chat = ChatSession(user_id=test_user.id, title='retry', document_workflow=state)
    db_session.add(chat)
    await db_session.flush()
    zone = timezone(timedelta(hours=5))
    evening = (datetime.now(zone) - timedelta(days=1)).replace(hour=23, minute=59, second=0, microsecond=0)
    def row(role, text, offset):
        return Message(chat_id=chat.id, role=role, content=text,
                       created_at=(evening + timedelta(seconds=offset)).astimezone(timezone.utc))
    initial = row('user', state['request'], -2)
    original = row('user', 'сегодня', 0)
    db_session.add_all([initial, row('assistant', question, -1), original, row('assistant', interrupted_reply, 1)])
    await db_session.commit()
    calls = []
    advance = document_conversation.conversational_interview_turn
    async def traced(snapshot, incoming, **kw):
        calls.append((incoming, snapshot.get('turn_date')))
        return await advance(snapshot, incoming, **kw)
    monkeypatch.setattr(document_conversation, 'conversational_interview_turn', traced)
    reply = await client.post(f'/chat/{chat.id}/send_stream', json={'content': 'повтори'})
    assert reply.status_code == 200 and '[DONE]' in reply.text
    text = ''.join(json.loads(line[6:]).get('content', '') for line in reply.text.splitlines()
                   if line.startswith('data: {'))
    link = re.search(r'\(/documents/([^/()]+)/download\)', text)
    assert link, text
    document = await client.get('/documents/' + link[1] + '/download')
    assert document.status_code == 200
    assert f'Дата: {evening:%d.%m.%Y}' in [p.text for p in Document(BytesIO(document.content)).paragraphs]
    await db_session.refresh(chat)
    assert chat.document_workflow['last_applied_message_id'] >= original.id
    repeated = await client.post(f'/chat/{chat.id}/send_stream', json={'content': 'повтори'})
    assert repeated.status_code == 200 and '[DONE]' in repeated.text
    assert [entry for entry in calls if entry[0] == 'сегодня'] == [('сегодня', evening.date().isoformat())]


def test_retry_skips_applied_pair_and_stays_within_current_document():
    def row(index, role, text):
        return Message(id=index, chat_id=1, role=role, content=text)
    rows = [row(1, 'user', 'сегодня'), row(2, 'assistant', ''),
            row(3, 'user', 'повтори'), row(4, 'assistant', _INTERRUPTED_STREAM_REPLY)]
    assert _interrupted_document_answer(rows, {}, 1, 5) is rows[0]
    assert _interrupted_document_answer(rows, {'last_applied_message_id': 1}, 1, 5) is None
    assert _interrupted_document_answer(rows, {}, 3, 5) is None


@pytest.mark.asyncio
async def test_late_stream_cannot_reapply_a_turn_already_finished_by_retry(
    interview_api, db_session, test_user, monkeypatch,
):
    from app.api.chat import SendStreamRequest, send_message_stream
    from app.services import document_conversation
    client, _ = interview_api
    state = make_state('pretense_consumer_defective_goods')
    state['fields'].pop('date')
    state.update(phase='collecting', last_questions=['date'])
    chat = ChatSession(user_id=test_user.id, title='delayed stream', document_workflow=state)
    db_session.add(chat)
    await db_session.commit()
    advance = document_conversation.conversational_interview_turn
    calls = []
    async def traced(snapshot, incoming, **kw):
        calls.append(incoming)
        return await advance(snapshot, incoming, **kw)
    monkeypatch.setattr(document_conversation, 'conversational_interview_turn', traced)
    # The request committed its user/assistant pair, but its streaming
    # generator has not acquired the interview lock or applied that turn.
    late = await send_message_stream(chat.id, SendStreamRequest(content='сегодня'), test_user, db_session)
    retry = await client.post(f'/chat/{chat.id}/send_stream', json={'content': 'повтори'})
    assert '[DONE]' in retry.text
    await db_session.refresh(chat)
    latest_id = chat.document_workflow['last_applied_message_id']
    assert calls == ['сегодня']
    _ = [event async for event in late.body_iterator]
    await db_session.refresh(chat)
    assert calls == ['сегодня']
    assert chat.document_workflow['last_applied_message_id'] == latest_id
