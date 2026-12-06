"""Regression cases found in ten live, varied-length document interviews."""
from pathlib import Path
import importlib.util
import pytest

from app.services.document_workflow import new_state, apply_updates, FieldUpdate
from app.services.document_dialogue import asks_for_help, leaves_blank
from app.services.document_contract_facts import contract_fragments, contract_candidate
from app.services.document_addresses import collect_role_addresses
from app.services.document_formula_intake import synchronize_formula_plan
from app.services.document_explicit_facts import collect_explicit_facts
from app.services.document_form_composition import _validate_slot
from app.services.document_drafting import canonical_editorial

spec=importlib.util.spec_from_file_location('qa_cases',Path(__file__).parent/'two-hour-qa'/'cases.py')
cases=importlib.util.module_from_spec(spec);spec.loader.exec_module(cases)

@pytest.mark.parametrize('text',['укажу сама потом','внесём вручную','реквизиты заполню позже','сам впишу потом'])
def test_manual_requisites_remain_a_control(text):
    assert leaves_blank(text)
    assert not leaves_blank('Тексты внесу сам до 12 ноября.')

def test_prohibition_is_an_agreed_term_not_a_question():
    source='Публиковать фотографии в портфолио без отдельного письменного согласия заказчика нельзя.'
    assert not asks_for_help(source)
    assert asks_for_help('А нельзя публиковать фотографии?')
    assert 'согласия Заказчика' in contract_candidate('additional_terms',source)

def test_long_other_facts_cannot_become_the_current_party_name():
    state=new_state('Договор подряда');state['scenario']='contract_work'
    state=apply_updates(state,[FieldUpdate(key='sender',value=cases.WEBSITE,status='filled',evidence=cases.WEBSITE)],cases.WEBSITE)
    assert state['fields']['sender']['status']=='incomplete'

def test_termination_preserves_condition_and_does_not_pollute_payment():
    fields=contract_fragments(cases.CONTRACT_END)
    assert 'payment' not in fields
    assert 'quality' in fields and 'liability' in fields
    text=contract_candidate('termination',fields['termination'])
    assert 'Если продолжить работу невозможно' in text
    assert 'принятую часть' in text and 'неотработанную' in text
    assert 'десяти календарных дней' in text
    assert _validate_slot('termination',text,fields['termination'],'sentence')
    assert not _validate_slot('termination',text.replace('неотработанную','неизрасходованную'),fields['termination'],'sentence')

def test_contract_acceptance_does_not_become_past_complaints():
    source='Заказчик проверяет фотографии в течение трёх рабочих дней после получения и сообщает замечания письменно.'
    assert contract_candidate('acceptance',source)==source
    assert not _validate_slot('quality','Исполнитель обязана исправить дефекты.','Исполнитель обязан исправить дефекты.','sentence')

def test_two_labelled_party_addresses_with_names_are_kept_separate():
    s=new_state(cases.PARTIAL);s['scenario']='pretense_debt_services'
    message=cases.CASES[2]['answers']['sender_address']
    assert collect_role_addresses(s,message)=={'sender_address','recipient_address'}
    assert s['fields']['sender_address']['value'].startswith('Екатеринбург, ул. Учебная')
    assert 'Деловая' in s['fields']['recipient_address']['value']
    from app.services.document_dialogue import normalize_address
    assert normalize_address('Адрес исполнителя Анны Викторовны Морозовой: Екатеринбург, ул. Учебная, д. 3, кв. 8').startswith('Екатеринбург')

def test_editor_does_not_invent_prior_claims_or_reverse_handover():
    assert not _validate_slot('additional_claims','Ранее заявлялось требование о возврате платежа. Других требований нет.','Других требований нет.','sentence')
    assert not _validate_slot('return_facts','Квартира передана нанимателю.','Квартиру передала.','sentence')

def test_partial_payment_calculates_two_periods_and_remaining_principal():
    s=new_state(cases.PARTIAL);s['scenario']='pretense_debt_services'
    s['fields']['amount']={'status':'filled','value':'70000.00'}
    p=synchronize_formula_plan(s,cases.PARTIAL,None,force=True)
    assert p['status']=='calculated'
    assert s['fields']['amount']['value']=='50000.00'
    assert [x['value'] for x in p['items'] if x['kind']=='penalty']==['1750.00']
    formula=next(x['formula'] for x in p['rules'] if x['id']=='contract_penalty')
    assert '10 дн. = 700 рублей' in formula and '21 дн. = 1 050 рублей' in formula
    assert 'Итого: 1 750 рублей' in formula
    # A later ordinary address reply cannot erase the balance or event history.
    p=synchronize_formula_plan(s,'Екатеринбург, ул. Лесная, д. 1','sender_address',force=True)
    assert [x['value'] for x in p['items'] if x['kind']=='penalty']==['1750.00']

def test_partial_payment_day_policy_is_never_guessed():
    source=cases.PARTIAL.replace('Частичная оплата уменьшает базу для начисления неустойки со дня поступления денег, включая этот день.','')
    s=new_state(source);s['scenario']='pretense_debt_services'
    p=synchronize_formula_plan(s,source,None,force=True)
    rule=next(x for x in p['rules'] if x['id']=='contract_penalty')
    assert rule['status']=='needs_input' and rule['missing']==['payment_day_policy']

def test_rich_loan_keeps_name_date_contact_and_clean_response_term():
    s=new_state(cases.LOAN);s['scenario']='pretense_debt_loan';collect_explicit_facts(s,cases.LOAN)
    assert s['fields']['recipient']['value']=='Никитин Андрей Павлович'
    assert '1 сентября 2026' in s['fields']['transfer']['value']
    assert '№ 8' in s['fields']['agreement']['value']
    assert 'olga@example.com' in s['fields']['contacts']['value']
    assert s['fields']['response_term']['value']=='до 20 ноября 2026 года'

def test_complete_simple_prose_never_becomes_an_editor_gap():
    assert canonical_editorial('deposit_payment','30 000 рублей перечислила 1 апреля 2026 года','pretense_rent_deposit').startswith('Обеспечительный платёж')
    assert canonical_editorial('additional_terms','Курение в квартире запрещено.','contract_housing')
    assert _validate_slot('additional_terms','Курение в квартире запрещено.','Курение в квартире запрещено.','phrase')

def test_party_name_and_unqualified_address_are_two_fields():
    from app.services.document_form_intake import collect_form_turn
    from app.services.document_template_library import load_text_package
    from app.services.document_scenarios import SCENARIOS
    from app.services.document_export_contract import clean_requisite
    s=new_state('Нужен договор с фотографом.');s['scenario']='contract_services'
    s['text_package']=load_text_package(SCENARIOS[s['scenario']])
    message=cases.CASES[1]['answers']['sender']
    collect_form_turn(s,message,'sender')
    assert s['fields']['sender']['value']=='Дмитрий Алексеевич Волков'
    assert 'Мира' in s['fields']['sender_address']['value']
    assert clean_requisite('sender','Дмитрий Алексеевич Волков. Адрес: Екатеринбург, ул. Мира, д. 9.')=='Дмитрий Алексеевич Волков'

def test_materials_answer_keeps_both_parties_equipment_and_program():
    source=cases.CASES[1]['answers']['materials']
    value=contract_fragments(source)['materials']
    assert 'своё оборудование' in value and 'программу праздника' in value

def test_attachment_list_ends_before_next_explicit_requisite_label():
    from app.services.document_form_intake import collect_form_turn
    from app.services.document_template_library import load_text_package
    from app.services.document_scenarios import SCENARIOS
    s=new_state(cases.APPEAL);s['scenario']='appeal_civil'
    s['text_package']=load_text_package(SCENARIOS[s['scenario']])
    collect_form_turn(s,cases.APPEAL,None)
    assert 'Дополнительные реквизиты' not in s['fields']['attachments']['value']

def test_editor_preserves_first_person_even_without_pronoun():
    from app.services.document_drafting import validate_edit
    assert not validate_edit('Автор жалобы первоначально заняла 100 000 рублей.','Первоначально занимала 100 000 рублей.')

def test_editor_keeps_rental_roles_and_payment_method():
    source='возвращается в течение пяти календарных дней после передачи квартиры и ключей'
    assert canonical_editorial('deposit_terms',source,'pretense_rent_deposit')=='Обеспечительный платёж возвращается в течение пяти календарных дней после передачи квартиры и ключей.'
    assert not _validate_slot('deposit_terms','Возврат в течение пяти календарных дней после передачи квартиры и ключей арендатору.',source,'sentence')
    repair=cases.CASES[9]['answers']['repairs']
    result=canonical_editorial('repairs',repair,'contract_housing')
    assert 'Наймодатель устраняет неисправности' in result
    assert not _validate_slot('repairs','Наниматель осуществляет замену расходных материалов и устранение неисправностей оборудования, возникших не по его вине, за счёт наймодателя.',repair,'sentence')
    assert canonical_editorial('payment_details','Банковским переводом; реквизиты сообщу отдельно.','pretense_debt_services')=='Банковским переводом; реквизиты будут сообщены отдельно.'

def test_party_role_prefix_does_not_trigger_a_second_signer_question():
    from app.services.document_scenarios import SCENARIOS
    from app.services.document_workflow import normalize_field
    from app.services.document_explicit_facts import reuse_personal_signer
    s=new_state('Нужен договор с фотографом.');s['scenario']='contract_services'
    spec=next(f for f in SCENARIOS['contract_services'].fields if f.key=='sender')
    name,error=normalize_field(spec,'Заказчик — Дмитрий Алексеевич Волков.')
    assert error is None and name=='Дмитрий Алексеевич Волков'
    s['fields']['sender']={'status':'filled','value':name}
    reuse_personal_signer(s)
    assert s['fields']['signature']['value']==name

def test_cyrillic_model_is_known_and_defect_is_not_proof():
    from app.services.document_consumer_facts import prepare_consumer_facts
    from app.services.document_field_safety import field_value_problem
    s=new_state('Холодильник сломался.');s['scenario']='pretense_consumer_defective_goods'
    s['fields']['purchase']={'status':'filled','value':'10 октября 2026 года купила холодильник ATLANT ХМ 4208-000 за 48 900 рублей.'}
    prepare_consumer_facts(s)
    assert s['fields']['goods_category']['value']=='холодильник ATLANT ХМ 4208-000'
    assert s['fields']['goods_category']['status']=='filled'
    assert field_value_problem('defect_evidence','20 октября холодильник перестал охлаждать.')=='evidence_is_defect'
    assert field_value_problem('defect_evidence','Есть видео: холодильник не охлаждает.') is None


def test_later_purchase_detail_replaces_incomplete_product_category():
    from app.services.document_consumer_facts import prepare_consumer_facts
    s=new_state('Купила холодильник, а он сломался.');s['scenario']='pretense_consumer_defective_goods'
    s['fields']['purchase']={'status':'filled','value':'Купила холодильник, а он сломался.'}
    prepare_consumer_facts(s)
    assert s['fields']['goods_category']['status']=='incomplete'
    s['fields']['purchase']={'status':'filled','value':'10 октября 2026 года купила холодильник ATLANT ХМ 4208-000 за 48 900 рублей.'}
    prepare_consumer_facts(s)
    assert s['fields']['goods_category']['status']=='filled'
    assert s['fields']['goods_category']['value']=='холодильник ATLANT ХМ 4208-000'


def test_party_name_with_role_address_still_reuses_personal_signer():
    from app.services.document_scenarios import SCENARIOS
    from app.services.document_workflow import normalize_field
    from app.services.document_explicit_facts import reuse_personal_signer
    s=new_state('Нужен договор с фотографом.');s['scenario']='contract_services'
    spec=next(f for f in SCENARIOS['contract_services'].fields if f.key=='recipient')
    name,error=normalize_field(spec,cases.CASES[1]['answers']['recipient'])
    assert error is None and name=='Анна Олеговна Лебедева'
    s['fields']['recipient']={'status':'filled','value':name}
    reuse_personal_signer(s)
    assert s['fields']['counterparty_signature']['value']==name


def test_housing_term_is_collected_from_short_opening():
    s=new_state('Хочу сдать квартиру на 11 месяцев. Составь договор найма.');s['scenario']='contract_housing'
    collect_explicit_facts(s,s['request'])
    assert s['fields']['term']['value']=='11 месяцев'


@pytest.mark.parametrize('text',['Купила холодильник, а он сломался. Хочу вернуть деньги.','Подписываю лично','Хочу сдать квартиру на 11 месяцев.'])
def test_short_request_cannot_be_a_party_identity(text):
    from app.services.document_field_safety import field_value_problem
    assert field_value_problem('sender',text)=='identity_is_description'


def test_motion_personal_signer_keeps_name_without_process_role():
    from app.services.document_explicit_facts import reuse_personal_signer
    s=new_state('Нужно приобщить выписку');s['scenario']='motion_attach'
    collect_explicit_facts(s,cases.CASES[8]['answers']['sender'],'sender')
    reuse_personal_signer(s)
    assert s['fields']['signature']['value']=='Павел Андреевич Кузнецов'


def test_purchase_editor_preserves_known_model_seller_price_and_date():
    source='10 октября 2026 года купила холодильник ATLANT ХМ 4208-000 за 48 900 рублей в ООО «ТехноДом».'
    result=canonical_editorial('purchase',source,'pretense_consumer_defective_goods')
    assert result=='10 октября 2026 года приобрела холодильник ATLANT ХМ 4208-000 стоимостью 48 900 рублей в ООО «ТехноДом».'
    assert _validate_slot('purchase',result,source,'sentence')


def test_housing_deposit_has_no_editor_commentary():
    source=cases.CASES[9]['answers']['deposit_terms']
    result=canonical_editorial('deposit_terms',source,'contract_housing')
    assert '32 000' in result and 'пяти календарных дней' in result
    assert _validate_slot('deposit_terms',result,source,'sentence')
    assert not _validate_slot('deposit_terms','Относится к условиям внесения платежа: '+result,source,'sentence')

def test_motion_keeps_role_case_number_and_opponent_from_long_answer():
    s=new_state('Нужно приобщить выписку');s['scenario']='motion_attach'
    collect_explicit_facts(s,cases.CASES[8]['answers']['sender'],'sender')
    assert s['fields']['sender']['value'].endswith(', ответчик')
    assert s['fields']['recipient']['value']=='ООО «Север», истец'
    assert s['fields']['case_number']['value']=='2-987/2026'
    assert 'Ленинский районный суд' in s['fields']['court']['value']
