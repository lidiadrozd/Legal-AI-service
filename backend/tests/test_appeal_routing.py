from unittest.mock import AsyncMock
import pytest
from app.services.document_workflow import new_state,advance_interview
from app.services.document_dialogue import document_kind,infer_scenario
from app.services.document_routing import scenario_has_evidence
from app.services.document_catalog import is_catalog_form
from app.services.document_scenarios import SCENARIOS
from app.services.document_template_library import load_text_package

PROMPT='Суд взыскал с меня весь долг, хотя часть я уже вернула. Нужна апелляционная жалоба.'


def test_reported_personal_debt_appeal_has_available_form():
    state=new_state(PROMPT)
    assert document_kind(state)=='appeal'
    assert infer_scenario(state,'')=='appeal_civil'
    assert scenario_has_evidence('appeal_civil',state)
    assert is_catalog_form('appeal_civil')
    assert load_text_package(SCENARIOS['appeal_civil'])['composition']=='clause_document'


@pytest.mark.asyncio
@pytest.mark.parametrize('stuck',[False,True])
async def test_reported_appeal_and_previously_stuck_chat_start_intake(monkeypatch,stuck):
    offline=AsyncMock(side_effect=RuntimeError('offline'))
    monkeypatch.setattr('app.services.document_workflow.get_gigachat_client',offline)
    state=new_state(PROMPT)
    if stuck:state.update(unsupported_subject=True,classification_questions=3,user_turns=[PROMPT,'жалоба в суд','Жалоба'])
    result,reply,_=await advance_interview(state,'Жалоба' if stuck else PROMPT)
    assert result['scenario']=='appeal_civil' and result['phase']=='collecting'
    assert not result.get('unsupported_subject')
    assert result['last_questions']==['sender']
    assert result['fields']['grounds']['value']=='Суд взыскал с меня весь долг, хотя часть я уже вернула'
    assert 'не удалось выбрать' not in reply
    assert not result['fields'].get('court',{}).get('value')
    assert not result['fields'].get('act_date',{}).get('value')
    if not stuck:offline.assert_not_called()


@pytest.mark.asyncio
async def test_generic_appeal_clarifies_proceeding_without_unsupported_loop(monkeypatch):
    monkeypatch.setattr('app.services.document_workflow.get_gigachat_client',AsyncMock(side_effect=RuntimeError('offline')))
    state=new_state('Нужна апелляционная жалоба')
    for message in ['Нужна апелляционная жалоба','жалоба в суд','Жалоба']:
        state,reply,_=await advance_interview(state,message)
        assert state['scenario'] is None and not state.get('unsupported_subject')
        assert 'название суда' in reply and 'гражданское' in reply
        assert 'какого результата' not in reply and 'не удалось выбрать' not in reply
    state,reply,_=await advance_interview(state,'Кировский районный суд города Екатеринбурга')
    assert state['scenario']=='appeal_civil'


@pytest.mark.parametrize('detail',[
    'Уголовное дело, обжалую приговор районного суда.',
    'Административное дело в районном суде, спор по КАС.',
    'Арбитражный суд взыскал долг с ООО.',
    'Суд взыскал с меня налоговый долг.',
    'Жалоба в суд.',
])
def test_other_proceedings_are_not_silently_civil(detail):
    state=new_state('Нужна апелляционная жалоба. '+detail)
    assert infer_scenario(state,'')!='appeal_civil'
    assert not scenario_has_evidence('appeal_civil',state)


@pytest.mark.asyncio
@pytest.mark.parametrize('description',['по уголовному делу на приговор районного суда','по административному делу','по арбитражному делу'])
async def test_unavailable_appeal_names_the_actual_missing_form(monkeypatch,description):
    monkeypatch.setattr('app.services.document_workflow.get_gigachat_client',AsyncMock(side_effect=RuntimeError('offline')))
    prompt='Нужна апелляционная жалоба '+description
    state,reply,_=await advance_interview(new_state(prompt),prompt)
    assert state['scenario'] is None and state.get('unsupported_subject')
    assert 'пока нет доступной формы' in reply and 'гражданскому делу' in reply


def test_judicial_order_objection_is_still_a_separate_document():
    state=new_state('Судебный приказ о взыскании долга. Нужны возражения, часть долга я вернула.')
    assert infer_scenario(state,'')=='motion_order_objection'
