"""A partial AI extraction must not make the claimant repeat explicit facts."""
from io import BytesIO

from docx import Document
import pytest

from app.services.document_docx_template import fill_docx_template
from app.services.document_fact_provenance import audit_sensitive_fields
from app.services.document_flood_facts import supplement_flood_narrative
from app.services.document_form_composition import form_presentation_fields, prepare_form_document
from app.services.document_scenarios import SCENARIOS
from app.services.document_template_library import load_text_package
from app.services.document_workflow import new_state


NARRATIVE = (
    'Составь иск о возмещении ущерба от залива квартиры. Меня зовут Крылова Марина Олеговна. '
    'Я собственница квартиры № 17 в Екатеринбурге по адресу: ул. Лесная, д. 12. '
    '4 ноября 2026 года меня залил сосед из квартиры № 21, Антонов Илья Сергеевич. '
    'На следующий день управляющая компания составила акт. В нём указано, что под кухонной мойкой '
    'в квартире соседа лопнул шланг. У меня вздулся ламинат в коридоре и намок потолок на кухне. '
    'По отчёту оценщика ремонт стоит 86 400 рублей. За саму оценку я отдельно заплатила 6 000 рублей, квитанция есть. '
    '12 ноября я вручила соседу письменную претензию. Он расписался на моём экземпляре, но денег не перечислил. '
    'Прошу взыскать стоимость ремонта и расходы на оценку. К иску приложу акт, фотографии, отчёт оценщика, '
    'квитанцию и копию претензии.'
)


def partial_state():
    state = new_state(NARRATIVE)
    state.update(scenario='claim_damage_flood', phase='collecting', official_rate_lookup=False,
                 user_turns=[NARRATIVE])
    name = 'Крылова Марина Олеговна'
    state['fields']['sender'] = {'value': name, 'evidence': name, 'status': 'filled', 'origin': 'llm_user_quote'}
    state['text_package'] = load_text_package(SCENARIOS[state['scenario']])
    return state


def test_flood_supplement_preserves_resolved_fields_and_leaves_unstated_facts_open():
    state = partial_state()
    state['fields']['pretrial'] = {'value': None, 'status': 'incomplete', 'origin': 'narrative_conflict'}
    captured = supplement_flood_narrative(state, NARRATIVE)
    assert {'property_right', 'evidence', 'damage_object', 'property_address', 'facts', 'attachments',
            'litigation_costs', 'amount', 'calculation', 'requests', 'flood_date', 'recipient'} <= captured
    assert not captured & {'restoration', 'restoration_costs', 'source_relation', 'sender_address', 'recipient_address',
                           'source_address', 'date', 'pretrial', 'sender'}
    assert not supplement_flood_narrative(state, NARRATIVE)
    assert state['fields']['sender']['origin'] == 'llm_user_quote'
    assert state['fields']['flood_date']['value'] == '2026-11-04'
    assert state['fields']['amount']['value'] == '86400.00'
    assert '6 000' in state['fields']['litigation_costs']['value']
    for key in captured:
        assert all(quote in NARRATIVE for quote in state['fields'][key]['source_quotes'])


def test_only_unrepaired_property_uses_full_estimate_for_remaining_work():
    state = partial_state()
    quote = 'По отчёту оценщика ремонт стоит 86 400 рублей.'
    state['fields']['restoration'] = {'value': 'не восстановлено', 'status': 'filled'}
    supplement_flood_narrative(state, quote)
    assert state['fields']['restoration_estimate']['value'] == quote
    state['fields']['restoration']['value'] = 'частично восстановлено'
    supplement_flood_narrative(state, quote)
    assert 'restoration_estimate' not in state['fields']
    state['fields']['restoration_estimate'] = {'value': 'Осталось 40 000 рублей', 'status': 'filled',
                                               'origin': 'llm_user_quote'}
    supplement_flood_narrative(state, quote)
    assert state['fields']['restoration_estimate']['value'] == 'Осталось 40 000 рублей'


@pytest.mark.parametrize('legacy_cost', [False, True])
def test_demanded_valuation_is_added_to_recovery_but_not_claim_price(legacy_cost):
    from app.services.document_formula_intake import synchronize_formula_plan

    state = partial_state()
    supplement_flood_narrative(state, NARRATIVE)
    if legacy_cost:
        state['fields']['litigation_costs'] = {'status': 'filled', 'value': 'на оцнщика', 'evidence': 'на оцнщика'}
    plan = synchronize_formula_plan(state, current='sender')
    assert plan['claim_price_total'] == '86400.00'
    assert plan['recovery_total'] == '92400.00'
    assert sum(item['kind'] == 'valuation' for item in plan['items']) == 1
    state['fields']['requests']['value'] = 'Прошу взыскать только стоимость ремонта.'
    plan = synchronize_formula_plan(state)
    assert plan['recovery_total'] == '86400.00'
    assert all(item['kind'] != 'valuation' for item in plan['items'])


@pytest.mark.parametrize(('reply', 'flat'), [
    ('нет, оставь квартиру № 17', '17'), ('укажите №21', '21'),
    ('г. Екатеринбург, ул. Лесная, д. 12, кв. 17', '17'),
    ('Екатеринбург Лесная 12 35', '35'),
])
@pytest.mark.asyncio
async def test_confirmed_source_flat_survives_later_sanitization(reply, flat, monkeypatch):
    from unittest.mock import AsyncMock
    from app.services.document_workflow import _repair_flood_source_address, advance_interview

    state = partial_state()
    address = 'Екатеринбург, ул. Лесная, д. 12, кв. '
    fields = state['fields']
    for key, value in [('property_address', address + '17'), ('source_address', 'г. ' + address + '17'),
                       ('recipient_address', address + '21')]:
        fields[key] = {'status': 'filled', 'value': value}
    _repair_flood_source_address(state)
    assert fields['source_address']['origin'] == 'source_address_conflict'
    state['last_questions'] = ['source_address']
    monkeypatch.setattr('app.services.document_workflow.get_gigachat_client', AsyncMock(side_effect=RuntimeError('offline')))
    updated, _, _ = await advance_interview(state, reply)
    _repair_flood_source_address(updated)
    source = updated['fields']['source_address']
    assert source['status'] == 'filled' and source['value'].endswith('кв. ' + flat), source


def test_source_comparison_preserves_different_buildings():
    from app.services.document_workflow import _repair_flood_source_address

    state = partial_state()
    address = 'Екатеринбург, ул. Лесная, д. 12, '
    fields = state['fields']
    for key, suffix in [('property_address', 'корп. 1, кв. 17'), ('source_address', 'корп. 2, кв. 17'),
                        ('recipient_address', 'корп. 1, кв. 21')]:
        fields[key] = {'status': 'filled', 'value': address + suffix}
    _repair_flood_source_address(state)
    assert fields['source_address']['status'] == 'filled'


def test_flood_supplement_replaces_empty_incomplete_slot():
    state = partial_state()
    state['fields']['litigation_costs'] = {
        'status': 'incomplete',
        'value': None,
        'origin': 'calculation_needs_components',
    }
    captured = supplement_flood_narrative(state, NARRATIVE)
    assert 'litigation_costs' in captured
    assert '6 000' in state['fields']['litigation_costs']['value']


@pytest.mark.asyncio
async def test_krylova_claim_exports_the_missing_facts_with_no_live_editor():
    state = partial_state()
    supplement_flood_narrative(state, NARRATIVE)
    state, _ = await prepare_form_document(state, client=None)
    fields, _ = audit_sensitive_fields(state, form_presentation_fields(state))
    binary = fill_docx_template(state['text_package'], SCENARIOS[state['scenario']], fields)
    body = '\n'.join(p.text for p in Document(BytesIO(binary)).paragraphs).replace('\xa0', ' ').casefold()
    for text in ('крылова марина олеговна', 'антонов илья сергеевич', 'собственница', 'лесная', 'кв. 17',
                 'на следующий день', 'лопнул шланг', 'ламинат', '86 400', '6 000', 'квитанци',
                 '12 ноября', 'расписался', 'расходы на оценку', 'фотографии'):
        assert text in body
