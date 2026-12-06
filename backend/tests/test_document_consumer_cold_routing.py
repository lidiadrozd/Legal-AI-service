"""Cold consumer routing must not depend on a remote classifier."""
from unittest.mock import AsyncMock

import pytest

from app.services.document_dialogue import infer_scenario
from app.services.document_workflow import advance_interview, new_state


REQUEST = 'Составь претензию продавцу о возврате денег за неисправный холодильник'


@pytest.mark.asyncio
async def test_faulty_fridge_request_starts_intake_without_provider(monkeypatch):
    provider = AsyncMock(side_effect=RuntimeError('offline'))
    monkeypatch.setattr('app.services.document_workflow.get_gigachat_client', provider)
    state, answer, _ = await advance_interview(new_state(REQUEST), REQUEST)
    assert state['scenario'] == 'pretense_consumer_defective_goods'
    assert state['phase'] == 'collecting'
    assert state['last_questions'] == ['sender']
    assert not state.get('provider_failure')
    assert 'Что произошло' not in answer
    provider.assert_not_awaited()
    assert not {'amount', 'recipient', 'date', 'payment_details'} & state['fields'].keys()


@pytest.mark.parametrize('prompt', [
    'Составь претензию о возврате денег за неисправную стиральную машину',
    'Составь претензию о возврате неисправного телевизора продавцу',
])
def test_faulty_description_is_bound_to_product(prompt):
    assert infer_scenario(new_state(prompt), prompt) == 'pretense_consumer_defective_goods'


@pytest.mark.parametrize('prompt', [
    'Составь претензию исполнителю о неисправности услуги. Холодильник стоит на кухне.',
    'Составь претензию за ремонт неисправного холодильника',
    'Составь претензию о возврате денег за неисправный сервис',
])
def test_service_or_repair_is_not_promoted_to_faulty_product(prompt):
    assert infer_scenario(new_state(prompt), prompt) != 'pretense_consumer_defective_goods'


def test_explicit_bad_repair_keeps_service_route():
    request = 'Составь претензию за некачественный ремонт неисправного холодильника'
    assert infer_scenario(new_state(request), request) == 'pretense_consumer_defective_service'
