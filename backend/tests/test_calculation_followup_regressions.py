"""Calculation inputs must survive ordinary follow-up turns."""
from copy import deepcopy

from app.services.document_calculation_ledger import collect_calculation_turn
from app.services.document_calculation_ledger import extract_components
from app.services.document_case_facts import set_field
from app.services.document_consumer_facts import collect_consumer_facts
from app.services.document_obligation_facts import collect_obligation_turn
from app.services.document_formula_intake import synchronize_formula_plan


CONSUMER_REQUEST = 'Составь исковое заявление о защите прав потребителя в связи с неисправностью смартфона.'
CONSUMER_FACTS = (
    'Истец — Орлова Марина Сергеевна. Ответчик — ООО «МобайлПрофи». '
    '10.09.2026 я купила смартфон стоимостью 50 000 рублей. '
    '15.09.2026 выявился существенный недостаток — телефон самопроизвольно выключается и не держит заряд. '
    '01.10.2026 продавец получил моё требование о возврате денег. '
    'Десятидневный срок возврата истёк 10.10.2026. По состоянию на 19.10.2026 деньги не возвращены. '
    'Просрочка составляет 9 дней — с 11.10.2026 по 19.10.2026 включительно. '
    'Требую: 1. вернуть стоимость смартфона — 50 000 рублей; '
    '2. взыскать неустойку 1% цены товара за 9 дней просрочки; '
    '3. возместить подтверждённые расходы на диагностику — 3 000 рублей; '
    '4. компенсировать моральный вред в размере 10 000 рублей; '
    '5. применить штраф 50% от суммы, присуждённой в пользу потребителя, если суд установит основания для его взыскания. '
    'К иску приложу чек, акт диагностики, претензию, подтверждение её получения и документы об оплате диагностики.'
)
CONTRACT_REQUEST = 'Составь претензию заказчику о взыскании задолженности и договорной неустойки.'
CONTRACT_FACTS = (
    'Исполнитель — ИП Морозов Павел Игоревич. Заказчик — ООО «ВекторПлюс». '
    '05.08.2026 заключён договор оказания услуг № 44/26. '
    'Исполнитель разработал сайт и передал результат 28.08.2026. Цена услуг — 200 000 рублей. '
    'Заказчик должен был оплатить остаток до 15.09.2026, но оплату не произвёл. '
    'Пунктом 7.2 договора предусмотрена неустойка 0,1% от суммы просроченной задолженности за каждый день просрочки. '
    'Требую взыскать 200 000 рублей основного долга и договорную неустойку за период с 16.09.2026 по 05.10.2026 включительно — 20 дней. '
    'Проценты по статье 395 ГК РФ и иные дополнительные суммы не заявляю, чтобы не дублировать договорную неустойку.'
)


def filled(value):
    return {'status': 'filled', 'value': value, 'evidence': value, 'original': value}


def test_consumer_purpose_followup_completes_saved_formula_without_reasking_inputs():
    state = {'scenario': 'claim_consumer', 'revision': 0, 'fields': {
        'amount': filled('50000'), 'category': filled('смартфон'),
        'defects': filled('Телефон самопроизвольно выключается и не держит заряд.'),
    }}
    collect_calculation_turn(state, CONSUMER_FACTS, 'sender')
    assert state['calculation_facts']['consumer_delay_penalty']['consumer_policy_missing_field'] == 'procedure'
    state['fields']['procedure'] = filled('для личных')
    synchronize_formula_plan(state, 'для личных', 'procedure')
    entry = next(x for x in state['calculation_plan']['rules'] if x['id'] == 'consumer_delay_penalty')
    assert entry['status'] == 'calculated', entry
    assert entry['items'][0]['value'] == '4500.00'
    assert 'consumer_policy_missing_field' not in state['calculation_facts']['consumer_delay_penalty']


def test_contract_penalty_in_dense_reply_keeps_rate_period_and_excludes_declined_interest():
    state = {'scenario': 'pretense_debt_services', 'revision': 0,
             'fields': {'amount': filled('200000')}}
    collect_calculation_turn(state, CONTRACT_REQUEST, 'requests')
    collect_calculation_turn(state, CONTRACT_FACTS, 'requests')
    plan = deepcopy(state['calculation_plan'])
    assert not any(x['id'] == 'civil_395' for x in plan['rules'])
    assert plan['recovery_total'] == '204000.00', plan
    synchronize_formula_plan(state, 'договор. переписку с заказчиком. чек', 'attachments')
    assert state['calculation_plan']['recovery_total'] == '204000.00'


def test_dense_consumer_amount_extractor_ignores_numbered_demands_and_day_counts():
    items, totals = extract_components(CONSUMER_FACTS)
    assert totals == []
    assert {(item['kind'], item['value']) for item in items} == {
        ('principal', '50000.00'),
        ('valuation', '3000.00'),
        ('moral', '10000.00'),
    }


def test_dense_consumer_formula_keeps_declared_moral_damage_in_recovery_total():
    state = {
        'scenario': 'claim_consumer', 'revision': 0,
        'fields': {
            'amount': filled('50000'),
            'category': filled('смартфон'),
            'defects': filled('Телефон самопроизвольно выключается.'),
            'procedure': filled('для личных нужд'),
            'consumer_status': filled('для личных нужд'),
            'requests': filled('Требую выполнить заявленные требования.'),
        },
    }
    collect_calculation_turn(state, CONSUMER_FACTS, 'requests')
    assert state['calculation_plan']['recovery_total'] == '67500.00'
    assert any(item['kind'] == 'moral' and item['value'] == '10000.00'
               for item in state['calculation_plan']['items'])


def test_document_heading_is_not_used_as_consumer_evidence():
    state = {'scenario': 'claim_consumer', 'revision': 0, 'fields': {}}
    put = lambda key, value, evidence, status='filled': set_field(
        state, key, value, evidence, status=status,
    )
    collect_consumer_facts(state, CONSUMER_REQUEST, put)
    assert state['fields'] == {}


def test_dense_consumer_attachments_are_split_by_evidence_role():
    state = {'scenario': 'pretense_consumer_defective_goods', 'revision': 0, 'fields': {}}
    put = lambda key, value, evidence, status='filled': set_field(
        state, key, value, evidence, status=status,
    )
    text = (
        '14.10.2026 куплен ноутбук Lenovo IdeaPad 5 за 89 990 рублей. '
        'Оплата произведена банковской картой, имеются чек и подтверждение заказа. '
        'Ноутбук перестал заряжаться. К претензии приложу чек, заказ, акт приёма и переписку.'
    )
    collect_consumer_facts(state, text, put)
    assert state['fields']['attachments']['value'] == 'чек, заказ, акт приёма и переписку'
    assert state['fields']['payment_evidence']['value'] == 'чек'
    assert state['fields']['defect_evidence']['value'] == 'акт приёма, переписку'
    assert 'заказ' not in state['fields']['payment_evidence']['value']


def test_dense_services_obligation_extracts_compact_reference_date_debt_and_nonpayment():
    state = {
        'scenario': 'pretense_debt_services',
        'revision': 0,
        'fields': {},
        'text_package': {'composition': 'clause_document'},
    }
    put = lambda key, value, evidence, status='filled': set_field(
        state, key, value, evidence, status=status,
    )
    collect_obligation_turn(state, CONTRACT_FACTS, None, put)
    assert state['fields']['agreement']['value'] == 'договор оказания услуг № 44/26 от 05.08.2026'
    assert state['fields']['performance']['value'] == 'Исполнитель разработал сайт и передал результат 28.08.2026'
    assert state['fields']['due_date']['value'] == 'до 15.09.2026'
    assert state['fields']['amount']['value'] == '200000.00'
    assert 'оплату не произвёл' in state['fields']['facts']['value']
