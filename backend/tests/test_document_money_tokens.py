from decimal import Decimal

import pytest

from app.services.document_formula_intake import _money_matches
from app.services.document_money_tokens import find_money_quotes
from app.services.document_calculation_ledger import collect_calculation_turn


@pytest.mark.parametrize('separator', [' ', '\u00a0', '\u202f', '\u2009'])
def test_formula_intake_preserves_whole_amount_and_original_offsets(separator):
    literal = f'1{separator}234{separator}567,89 рублей'
    message = f'Основной долг — {literal}. Оплата не поступила.'
    matches = _money_matches(message)
    assert len(matches) == 1
    amount, start, end = matches[0]
    assert amount == '1234567.89'
    assert message[start:end] == literal
    assert find_money_quotes(message) == [literal]


@pytest.mark.parametrize('literal', [
    '40  500 рублей', '40\t500 рублей', '40\u200b500 рублей',
    '40\u202f50 рублей', '4000 500 рублей', '-40\u202f500 рублей', '\u221240\u202f500 рублей',
    '40\u202f500,123 рублей', '40\u202f500,10,20 рублей', '- 40\u202f500 рублей',
])
def test_malformed_money_cannot_become_a_valid_looking_suffix(literal):
    message = 'Цена товара: ' + literal
    assert find_money_quotes(message) == []
    assert _money_matches(message) == []


def test_multiple_money_facts_remain_separate_not_concatenated():
    message = 'Цена 40\u202f500 рублей, аванс 10\u2009000 рублей.'
    assert find_money_quotes(message) == ['40\u202f500 рублей', '10\u2009000 рублей']
    assert [item[0] for item in _money_matches(message)] == ['40500.00', '10000.00']


def test_partial_repayment_keeps_its_full_amount_in_calculation_inputs():
    state = {
        'scenario': 'claim_debt_loan', 'revision': 0, 'official_rate_lookup': False,
        'fields': {
            'amount': {'status': 'filled', 'value': '150000.00'},
            'due_date': {'status': 'filled', 'value': '2026-10-01'},
            'calculation': {'status': 'incomplete', 'value': None},
        },
    }
    collect_calculation_turn(state,
        'Рассчитай проценты по статье 395 ГК РФ по 01.11.2026. '
        'Частично вернул 40\u202f500 рублей 15.10.2026.', 'calculation')
    payments = state['calculation_facts']['civil_395']['partial_payments']
    assert len(payments) == 1
    assert Decimal(payments[0]['amount']) == Decimal('40500.00')
    assert payments[0]['date'] == '2026-10-15'
