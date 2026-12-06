from copy import deepcopy

import pytest

from app.services.document_fact_provenance import audit_sensitive_fields
from app.services.document_obligation_facts import prepare_service_balance
from app.services.document_workflow import new_state


PRICE = 'Стоимость оказанных услуг 24 500,50 рублей.'
PAID = 'Заказчик перечислил аванс 7 100 рублей.'
CLOSED = 'Других платежей не поступало.'
SCOPE = 'Прошу взыскать только неоплаченный остаток.'


def service_claim(*turns):
    state = new_state('Нужен иск по договору услуг.')
    state.update(scenario='claim_debt_services', user_turns=list(turns))
    return state


def test_split_payments_are_checked_at_intake_and_at_export():
    state = service_claim(PRICE, PAID, CLOSED, SCOPE)
    prepare_service_balance(state)
    verified, issues = audit_sensitive_fields(state)
    assert not issues
    assert verified['amount']['value'] == '17400.50'
    assert verified['calculation']['value'] == '24 500.5 рублей − 7 100 рублей = 17 400.5 рублей.'
    assert verified['amount']['provenance_status'] == 'verified_deterministic_derivation'
    assert state['calculation_ledger']['total'] == '17400.50'
    before = deepcopy(state)
    prepare_service_balance(state)
    assert state == before
    state['fields']['amount']['value'] = '7100.00'
    _, issues = audit_sensitive_fields(state)
    assert any(item['field'] == 'amount' for item in issues)


@pytest.mark.parametrize('partial', [
    (PRICE, PAID, SCOPE), (PRICE, PAID, CLOSED),
    (PRICE, 'По договору аванс 7 100 рублей должен быть уплачен.', CLOSED, SCOPE),
    (PRICE, 'Аванс 7 100 рублей будет получен завтра.', CLOSED, SCOPE),
    (PRICE, 'Заказчик не перечислил аванс 7 100 рублей.', CLOSED, SCOPE),
    (PRICE, PAID, 'Позднее заказчик доплатил 3 000 рублей.', CLOSED, SCOPE),
    (PRICE, PAID, 'Заказчик перечислил аванс 8 200 рублей.', CLOSED, SCOPE),
    (PRICE, 'Заказчик перечислил аванс 26 000 рублей.', CLOSED, SCOPE),
])
def test_unconfirmed_or_conflicting_payment_histories_are_not_subtracted(partial):
    state = service_claim(*partial)
    prepare_service_balance(state)
    assert 'amount' not in state['fields'] and 'calculation_ledger' not in state


def test_new_payment_invalidates_an_old_computed_balance():
    state = service_claim(PRICE, PAID, CLOSED, SCOPE)
    prepare_service_balance(state)
    state['user_turns'].append('Вспомнил, заказчик доплатил 3 000 рублей.')
    prepare_service_balance(state)
    assert 'amount' not in state['fields'] and 'calculation_ledger' not in state
