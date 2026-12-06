"""Route and process free-form document interviews through their chat entry point."""
import json
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from docx import Document

from app.services import document_workflow
from app.services.document_conversation import conversational_interview_turn
from app.services.document_dialogue import infer_scenario
from app.services.document_docx_template import fill_docx_template
from app.services.document_fact_provenance import audit_sensitive_fields
from app.services.document_form_composition import form_presentation_fields, prepare_form_document
from app.services.document_routing import scenario_has_evidence
from app.services.document_scenarios import SCENARIOS
from app.services.llm_cost import TokenUsage


FLOOD_REQUEST = 'Помоги составить иск. Сосед сверху залил мою квартиру и отказывается возмещать ущерб.'


@pytest.mark.parametrize(('request_text', 'expected'), [
    (FLOOD_REQUEST, 'claim_damage_flood'),
    ('Нужна претензия соседям. Нас затопило, хотим возмещения.', 'pretense_damage_flood'),
    ('Нужен иск о взыскании ущерба от залива квартиры.', 'claim_damage_flood'),
])
def test_flood_selection_and_evidence_match(request_text, expected):
    state = document_workflow.new_state(request_text)
    assert infer_scenario(state, '') == expected
    assert scenario_has_evidence(expected, state)


def test_filling_a_tank_does_not_select_an_apartment_flood():
    state = document_workflow.new_state('Нужен иск о возмещении ущерба. Мне залили бензин в бак и повредили автомобиль.')
    assert infer_scenario(state, '') == 'claim_damage_property'
    assert not scenario_has_evidence('claim_damage_flood', state)


def stub_extractor(monkeypatch, narrative, expected):
    calls = []

    async def extract(client, system, payload, schema, *, name, **options):
        if name == 'document_missing_facts':
            return SimpleNamespace(content='{"answers":[]}', usage=TokenUsage(1, 1, 2, False))
        assert name == 'contextual_template_facts'
        selected = []
        if narrative in payload['user_evidence_turns']:
            calls.append(payload)
            selected = [{'key': key, 'quote': quote} for key, quote in expected.items()]
            # The field exists, but neither a question nor a model guess supplies evidence.
            selected.append({'key': 'date', 'quote': '31 декабря 2030'})
        return SimpleNamespace(content=json.dumps({'answers': selected}, ensure_ascii=False),
                               usage=TokenUsage(1, 1, 2, False))

    monkeypatch.setattr(document_workflow, 'get_gigachat_client', AsyncMock(return_value=object()))
    monkeypatch.setattr(document_workflow, '_structured', extract)
    return calls


@pytest.mark.asyncio
async def test_flood_narrative_answers_other_fields_and_keeps_costs_separate(monkeypatch):
    narrative = (
        'Я Анна Сергеевна Лукина, собственница квартиры 14 в доме 18 по улице Садовой в Екатеринбурге. '
        '3 ноября 2026 года меня залил сосед из квартиры 18, Игорь Павлович Белов. '
        'У меня испорчены ламинат в коридоре и потолок на кухне. '
        'Оценщик определил стоимость ремонта в 86 400 рублей. '
        'За саму оценку я отдельно заплатила 5 000 рублей, чек сохранился. '
        'Прошу взыскать стоимость ремонта.'
    )
    extracted = {
        'sender': 'Анна Сергеевна Лукина',
        'recipient': 'Игорь Павлович Белов',
        'property_address': 'квартиры 14 в доме 18 по улице Садовой в Екатеринбурге',
        'flood_date': '3 ноября 2026 года',
        'damage_object': 'ламинат в коридоре и потолок на кухне',
        'amount': '86 400 рублей',
        'litigation_costs': 'За саму оценку я отдельно заплатила 5 000 рублей, чек сохранился.',
        'requests': 'Прошу взыскать стоимость ремонта.',
    }
    calls = stub_extractor(monkeypatch, narrative, extracted)
    state = document_workflow.new_state(FLOOD_REQUEST)
    state['official_rate_lookup'] = False
    state, _, _ = await conversational_interview_turn(state, FLOOD_REQUEST)
    assert state['scenario'] == 'claim_damage_flood'
    state, question, _ = await conversational_interview_turn(state, narrative)
    fields = state['fields']

    assert len(calls) == 1
    assert fields['sender']['value'] == extracted['sender']
    assert fields['recipient']['value'] == extracted['recipient']
    assert fields['flood_date']['value'] == '2026-11-03'
    assert fields['amount']['value'] == '86400.00'
    assert '5 000' in fields['litigation_costs']['value']
    assert '5 000' not in fields['amount']['value']
    assert fields['property_address']['status'] == 'filled'
    assert 'Екатеринбург' in fields['property_address']['value']
    assert fields['damage_object']['value'] == extracted['damage_object']
    assert fields.get('sender_address', {}).get('status') != 'filled'
    assert fields.get('date', {}).get('value') != '2030-12-31'
    assert not set(extracted).intersection(state['last_questions'])
    assert 'Екатеринбург' in question and state['last_questions'] == ['sender_address']
    state, _, _ = await conversational_interview_turn(state, 'Да, укажите тот же адрес.')
    assert state['fields']['sender_address']['value'] == fields['property_address']['value']
    state, _ = await prepare_form_document(state, client=None)
    safe_fields, _ = audit_sensitive_fields(state, form_presentation_fields(state))
    draft = fill_docx_template(state['text_package'], SCENARIOS[state['scenario']], safe_fields)
    text = '\n'.join(p.text for p in Document(BytesIO(draft)).paragraphs)
    for fragment in (extracted['recipient'], 'Садов', 'Екатеринбург', '86 400', '5 000'):
        assert fragment in text.replace('\xa0', ' ')


@pytest.mark.asyncio
async def test_consumer_narrative_supplies_product_model_and_payment_from_one_reply(monkeypatch):
    request_text = 'Нужна претензия продавцу за некачественный товар.'
    narrative = (
        'На коробке написано «Орбита М4». Это мой проектор. На кассе отдала 19 900 рублей. '
        'Вместо картинки теперь серая полоса. Оплату подтверждает электронный чек.'
    )
    extracted = {'goods_category': 'Орбита М4', 'amount': '19 900 рублей',
                 'defect': 'Вместо картинки теперь серая полоса.',
                 'payment_evidence': 'электронный чек'}
    calls = stub_extractor(monkeypatch, narrative, extracted)
    state = document_workflow.new_state(request_text)
    state['official_rate_lookup'] = False
    state, _, _ = await conversational_interview_turn(state, request_text)
    assert state['scenario'] == 'pretense_consumer_defective_goods'
    state, _, _ = await conversational_interview_turn(state, narrative)
    fields = state['fields']

    assert len(calls) == 1
    assert fields['goods_category']['value'] == extracted['goods_category']
    assert fields['defect']['value'] == extracted['defect']
    assert fields['payment_evidence']['value'] == extracted['payment_evidence']
    assert fields['amount']['value'] == '19900.00'
    assert not set(extracted).intersection(state['last_questions'])
    assert fields.get('date', {}).get('value') != '2030-12-31'


@pytest.mark.asyncio
@pytest.mark.parametrize('unavailable', [False, True])
async def test_partial_services_answer_rechecks_user_statements_and_keeps_first_pass(monkeypatch, unavailable):
    scenario = SCENARIOS['pretense_debt_services']
    text = ('Размер долга составляет 9 400 рублей. Готовые макеты передала заказчику через личный кабинет. '
            'Он подтвердил получение в ответном письме.')
    state = document_workflow.new_state('Нужна претензия по договору услуг')
    state.update(scenario=scenario.key, phase='collecting', last_questions=['agreement'])
    calls = []

    async def extract(client, system, payload, schema, *, name, **options):
        calls.append(name)
        if name == 'contextual_template_facts':
            items = [{'key': 'amount', 'quote': '9 400 рублей'}]
        else:
            assert name == 'document_missing_facts'
            assert 'amount' not in {row['key'] for row in payload['fields']}
            assert payload['statements'][1]['text'].startswith('Готовые макеты')
            if unavailable:
                raise TimeoutError()
            items = [{'key': 'performance', 'statement': 1, 'quote': payload['statements'][1]['text']},
                     {'key': 'performance', 'statement': 2, 'quote': payload['statements'][2]['text']},
                     {'key': 'date', 'statement': 2, 'quote': '19 марта 2025 года'},
                     {'key': 'recipient', 'statement': -1, 'quote': 'ООО Тест'}]
        return SimpleNamespace(content=json.dumps({'answers': items}), usage=TokenUsage(1, 1, 2, False))

    monkeypatch.setattr(document_workflow, 'get_gigachat_client', AsyncMock(return_value=object()))
    monkeypatch.setattr(document_workflow, '_structured', extract)
    updated, _ = await document_workflow._capture_contextual_facts(state, scenario, 'agreement', text)
    assert calls == ['contextual_template_facts', 'document_missing_facts']
    assert updated['fields']['amount']['value'] == '9400.00'
    assert 'date' not in updated['fields'] and 'recipient' not in updated['fields']
    if unavailable:
        assert 'performance' not in updated['fields']
    else:
        assert updated['fields']['performance']['value'].splitlines() == [
            'Готовые макеты передала заказчику через личный кабинет.',
            'Он подтвердил получение в ответном письме.']


def test_manual_dispatch_date_preserves_contact_and_enclosures():
    from app.services.document_narrative import retain_service_debt_statements
    text = ('Вручил письменную претензию. Точную дату отправки не помню, заполню сам. '
            'К иску приложу договор, акт и выписку.')
    state = document_workflow.new_state(text)
    state.update(scenario='claim_debt_services', fields={
        'pretrial': {'status': 'unknown', 'evidence': 'не помню'},
        'attachments': {'status': 'filled', 'value': 'акт', 'origin': 'llm_user_quote'}})
    retain_service_debt_statements(state, text)
    assert state['fields']['pretrial']['value'] == 'Вручил письменную претензию.'
    assert state['fields']['pretrial']['pending_dispatch_date'] == 'Точную дату отправки не помню, заполню сам.'
    assert state['fields']['attachments']['value'] == 'договор, акт и выписку'
    for negative in ('Не отправил письменную претензию.', 'Если отправил письменную претензию, нужна ли копия?'):
        state['fields'].clear()
        retain_service_debt_statements(state, negative + ' Точную дату отправки не помню.')
        assert 'pretrial' not in state['fields']


@pytest.mark.asyncio
async def test_coverage_revisits_a_sentence_after_one_fact_was_found(monkeypatch):
    from app.services.document_narrative import extract_narrative

    scenario = SCENARIOS['pretense_consumer_defective_goods']
    text = ('Для дома заказала настольный проектор «Алмаз Л4» за 19 900 рублей. '
            'В кассе мне выдали электронный чек, а для возврата денег я указала банковский счёт.')
    state = document_workflow.new_state('Нужна претензия.')
    state.update(scenario=scenario.key, phase='collecting')
    async def extract(client, system, payload, schema, *, name, **options):
        if name == 'contextual_template_facts':
            items = [{'key': 'amount', 'quote': '19 900 рублей'},
                     {'key': 'payment_evidence', 'quote': 'электронный чек'},
                     {'key': 'goods_category', 'quote': text[text.index('настольный'):text.index(', а для')]}]
        else:
            assert name == 'document_missing_facts'
            assert all(statement['saved_as'] for statement in payload['statements'])
            items = [{'key': 'goods_category', 'statement': 0, 'quote': 'настольный проектор «Алмаз Л4»'},
                     {'key': 'consumer_status', 'statement': 0, 'quote': 'Для дома'},
                     {'key': 'payment', 'statement': 1, 'quote': 'банковский счёт'}]
        return SimpleNamespace(content=json.dumps({'answers': items}), usage=TokenUsage(1, 1, 2, False))

    monkeypatch.setattr(document_workflow, 'get_gigachat_client', AsyncMock(return_value=object()))
    monkeypatch.setattr(document_workflow, '_structured', extract)
    updated, _ = await extract_narrative(state, scenario, None, text)
    assert updated['fields']['goods_category']['value'] == 'настольный проектор «Алмаз Л4»'
    assert updated['fields']['consumer_status']['value'] == 'Для дома'
    assert updated['fields']['payment']['value'] == 'банковский счёт'


@pytest.mark.asyncio
@pytest.mark.parametrize('from_history', [True, False])
async def test_second_read_completes_a_partially_extracted_description(monkeypatch, from_history):
    from app.services.document_narrative import extract_narrative

    scenario = SCENARIOS['claim_debt_services']
    text = ('Первый комплект документов я передал заказчику в офисе. '
            'Через неделю он принял второй комплект и расписался на моём экземпляре.')
    first, second = text.split('. ', 1)
    state = document_workflow.new_state(text)
    state.update(scenario=scenario.key, phase='collecting')

    async def model(client, prompt, data, schema, *, name, **options):
        if name == 'contextual_template_facts':
            items = [{'key': 'performance', 'quote': first, 'source_turn': 0}]
        else:
            summary = next(field for field in data['fields'] if field['key'] == 'performance')
            assert summary['current_value'] == first
            items = [{'key': 'performance', 'quote': second, 'statement': 1, 'action': 'append'}]
        return SimpleNamespace(content=json.dumps({'answers': items}), usage=TokenUsage(1, 1, 2, False))

    monkeypatch.setattr(document_workflow, 'get_gigachat_client', AsyncMock(return_value=object()))
    monkeypatch.setattr(document_workflow, '_structured', model)
    updated, _ = await extract_narrative(state, scenario, None, text,
                                         history_sources=[text] if from_history else None)
    assert updated['fields']['performance']['value'].splitlines() == [first, second]
    assert not updated.get('narrative_conflicts')


def test_consumer_amount_uses_prepaid_role_not_first_price():
    from app.services.document_consumer_facts import _preferred_paid_amount

    text = (
        'Цена товара — 135 000 рублей. Предоплата — 100 000 рублей, '
        'внесена 12.11.2026 банковской картой через сайт продавца.'
    )
    selected = _preferred_paid_amount(text)
    assert selected['value'] == '100 000 рублей'
    assert selected['role'] == 'paid'


def test_consumer_short_repeat_does_not_erase_rich_purchase():
    from app.services.document_form_intake import collect_form_turn

    state = document_workflow.new_state('Составить претензию продавцу о возврате предоплаты.')
    state.update(
        scenario='pretense_consumer_late_delivery',
        phase='collecting',
        last_questions=['purchase'],
        fields={
            'purchase': {
                'status': 'filled',
                'value': 'Модульный диван «Лофт-3». Заказ № MS-2411-08 от 12.11.2026. Цена товара — 135 000 рублей.',
                'original': 'Модульный диван «Лофт-3». Заказ № MS-2411-08 от 12.11.2026. Цена товара — 135 000 рублей.',
                'evidence': 'Модульный диван «Лофт-3». Заказ № MS-2411-08 от 12.11.2026. Цена товара — 135 000 рублей.',
            },
        },
    )
    collect_form_turn(state, 'модульный диван «Лофт-3»', 'purchase')
    purchase = state['fields']['purchase']['value']
    assert 'MS-2411-08' in purchase
    assert '12.11.2026' in purchase
    assert '135 000' in purchase


@pytest.mark.asyncio
async def test_consumer_contextual_extraction_repairs_wrong_price_binding(monkeypatch):
    text = (
        'Товар: модульный диван «Лофт-3». Заказ № MS-2411-08 от 12.11.2026. '
        'Цена товара — 135 000 рублей. Предоплата — 100 000 рублей, внесена '
        '12.11.2026 банковской картой через сайт продавца. Согласованный срок '
        'доставки — не позднее 20.11.2026. По состоянию на 26.11.2026 товар не доставлен.'
    )
    state = document_workflow.new_state('Составить претензию продавцу о возврате предоплаты.')
    state.update(
        scenario='pretense_consumer_late_delivery',
        phase='collecting',
        last_questions=['purchase'],
        fields={},
    )

    async def extract(client, prompt, payload, schema, *, name, **options):
        if name == 'contextual_template_facts':
            # Deliberately emulate the old failure: the model binds the first
            # money token to amount. The source-bound validator must repair it.
            items = [
                {'key': 'purchase', 'quote': 'Товар: модульный диван «Лофт-3».', 'source_turn': 0},
                {'key': 'amount', 'quote': '135 000 рублей', 'source_turn': 0},
                {'key': 'delivery_due', 'quote': 'не позднее 20.11.2026', 'source_turn': 0},
                {'key': 'delivery_status', 'quote': 'По состоянию на 26.11.2026 товар не доставлен.', 'source_turn': 0},
            ]
        else:
            items = []
        return SimpleNamespace(
            content=json.dumps({'answers': items}, ensure_ascii=False),
            usage=TokenUsage(1, 1, 2, False),
        )

    monkeypatch.setattr(document_workflow, 'get_gigachat_client', AsyncMock(return_value=object()))
    monkeypatch.setattr(document_workflow, '_structured', extract)
    updated, _ = await document_workflow._capture_contextual_facts(
        state, SCENARIOS[state['scenario']], 'purchase', text, force=True,
    )

    assert updated['fields']['amount']['value'] == '100000.00'
    assert updated['fields']['amount']['source_role'] == 'paid'
    assert updated['fields']['amount'].get('previous_value') in {None, '135000.00'}, updated['fields']['amount']
    assert 'MS-2411-08' in text
