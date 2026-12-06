import json

import pytest

from app.services import document_workflow
from app.services.document_consumer_facts import consumer_role_quote, prepare_consumer_facts, receipt_parties
from test_split_document_interviews_api import interview, interview_api


LABEL = 'ООО «Световая мастерская»'
SELLER = 'ООО «Дом и свет»'
RECEIPT = f'На коробке написано {LABEL}, а в электронном чеке продавцом указано {SELLER}.'
MESSAGE = ('7 ноября 2026 года я купила для дома настольную лампу «Линия L4» за 3 250 рублей. '
           '9 ноября лампа стала гаснуть через пять минут после включения. Я сняла это на видео. '
           '11 ноября в магазине предложили обмен, но я хочу вернуть деньги на карту, которой платила. '
           'Приложу чек и видео.')


@pytest.mark.parametrize(('source', 'expected'), [
    (RECEIPT, ('электронный чек', SELLER)),
    (f'В кассовом чеке продавцом указано не {SELLER}.', ('кассовый чек', None)),
    (f'В чеке продавцом указано {SELLER} или {LABEL}.', ('чек', None)),
    (f'Если в электронном чеке продавцом указано {SELLER}?', (None, None)),
    (f'Я не уверена, в электронном чеке продавцом указано {SELLER}.', (None, None)),
])
def test_seller_mentioned_on_receipt(source, expected):
    assert receipt_parties(source) == expected
    if expected[1] is None:
        assert consumer_role_quote('recipient', SELLER, source, source) is None


def test_recover_slots_saved_from_receipt():
    purchase = MESSAGE.split('. ', 1)[0]
    def saved(value, evidence):
        return {'value': value, 'evidence': evidence, 'origin': 'llm_user_quote', 'status': 'filled'}
    state = {'scenario': 'pretense_consumer_defective_goods', 'fields': {
        'recipient': saved(LABEL, RECEIPT), 'goods_category': saved(RECEIPT, RECEIPT),
        'purchase': saved(purchase, purchase)}}
    prepare_consumer_facts(state)
    assert state['fields']['recipient']['value'] == SELLER
    assert 'Линия L4' in state['fields']['goods_category']['value']
    assert LABEL not in state['fields']['goods_category']['value']


@pytest.mark.asyncio
async def test_split_lamp_receipt_download(interview_api, monkeypatch):
    client, _ = interview_api
    partial_model = document_workflow._structured
    async def mismatched_model(_client, instructions, payload, schema, **kwargs):
        reply = await partial_model(_client, instructions, payload, schema, **kwargs)
        if kwargs.get('name') == 'contextual_template_facts' and payload.get('latest_message') == RECEIPT:
            reply.content = json.dumps({'answers': [
                {'key': 'recipient', 'quote': LABEL, 'evidence': RECEIPT},
                {'key': 'goods_category', 'quote': RECEIPT},
            ]})
        if kwargs.get('name') == 'contextual_template_facts' and payload.get('latest_message') == MESSAGE:
            mixed = '11 ноября в магазине предложили обмен, но я хочу вернуть деньги на карту, которой платила.'
            reply.content = json.dumps({'answers': [
                {'key': key, 'quote': mixed, 'evidence': mixed} for key in ('facts', 'seller_response', 'requests')
            ]})
        return reply
    monkeypatch.setattr(document_workflow, '_structured', mismatched_model)
    asked, text = await interview(client, 'Претензия о возврате денег за товар', {
        'sender': 'Соколова Вера Андреевна', 'recipient': RECEIPT,
        'sender_address': 'Екатеринбург Садовая 18 14', 'recipient_address': 'не знаю',
        'purchase': MESSAGE, 'date': 'сегодня', 'additional_claims': 'нет', 'contacts': 'не знаю',
    })
    assert 'recipient' in asked and 'payment_evidence' not in asked
    assert text.splitlines()[0] == SELLER.lower()
    assert LABEL.lower() not in text and 'линия l4' in text
    assert 'электронный чек' in text and '3 250' in text and '9 ноября' in text
    assert text.count('предложили обмен') == 1
    _, requests = text.split('на основании изложенного прошу', 1)
    assert 'вернуть' in requests and 'на карту' in requests and 'обмен' not in requests
