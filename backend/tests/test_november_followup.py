from unittest.mock import AsyncMock
from copy import deepcopy
from types import SimpleNamespace
import pytest
from app.services.document_workflow import new_state,advance_interview,pending_fields,sanitize_interview
from app.services.document_scenarios import SCENARIOS
from app.services.document_template_library import load_text_package

LOAN=('Помоги составить претензию о возврате займа. Я, Анна Сергеевна Миронова, 1 сентября 2026 года передала '
      'Иванову Петру Андреевичу 50 000 рублей банковским переводом. Есть письменный договор займа № 7. '
      'Заём беспроцентный, вернуть деньги он должен был не позднее 30 сентября 2026 года. '
      'В договоре предусмотрена неустойка 0,1% от непогашенной суммы займа за каждый день просрочки. '
      'Ничего не возвращено. Рассчитай неустойку за период с 1 по 30 октября 2026 года включительно '
      'и включи в претензию основной долг и неустойку. Другие проценты и расходы не заявляю.')


@pytest.fixture
def offline(monkeypatch):
    monkeypatch.setattr('app.services.document_workflow.get_gigachat_client',AsyncMock(side_effect=RuntimeError('offline')))


@pytest.mark.asyncio
async def test_loan_first_message_has_facts_and_correct_calculation(offline):
    state,answer,_=await advance_interview(new_state(LOAN),LOAN)
    for key in ('sender','recipient','agreement','transfer','due_date','amount','payments','requests','signature'):
        assert state['fields'].get(key,{}).get('status')=='filled',(key,state)
    assert state['fields']['sender']['value']=='Анна Сергеевна Миронова'
    assert state['fields']['recipient']['value']=='Иванов Петр Андреевич'
    assert state['fields']['due_date']['value']=='2026-09-30'
    assert 'беспроцентный' in state['fields']['agreement']['value']
    plan=state['calculation_plan']
    assert plan['status']=='calculated',plan
    assert {rule['id'] for rule in plan['rules']}=={'contract_penalty','arithmetic_components'}
    assert state['calculation_facts']['contract_penalty']['days']==30
    assert '1 500' in state['fields']['requests']['value'],state['fields']['requests']
    assert '51 500' in state['fields']['requests']['value']
    assert 'с 01.10.2026 по 30.10.2026 включительно' in state['fields']['requests']['value']
    state,_,_=await advance_interview(state,'Екатеринбург, Мира 66, 77')
    assert state['calculation_facts']['contract_penalty']['days']==30


@pytest.mark.parametrize('text',['ты уже спрашивал','посмотри выше','а сам подумай'])
def test_control_replies_cannot_be_names(text):
    from app.services.document_dialogue import conversational_value
    assert conversational_value(text)


def consumer():
    state=new_state('Претензия за некачественный холодильник')
    state.update(scenario='pretense_consumer_defective_goods',phase='collecting',last_questions=['sender_address'])
    state['text_package']=load_text_package(SCENARIOS[state['scenario']])
    return state


@pytest.mark.asyncio
async def test_two_addresses_corrected_together_and_retained(offline):
    state=consumer()
    state['fields']['sender_address']={'status':'filled','value':'Екатеринбург, ул. Примерная, д. 20'}
    text='ой это у продовца: Екатеринбург, ул. Примерная, д. 20, а это у потребитель: Екатеринбург, Тестовая, 15, 8'
    state,_,_=await advance_interview(state,text)
    state=sanitize_interview(state)
    assert state['fields']['sender_address']['value']=='г. Екатеринбург, ул. Тестовая, д. 15, кв. 8'
    assert state['fields']['recipient_address']['value']=='Екатеринбург, ул. Примерная, д. 20'
    assert state['fields']['sender_address']['status']=='filled'


@pytest.mark.asyncio
async def test_card_question_saves_method_and_never_requests_expiry(offline):
    state=consumer();state['last_questions']=['payment']
    state,answer,_=await advance_interview(state,'перевод на карту, а номер карты надо?')
    assert state['fields']['payment']['status']=='filled'
    assert 'не нужны' in answer
    assert 'payment' not in [f.key for f in pending_fields(state)]


@pytest.mark.asyncio
async def test_today_uses_current_turn_date(offline,monkeypatch):
    state=consumer();state['last_questions']=['date']
    monkeypatch.setattr('app.services.document_explicit_facts.document_today',lambda s:'2026-11-03')
    state,_,_=await advance_interview(state,'сегодня')
    assert state['fields']['date']['value']=='2026-11-03'


@pytest.mark.asyncio
async def test_today_is_bound_to_the_previous_date_question_when_cursor_is_stale(offline,monkeypatch):
    state=consumer();state['last_questions']=['recipient_address']
    state['conversation']=[
        {'role':'assistant','content':'Какую дату документа указываем?'},
    ]
    monkeypatch.setattr('app.services.document_explicit_facts.document_today',lambda s:'2026-11-20')
    state,_,_=await advance_interview(state,'сегодня')
    assert state['fields']['date']['value']=='2026-11-20'


@pytest.mark.asyncio
async def test_no_previous_contact_is_reused(offline):
    state=consumer();state['last_questions']=['facts']
    state,_,_=await advance_interview(state,'я ни к кому не обращалась, сейчас только пишу притензию')
    assert state['fields']['seller_response']['status']=='filled'


def test_make_model_question_is_specific():
    from app.services.document_consumer_facts import prepare_consumer_facts
    state=consumer();state['fields']['purchase']={'status':'filled','value':'Купила холодильник за 48900 рублей.'}
    prepare_consumer_facts(state)
    field=state['fields']['goods_category']
    assert field['status']=='incomplete'
    assert 'марка и модель' in field['error']


def test_personal_signer_is_reused_but_representative_is_not_guessed():
    from app.services.document_explicit_facts import reuse_personal_signer
    state=consumer();state['fields']['sender']={'status':'filled','value':'Анна Сергеевна Миронова'}
    reuse_personal_signer(state)
    assert state['fields']['signature']['value']=='Анна Сергеевна Миронова'
    other=consumer();other['request']+=' Документ подпишет представитель по доверенности.'
    other['fields']['sender']=state['fields']['sender']
    reuse_personal_signer(other)
    assert 'signature' not in other['fields']


@pytest.mark.asyncio
async def test_exact_loan_exports_calculation_and_downloads(client,db_session,tmp_path,monkeypatch,offline):
    from io import BytesIO
    from docx import Document
    from app.models.chat import ChatSession
    monkeypatch.setattr('app.core.config.settings.DOCUMENTS_STORAGE_DIR',str(tmp_path))
    monkeypatch.setattr('app.services.gigachat_client.get_gigachat_client',AsyncMock(side_effect=RuntimeError('offline')))
    state,_,_=await advance_interview(new_state(LOAN),LOAN)
    # Only absent details; none of the initial facts should be re-entered.
    for key,value in {'sender_address':'Екатеринбург, Мира 66, 77',
                      'recipient_address':'Екатеринбург, Мира 66, 80',
                      'date':'3.11.2026','payment':'на карту'}.items():
        state['last_questions']=[key]
        state,_,_=await advance_interview(state,value)
    state,_,_=await advance_interview(state,'пришли файл')
    assert state['phase']=='ready'
    chat=ChatSession(user_id=1,title='loan regression',document_workflow=state)
    db_session.add(chat);await db_session.commit()
    response=await client.post(f'/documents/interviews/{chat.id}/export')
    assert response.status_code==201,response.text
    download=await client.get('/documents/'+response.json()['document_id']+'/download')
    assert download.status_code==200
    doc=Document(BytesIO(download.content))
    text='\n'.join(p.text for p in doc.paragraphs)+'\n'+'\n'.join(c.text for t in doc.tables for r in t.rows for c in r.cells)
    for fragment in ('1 500','51 500','Иванов Петр Андреевич','Анна Сергеевна Миронова','№ 7'):
        assert fragment in text,(fragment,text)
    assert '[расчёт' not in text.lower()


@pytest.mark.asyncio
async def test_payment_credentials_are_removed_from_new_answers(offline):
    state=consumer();state['last_questions']=['payment']
    state,_,_=await advance_interview(state,'на карту, срок действия до: 09.28, CVV: 000')
    assert state['fields']['payment']['value']=='Банковским переводом; реквизиты будут сообщены отдельно.'


def test_saved_corrupt_loan_recovers_source_and_signer():
    from complete_form_cases import make_state
    state=make_state('pretense_debt_loan');state['request']=LOAN
    for key,value in {'sender':'Анна Сергеевна Миронова','recipient':'Ты Уже Спрашивал',
                      'signature':'А Сам Подумай','agreement':'на личные нужды наверное',
                      'response_term':'посмотри выше','transfer':'на карту',
                      'facts':'на личные нужды наверное','attachments':'на личные нужды наверное',
                      'payments':'на карту','amount':'50000.00'}.items():
        state['fields'][key]={'status':'filled','value':value}
    state=sanitize_interview(state)
    assert state['fields']['recipient']['value']=='Иванов Петр Андреевич'
    assert state['fields']['signature']['value']=='Анна Сергеевна Миронова'
    assert state['fields']['response_term']['status']!='filled'
    assert state['fields']['attachments']['status']!='filled'
    assert 'не поступали' in state['fields']['payments']['value']
    assert '№ 7' in state['fields']['agreement']['value']
    assert state['calculation_facts']['contract_penalty']['days']==30


@pytest.mark.asyncio
async def test_old_ready_consumer_can_request_draft_without_unknown_model(offline):
    from complete_form_cases import make_state
    state=make_state('pretense_consumer_defective_goods')
    state['fields']['purchase']={'status':'filled','value':'Купила холодильник за 48900 рублей.'}
    state['fields']['goods_category']={'status':'filled','value':'бытовая техника','origin':'product_vocabulary'}
    state,answer,_=await advance_interview(state,'пришли файл')
    assert state['phase']=='ready',answer
    assert state['fields']['goods_category']['status']=='unknown'


@pytest.mark.asyncio
@pytest.mark.parametrize('text',['ты уже спрашивал','посмотри выше','а сам подумай'])
async def test_control_turn_does_not_fill_party_name(text,offline):
    state=consumer();state['last_questions']=['recipient']
    state,_,_=await advance_interview(state,text)
    assert state['fields'].get('recipient',{}).get('status')!='filled'


def test_address_roles_follow_sale_contract_parties():
    from complete_form_cases import make_state
    from app.services.document_addresses import collect_role_addresses
    state=make_state('contract_sale_nonresidential')
    collect_role_addresses(state,'Продавец: Екатеринбург, Мира 66, 77; Покупатель: Екатеринбург, Мира 66, 80')
    assert state['fields']['sender_address']['value'].endswith('кв. 77')
    assert state['fields']['recipient_address']['value'].endswith('кв. 80')
