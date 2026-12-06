from io import BytesIO
from unittest.mock import AsyncMock

from docx import Document
import pytest

from app.models.chat import ChatSession
from app.services.document_conversation import conversational_interview_turn
from app.services.document_workflow import new_state


OPENING = (
    'Нужна претензия в химчистку. Я Орлова Дарья Максимовна. '
    '4 ноября 2026 года сдала шерстяное пальто в ООО «Чистая ткань» для обычной чистки. '
    'Номер заказа ХЧ-318. За услугу заплатила картой 2 800 рублей, квитанция сохранилась.'
)
INCIDENT = (
    'После чистки на пальто остались пятна. Я сфотографировала пятна. '
    'Администратор отказался исправлять недостатки. Прошу вернуть деньги за услугу на карту. '
    'Приложу квитанцию и фотографии.'
)


@pytest.mark.asyncio
async def test_dry_cleaning_discussion_until_download(client, db_session, tmp_path, monkeypatch):
    offline = AsyncMock(side_effect=RuntimeError('offline'))
    monkeypatch.setattr('app.services.document_workflow.get_gigachat_client', offline)
    monkeypatch.setattr('app.services.gigachat_client.get_gigachat_client', offline)
    monkeypatch.setattr('app.core.config.settings.DOCUMENTS_STORAGE_DIR', str(tmp_path))
    state, _, _ = await conversational_interview_turn(new_state(OPENING), OPENING)
    assert state['scenario'] == 'pretense_consumer_defective_service'
    fields = state['fields']
    assert fields['sender']['value'] == 'Орлова Дарья Максимовна'
    assert fields['recipient']['value'] == 'ООО «Чистая ткань»'
    assert 'ХЧ-318' in fields['purchase']['value'] and '4 ноября' in fields['purchase']['value']
    assert fields['amount']['value'] == '2800.00' and 'квитанция' in fields['payment_evidence']['value']
    assert not fields.get('date', {}).get('value')
    assert not fields.get('defect', {}).get('value')
    assert not fields.get('sender_address', {}).get('value')
    assert not fields.get('recipient_address', {}).get('value')
    remaining = {
        'sender_address': 'г. Екатеринбург, ул. Садовая, д. 14, кв. 21.',
        'recipient_address': 'не знаю', 'consumer_status': 'Для личных нужд',
        'defect': INCIDENT, 'facts': 'нет', 'additional_claims': 'нет',
        'contacts': 'не знаю', 'date': '22.11.2026',
    }
    for _ in range(len(remaining)):
        if state['phase'] == 'ready':
            break
        key = state['last_questions'][0]
        assert key in remaining, (key, state['fields'])
        state, _, _ = await conversational_interview_turn(state, remaining.pop(key))
    assert state['fields']['date']['value'] == '2026-11-22'
    assert state['phase'] == 'ready' and not state['last_questions']
    chat = ChatSession(user_id=1, title='dry cleaning interview', document_workflow=state)
    db_session.add(chat)
    await db_session.commit()
    export = await client.post(f'/documents/interviews/{chat.id}/export')
    assert export.status_code == 201, export.text
    file = await client.get('/documents/' + export.json()['document_id'] + '/download')
    assert file.status_code == 200
    paragraphs = [p.text for p in Document(BytesIO(file.content)).paragraphs]
    body = '\n'.join(paragraphs)
    for value in ('ХЧ-318', '4 ноября 2026 года', 'пальто', 'пятна', '2 800 рублей', 'квитанци', 'Чистая ткань', 'Садовая'):
        assert value.casefold() in body.casefold(), value
    assert 'Дата: 22.11.2026' in paragraphs
    assert 'Примерная' not in body


@pytest.mark.asyncio
async def test_order_survives_partial_model_extraction_and_address_example(monkeypatch):
    import json
    from types import SimpleNamespace
    from app.services.document_narrative import extract_narrative
    from app.services.document_consumer_facts import supplement_consumer_narrative
    from app.services.document_scenarios import SCENARIOS
    from app.services.llm_cost import TokenUsage

    state = new_state(OPENING)
    scenario = SCENARIOS['pretense_consumer_defective_service']
    state.update(scenario=scenario.key, source_messages=[
        {'role': 'assistant', 'content': 'Например: г. Екатеринбург, ул. Примерная, д. 10, кв. 5.'}])
    monkeypatch.setattr('app.services.document_workflow.get_gigachat_client', AsyncMock(return_value=object()))
    payload = {'answers': [
        {'key': 'purchase', 'quote': 'шерстяное пальто', 'source_turn': 0},
        {'key': 'sender_address', 'quote': 'г. Екатеринбург, ул. Примерная, д. 10, кв. 5', 'source_turn': 0},
    ]}
    monkeypatch.setattr('app.services.document_workflow._structured', AsyncMock(return_value=SimpleNamespace(
        content=json.dumps(payload), usage=TokenUsage(1, 1, 2, False))))
    extracted, _ = await extract_narrative(state, scenario, None, OPENING)
    supplement_consumer_narrative(extracted, OPENING)
    assert 'ХЧ-318' in extracted['fields']['purchase']['value']
    assert '4 ноября' in extracted['fields']['purchase']['value']
    assert not extracted['fields'].get('sender_address', {}).get('value')


@pytest.mark.asyncio
async def test_dense_reply_to_refund_question_until_download(client, db_session, tmp_path, monkeypatch):
    from types import SimpleNamespace
    import json
    from app.services import document_workflow
    from app.services.document_case_facts import set_field
    from app.services.llm_cost import TokenUsage

    title = 'Претензия за некачественную услугу'
    message = (OPENING[OPENING.index('4 ноября'):] +
               ' Когда забирала пальто 8 ноября, увидела на рукаве два светлых пятна. '
               'При приёмке их не было, это видно на фотографии от 4 ноября. '
               'Администратор предложил повторную чистку. Я отказалась. '
               'Хочу вернуть только 2 800 рублей за услугу. Стоимость самого пальто не требую. '
               'Приложу квитанцию и фотографии до и после чистки. Претензию датируй сегодняшним числом.')
    offline = AsyncMock(side_effect=RuntimeError('offline'))
    monkeypatch.setattr('app.services.gigachat_client.get_gigachat_client', offline)
    monkeypatch.setattr('app.services.document_conversation.get_gigachat_client', offline)
    monkeypatch.setattr(document_workflow, 'get_gigachat_client', offline)
    monkeypatch.setattr('app.core.config.settings.DOCUMENTS_STORAGE_DIR', str(tmp_path))
    state, _, _ = await conversational_interview_turn(new_state(title), title)
    state['turn_date'] = '2026-11-22'
    for key, value in [('sender', 'Орлова Дарья Максимовна'), ('recipient', 'ООО «Чистая ткань»'),
                       ('sender_address', 'г. Екатеринбург, ул. Мира, д. 66, кв. 33'),
                       ('recipient_address', 'г. Екатеринбург, ул. Мира, д. 70')]:
        set_field(state, key, value, value)
        state.setdefault('user_turns', []).append(value)
    state['last_questions'] = ['payment']
    state['conversation'].append({'role': 'assistant', 'content': 'Как вернуть деньги?'})
    calls = []

    async def propose(provider, prompt, data, schema, *, name, **kw):
        calls.append(name)
        if name == 'contextual_template_facts':
            # A truncated first response used to discard semantic extraction for this turn.
            return SimpleNamespace(content='{"answers":[', usage=TokenUsage(1, 1, 2, False))
        if name == 'document_missing_facts':
            statements = data['statements']
            def answer(key, fragment):
                return {'key': key, 'statement': next(s['id'] for s in statements if fragment in s['text']), 'quote': fragment}
            answers = [answer('defect', 'Когда забирала пальто 8 ноября, увидела на рукаве два светлых пятна.'),
                       answer('payment', 'картой')]
            return SimpleNamespace(content=json.dumps({'answers': answers}), usage=TokenUsage(1, 1, 2, False))
        raise RuntimeError('offline')

    monkeypatch.setattr(document_workflow, 'get_gigachat_client', AsyncMock(return_value=object()))
    monkeypatch.setattr(document_workflow, '_structured', propose)
    state, _, _ = await conversational_interview_turn(state, message)
    assert calls[:2] == ['contextual_template_facts', 'document_missing_facts']
    fields = state['fields']
    assert fields['defect']['origin'] == 'llm_user_quote'
    assert '8 ноября' in fields['defect']['value'] and 'два светлых пятна' in fields['defect']['value']
    assert fields['date']['value'] == '2026-11-22'
    assert 'фотографии от 4 ноября' in fields['defect_evidence']['value']
    assert 'отказалась' in fields['seller_response']['value']
    assert fields['amount']['value'] == '2800.00' and 'ХЧ-318' in fields['purchase']['value']
    assert 'шерстяное пальто' in fields['service_description']['value']
    assert 'до и после' in fields['attachments']['value']
    assert not fields.get('payment', {}).get('value')
    remaining = {'consumer_status': 'для личных нужд', 'payment': 'на карту, с которой платила', 'contacts': 'не знаю'}
    while state['phase'] == 'collecting':
        key = state['last_questions'][0]
        assert key in remaining, key
        state, _, _ = await conversational_interview_turn(state, remaining.pop(key))
    chat = ChatSession(user_id=1, title=title, document_workflow=state)
    db_session.add(chat)
    await db_session.commit()
    export = await client.post(f'/documents/interviews/{chat.id}/export')
    assert export.status_code == 201, export.text
    download = await client.get('/documents/' + export.json()['document_id'] + '/download')
    body = '\n'.join(p.text for p in Document(BytesIO(download.content)).paragraphs)
    for text in ('8 ноября', 'два светлых пятна', 'до и после', 'ХЧ-318', '22.11.2026'):
        assert text in body, text
    assert 'Администратор предложил повторную чистку, однако я отказалась от этого предложения.' in body
    assert 'Я отказалась.' not in body
    assert 'Хочу вернуть' not in body
    assert '1. Квитанция.' in body
    assert body.count('2 800 рублей') == 2
    # Correct the payment once, then download a new file through the same
    # export endpoint. Both the payment and the full refund refer to it.
    state, _, _ = await conversational_interview_turn(state, 'Я перепутала сумму, поменяй на 3000')
    assert state['fields']['amount']['value'] == '3000.00'
    assert '3 000 рублей' in state['fields']['requests']['value']
    chat.document_workflow = state
    await db_session.commit()
    corrected = await client.post(f'/documents/interviews/{chat.id}/export')
    assert corrected.status_code == 201, corrected.text
    assert corrected.json()['document_id'] != export.json()['document_id']
    download = await client.get('/documents/' + corrected.json()['document_id'] + '/download')
    download.raise_for_status()
    revised = '\n'.join(p.text for p in Document(BytesIO(download.content)).paragraphs)
    assert '2 800' not in revised and revised.count('3 000 рублей') == 2, (revised, chat.document_workflow['fields']['requests'], chat.document_workflow.get('fact_provenance_issues'))
    assert 'ХЧ-318' in revised and 'самого пальто' in revised


def test_price_change_keeps_distinct_expenses_and_partial_refunds():
    from app.services.document_consumer_facts import reprice_consumer_text
    request = ('Прошу вернуть 2 800 рублей за услугу и возместить расходы на экспертизу в размере 2 800 рублей. '
               'За доставку я также заплатила 2 800 рублей.')
    assert reprice_consumer_text('requests', request, '2800.00', '3100.00') == request.replace('2 800', '3 100', 1)
    for independent in ('Прошу вернуть часть оплаты в размере 2 800 рублей.',
                        'Прошу вернуть 2 800 рублей за доставку.',
                        'Прошу вернуть 2 800 рублей за пальто.',
                        'Прошу вернуть 2 800 рублей за услугу в качестве частичного возврата.'):
        assert reprice_consumer_text('requests', independent, '2800.00', '3100.00') == independent
