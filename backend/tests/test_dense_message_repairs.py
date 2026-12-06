from copy import deepcopy
from io import BytesIO
import asyncio
from app.services.document_catalog import unsupported_catalog_subject
from app.services.document_consumer_facts import (
    collect_consumer_facts,
    consumer_status_fragment,
    payment_method_fragment,
)
from app.services.document_catalog import infer_catalog_scenario
from app.services.document_drafting import canonical_editorial, presentation_fields, prepare_document_draft, source_bound_draft
from app.services.document_dialogue import leaves_blank, requests_manual_entry
from app.services.document_explicit_facts import reuse_personal_signer
from app.services.document_explicit_facts import collect_explicit_facts
from app.services.document_addresses import collect_role_addresses
from app.services.document_form_intake import collect_form_turn
from app.services.document_form_composition import (
    _compose_consumer_evidence,
    form_presentation_fields,
    _service_performance_sentence,
    _service_violation_sentence,
    _validate_slot,
    local_candidate,
)
from app.services.document_formula_registry import detect_requested_rules
from app.services.document_narrative import _apply_answers
from app.services.document_scenarios import SCENARIOS
from app.services.document_template_library import (
    format_template_fields,
    load_text_package,
    render_text_package,
)
from app.services.document_docx_template import fill_docx_template
from app.services.document_workflow import new_state


def _filled(value, *, evidence=None):
    return {
        'status': 'filled',
        'value': value,
        'original': evidence or value,
        'evidence': evidence or value,
    }


def test_same_dense_turn_appends_compatible_text_events_instead_of_conflict():
    source = '22.10.2026 направлена претензия. 25.10.2026 товар передан в сервисный центр.'
    state = new_state('Нужна претензия продавцу о неисправном товаре.')
    state.update(scenario='pretense_consumer_defective_goods', fields={})
    specs = {field.key: field for field in SCENARIOS[state['scenario']].fields}
    rows = [{'role': 'user', 'content': source, 'id': 'u1'}]

    result = _apply_answers(
        state,
        specs,
        'seller_response',
        [source],
        rows,
        [
            {'key': 'seller_response', 'quote': '22.10.2026 направлена претензия', 'evidence': '22.10.2026 направлена претензия'},
            {'key': 'seller_response', 'quote': '25.10.2026 товар передан в сервисный центр', 'evidence': '25.10.2026 товар передан в сервисный центр'},
        ],
        'seller_response',
    )

    field = result['fields']['seller_response']
    assert field['status'] == 'filled'
    assert '22.10.2026' in field['value'] and '25.10.2026' in field['value']
    assert 'narrative_conflicts' not in result or 'seller_response' not in result['narrative_conflicts']


def test_consumer_contact_chronology_is_captured_from_one_long_message():
    state = new_state('Составь претензию продавцу о возврате денег за неисправный ноутбук.')
    state.update(scenario='pretense_consumer_defective_goods', text_package=load_text_package(SCENARIOS['pretense_consumer_defective_goods']))

    def put(key, value, evidence):
        state['fields'][key] = _filled(value, evidence=evidence)

    text = (
        '14.10.2026 куплен ноутбук Lenovo IdeaPad 5. '
        '22.10.2026 продавцу направлена претензия через личный кабинет. '
        '25.10.2026 товар передан в сервисный центр. '
        '02.11.2026 продавец сообщил, что ремонт возможен, но срок не назвал.'
    )
    collect_consumer_facts(state, text, put)
    response = state['fields']['seller_response']['value']
    assert '22.10.2026' in response
    assert '25.10.2026' in response
    assert '02.11.2026' in response


def test_consumer_request_does_not_repeat_payment_method():
    state = new_state('Нужна претензия продавцу о возврате денег за товар.')
    state.update(
        scenario='pretense_consumer_defective_goods',
        text_package=load_text_package(SCENARIOS['pretense_consumer_defective_goods']),
        fields={
            'payment': _filled('тем же способом оплаты'),
            'requests': _filled('Прошу вернуть 89 990 рублей тем же способом оплаты.'),
        },
    )
    presented = deepcopy(state['fields'])
    _compose_consumer_evidence(state, presented)
    assert presented['requests']['value'] == 'Прошу вернуть 89 990 рублей.'


def test_generic_prepaid_seller_request_routes_to_late_delivery_form():
    assert infer_catalog_scenario(
        'pretense',
        'Составь претензию продавцу о возврате предоплаты и взыскании неустойки.',
    ) == 'pretense_consumer_late_delivery'


def test_contract_clause_written_as_point_of_agreement_selects_contract_penalty():
    assert detect_requested_rules(
        'pretense_debt_services',
        'Пунктом 7.3 договора предусмотрена неустойка 0,1% от суммы задолженности за каждый день просрочки.',
    ) == {'contract_penalty'}


def test_confirmed_service_penalty_fills_request_and_total():
    scenario = 'pretense_debt_services'
    state = new_state('Составь претензию заказчику о взыскании задолженности и договорной неустойки.')
    state.update(
        scenario=scenario,
        text_package=load_text_package(SCENARIOS[scenario]),
        fields={field.key: {'status': 'unknown', 'value': None} for field in SCENARIOS[scenario].fields},
        calculation_plan={
            'status': 'calculated',
            'recovery_total': '127500.00',
            'items': [
                {'kind': 'principal', 'value': '125000.00', 'label': 'Основная сумма требования'},
                {'kind': 'penalty', 'value': '2500.00', 'label': 'Договорная неустойка'},
            ],
        },
    )
    state['fields']['amount'] = _filled('125000')
    state['user_turns'] = ['Требую взыскать 125 000 рублей основного долга и договорную неустойку.']
    state['fields']['requests'] = {'status': 'unknown', 'value': None}

    presented = form_presentation_fields(state)

    assert presented['requests']['value'] == (
        'Требую взыскать основной долг по оплате оказанных услуг в размере 125 000 рублей '
        'и договорную неустойку в размере 2 500 рублей. '
        'Общая сумма требований составляет 127 500 рублей.'
    )


def test_service_performance_converts_accusative_source_to_nominative_fragment():
    value = _service_performance_sentence(
        'Исполнитель выполнил разработку сайта. акт подписан 08.10.2026',
        '',
        'ООО «СтройКонтур»',
    )
    assert value == 'Выполнена разработка сайта.'


def test_late_delivery_drops_duplicate_breach_restatement_and_label_echo():
    scenario = 'pretense_consumer_late_delivery'
    state = new_state('Составь претензию продавцу о возврате предоплаты и взыскании неустойки.')
    state.update(scenario=scenario, text_package=load_text_package(SCENARIOS[scenario]))
    state['fields'] = {field.key: {'status': 'unknown', 'value': None} for field in SCENARIOS[scenario].fields}
    state['fields']['delivery_status'] = _filled('Обстоятельства нарушения: По состоянию на 19.09.2026 товар не доставлен.')
    state['fields']['facts'] = _filled('Обстоятельства нарушения: срок доставки не соблюдён.')

    presented = form_presentation_fields(state)

    assert presented['delivery_status']['value'] == 'По состоянию на 19.09.2026 товар не доставлен.'
    assert presented['facts']['status'] == 'not_applicable'


def test_dense_party_identity_and_purpose_are_rendered_once_in_their_own_slots():
    scenario = 'pretense_consumer_defective_goods'
    state = new_state('Составь претензию продавцу о возврате денег за неисправный планшет.')
    state.update(scenario=scenario, phase='ready', text_package=load_text_package(SCENARIOS[scenario]))
    state['fields'] = {field.key: {'status': 'unknown', 'value': None} for field in SCENARIOS[scenario].fields}
    consumer = 'Жукова Мария Алексеевна'
    address = 'г. Ростов-на-Дону, ул. Пушкинская, д. 17, кв. 6'
    state['fields'].update({
        'sender': _filled(f'Потребитель — {consumer}, адрес: {address}'),
        'sender_address': _filled(address),
        'recipient': _filled('ООО «МедиаПланшет»'),
        'recipient_address': _filled('г. Ростов-на-Дону, ул. Большая Садовая, д. 42'),
        'purchase': _filled('03.10.2026 куплен планшет Xiaomi Pad 6, серийный номер XP-7712, цена — 42 990 рублей.'),
        'amount': _filled('42990'),
        'consumer_status': _filled(f'Потребитель — {consumer}, адрес: {address}'),
        'facts': _filled(f'Потребитель: {consumer}, адрес: {address}.'),
        'requests': _filled('Прошу вернуть полную стоимость товара.'),
        'payment': _filled('Требую вернуть полную стоимость товара тем же способом оплаты.'),
        'date': _filled('2026-10-30'),
        'signature': _filled(consumer),
    })

    presented = form_presentation_fields(state)

    assert presented['sender']['value'] == consumer
    assert presented['consumer_status']['status'] == 'not_applicable'
    assert presented['facts']['status'] == 'not_applicable'
    assert presented['payment']['value'] == 'тем же способом оплаты'
    assert 'Потребитель' not in (presented['facts'].get('value') or '')
    formatted = format_template_fields(SCENARIOS[scenario], presented)
    body = render_text_package(state['text_package'], SCENARIOS[scenario], presented, formatted)
    assert 'Потребитель —' not in body
    assert 'для Не применимо' not in body
    assert body.count('Потребитель:') == 1


def test_consumer_status_and_payment_extract_only_their_fragments_from_dense_text():
    assert consumer_status_fragment(
        'Товар приобретался для личных, не предпринимательских нужд.'
    ) == 'личных, не предпринимательских нужд'
    assert consumer_status_fragment(
        'Потребитель — Жукова Мария Алексеевна, адрес: г. Ростов-на-Дону, ул. Пушкинская, д. 17, кв. 6.'
    ) is None
    assert payment_method_fragment(
        'Прошу вернуть 42 990 рублей тем же способом оплаты.'
    ) == 'тем же способом оплаты'
    assert payment_method_fragment('Оплата произведена банковской картой через сайт.') is None


def test_manual_entry_phrase_is_a_control_answer_and_not_a_follow_up_question():
    assert requests_manual_entry('не указывай')
    assert requests_manual_entry('не указывайте эти реквизиты')
    assert requests_manual_entry('Заполнить самому')
    assert requests_manual_entry('Заполнить самостоятельно')
    assert leaves_blank('не указывай')


def test_dense_service_message_keeps_tv_subject_and_normalizes_evidence():
    scenario = 'pretense_consumer_defective_service'
    state = new_state('Составь претензию исполнителю о возврате оплаты за некачественный ремонт и взыскании неустойки.')
    state.update(scenario=scenario, text_package=load_text_package(SCENARIOS[scenario]))
    state['fields'] = {field.key: {'status': 'unknown', 'value': None} for field in SCENARIOS[scenario].fields}
    source = (
        'Потребитель — Фёдорова Светлана Олеговна. Исполнитель — ООО «СервисПрофи», '
        'адрес: г. Екатеринбург, ул. Техническая, д. 19. '
        '02.11.2026 в сервис передан телевизор Samsung UE55, заказ-наряд № SP-442. '
        'Стоимость ремонта — 24 000 рублей, оплачена полностью. '
        'После ремонта 06.11.2026 телевизор снова перестал включаться. '
        'Исполнитель получил требование о возврате оплаты 12.11.2026. '
        'Требую вернуть 24 000 рублей и взыскать неустойку 3% цены услуги за каждый день просрочки. '
        'Приложу заказ-наряд, чек, фотографии и переписку.'
    )
    state['user_turns'] = [source]
    state['fields'].update({
        'purchase': _filled('02.11.2026 в сервис передан телевизор Samsung UE55, заказ-наряд № SP-442.'),
        'service_description': _filled('ремонт квартиры'),
        'defect_evidence': _filled('фотографии, переписку'),
        'payment': _filled('Стоимость ремонта — 24 000 рублей, оплачена полностью.'),
    })

    presented = form_presentation_fields(state)

    assert presented['service_description']['value'] == 'ремонт телевизора Samsung UE55'
    assert presented['defect_evidence']['value'] == 'Фотографии и переписка'
    assert presented['payment']['status'] == 'not_applicable'


def test_confirmed_consumer_calculation_is_written_in_full_operational_request():
    scenario = 'pretense_consumer_defective_service'
    state = new_state('Составь претензию исполнителю о возврате оплаты за некачественный ремонт и взыскании неустойки.')
    state.update(scenario=scenario, text_package=load_text_package(SCENARIOS[scenario]))
    state['fields'] = {field.key: {'status': 'unknown', 'value': None} for field in SCENARIOS[scenario].fields}
    state['fields'].update({
        'amount': _filled('24000'),
        'requests': _filled('Прошу вернуть 24 000 рублей и взыскать неустойку 3% цены услуги.'),
    })
    state['calculation_plan'] = {
        'status': 'calculated',
        'recovery_total': '29760.00',
        'items': [
            {'kind': 'principal', 'value': '24000.00'},
            {'kind': 'consumer_penalty', 'value': '5760.00'},
        ],
    }

    presented = form_presentation_fields(state)

    assert presented['requests']['value'] == (
        'Прошу вернуть 24 000 рублей и взыскать неустойку в размере 5 760 рублей. '
        'Общая сумма требований составляет 29 760 рублей.'
    )


def test_operative_request_is_not_presented_as_previous_contact():
    scenario = 'pretense_consumer_late_delivery'
    state = new_state('Составь претензию продавцу о возврате предоплаты и взыскании неустойки.')
    state.update(scenario=scenario, text_package=load_text_package(SCENARIOS[scenario]))
    state['fields'] = {field.key: {'status': 'unknown', 'value': None} for field in SCENARIOS[scenario].fields}
    state['fields'].update({
        'seller_response': _filled('Вернуть 60 000 рублей предоплаты и выплатить неустойку 0,5% за 14 дней.'),
        'pretrial': _filled('Вернуть 60 000 рублей предоплаты и выплатить неустойку 0,5% за 14 дней.'),
    })

    presented = form_presentation_fields(state)

    assert presented['seller_response']['status'] == 'not_applicable'
    assert presented['pretrial']['status'] == 'not_applicable'


def test_service_review_placeholders_are_not_exported_to_the_word_body():
    scenario = 'claim_debt_loan'
    state = new_state('Составь исковое заявление о взыскании долга по договору займа.')
    state.update(scenario=scenario, phase='ready', text_package=load_text_package(SCENARIOS[scenario]))
    state['fields'] = {field.key: {'status': 'unknown', 'value': None} for field in SCENARIOS[scenario].fields}
    state['fields']['sender'] = _filled('Романова Екатерина Андреевна')
    state['fields']['recipient'] = _filled('Гусев Николай Викторович')
    state['fields']['requests'] = _filled('Взыскать 220 000 рублей основного долга.')
    state['fields']['claim_price'] = _filled('220000')
    presented = form_presentation_fields(state)
    formatted = format_template_fields(SCENARIOS[scenario], presented)
    body = render_text_package(state['text_package'], SCENARIOS[scenario], presented, formatted)
    assert 'государственная пошлина' not in body.casefold()
    assert '[ДАННЫЕ ОТСУТСТВУЮТ: государственная пошлина' not in body.casefold()
    assert 'Цена иска: 220000' in body


def test_service_performance_keeps_full_handover_date():
    value = _service_performance_sentence(
        'Исполнитель разработал сайт и передал результат 28.08.2026',
        '',
        'ООО «ВекторПлюс»',
    )
    assert value == 'Исполнитель разработал сайт и передал результат 28.08.2026.'


def test_service_violation_keeps_pretrial_contact_chronology():
    value = _service_violation_sentence(
        'Оплата остатка не поступила. 10.09.2026 и 05.10.2026 направлялись требования по электронной почте, ответа нет.'
    )
    assert '10.09.2026' in value and '05.10.2026' in value
    assert 'электронной почте' in value
    assert 'ответа нет' in value


def test_contact_never_remains_in_payment_details_and_missing_slot_is_visible():
    scenario = 'pretense_debt_services'
    state = new_state('Составь претензию заказчику о взыскании задолженности.')
    state.update(scenario=scenario, text_package=load_text_package(SCENARIOS[scenario]))
    state['fields'] = {
        field.key: {'status': 'unknown', 'value': None}
        for field in SCENARIOS[scenario].fields
    }
    state['fields']['payment_details'] = _filled('Контакт: +7 901 111-20-30')

    presented = form_presentation_fields(state)

    assert presented['payment_details']['status'] == 'unknown'
    assert presented['payment_details']['value'] is None
    body = render_text_package(
        state['text_package'], SCENARIOS[scenario], presented,
        format_template_fields(SCENARIOS[scenario], presented),
    )
    assert '+7 901 111-20-30' not in body
    assert '[ДАННЫЕ ОТСУТСТВУЮТ: реквизиты для оплаты]' in body


def test_service_editorial_drops_duplicate_violation_labels_and_events():
    scenario = 'pretense_debt_services'
    state = new_state('Составь претензию заказчику о взыскании задолженности.')
    state.update(scenario=scenario, text_package=load_text_package(SCENARIOS[scenario]))
    state['fields'] = {
        field.key: {'status': 'unknown', 'value': None}
        for field in SCENARIOS[scenario].fields
    }
    state['fields']['facts'] = _filled(
        'Оплата не поступила. Обстоятельства нарушения: Оплата остатка не поступила.'
    )
    state['draft_fields'] = {
        'facts': 'Оплата не поступила. Обстоятельства нарушения: Оплата остатка не поступила.'
    }

    presented = form_presentation_fields(state)
    value = presented['facts']['value']

    assert value == 'Оплата оказанных услуг не поступила.'
    assert value.count('Обстоятельства нарушения') == 0


def test_manual_payment_slot_is_visible_as_placeholder_in_text_export():
    scenario = 'pretense_consumer_late_delivery'
    state = new_state('Составь претензию продавцу о возврате предоплаты.')
    state.update(scenario=scenario, text_package=load_text_package(SCENARIOS[scenario]))
    state['fields'] = {
        field.key: {'status': 'unknown', 'value': None}
        for field in SCENARIOS[scenario].fields
    }
    state['fields']['payment'] = {
        'status': 'unknown', 'value': None,
        'origin': 'manual_question_limit', 'evidence': 'Заполнить самостоятельно',
    }

    body = render_text_package(
        state['text_package'], SCENARIOS[scenario], state['fields'],
        format_template_fields(SCENARIOS[scenario], state['fields']),
    )

    assert 'Способ возврата денежных средств' in body
    assert '[ДАННЫЕ ОТСУТСТВУЮТ: способ исполнения денежного требования]' in body


def test_docx_keeps_deferred_payment_placeholder_and_lowercase_continuation():
    scenario = 'pretense_debt_services'
    state = new_state('Составь претензию заказчику о взыскании задолженности.')
    state.update(scenario=scenario, text_package=load_text_package(SCENARIOS[scenario]))
    state['fields'] = {
        field.key: {'status': 'unknown', 'value': None}
        for field in SCENARIOS[scenario].fields
    }
    state['fields'].update({
        'agreement': _filled('Договор оказания услуг № 18/26 от 05.08.2026'),
        'response_term': _filled('до 15.11.2026'),
        'payment_details': {
            'status': 'unknown', 'value': None,
            'origin': 'manual_question_limit', 'evidence': 'Заполнить самостоятельно',
        },
    })

    payload = fill_docx_template(
        state['text_package'], SCENARIOS[scenario], state['fields']
    )
    from docx import Document
    document = Document(BytesIO(payload))
    text = '\n'.join(paragraph.text for paragraph in document.paragraphs)

    assert 'Основание обязательства: договор оказания услуг' in text
    assert 'Реквизиты или согласованный способ оплаты' in text
    assert '[ДАННЫЕ ОТСУТСТВУЮТ: реквизиты для оплаты]' in text


def test_slot_case_follows_template_sentence_position():
    loan = 'pretense_debt_loan'
    loan_state = new_state('Составь претензию о возврате займа.')
    loan_state.update(scenario=loan, text_package=load_text_package(SCENARIOS[loan]))
    loan_state['fields'] = {
        field.key: {'status': 'unknown', 'value': None}
        for field in SCENARIOS[loan].fields
    }
    loan_state['fields']['agreement'] = _filled('договор займа № З-04/26.')
    loan_body = render_text_package(
        loan_state['text_package'], SCENARIOS[loan], loan_state['fields'],
        format_template_fields(SCENARIOS[loan], loan_state['fields']),
    )
    assert '\n\nДоговор займа № З-04/26.' in loan_body
    assert '\n\nдоговор займа № З-04/26.' not in loan_body

    services = 'pretense_debt_services'
    service_state = new_state('Составь претензию об оплате услуг.')
    service_state.update(scenario=services, text_package=load_text_package(SCENARIOS[services]))
    service_state['fields'] = {
        field.key: {'status': 'unknown', 'value': None}
        for field in SCENARIOS[services].fields
    }
    service_state['fields']['agreement'] = _filled('Договор оказания услуг № 18/26.')
    service_body = render_text_package(
        service_state['text_package'], SCENARIOS[services], service_state['fields'],
        format_template_fields(SCENARIOS[services], service_state['fields']),
    )
    assert 'Основание обязательства: договор оказания услуг № 18/26.' in service_body


def test_text_export_drops_exact_repeated_facts_across_rent_deposit_slots():
    scenario = 'pretense_rent_deposit'
    state = new_state('Составь требование о возврате обеспечительного платежа.')
    state.update(scenario=scenario, text_package=load_text_package(SCENARIOS[scenario]))
    state['fields'] = {
        field.key: {'status': 'unknown', 'value': None}
        for field in SCENARIOS[scenario].fields
    }
    repeated = 'Обеспечительный платёж в размере 42 000 рублей был внесён при заселении.'
    state['fields'].update({
        'deposit_payment': _filled(repeated),
        'return_facts': _filled(repeated + ' Квартира освобождена 31.08.2026.'),
        'payment_details': _filled(repeated),
        'amount': _filled('42000.00'),
    })
    body = render_text_package(
        state['text_package'], SCENARIOS[scenario], state['fields'],
        format_template_fields(SCENARIOS[scenario], state['fields']),
    )
    assert body.count(repeated) == 1


def test_docx_export_drops_cross_slot_repeats_and_title_echo():
    scenario = 'pretense_rent_deposit'
    state = new_state('Составь требование о возврате обеспечительного платежа.')
    state.update(scenario=scenario, text_package=load_text_package(SCENARIOS[scenario]))
    state['fields'] = {
        field.key: {'status': 'unknown', 'value': None}
        for field in SCENARIOS[scenario].fields
    }
    repeated = 'Обеспечительный платёж в размере 42 000 рублей был внесён при заселении.'
    state['fields'].update({
        'agreement': _filled('Требование о возврате обеспечительного платежа по договору найма № 21/25.'),
        'deposit_payment': _filled(repeated),
        'return_facts': _filled(repeated + ' Квартира освобождена 31.08.2026.'),
        'payment_details': _filled(repeated),
        'amount': _filled('42000.00'),
    })
    presented = form_presentation_fields(state)
    assert presented['agreement']['value'] == 'Договор найма № 21/25.'
    payload = fill_docx_template(state['text_package'], SCENARIOS[scenario], presented)
    from docx import Document
    text = '\\n'.join(paragraph.text for paragraph in Document(BytesIO(payload)).paragraphs)
    assert text.count(repeated) == 1
    assert 'Требование о возврате обеспечительного платежа по договору найма № 21/25.' not in text


def test_dense_rent_roles_capture_addresses_without_contract_text():
    from app.services.document_addresses import collect_role_addresses

    scenario = 'pretense_rent_deposit'
    state = new_state('Составь претензию наймодателю о возврате обеспечительного платежа.')
    state.update(scenario=scenario)
    message = (
        'Наниматель — Белова Наталья Игоревна, адрес: г. Самара, ул. Молодёжная, д. 9, кв. 18. '
        'Наймодатель — Королёв Андрей Сергеевич, адрес неизвестен. '
        'Договор найма № 21/25 заключён 01.09.2025 и прекращён 31.08.2026.'
    )

    consumed = collect_role_addresses(state, message)

    assert 'sender_address' in consumed
    assert state['fields']['sender_address']['value'] == 'г. Самара, ул. Молодёжная, д. 9, кв. 18'
    assert 'recipient_address' not in consumed
    assert 'Договор' not in state['fields']['sender_address']['value']


def test_contextual_extractor_does_not_put_contract_sentence_into_address_slot():
    from app.services.document_narrative import _apply_answers

    scenario = 'pretense_rent_deposit'
    state = new_state('Составь претензию наймодателю о возврате обеспечительного платежа.')
    state.update(scenario=scenario)
    state['fields'] = {
        field.key: {'status': 'unknown', 'value': None}
        for field in SCENARIOS[scenario].fields
    }
    source = 'Договор найма № 21/25 заключён 01.09.2025 и прекращён 31.08.2026.'
    specs = {field.key: field for field in SCENARIOS[scenario].fields}

    result = _apply_answers(
        state, specs, 'sender', [source], [],
        [{'key': 'property', 'quote': source, 'evidence': source}], True,
    )

    assert result['fields']['property']['status'] == 'unknown'
    assert result['fields']['property']['value'] is None


def test_tourism_request_routes_to_dedicated_form():
    from app.services.document_catalog import (
        infer_catalog_scenario, is_catalog_form, unsupported_catalog_subject,
    )
    text = 'Составь претензию туристической компании о возврате денег за отменённый тур.'

    assert infer_catalog_scenario('pretense', text) == 'pretense_tourism_refund'
    assert is_catalog_form('pretense_tourism_refund')
    assert not unsupported_catalog_subject(text)
    assert load_text_package(SCENARIOS['pretense_tourism_refund'])['scenario'] == 'pretense_tourism_refund'


def test_formal_tourism_facts_survive_editor_failure_without_blocking_export():
    scenario = 'pretense_tourism_refund'
    state = new_state('Составь претензию туристической компании о возврате денег за отменённый тур.')
    state.update(scenario=scenario, text_package=load_text_package(SCENARIOS[scenario]))
    state['fields'] = {
        field.key: {'status': 'unknown', 'value': None}
        for field in SCENARIOS[scenario].fields
    }
    values = {
        'agreement': 'Договор реализации туристского продукта № Т-77/26 заключён 02.09.2026.',
        'trip': 'Тур в ОАЭ для двух человек должен был состояться с 15.11.2026 по 23.11.2026.',
        'payment_facts': 'Стоимость тура — 132 000 рублей, оплачена полностью 02.09.2026.',
        'consumer_status': 'семейных нужд',
        'cancellation': '05.11.2026 туроператор сообщил об отмене поездки из-за невозможности предоставить забронированный отель.',
        'alternative': 'От предложенной замены я отказалась.',
        'pretrial': '07.11.2026 направила заявление об отказе от договора и возврате денег.',
        'requests': 'Требую вернуть 132 000 рублей.',
        'additional_claims': 'Убытки, проценты, неустойку и компенсацию морального вреда не заявляю.',
        'response_term': 'в течение 10 календарных дней со дня получения претензии',
        'contacts': '+7 910 101-12-23',
    }
    state['fields'].update({key: _filled(value) for key, value in values.items()})
    state['fields']['amount'] = _filled('132000.00')

    class RejectingEditor:
        async def chat_completion(self, messages, *, model, temperature):
            raise RuntimeError('editor unavailable')

    result, _ = asyncio.run(prepare_document_draft(state, RejectingEditor()))

    assert result.get('draft_error') is None
    assert set(values).issubset(result.get('draft_fields', {}))
    assert result['draft_fields']['contacts'] == values['contacts']
    offline_result, _ = source_bound_draft(state)
    assert offline_result is not None
    assert set(values).issubset(offline_result.get('draft_fields', {}))

    presented = form_presentation_fields(result)
    assert presented['agreement']['value'] == 'Договор реализации туристского продукта № Т-77/26 заключён 02.09.2026.'
    assert presented['payment_facts']['value'] == 'Оплата произведена полностью 02.09.2026.'
    body = render_text_package(
        result['text_package'], SCENARIOS[scenario], presented,
        format_template_fields(SCENARIOS[scenario], presented),
    )
    assert body.count('Договор реализации туристского продукта № Т-77/26 заключён 02.09.2026.') == 1
    assert 'Стоимость тура — 132 000 рублей' not in body
    assert 'Оплата произведена полностью 02.09.2026.' in body


def test_legacy_presentation_route_repairs_service_debt_and_contact_drift():
    """The final export repair also applies to old questionnaire states."""
    scenario = 'pretense_debt_services'
    state = new_state('Составь претензию заказчику о взыскании задолженности.')
    state.update(scenario=scenario, fields={
        field.key: {'status': 'unknown', 'value': None}
        for field in SCENARIOS[scenario].fields
    })
    state['fields']['facts'] = _filled(
        'Оплата не поступила. Обстоятельства нарушения: Оплата остатка не поступила.'
    )
    state['fields']['payment_details'] = _filled('Контакт: +7 901 111-20-30')

    presented = presentation_fields(state)

    assert presented['facts']['value'] == 'Оплата оказанных услуг не поступила.'
    assert presented['payment_details']['status'] == 'unknown'
    assert presented['payment_details']['value'] is None


def test_individual_entrepreneur_gets_personal_signature():
    state = new_state('Составь претензию заказчику о взыскании долга по договору услуг.')
    state.update(scenario='pretense_debt_services', fields={'sender': _filled('ИП Морозов Павел Игоревич')})
    reuse_personal_signer(state)
    assert state['fields']['signature']['value'] == 'Морозов Павел Игоревич'


def test_yearless_deadline_is_valid_source_bound_data():
    assert local_candidate('response_term', 'до 10 декабря', 'sentence', 'pretense_debt_services') == 'до 10 декабря'
    assert _validate_slot('response_term', 'До 10 декабря.', 'до 10 декабря', 'sentence')


def test_short_debt_request_is_put_in_official_form():
    assert canonical_editorial('requests', 'оплатит 100 000 руб', 'pretense_debt_services') == (
        'Требую оплатить задолженность в размере 100 000 руб.'
    )


def test_tourism_is_not_misrouted_to_consumer_goods_template():
    text = 'Составь претензию туристической компании о возврате денег за отменённый тур.'
    from app.services.document_catalog import infer_catalog_scenario
    assert not unsupported_catalog_subject(text)
    assert infer_catalog_scenario('pretense', text) == 'pretense_tourism_refund'


def test_laptop_dense_message_is_split_before_the_next_question():
    state = new_state('Составь претензию продавцу о возврате денег за неисправный ноутбук.')
    state.update(scenario='pretense_consumer_defective_goods', text_package=load_text_package(SCENARIOS['pretense_consumer_defective_goods']))
    text = (
        'Данные: потребитель — Крылова Анна Викторовна, адрес: г. Казань, ул. Чистопольская, д. 12, кв. 45. '
        'Продавец — ООО «ДиджиталМаркет», адрес: г. Казань, ул. Баумана, д. 8. '
        '14.10.2026 куплен ноутбук Lenovo IdeaPad 5, серийный номер LNV-55219, заказ № DM-1014, цена 89 990 рублей. '
        'Оплата произведена банковской картой через сайт, имеются чек и подтверждение заказа. '
        'Товар использовался для личных целей. 18.10.2026 ноутбук начал самопроизвольно выключаться, а 21.10.2026 перестал заряжаться. '
        '22.10.2026 продавцу направлена претензия через личный кабинет, 25.10.2026 товар передан в сервисный центр. '
        '02.11.2026 продавец сообщил, что ремонт возможен, но срок не назвал. '
        'Прошу вернуть 89 990 рублей тем же способом оплаты. Убытки не заявляю. '
        'Приложу чек, заказ, акт приёма и переписку. Телефон: +7 901 222-14-15. Дата документа — 30.11.2026.'
    )
    collect_role_addresses(state, text)
    collect_explicit_facts(state, text, None)
    collect_form_turn(state, text, None)
    fields = state['fields']
    assert fields['sender']['value'] == 'Крылова Анна Викторовна'
    assert fields['recipient']['value'] == 'ООО «ДиджиталМаркет»'
    assert 'Чистопольская' in fields['sender_address']['value']
    assert 'Баумана' in fields['recipient_address']['value']
    assert fields['purchase']['status'] == 'filled'
    assert '14.10.2026' in fields['purchase']['value']
    assert fields['amount']['value'] == '89990.00'
    assert fields['consumer_status']['status'] == 'filled'
    assert fields['defect']['status'] == 'filled'
    assert fields['seller_response']['status'] == 'filled'
    assert '02.11.2026' in fields['seller_response']['value']
    assert fields['requests']['status'] == 'filled'
    assert fields['attachments']['status'] == 'filled'
    assert fields['date']['value'] == '2026-11-30'


def test_universal_consumer_claim_maps_specialised_facts_and_numbered_demands():
    state = new_state('Составь иск о защите прав потребителя в связи с неисправностью смартфона.')
    state.update(
        scenario='claim_consumer',
        text_package=load_text_package(SCENARIOS['claim_consumer']),
        fields={},
    )
    text = (
        'Истец — Орлова Марина Сергеевна. Ответчик — ООО «МобайлПрофи». '
        '10.09.2026 я купила смартфон стоимостью 50 000 рублей. '
        'Товар приобретался для личных нужд. '
        '15.09.2026 выявился существенный недостаток — телефон самопроизвольно выключается и не держит заряд. '
        '01.10.2026 продавец получил моё требование о возврате денег. '
        'Требую: 1. вернуть стоимость смартфона — 50 000 рублей; '
        '2. взыскать неустойку 1% цены товара за 9 дней просрочки; '
        '3. возместить расходы на диагностику — 3 000 рублей; '
        '4. компенсировать моральный вред в размере 10 000 рублей. '
        'К иску приложу чек, акт диагностики и претензию.'
    )
    collect_role_addresses(state, text)
    collect_explicit_facts(state, text, None)
    collect_form_turn(state, text, None)
    fields = state['fields']
    assert fields['category']['value'] == 'смартфон'
    assert fields['procedure']['value'] == 'для личных нужд'
    assert 'самопроизвольно выключается' in fields['defects']['value']
    assert 'взыскать неустойку' in fields['requests']['value']
    assert fields['payment_evidence']['status'] == 'filled'
