"""Reported split-turn document interviews, from their first question to the Word download."""
import json
import re
from datetime import datetime, timedelta, timezone
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from docx import Document

from app.api import chat
from app.core.config import settings
from app.services.llm_cost import TokenUsage
from test_document_flood_gaps import NARRATIVE


CLAIM = 'Составь иск о возмещении ущерба от залива квартиры.'
PURCHASE = ('3 ноября 2026 года купила для дома электрический чайник «Терма K17» '
            'в ООО «Северный дом» за 4 790 рублей')
DEFECT = ('8 ноября заметила, что при нагреве из-под ручки течёт вода. '
          'Чайник не роняла, протечку сняла на видео. 10 ноября принесла его в магазин. '
          'Продавец предложил ремонт, я отказалась и забрала чайник. '
          'Хочу вернуть товар и получить 4 790 рублей на карту, с которой платила.')
SELLER_PROMPT = 'Нужна претензия продавцу.'
SELLER_ANSWER = ('Я, Белова Анна Игоревна, ' + PURCHASE + '. Платила картой, электронный чек сохранился. '
                 + DEFECT + ' Приложу чек и видео. Дата составления претензии 21 ноября 2026 года.')


@pytest.fixture
def interview_api(client, tmp_path, monkeypatch):
    client._transport.app.include_router(chat.router)
    monkeypatch.setattr(settings, 'DOCUMENTS_STORAGE_DIR', str(tmp_path))
    monkeypatch.setattr(chat, 'build_rag_bundle', lambda _: ('', []))
    monkeypatch.setattr(chat, 'sync_user_interests_from_message', AsyncMock())
    monkeypatch.setattr(chat, 'get_relevant_law_changes_for_user', AsyncMock(return_value=[]))
    monkeypatch.setattr(chat._law_change_crud, 'get_multi', AsyncMock(return_value=[]))
    monkeypatch.setattr(chat._law_change_crud, 'count', AsyncMock(return_value=0))
    unavailable = AsyncMock(side_effect=RuntimeError('offline editor'))
    monkeypatch.setattr('app.services.gigachat_client.get_gigachat_client', unavailable)
    monkeypatch.setattr('app.services.document_workflow.get_gigachat_client',
                        AsyncMock(return_value=SimpleNamespace(chat_completion=unavailable)))
    calls = []

    async def partial_model(_client, _instructions, payload, _schema, *, name=None, **options):
        if 'catalog' in payload:
            scenario = ('unresolved' if payload['request'] == SELLER_PROMPT and not any(
                'чайник' in answer for answer in payload['answers']) else 'pretense_consumer_defective_goods')
            if 'иск о взыскании долга по расписке' in payload['request']:
                scenario = 'claim_debt_loan'
            data = {'scenario': scenario, 'question': ''}
        elif name == 'contextual_template_facts':
            latest = payload['latest_message']
            calls.append(latest)
            candidates = [('amount', '4 790 рублей'), ('sender', 'Крылова Марина Олеговна')]
            if SELLER_ANSWER in latest:
                candidates.extend([('sender', 'Белова Анна Игоревна'), ('recipient', PURCHASE)])
            data = {'answers': [{'key': key, 'quote': literal} for key, literal in candidates if literal in latest]}
        elif name == 'document_missing_facts':
            data = {'answers': []}
        else:
            raise RuntimeError('offline test provider')
        return SimpleNamespace(content=json.dumps(data, ensure_ascii=False), usage=TokenUsage(1, 1, 2, False))

    monkeypatch.setattr('app.services.document_workflow._structured', partial_model)
    return client, calls


async def interview(client, prompt, answers, *, expected_totals=None, correction=None, ready_correction=None):
    result = await client.post('/documents/interviews', json={'prompt': prompt, 'output_format': 'docx'})
    result.raise_for_status()
    chat_id = result.json()['chat_id']
    if correction:
        changed = await client.post(f'/chat/{chat_id}/send_stream', json={'content': correction})
        changed.raise_for_status()
    asked = []
    reply = ''
    for _ in range(40):
        status = await client.get(f'/documents/interviews/{chat_id}')
        status.raise_for_status()
        state = status.json()
        if state['phase'] == 'ready':
            break
        key = 'classification' if state['phase'] == 'classifying' else state['last_questions'][0]
        assert key in answers and key not in asked, (key, asked, reply, state['scenario'])
        asked.append(key)
        turn = await client.post(f'/chat/{chat_id}/send_stream', json={'content': answers[key]})
        turn.raise_for_status()
        reply = ''.join(json.loads(line[6:]).get('content', '') for line in turn.text.splitlines()
                        if line.startswith('data: {'))
    match = re.search(r'\]\((/documents/[\da-f-]+/download)\)', reply)
    assert match, (asked, reply)
    if ready_correction:
        old_path = match[1]
        changed = await client.post(f'/chat/{chat_id}/send_stream', json={'content': ready_correction})
        changed.raise_for_status()
        reply = ''.join(json.loads(line[6:]).get('content', '') for line in changed.text.splitlines()
                        if line.startswith('data: {'))
        match = re.search(r'\]\((/documents/[\da-f-]+/download)\)', reply)
        assert match and match[1] != old_path, reply
        old = await client.get(old_path)
        old.raise_for_status()
        original = '\n'.join(p.text for p in Document(BytesIO(old.content)).paragraphs)
        assert '75 000 рублей − 10 000 рублей = 65 000 рублей' in original
        updated = await client.get(f'/documents/interviews/{chat_id}')
        updated.raise_for_status()
        state = updated.json()
        assert state['phase'] == 'ready'
    if expected_totals:
        assert state.get('calculation_plan'), (state['scenario'], list(state))
        plan = state['calculation_plan']
        assert (plan['claim_price_total'], plan['recovery_total']) == expected_totals, (
            state.get('loan_facts'), state['fields']['amount'], [(r['id'], r['status']) for r in plan['rules']])
    file = await client.get(match[1])
    file.raise_for_status()
    body = '\n'.join(p.text for p in Document(BytesIO(file.content)).paragraphs).replace('\xa0', ' ').lower()
    return asked, body


@pytest.mark.asyncio
@pytest.mark.parametrize(('correction', 'ready_correction', 'paid', 'balance'), [
    (None, None, '10 000', '65 000'),
    ('Исправь платёж на 15 000 рублей.', None, '15 000', '60 000'),
    (None, 'Поправка: открыл выписку. 5 ноября он перевёл 15 000 рублей. Я ошибся, когда написал '
           '10 000. Это один и тот же перевод.', '15 000', '60 000')])
async def test_receipt_cash_loan_partial_bank_return_download(interview_api, correction, ready_correction, paid, balance):
    client, _ = interview_api
    narrative = ('Помоги составить иск о взыскании долга по расписке. Я, Громов Денис Олегович, '
                 '12 августа 2026 года передал Ковалёву Павлу Ильичу 75 000 рублей наличными. '
                 'Он подписал расписку и обещал вернуть деньги до 1 ноября. 5 ноября он перевёл мне '
                 '10 000 рублей. Больше переводов не было. Хочу взыскать только остаток долга. '
                 'Расписка и банковская выписка у меня есть.')
    expected = balance.replace(' ', '') + '.00'
    asked, body = await interview(client, narrative, {
        'sender_address': 'Екатеринбург Мира 44 66', 'sender_details': 'дополнить позднее',
        'recipient_address': 'Екатеринбург Лесная 12 21', 'court': 'Октябрьский районный суд',
        'party_details': 'укажу позднее', 'order_history': 'приказ отменён',
        'pretrial': 'не обращался', 'fee': 'заполню сам', 'other_participants': 'нет',
        'copy_notice': 'заполню сам', 'contacts': 'не знаю', 'date': 'сегодня',
        'attachments': 'Расписка и банковская выписка.',
    }, expected_totals=(expected, expected), correction=correction, ready_correction=ready_correction)
    assert 'громов денис олегович' in body and 'ковалёв павел ильич' in body
    assert '[данные отсутствуют: дополнительные реквизиты истца]' in body
    assert '[данные отсутствуют: дополнительные реквизиты ответчика]' in body
    assert 'дополнить позднее' not in body and 'укажу позднее' not in body
    assert 'цена иска: ' + balance in body
    assert f'75 000 рублей − {paid} рублей = {balance} рублей' in body
    assert '1 ноября' in body and '5 ноября' in body
    assert 'других платежей не было' in body
    assert 'требование ответчику не направлялось' in body
    assert f'основная непогашенная сумма составляет {balance} рублей' in body
    assert f'основную задолженность по договору займа в размере {balance} рублей' in body
    assert not re.search(r'(?:1|5) ноября (?:19|20)\d\d', body)
    assert '10 000 рублей = 10 000' not in body
    if correction or ready_correction:
        assert '10 000' not in body, body
        assert '65 000' not in body, body


@pytest.mark.asyncio
async def test_classification_reply_cannot_become_a_second_seller(interview_api):
    client, calls = interview_api
    asked, body = await interview(client, SELLER_PROMPT, {
        'classification': SELLER_ANSWER, 'sender_address': 'Екатеринбург Мира 44 66',
        'recipient_address': 'не знаю', 'additional_claims': 'нет', 'contacts': 'не знаю',
    })
    assert asked[0] == 'classification' and any(SELLER_ANSWER in msg for msg in calls)
    assert body.splitlines()[0] == 'ооо «северный дом»'
    assert '21.11.2026' in body and 'терма k17' in body
    purchase, remainder = body.split('\nнедостатки приобретения\n', 1)
    assert purchase.count('4 790') == 1
    assert '4 790' in remainder.split('на основании изложенного прошу', 1)[1]


@pytest.mark.asyncio
async def test_export_migrates_legacy_confirmed_repayment_before_cache_lookup(interview_api, db_session, test_user):
    from copy import deepcopy
    from app.models.chat import ChatSession
    from app.services.document_loan_facts import collect_loan_facts
    from app.services.document_formula_intake import synchronize_formula_plan
    from complete_form_cases import make_state

    client, _ = interview_api
    source = '12 августа 2026 года передал 75 000 рублей наличными. 5 ноября он перевёл мне 10 000 рублей.'
    correction = 'Фактически полученные в счёт возврата платежи - 15000'
    state = make_state('claim_debt_loan')
    state['user_turns'] = [source]
    for key in ('payments', 'transfer', 'amount', 'calculation', 'facts'):
        state['fields'].pop(key, None)
    collect_loan_facts(state, source)
    synchronize_formula_plan(state, force=True)
    chat = ChatSession(user_id=test_user.id, title='Иск', document_workflow=state)
    db_session.add(chat)
    await db_session.commit()
    export_url = f'/documents/interviews/{chat.id}/export'
    first = await client.post(export_url)
    first.raise_for_status()

    await db_session.refresh(chat)
    saved = deepcopy(chat.document_workflow)
    saved['user_turns'].append(correction)
    saved['fields']['payments'].update(origin='user_correction', original=correction,
                                       evidence=correction, value=correction)
    chat.document_workflow = saved
    await db_session.commit()
    second = await client.post(export_url)
    second.raise_for_status()
    assert first.json()['document_id'] != second.json()['document_id']
    for response, payment, balance in [(first, '10 000', '65 000'), (second, '15 000', '60 000')]:
        download = await client.get('/documents/' + response.json()['document_id'] + '/download')
        download.raise_for_status()
        body = '\n'.join(p.text for p in Document(BytesIO(download.content)).paragraphs)
        assert 'Цена иска: ' + balance + ' рублей' in body
        assert f'75 000 рублей − {payment} рублей = {balance} рублей' in body
        assert any(payment in line and '5 ноября' in line for line in body.splitlines())


@pytest.mark.asyncio
async def test_split_consumer_conversation_download(interview_api):
    client, calls = interview_api
    today = datetime.now(timezone(timedelta(hours=5))).date()
    asked, body = await interview(client, 'Претензия о возврате денег за товар', {
        'sender': 'Я, Белова Анна Игоревна', 'recipient': 'ООО «Северный дом»',
        'sender_address': 'Екатеринбург Мира 44 66', 'recipient_address': 'не знаю',
        'purchase': PURCHASE, 'payment_evidence': 'есть чек', 'defect': DEFECT,
        'date': 'сегодня', 'additional_claims': 'нет', 'contacts': '+79000559495',
        'attachments': 'Приложу чек и видео.',
    })
    assert any(PURCHASE in msg for msg in calls) and any(DEFECT in msg for msg in calls)
    assert 'purchase' in asked and 'defect' in asked and 'date' in asked
    assert 'терма k17' in body and '4 790' in body and 'северный дом' in body
    assert today.strftime('%d.%m.%Y') in body and 'отсутствуют: дата документа' not in body
    assert 'течёт' in body and 'не роняла' in body
    before_attachments = body.split('\nприложения\n')[0]
    assert before_attachments.count('видео') == 1, before_attachments
    assert 'чек' in body.split('\nприложения\n')[1] and 'видео' in body.split('\nприложения\n')[1]


@pytest.mark.asyncio
@pytest.mark.parametrize('as_loss', [False, True], ids=['court-expense', 'claimed-loss'])
async def test_flood_first_answer_conversation_download(interview_api, as_loss):
    client, calls = interview_api
    narrative = NARRATIVE.removeprefix(CLAIM).strip()
    if as_loss:
        narrative = narrative.replace('расходы на оценку.', 'расходы на оценку как самостоятельные убытки.')
    asked, body = await interview(client, CLAIM, {
        'sender': narrative, 'sender_address': 'Екатеринбург Лесная 12 17',
        'sender_details': 'заполню сама', 'recipient_address': 'Екатеринбург Лесная 12 21',
        'recipient_details': 'заполню сама', 'court': 'Октябрьский районный суд',
        'source_address': 'Екатеринбург Лесная 12 21', 'source_relation': 'не знаю',
        'restoration': 'не восстановлено', 'expertise': 'нет', 'security': 'нет',
        'other_participants': 'нет', 'copy_status': 'нет', 'copy_notice': 'заполню сама',
        'jurisdiction': 'заполню сама', 'date': 'сегодня', 'fee': 'заполню сама',
    }, expected_totals=('92400.00' if as_loss else '86400.00', '92400.00'))
    assert asked[0] == 'sender' and narrative in calls
    header, _, _ = body.partition('исковое заявление')
    if as_loss:
        assert 'цена иска: 92 400 рублей' in header
        assert body.count('взыскать с ответчика убытки в виде расходов на оценку') == 1
        assert 'взыскать с ответчика в пользу истца судебные расходы' not in body
    else:
        assert 'цена иска: 86 400 рублей' in header
        assert 'всего к взысканию с учётом расходов: 92 400 рублей' in header
        assert body.count('взыскать с ответчика расходы на оценку') == 1
    assert body.count('квитанция есть') == 1
    assert 'прошу взыскать стоимость ремонта и расходы на оценку' not in body
    for fact in ('крылова марина олеговна', 'антонов илья сергеевич', 'лесная', 'кв. 17',
                 '04.11.2026', 'лопнул шланг', 'ламинат', 'потолок', '86 400', '6 000',
                 '12 ноября', 'на оценку', 'фотографии'):
        assert fact in body, (fact, body)
