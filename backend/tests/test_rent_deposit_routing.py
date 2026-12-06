"""Housing deposit demands must not become rent debts or court claims."""
from io import BytesIO
from unittest.mock import AsyncMock

import pytest
from docx import Document

from app.services.document_catalog import is_catalog_form
from app.services.document_dialogue import document_kind, infer_scenario, scenario_candidates
from app.services.document_docx_template import fill_docx_template
from app.services.document_routing import scenario_has_evidence
from app.services.document_scenarios import SCENARIOS
from app.services.document_template_library import load_text_package
from app.services.document_workflow import new_state, advance_interview
from app.services.document_export_contract import role_evidence_allowed

KEY = 'pretense_rent_deposit'
PROMPT = 'Съехала с квартиры, но собственник не возвращает обеспечительный платёж. Помоги написать требование.'


@pytest.mark.parametrize('prompt,key', [
    (PROMPT, KEY),
    ('Требование о возврате обеспечительного платежа по договору найма', KEY),
    ('Подготовь письменное требование собственнику квартиры о возврате обеспечительного платежа 30 000 рублей.', KEY),
    ('Нужна претензия: хозяин квартиры не отдаёт залог после выезда.', KEY),
    ('Претензия о возврате депозита по аренде квартиры', KEY),
    ('Иск: собственник квартиры удерживает обеспечительный платёж.', 'claim_rent_deposit'),
    ('Иск о возврате обеспечительного платежа по договору найма', 'claim_rent_deposit'),
    ('Претензия арендатору о задолженности по арендной плате', 'pretense_debt_rent'),
    ('Нужен договор найма квартиры с обеспечительным платежом и условиями его возврата', 'contract_housing'),
    ('Нужен акт возврата квартиры с указанием возвращённого депозита', 'act_housing_return'),
])
def test_routing_preserves_purpose_and_parties(prompt, key):
    state = new_state(prompt)
    assert infer_scenario(state, '') == key
    assert key in scenario_candidates(state)
    assert scenario_has_evidence(key, state)
    assert is_catalog_form(key)


def test_bank_deposit_is_not_housing_demand():
    state = new_state('Напиши требование банку о возврате депозита')
    assert infer_scenario(state, '') is None


def test_housing_role_evidence_does_not_confuse_correspondence_and_property():
    state = dict(scenario=KEY)
    assert role_evidence_allowed('sender', 'Я — Елена Викторовна Крылова', state)
    assert role_evidence_allowed('recipient', 'Наймодатель — Сергей Павлович Белов', state)
    assert role_evidence_allowed('sender_address', 'Мой нынешний адрес: Екатеринбург, Лесная, 6, 9', state)
    assert role_evidence_allowed('recipient_address', 'Адрес собственника: Екатеринбург, Центральная, 14, 3', state)
    assert not role_evidence_allowed('sender_address', 'Адрес квартиры по договору: Екатеринбург, Садовая, 22, 16', state)
    assert not role_evidence_allowed('recipient_address', 'Мой нынешний адрес: Екатеринбург, Лесная, 6, 9', state)


@pytest.mark.asyncio
async def test_short_reported_request_starts_intake_without_classifier(monkeypatch):
    provider = AsyncMock(side_effect=RuntimeError('offline'))
    monkeypatch.setattr('app.services.document_workflow.get_gigachat_client', provider)
    state, reply, _ = await advance_interview(new_state(PROMPT), PROMPT)
    assert state['scenario'] == KEY
    assert state['last_questions'] == ['sender']
    assert 'не удалось выбрать' not in reply
    provider.assert_not_called()


@pytest.mark.asyncio
async def test_previously_unsupported_conversation_can_resume(monkeypatch):
    monkeypatch.setattr('app.services.document_workflow.get_gigachat_client', AsyncMock(side_effect=RuntimeError('offline')))
    state = new_state(PROMPT)
    state.update(unsupported_subject=True, document_kind='', classification_questions=2)
    state, reply, _ = await advance_interview(state, 'Хочу обратиться напрямую к собственнику квартиры. Подготовь письменное требование о возврате обеспечительного платежа 30 000 рублей.')
    assert state['scenario'] == KEY
    assert not state.get('unsupported_subject')
    assert 'не удалось выбрать' not in reply
    assert state['last_questions'] == ['sender']


def test_template_keeps_addresses_and_has_no_court_requirements():
    scenario = SCENARIOS[KEY]
    keys = {field.key for field in scenario.fields}
    assert not keys & {'court', 'fee', 'claim_price', 'copy_notice', 'party_details'}
    fields = {key: dict(status='unknown', value=None) for key in keys}
    values = dict(sender='Елена Викторовна Крылова', recipient='Сергей Павлович Белов',
                  sender_address='Екатеринбург, ул. Лесная, д. 6, кв. 9',
                  property='Екатеринбург, ул. Садовая, д. 22, кв. 16',
                  amount='30000.00', deadline='до 10 ноября 2026 года',
                  date='2026-11-03', signature='Елена Викторовна Крылова',
                  attachments='Копия договора найма\nПодтверждение перевода\nАкт возврата квартиры')
    fields.update({key: dict(status='filled', value=value) for key, value in values.items()})
    fields['additional_claims'] = dict(status='not_applicable', value=None)
    result = fill_docx_template(load_text_package(scenario), scenario, fields)
    paragraphs = [p.text for p in Document(BytesIO(result)).paragraphs]
    text = '\n'.join(paragraphs)
    assert 'Наймодатель: Сергей Павлович Белов' in text
    assert 'Наниматель: Елена Викторовна Крылова' in text
    assert 'Адрес для корреспонденции: ' + values['sender_address'] in text
    assert 'Адрес жилого помещения по договору: ' + values['property'] in text
    assert '30 000' in text and 'до 10 ноября 2026 года' in text
    assert all(word not in text.lower() for word in ('истец', 'ответчик', 'госпошлин', 'арендной плате'))
    assert sum(any(item in p for item in ('Копия договора', 'Подтверждение перевода', 'Акт возврата')) for p in paragraphs) == 3
