"""Count the questions actually shown by the API, including the first one."""
from io import BytesIO
import json
import re

from docx import Document
import pytest

from app.models.chat import ChatSession
from app.services.document_conversation import conversational_interview_turn
from app.services.document_dialogue import leaves_blank
from app.services.document_docx_template import fill_docx_template
from app.services.document_drafting import presentation_fields
from app.services.document_formula_registry import apply_plan_to_state, build_calculation_plan
from app.services.document_scenarios import SCENARIOS, render_scenario
from app.services.document_workflow import sanitize_interview
from complete_form_cases import make_state
from test_document_formula_recovery import blocked_state, no_model
from test_split_document_interviews_api import interview_api


def test_previously_stored_deferrals_render_as_named_blanks_in_both_formats():
    state = make_state('claim_debt_loan')
    for key, reply in [('sender_details', 'дополнить позднее'), ('party_details', 'укажу позднее')]:
        state['fields'][key] = {'status': 'filled', 'value': reply, 'evidence': reply, 'original': reply}
    state = sanitize_interview(state)
    fields = presentation_fields(state)
    scenario = SCENARIOS[state['scenario']]
    package = state['text_package']
    payload = fill_docx_template(package, scenario, fields)
    word_text = '\n'.join(p.text for p in Document(BytesIO(payload)).paragraphs)
    for body in [word_text, render_scenario(scenario, fields, package)]:
        assert '[ДАННЫЕ ОТСУТСТВУЮТ: дополнительные реквизиты истца]' in body
        assert '[ДАННЫЕ ОТСУТСТВУЮТ: дополнительные реквизиты ответчика]' in body
        assert 'дополнить позднее' not in body and 'укажу позднее' not in body
    assert not leaves_blank('Ответчик обещал вернуть деньги позднее.')
    assert not leaves_blank('Укажу позднее номер, у меня есть чек от 4 ноября.')


@pytest.mark.asyncio
async def test_question_limit_survives_api_roundtrips_and_exports_placeholder(interview_api, db_session, test_user):
    client, _ = interview_api
    state = make_state('pretense_consumer_defective_service')
    state['fields'].pop('contacts')
    state.update(phase='collecting', last_questions=['contacts'])
    chat = ChatSession(user_id=test_user.id, title='Претензия', document_workflow=state)
    db_session.add(chat)
    await db_session.commit()
    replies = []
    for index, message in enumerate(('пять букв', 'указал словами', 'неразборчиво')):
        response = await client.post(f'/chat/{chat.id}/send_stream', json={'content': message})
        response.raise_for_status()
        replies.append(''.join(json.loads(line[6:]).get('content', '') for line in response.text.splitlines()
                               if line.startswith('data: {')))
        status = (await client.get(f'/documents/interviews/{chat.id}')).json()
        if index < 2:
            assert status['last_questions'] == ['contacts']
            assert status['question_counts']['contacts'] == index + 2
    assert status['phase'] == 'ready'
    assert status['fields']['contacts']['origin'] == 'manual_question_limit'
    assert all(text in status['user_turns'] for text in ('пять букв', 'указал словами', 'неразборчиво'))
    link = re.search(r'\]\((/documents/[^)]+/download)\)', replies[-1])
    assert link, replies[-1]
    file = await client.get(link[1])
    body = ' '.join(Document(BytesIO(file.content)).element.body.itertext())
    assert 'неразборчиво' not in body
    assert 'контакт' in body.lower() and 'ДАННЫЕ ОТСУТСТВУЮТ' in body


@pytest.mark.asyncio
async def test_deferred_system_tariff_does_not_reopen_claim_composition(no_model):
    state = make_state('claim_debt_loan')
    state.update(phase='collecting', last_questions=['sender_address'])
    state['fields'].pop('sender_address')
    state['calculation_facts'] = {'state_duty': {'source_error': 'Тариф требует проверки.'}}
    state['formula_requested_rules'] = ['state_duty']
    apply_plan_to_state(state, build_calculation_plan(
        state['scenario'], fields=state['fields'], facts=state['calculation_facts'], requested=['state_duty']))
    assert state['calculation_plan']['deferred']
    old = state['fields']['calculation'].copy()
    updated, _, _ = await conversational_interview_turn(state, 'Продолжить')
    assert updated['last_questions'] == ['sender_address']
    assert updated['fields']['calculation'] == old


@pytest.mark.asyncio
async def test_unanswered_formula_moves_on_with_unfinished_rule(no_model):
    state = blocked_state(missing_end=True)
    state['official_rate_lookup'] = False
    state, _, _ = await conversational_interview_turn(state, 'Продолжить')
    key = state['last_questions'][0]
    state['fields'].pop('contacts')
    state['question_counts'][key] = 3
    updated, _, _ = await conversational_interview_turn(state, 'Продолжить')
    assert updated['last_questions'] == ['contacts']
    assert updated['fields'][key]['status'] == 'unknown'
    assert updated['calculation_plan']['status'] == 'needs_input'
    assert updated['manual_formula_input']
    # The next normal answer may rebuild the same calculation plan.
    updated, _, _ = await conversational_interview_turn(updated, '+79000000022')
    assert updated['fields']['contacts']['status'] == 'filled'
    assert updated['requested_calculation_draft']
