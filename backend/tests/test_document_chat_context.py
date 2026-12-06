import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.services.document_chat_context import build_chat_context, initial_user_sources
from app.services.document_dialogue import document_kind, infer_scenario
from app.services.document_scenarios import SCENARIOS
from app.services.document_workflow import (
    _capture_contextual_facts, _seed_exact_context_answers, advance_interview, new_state,
)
from app.services.llm_cost import TokenUsage


def message(identifier, role, content):
    return {'id': identifier, 'role': role, 'content': content}


def mock_extractor(monkeypatch, answers):
    async def client():
        return object()
    structured = AsyncMock(return_value=SimpleNamespace(
        content=json.dumps({'answers': answers}, ensure_ascii=False),
        usage=TokenUsage(1, 1, 2, False),
    ))
    monkeypatch.setattr('app.services.document_workflow.get_gigachat_client', client)
    monkeypatch.setattr('app.services.document_workflow._structured', structured)
    return structured


def context_state(rows, request='Составь иск о долге по расписке'):
    context, sources = build_chat_context(rows)
    state = new_state(request, context=context)
    state.update(source_messages=sources, scenario='claim_debt_loan', phase='collecting', official_rate_lookup=False)
    return state


def test_context_keeps_whole_pairs_and_only_user_text_is_evidence():
    rows = [message(1, 'user', 'old' * 30), message(2, 'assistant', 'How much?'),
            SimpleNamespace(id=3, role='user', content='40000')]
    context, selected = build_chat_context(rows, max_chars=30)
    assert context == '40000'
    assert [row['id'] for row in selected] == [2, 3]
    assert 'How much?' not in context
    assert sum(len(row['content']) + 2 for row in selected) <= 30
    assert build_chat_context([message(1, 'user', 'x' * 31)], max_chars=30) == ('', [])


def test_sources_keep_chronology_and_do_not_duplicate_start_request():
    state = context_state([message(1, 'user', 'Сумма долга 40000 рублей.')])
    assert initial_user_sources(state, [state['request'], 'Исправление: долг 45000 рублей.']) == [
        'Сумма долга 40000 рублей.', state['request'], 'Исправление: долг 45000 рублей.',
    ]


@pytest.mark.asyncio
async def test_initial_interview_extracts_prior_user_context_before_asking(monkeypatch):
    prior = 'За оказанные услуги мне должны 40000 рублей. Заказчик не оплатил работу.'
    request = 'Составь претензию о долге за услуги'
    state = new_state(request, context=prior)
    state['official_rate_lookup'] = False
    extractor = mock_extractor(monkeypatch, [{'key': 'amount', 'quote': '40000 рублей'}])

    updated, _, _ = await advance_interview(state, request)

    assert updated['scenario'] == 'pretense_debt_services'
    assert updated['fields']['amount']['value'] == '40000.00'
    assert 'amount' not in updated['last_questions']
    payload = extractor.await_args.args[2]
    assert payload['user_evidence_turns'] == [prior, request]
    assert payload['latest_message'].startswith(prior)


@pytest.mark.asyncio
async def test_assistant_examples_and_cross_message_quotes_cannot_become_facts(monkeypatch):
    rows = [message(1, 'assistant', 'Например, долг 90000 рублей, истец Иванов Иван Иванович.'),
            message(2, 'user', 'Иванов'), message(3, 'user', 'Иван Иванович')]
    state = context_state(rows)
    extractor = mock_extractor(monkeypatch, [
        {'key': 'amount', 'quote': '90000 рублей'},
        {'key': 'sender', 'quote': 'Иванов Иван Иванович'},
    ])
    sources = initial_user_sources(state, [state['request']])

    updated, _ = await _capture_contextual_facts(
        state, SCENARIOS[state['scenario']], None, '\n\n'.join(sources),
        force=True, history_sources=sources,
    )

    assert 'amount' not in updated['fields']
    assert 'sender' not in updated['fields']
    payload = extractor.await_args.args[2]
    assert payload['source_messages'][0]['role'] == 'assistant'
    assert all('90000' not in text for text in payload['user_evidence_turns'])


@pytest.mark.asyncio
async def test_latest_user_correction_wins_over_older_extracted_amount(monkeypatch):
    state = context_state([message(1, 'user', 'Долг 40000 рублей.'),
                           message(2, 'user', 'Исправление: долг 45000 рублей.')])
    mock_extractor(monkeypatch, [{'key': 'amount', 'quote': '40000 рублей'},
                                 {'key': 'amount', 'quote': '45000 рублей'}])
    sources = initial_user_sources(state, [state['request']])
    updated, _ = await _capture_contextual_facts(
        state, SCENARIOS[state['scenario']], None, '\n\n'.join(sources),
        force=True, history_sources=sources,
    )
    assert updated['fields']['amount']['value'] == '45000.00'
    assert updated['fields']['amount']['evidence'] == 'Исправление: долг 45000 рублей.'


@pytest.mark.asyncio
async def test_extractor_cannot_replace_a_later_seeded_answer_with_an_older_quote(monkeypatch):
    scenario = SCENARIOS['claim_debt_loan']
    amount_question = next(field.question for field in scenario.fields if field.key == 'amount')
    state = context_state([message(1, 'user', 'Долг 40000 рублей.'),
                           message(2, 'assistant', amount_question), message(3, 'user', '45000')])
    state = _seed_exact_context_answers(state, scenario)
    mock_extractor(monkeypatch, [{'key': 'amount', 'quote': '40000 рублей'}])
    sources = initial_user_sources(state, [state['request']])
    updated, _ = await _capture_contextual_facts(
        state, scenario, None, '\n\n'.join(sources), force=True, history_sources=sources,
    )
    assert updated['fields']['amount']['value'] == '45000.00'


def test_exact_question_pairs_seed_short_answers_without_model_or_invented_year():
    scenario = SCENARIOS['claim_debt_loan']
    specs = {field.key: field for field in scenario.fields}
    rows = []
    for key, value in [('amount', '40000'), ('payments', 'нет'), ('date', '15 марта')]:
        rows.extend([message(len(rows) + 1, 'assistant', specs[key].question),
                     message(len(rows) + 2, 'user', value)])
    updated = _seed_exact_context_answers(context_state(rows), scenario)
    assert updated['fields']['amount']['value'] == '40000.00'
    assert updated['fields']['payments']['value'] == 'нет'
    assert updated['fields']['date']['status'] == 'incomplete'
    assert updated['fields']['date']['value'] == '15 марта'
    assert updated['fields']['amount']['evidence'] == '40000'
    assert updated['fields']['amount']['source_message_id'] == 2


def test_later_historical_question_answer_can_correct_earlier_history():
    scenario = SCENARIOS['claim_debt_loan']
    question = next(field.question for field in scenario.fields if field.key == 'amount')
    state = context_state([message(1, 'assistant', question), message(2, 'user', '40000'),
                           message(3, 'assistant', question), message(4, 'user', '45000')])
    updated = _seed_exact_context_answers(state, scenario)
    assert updated['fields']['amount']['value'] == '45000.00'
    assert updated['fields']['amount']['source_message_id'] == 4


@pytest.mark.asyncio
async def test_old_question_does_not_transfer_a_counterparty_into_sender(monkeypatch):
    state = context_state([message(1, 'assistant', 'Назовите продавца товара.'),
                           message(2, 'user', 'ООО Ромашка')])
    mock_extractor(monkeypatch, [{'key': 'sender', 'quote': 'ООО Ромашка'}])
    sources = initial_user_sources(state, [state['request']])
    updated, _ = await _capture_contextual_facts(
        state, SCENARIOS[state['scenario']], None, '\n\n'.join(sources),
        force=True, history_sources=sources,
    )
    assert 'sender' not in updated['fields']


def test_new_claim_request_keeps_its_kind_when_context_mentions_a_pretense():
    state = new_state('Составь иск', context='Составь претензию о долге по расписке. Долг 40000 рублей.')
    state['user_turns'] = ['Составь иск']
    assert document_kind(state) == 'claim'
    assert infer_scenario(state, 'Составь иск') == 'claim_debt_loan'


@pytest.mark.asyncio
async def test_current_request_facts_take_priority_over_old_question_pairs_offline(monkeypatch):
    scenario = SCENARIOS['pretense_debt_services']
    specs = {field.key: field for field in scenario.fields}
    rows = [message(1, 'assistant', specs['amount'].question), message(2, 'user', '40000'),
            message(3, 'assistant', specs['date'].question), message(4, 'user', '01.10.2026')]
    request = ('Составь претензию: за оказанные услуги заказчик не выплатил оставшиеся 60000 рублей. '
               'Дата документа: 16.11.2026.')
    context, sources = build_chat_context(rows)
    state = new_state(request, context=context)
    state.update(source_messages=sources, official_rate_lookup=False)
    monkeypatch.setattr('app.services.document_workflow.get_gigachat_client',
                        AsyncMock(side_effect=RuntimeError('offline')))

    updated, _, _ = await advance_interview(state, request)

    assert not updated.get('provider_failure')
    assert updated['fields']['amount']['value'] == '60000.00'
    assert updated['fields']['date']['value'] == '2026-11-16'
    assert '60000' in updated['fields']['amount']['evidence']
    assert '16.11.2026' in updated['fields']['date']['evidence']
