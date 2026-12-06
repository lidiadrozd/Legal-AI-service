from io import BytesIO
import json
import re
from types import SimpleNamespace
from unittest.mock import AsyncMock

from docx import Document
import pytest

from app.models.chat import ChatSession
from app.services.llm_cost import TokenUsage
from complete_form_cases import make_state
from test_split_document_interviews_api import interview_api


def test_ready_loan_payment_correction_recomputes_derived_fields():
    from app.services.document_loan_facts import apply_ready_loan_edit
    state = make_state('claim_debt_loan')
    state['loan_facts'] = {
        'principal': '75000.00',
        'principal_evidence': 'передал 75 000 рублей',
        'payments': [{'amount': '10000.00', 'date_text': '5 ноября',
                      'evidence': '5 ноября он перевёл 10 000 рублей.'}],
    }
    for key, value in {
        'payments': 'Возвращено 10000.00 рублей 5 ноября.',
        'amount': '65000.00', 'calculation': '75 000 − 10 000 = 65 000.',
        'facts': 'Сумма займа: 75000.00 рублей. Возвращено: 10000.00 рублей.',
    }.items():
        state['fields'][key] = {'status': 'filled', 'value': value}

    updated, question = apply_ready_loan_edit(
        state, 'payments', '15 000 рублей', previous_quote='10 000',
        message='Поправка: я ошибся, этот же перевод был 15 000 рублей.',
    )
    assert updated and not question
    assert state['loan_facts']['payments'][0]['amount'] == '15000.00'
    assert state['fields']['amount']['value'] == '60000.00'
    assert state['fields']['calculation']['value'] == '75 000 рублей − 15 000 рублей = 60 000 рублей.'


@pytest.mark.parametrize(('model_value', 'expected'), [
    ('Возвращено 15000.00 рублей 5 ноября.', '15 000 рублей'),
    ('Возвращено 10000.00 рублей 5 ноября.', '10 000'),
    ('Возвращено 5000.00 рублей 5 ноября.', ''),
])
def test_formatted_bank_amount_must_match_a_whole_user_amount(model_value, expected):
    from app.services.document_ready_edits import _loan_amount_quote
    message = '5 ноября он перевёл 15 000 рублей. Я ошибся, когда написал 10 000.'
    assert _loan_amount_quote(model_value, [message]) == expected


@pytest.mark.asyncio
@pytest.mark.parametrize('online', [True, False])
async def test_free_form_phone_edit_returns_new_docx(interview_api, db_session, test_user, monkeypatch, online):
    client, _ = interview_api
    old, new = '+79000227384', '+79000227389'
    state = make_state('pretense_consumer_defective_service')
    state['fields']['contacts'] = {'status': 'filled', 'value': old + ', info@example.ru'}
    chat = ChatSession(user_id=test_user.id, title='Претензия', document_workflow=state)
    db_session.add(chat)
    await db_session.commit()
    first = await client.post(f'/documents/interviews/{chat.id}/export')
    first.raise_for_status()
    first_path = '/documents/' + first.json()['document_id'] + '/download'
    payload = {'intent': 'edit', 'replacements': [{'key': 'contacts', 'quote': new}]}
    decision = SimpleNamespace(content=json.dumps(payload), usage=TokenUsage(1, 1, 2, False))
    editor = AsyncMock(return_value=decision) if online else AsyncMock(side_effect=RuntimeError('offline'))
    monkeypatch.setattr('app.services.document_workflow._structured', editor)

    reply = await client.post(f'/chat/{chat.id}/send_stream', json={
        'content': f'я перепутала номер телефона, поменяй на {new}'})
    text = ''.join(json.loads(s[6:]).get('content', '') for s in reply.text.splitlines() if s.startswith('data: {'))
    link = re.search(r'\]\((/documents/[^/()]+/download)\)', text)
    assert link, text
    assert editor.await_args_list[0].kwargs['name'] == 'edit_completed_document'
    assert first_path != link[1]
    for path, expected, removed in [(first_path, old, new), (link[1], new, old)]:
        file = await client.get(path)
        file.raise_for_status()
        document = Document(BytesIO(file.content))
        body = ' '.join(document.element.body.itertext())
        assert expected in body and removed not in body and 'info@example.ru' in body


@pytest.mark.asyncio
async def test_unverified_model_edit_keeps_existing_values(monkeypatch):
    from app.services.document_conversation import conversational_interview_turn

    state = make_state('pretense_consumer_defective_service')
    decision = {'intent': 'edit', 'replacements': [{'key': 'contacts', 'quote': '+79998887766'}]}
    monkeypatch.setattr('app.services.document_workflow.get_gigachat_client', AsyncMock(return_value=object()))
    monkeypatch.setattr('app.services.document_workflow._structured', AsyncMock(return_value=SimpleNamespace(
        content=json.dumps(decision), usage=TokenUsage(1, 1, 2, False))))
    edited, reply, _ = await conversational_interview_turn(state, 'Поменяй мой телефон на +79876543210')
    assert edited['fields']['contacts']['value'] == state['fields']['contacts']['value']
    assert '?' in reply and edited['pending_document_edit']


@pytest.mark.asyncio
async def test_address_correction_remembers_value_while_clarifying_party(monkeypatch):
    from app.services.document_conversation import conversational_interview_turn

    state = make_state('pretense_consumer_defective_service')
    address = 'г. Екатеринбург, ул. Полевая, д. 87'
    start = 'Замени адрес на ' + address
    decisions = [
        {'intent': 'clarify', 'question': 'У кого изменился адрес: у потребителя или исполнителя?'},
        {'intent': 'edit', 'replacements': [{'key': 'recipient_address', 'quote': address}]},
    ]
    provider = AsyncMock(side_effect=[SimpleNamespace(content=json.dumps(d), usage=TokenUsage(1, 1, 2, False))
                                      for d in decisions])
    monkeypatch.setattr('app.services.document_workflow.get_gigachat_client', AsyncMock(return_value=object()))
    monkeypatch.setattr('app.services.document_workflow._structured', provider)
    pending, reply, _ = await conversational_interview_turn(state, start)
    assert 'исполнителя' in reply and '?' in reply
    updated, _, _ = await conversational_interview_turn(pending, 'У исполнителя')
    assert 'Полевая' in updated['fields']['recipient_address']['value']
    assert updated['fields']['sender_address']['value'] == state['fields']['sender_address']['value']
    assert not updated.get('pending_document_edit')


@pytest.mark.asyncio
async def test_unclear_post_export_edit_stops_after_three_questions(monkeypatch):
    from app.services.document_ready_edits import edit_completed_fields
    decision = SimpleNamespace(content=json.dumps({'intent': 'clarify', 'question': 'Какую сумму изменить?'}),
                               usage=TokenUsage(1, 1, 2, False))
    monkeypatch.setattr('app.services.document_workflow.get_gigachat_client', AsyncMock(return_value=object()))
    monkeypatch.setattr('app.services.document_workflow._structured', AsyncMock(return_value=decision))
    state = make_state('claim_debt_loan')
    for turn in ('Исправьте сумму', 'было 65000', 'стало 60000'):
        state, response, _ = await edit_completed_fields(state, turn)
        assert response == 'Какую сумму изменить?'
    state, response, _ = await edit_completed_fields(state, '60000')
    assert '?' not in response and 'ручного' in response and not state.get('pending_document_edit')


@pytest.mark.asyncio
async def test_editing_several_source_facts_keeps_other_details_and_updates_signature(monkeypatch):
    from app.services.document_conversation import conversational_interview_turn
    state = make_state('claim_damage_flood')
    state['fields']['signature'].update(origin='personal_author_signature', inputs=['sender'])
    state['fields']['damage_object']['value'] = 'Вздулся ламинат. Пострадал потолок на кухне.'
    decisions = [
        {'key': 'damage_object', 'previous_quote': 'ламинат', 'quote': 'паркет'},
        {'key': 'sender', 'quote': 'Лукина Анна Олеговна'},
        {'key': 'date', 'quote': '24.11.2026'},
    ]
    provider = AsyncMock(return_value=SimpleNamespace(
        content=json.dumps({'intent': 'edit', 'replacements': decisions}), usage=TokenUsage(1, 1, 2, False)))
    monkeypatch.setattr('app.services.document_workflow.get_gigachat_client', AsyncMock(return_value=object()))
    monkeypatch.setattr('app.services.document_workflow._structured', provider)
    edited, _, _ = await conversational_interview_turn(state,
        'Уточню: вместо «ламинат» напиши «паркет». Моё ФИО Лукина Анна Олеговна. Дата иска 24.11.2026.')
    assert edited['fields']['damage_object']['value'] == 'Вздулся паркет. Пострадал потолок на кухне.'
    assert edited['fields']['sender']['value'] == edited['fields']['signature']['value'] == 'Лукина Анна Олеговна'
    assert edited['fields']['date']['value'] == '2026-11-24'


@pytest.mark.asyncio
@pytest.mark.parametrize('correction', [
    'Поправка: открыл выписку. 5 ноября он перевёл 15 000 рублей. Я ошибся, когда написал 10 000. Это один и тот же перевод.',
    'поменяй 10000 на 15000',
    '10 000 на 15 000 поменяй',
])
async def test_loan_edit_in_legacy_chat_keeps_evidence_stored_only_in_workflow(
        interview_api, db_session, test_user, monkeypatch, correction):
    from app.services.document_loan_facts import collect_loan_facts
    client, _ = interview_api
    state = make_state('claim_debt_loan')
    narrative = ('12 августа 2026 года передал Ковалёву Павлу Ильичу 75 000 рублей наличными. '
                 '5 ноября он перевёл мне 10 000 рублей.')
    state['user_turns'] = [narrative]
    for key in ('payments', 'transfer', 'amount', 'calculation', 'facts'):
        state['fields'].pop(key, None)
    collect_loan_facts(state, narrative)
    chat = ChatSession(user_id=test_user.id, title='Иск о взыскании долга', document_workflow=state)
    db_session.add(chat)
    await db_session.commit()
    if 'поменяй' in correction:
        response = SimpleNamespace(content='{"intent":"clarify","question":"Какое поле изменить?"}',
                                   usage=TokenUsage(1, 1, 2, False))
        monkeypatch.setattr('app.services.document_workflow._structured', AsyncMock(return_value=response))
    reply = await client.post(f'/chat/{chat.id}/send_stream', json={'content': correction})
    reply.raise_for_status()
    text = ''.join(json.loads(s[6:]).get('content', '') for s in reply.text.splitlines() if s.startswith('data: {'))
    link = re.search(r'\]\((/documents/[^/()]+/download)\)', text)
    assert link, text
    download = await client.get(link[1])
    download.raise_for_status()
    paragraphs = [p.text for p in Document(BytesIO(download.content)).paragraphs]
    assert any('Цена иска: 60 000 рублей' in p for p in paragraphs)
    assert any('15 000' in p and '5 ноября' in p for p in paragraphs), paragraphs
    assert any('непогашенная сумма составляет 60 000' in p for p in paragraphs), paragraphs
    assert all('65 000' not in p and '10 000' not in p for p in paragraphs)


@pytest.mark.asyncio
async def test_same_amount_on_two_loan_payments_keeps_correction_while_confirming_date(monkeypatch):
    from app.services.document_ready_edits import edit_completed_fields
    state = make_state('claim_debt_loan')
    state['loan_facts'] = {'principal': '75000.00', 'payments': [
        {'amount': '10000.00', 'date_text': day} for day in ('5 ноября', '8 ноября')]}
    model = AsyncMock(return_value=SimpleNamespace(content='{"intent":"clarify","question":"Какое поле?"}',
                                                   usage=TokenUsage(1, 1, 2, False)))
    monkeypatch.setattr('app.services.document_workflow.get_gigachat_client', AsyncMock(return_value=object()))
    monkeypatch.setattr('app.services.document_workflow._structured', model)
    pending, question, _ = await edit_completed_fields(state, 'замени 10 000 на 15 000')
    assert 'датой' in question and pending['loan_facts'] == state['loan_facts']
    done, question, _ = await edit_completed_fields(pending, '8 ноября')
    assert question == ''
    assert [p['amount'] for p in done['loan_facts']['payments']] == ['10000.00', '15000.00']
    assert done['fields']['amount']['value'] == '50000.00'
