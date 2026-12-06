"""Replay the unpaid services interview from a single initial message to its Word file."""
import json
import re
from types import SimpleNamespace

import pytest

from app.services.llm_cost import TokenUsage
from test_split_document_interviews_api import interview, interview_api


STORY = (
    'Нужен иск о взыскании оплаты за услуги. Я фотограф Миронов Артём Юрьевич. '
    'По договору № Ф-27 от 10 сентября 2026 года я снимал товары для ООО «Медный лист». '
    'Цена всей работы 54 000 рублей. Заказчик перечислил аванс 18 000 рублей. '
    '25 сентября я передал фотографии, а 28 сентября заказчик подписал акт без замечаний. '
    'По договору остаток нужно было оплатить до 5 октября. Других платежей не поступало. '
    'Позже я отправил письменную претензию. Точную дату отправки сейчас не помню, заполню сам. '
    'Прошу взыскать только неоплаченный остаток. К иску приложу договор, акт и выписку.'
)


def test_customers_demand_for_refund_does_not_override_provider_fee_claim():
    from app.services.document_routing import requests_service_payment
    assert requests_service_payment('Хочу взыскать оплату за услуги. Заказчик требует вернуть деньги.')


@pytest.mark.asyncio
async def test_photographer_unpaid_services_to_download(interview_api, monkeypatch):
    client, _ = interview_api
    extraction_inputs = []
    # The model locates evidence but gives the requested form's name for two
    # values and omits the balance. Neither is a monetary fact.
    async def model(_client, _instructions, payload, _schema, *, name=None, **_options):
        if 'catalog' in payload:
            data = {'scenario': 'claim_debt_services', 'question': ''}
        elif name == 'contextual_template_facts':
            turns = payload['user_evidence_turns']
            extraction_inputs.extend(turns)
            candidates = {
                'sender': 'Я фотограф Миронов Артём Юрьевич',
                'recipient': 'ООО «Медный лист»',
                'agreement': 'По договору № Ф-27 от 10 сентября 2026 года я снимал товары для ООО «Медный лист»',
                'performance': '25 сентября я передал фотографии, а 28 сентября заказчик подписал акт без замечаний',
                'due_date': 'до 5 октября',
                'payments': 'Нужен иск о взыскании оплаты за услуги',
                'calculation': 'Нужен иск о взыскании оплаты за услуги',
                'pretrial': 'Позже я отправил письменную претензию',
                'requests': 'Прошу взыскать только неоплаченный остаток',
                'attachments': 'договор, акт и выписку',
            }
            data = {'answers': [
                {'key': key, 'quote': quote, 'evidence': quote, 'source_turn': index}
                for index, turn in enumerate(turns) for key, quote in candidates.items() if quote in turn
            ]}
        elif name == 'document_missing_facts':
            data = {'answers': []}
        else:
            raise RuntimeError('test provider unavailable')
        return SimpleNamespace(content=json.dumps(data, ensure_ascii=False), usage=TokenUsage(1, 1, 2, False))

    monkeypatch.setattr('app.services.document_workflow._structured', model)
    _, body = await interview(client, STORY, {
        'court': 'Кировский районный суд города Екатеринбурга',
        'sender_address': 'Екатеринбург Мира 44 66', 'recipient_address': 'Екатеринбург Лесная 12 21',
        'sender_details': 'заполню сам', 'party_details': 'заполню сам', 'procedure': 'заполню сам',
        'signature': 'подпишу сам',
        'facts': 'добавить нечего', 'fee': 'заполню сам', 'copy_notice': 'копии ещё не направлены',
        'other_participants': 'нет', 'contacts': 'не знаю', 'date': 'сегодня',
    }, expected_totals=('36000.00', '36000.00'))
    assert STORY in extraction_inputs
    assert 'миронов артём юрьевич' in body and 'я фотограф миронов' not in body
    assert 'миронов артём юрьевич' in body.split('подпись:')[-1]
    assert 'ооо «медный лист»' in body and 'ф-27' in body
    assert 'без замечаний' in body and 'отправил письменную претензию' in body
    assert 'дата направления претензии: ___' in body
    assert 'цена иска: 36 000' in body
    assert '54 000 рублей − 18 000 рублей = 36 000 рублей' in body
    assert re.search(r'(?:5 октября|05\.10\.)', body)
    assert 'нужен иск' not in body
    attachments = body.split('\nприложения\n', 1)[1]
    assert all(x in attachments for x in ('договор', 'акт', 'выписк'))
    chats = await client.get('/chat/list')
    chats.raise_for_status()
    assert [chat['title'] for chat in chats.json()] == ['Иск о взыскании оплаты за услуги']


@pytest.mark.asyncio
async def test_existing_new_chat_gets_title_after_request(interview_api):
    client, _ = interview_api
    new_chat = await client.post('/chat/new')
    new_chat.raise_for_status()
    chat_id = new_chat.json()['id']
    assert new_chat.json()['title'] == 'Новый чат'
    start = await client.post('/documents/interviews', json={
        'chat_id': chat_id, 'prompt': 'Нужен иск о взыскании оплаты за оказанные услуги.',
        'output_format': 'docx',
    })
    start.raise_for_status()
    assert start.json()['chat_id'] == chat_id
    chats = await client.get('/chat/list')
    chats.raise_for_status()
    assert [chat['title'] for chat in chats.json()] == ['Иск о взыскании оплаты за услуги']


@pytest.mark.asyncio
@pytest.mark.parametrize('story', [
    'Нужен иск о взыскании оплаты за услуги. Мне сделали некачественную химчистку, хочу вернуть деньги.',
    'Нужен иск о взыскании оплаты за неоказанные услуги. Хочу вернуть деньги за химчистку.',
])
async def test_consumers_payment_recovery_keeps_model_selected_role(interview_api, monkeypatch, story):
    client, _ = interview_api

    async def model(_client, _instructions, payload, _schema, **options):
        data = {'scenario': 'claim_consumer', 'question': ''} if 'catalog' in payload else {'answers': []}
        return SimpleNamespace(content=json.dumps(data), usage=TokenUsage(1, 1, 2, False))

    monkeypatch.setattr('app.services.document_workflow._structured', model)
    start = await client.post('/documents/interviews', json={'prompt': story, 'output_format': 'docx'})
    start.raise_for_status()
    status = await client.get(f"/documents/interviews/{start.json()['chat_id']}")
    status.raise_for_status()
    assert status.json()['scenario'] == 'claim_consumer'


@pytest.mark.asyncio
async def test_clarified_service_claim_recovers_old_unresolved_chat(interview_api, db_session, test_user):
    from app.models.chat import ChatSession
    from app.services.document_workflow import new_state

    client, _ = interview_api
    state = new_state('Нужен иск.')
    state.update(phase='classifying', unsupported_subject=True, user_turns=['Нужен иск.'])
    chat = ChatSession(user_id=test_user.id, title='Новый чат', document_workflow=state)
    db_session.add(chat)
    await db_session.commit()
    sent = await client.post(f'/chat/{chat.id}/send_stream', json={'content': STORY})
    sent.raise_for_status()
    status = await client.get(f'/documents/interviews/{chat.id}')
    status.raise_for_status()
    recovered = status.json()
    assert recovered['scenario'] == 'claim_debt_services' and recovered['phase'] == 'collecting'
    assert not recovered.get('unsupported_subject')
