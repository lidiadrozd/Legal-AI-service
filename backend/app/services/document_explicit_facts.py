"""Unambiguous narrative facts and controls, independent of the next question."""
import re
from datetime import datetime, timedelta, timezone

NAME=r'[А-ЯЁ][а-яё-]+(?:\s+[А-ЯЁ][а-яё-]+){2}'
RELATIVE_DAYS = {'сегодня': 0, 'завтра': 1, 'вчера': -1,
                 'сегодняшним числом': 0, 'завтрашним числом': 1, 'вчерашним числом': -1}
RELATIVE_DAY_PATTERN = '|'.join(RELATIVE_DAYS)


def stated_document_date(scenario, text):
    """Return a date explicitly assigned to the document being drafted."""
    from app.services.document_case_facts import DATE
    kinds = {'pretense': 'претензии', 'claim': 'иска', 'complaint': 'жалобы',
             'appeal': 'жалобы', 'contract': 'договора', 'motion': 'ходатайства',
             'act': 'акта', 'power': 'доверенности', 'labor': 'заявления'}
    noun = kinds.get(scenario.split('_', 1)[0])
    names = 'документа' + ('|' + noun if noun else '')
    label = (r'дат[ау]\s+(?:(?:составления|подписания|оформления)'
             r'(?:\s+(?:' + names + r'))?|' + names + r')')
    object_nouns = {'pretense': 'претензию', 'claim': 'иск', 'complaint': 'жалобу', 'appeal': 'жалобу',
                    'contract': 'договор', 'motion': 'ходатайство', 'act': 'акт', 'power': 'доверенность',
                    'labor': 'заявление'}
    obj = object_nouns.get(scenario.split('_', 1)[0])
    document = r'(?:документ' + ('|' + obj if obj else '') + ')'
    imperative = r'(?:' + document + r'\s+датируй(?:те)?|датируй(?:те)?\s+' + document + ')'
    matches = re.finditer(r'(?<!не )\b(?:' + label + '|' + imperative + r')\s*(?:[—–:-]|на)?\s*(?P<day>'
                          + DATE + r'|\d{4}-\d{2}-\d{2}|' + RELATIVE_DAY_PATTERN + r')\b', text, re.I)
    return next(reversed(list(matches)), None)


def document_date_answer(state, text, current, *, source_question=None):
    """A bare date answers the drafting-date question only in its own turn."""
    from app.services.document_case_facts import DATE
    from app.services.document_scenarios import SCENARIOS
    labelled = stated_document_date(state['scenario'], text)
    if labelled:
        return labelled['day']
    if current != 'date':
        return None
    previous = source_question if source_question is not None else state.get('_replayed_question') or next(
        (row.get('content', '') for row in reversed(state.get('conversation', ()))
         if row.get('role') == 'assistant'), '')
    # Older interviews could display a purchase question while the cursor
    # pointed to date. Its unqualified answer belongs to the purchase.
    if previous:
        spec = next((f for f in SCENARIOS[state['scenario']].fields if f.key == 'date'), None)
        date_error = state.get('fields', {}).get('date', {}).get('error')
        if previous != date_error and (not spec or spec.question.casefold() not in previous.casefold()) and not re.search(
                r'(?:дат\w*|числ\w*)\s+(?:составлен|подписан|оформлен|документ)|дат\w*\s+указать\s+в\s+(?:претензи|иск)', previous, re.I):
            return None
    # Keep an explicitly answered day/month for a targeted year clarification.
    partial = r'\d{1,2}\s+(?:января|февраля|марта|апреля|мая|июня|июля|августа|сентября|октября|ноября|декабря)'
    match = re.fullmatch(r'\s*(?:от\s+)?(' + DATE + '|' + partial + r'|\d{4}-\d{2}-\d{2}|' + RELATIVE_DAY_PATTERN + r')(?:\s*г\.?)?[.! ]*',
                         text, re.I)
    return match[1] if match else None


def nominative_name(value):
    """Conservative dative -> nominative for recognisable Russian full names.

    Do not guess unfamiliar first names or change an ambiguous surname.
    Keep the literal input in field evidence.
    """
    parts=value.strip(' .').split()
    first_names={'Ивану':'Иван','Петру':'Петр','Пётру':'Пётр','Андрею':'Андрей','Сергею':'Сергей',
                 'Алексею':'Алексей','Дмитрию':'Дмитрий','Михаилу':'Михаил','Николаю':'Николай','Павлу':'Павел'}
    if len(parts)==3 and parts[1] in first_names and re.search(r'(?:овичу|евичу|ичу)$',parts[2]) and re.search(r'(?:ову|[её]ву|ину)$',parts[0]):
        return ' '.join([parts[0][:-1],first_names[parts[1]],parts[2][:-1]])
    return value


def document_today(state):
    # Dates supplied by the client take precedence over the local service day.
    return state.get('turn_date') or datetime.now(timezone(timedelta(hours=5))).date().isoformat()


def resolve_relative_date(day, base):
    return (datetime.fromisoformat(base).date() + timedelta(days=RELATIVE_DAYS[day.casefold()])).isoformat()


def safe_payment_value(value):
    if re.search(r'срок действия|\b(?:cvv|cvc|пин)\b',value,re.I):
        return 'Банковским переводом; реквизиты будут сообщены отдельно.'
    return value


def contact_only_value(value):
    """Return a normalized contact when a payment slot contains only it.

    A dense opening message may contain ``Контакт: +7 ...`` while the active
    question is about payment details.  That is a role-placement error, not a
    payment requisite.  Keep the check deliberately narrow: a bank account
    or a real transfer instruction must not be rejected merely because it
    contains digits.
    """
    from app.services.document_case_facts import normalize_contacts

    text = (value or '').strip()
    text = re.sub(
        r'^(?:контакт(?:ные\s+данные)?|телефон|тел\.?|e-mail|email|'
        r'электронная\s+почта)\s*[:—–-]\s*',
        '', text, flags=re.I,
    ).strip(' .;')
    if not text:
        return None
    phone = re.fullmatch(r'\+?\d[\d ()-]{8,}\d', text)
    email = re.fullmatch(r'[\w.+-]+@[\w.-]+\.[A-Za-zА-Яа-я]{2,}', text)
    if not (phone or email):
        return None
    normalized = normalize_contacts(text)
    return normalized or None


def repair_contact_payment_fields(state):
    """Move a contact accidentally saved as payment data to contacts.

    This is a source-bound safety repair.  It never invents bank details and
    never changes an actual transfer method such as ``перевод на карту``.
    """
    fields = state.get('fields', {})
    for key in ('payment', 'payment_details', 'payment_method'):
        item = fields.get(key, {})
        if item.get('status') != 'filled' or not item.get('value'):
            continue
        contact = contact_only_value(item.get('value'))
        if not contact:
            continue
        contacts = fields.get('contacts')
        if contacts is not None and contacts.get('status') != 'filled':
            fields['contacts'] = {
                **contacts,
                'status': 'filled',
                'value': contact,
                'original': item.get('original') or item.get('value'),
                'evidence': item.get('evidence') or item.get('value'),
                'origin': 'recovered_contact_from_payment',
                'error': None,
            }
        item.update(
            status='unknown', value=None,
            origin='contact_not_payment_details',
            error=None,
        )


def collect_explicit_facts(state,text,current=None):
    from app.services.document_scenarios import SCENARIOS
    from app.services.document_case_facts import set_field, DATE, MONEY
    from app.services.document_dialogue import conversational_value
    specs={f.key:f for f in SCENARIOS[state['scenario']].fields};consumed=set()
    from app.services.document_loan_facts import collect_loan_facts
    consumed.update(collect_loan_facts(state, text, current))
    def put(key,value,evidence):
        if key not in specs or not value or conversational_value(value):return
        if key in consumed:return
        if key!=current and state['fields'].get(key,{}).get('status')=='filled':return
        if set_field(state,key,value,evidence):consumed.add(key)
    from app.services.document_source_quotes import source_sentences
    from app.services.document_case_facts import normalize_contacts
    for sentence in source_sentences(text):
        address = re.fullmatch(r'мой\s+(?:почтовый\s+)?адрес\s*:\s*(.+)', sentence, re.I)
        if address:
            put('sender_address', address[1].rstrip('.'), sentence)
        contact = re.fullmatch(r'(?:телефон|электронная почта|контакты)\s*:\s*(.+)', sentence, re.I)
        if contact:
            put('contacts', normalize_contacts(contact[1]), sentence)
        attachment = re.fullmatch(r'(?:к\s+\w+\s+)?(?:я\s+)?(?:приложу|прилагаю)\s+(.+)', sentence, re.I)
        if attachment:
            put('attachments', attachment[1].rstrip('.'), sentence)
    author=re.search(r'\b(?:[Яя]\s*[—–,:-]?\s+|[Мм]еня зовут\s+)('+NAME+r')',text)
    if not author and 'consumer' in state.get('scenario', ''):
        # A consumer often identifies their role before their name.  Bind it
        # only in a consumer form, where "покупатель" unambiguously means the
        # author rather than another person mentioned in the narrative.
        author=re.search(r'\b[Яя]\s*[—–,:-]\s*покупател[ья]\s*,\s*('+NAME+r')',text)
    if author and author[1] not in (state['fields'].get('sender',{}).get('value') or ''):put('sender',author[1],author[0])
    if state['scenario'].startswith('motion_'):
        from app.services.document_source_quotes import source_sentences
        own_role=re.search(r'\b(?:Я\s*[—–,:-]?\s+)('+NAME+r')\s*,\s*(истец|ответчик)\b',text)
        if own_role:
            # The role is part of the court-document identity, not a separate
            # guessed fact. The generic name collector above may have run first.
            set_field(state,'sender',own_role[1]+', '+own_role[2],own_role[0]);consumed.add('sender')
            other='Истец' if own_role[2]=='ответчик' else 'Ответчик'
            for sentence in source_sentences(text):
                party=re.match(other+r'\s*[—–:-]\s*(.+)',sentence,re.I)
                if party:put('recipient',party[1].rstrip(' .')+', '+other.lower(),sentence)
        number=re.search(r'дел[аоу]?\s*№\s*([\w/-]+)',text,re.I)
        if number:put('case_number',number[1],number[0])
        for sentence in source_sentences(text):
            court=re.match(r'Дело рассматривает\s+(.+\bсуд\b.*)',sentence,re.I)
            if court:put('court',court[1].rstrip(' .'),sentence)
    relative_word = text.strip(' .!?').casefold()
    if relative_word in RELATIVE_DAYS:
        # Normally the active cursor is the date field. If an older saved
        # interview left it on another field, bind the answer through the
        # immediately preceding date question instead of discarding it as an
        # acknowledgement.
        target = current if current in specs and specs[current].kind == 'date' else None
        if target is None and 'date' in specs and state['fields'].get('date',{}).get('status') != 'filled':
            previous_question = next(
                (item.get('content','') for item in reversed(state.get('conversation',[]))
                 if item.get('role') == 'assistant'),
                '',
            )
            if re.search(r'дат\w*\s+(?:составлен|подписан|документ)', previous_question, re.I):
                target = 'date'
        if target == 'date' and not document_date_answer(state, text, target):
            target = None
        if target:
            put(target,relative_word,text)
    contact=re.search(r'\bКонтакт(?:ы)?\s*:\s*([^\s;,]+@[^\s;,]+)',text,re.I)
    if contact:put('contacts',contact[1].rstrip('.'),contact[0])
    # A detailed opening message often gives the document date together with
    # the case facts. Capture the explicitly labelled date immediately; do not
    # confuse it with dates of the contract, payments, or events.
    if 'date' in specs and state['fields'].get('date',{}).get('status') != 'filled':
        labelled = stated_document_date(state['scenario'], text)
        if labelled:
            value = labelled['day']
            put('date', value, labelled[0])
    agreement=re.search(r'договор(?:у|а)?\s+(?:оказания\s+услуг|подряда|найма|займа)\s*№\s*[\w/-]+(?:\s+от\s+'+DATE+r')?',text,re.I)
    if agreement:put('agreement',re.sub(r'^договор[ау]\b','Договор',agreement[0],flags=re.I),agreement[0])
    response=re.search(r'Срок\s+(?:исполнения\s+требования|ответа)\s*[—–:-]?\s*(до\s+'+DATE+r')',text,re.I)
    if response:put('response_term',response[1],response[0])
    if state['scenario']=='contract_housing':
        duration=re.search(r'(?:сдать|снять|нанять)\s+квартиру\s+на\s+(\d+\s+(?:месяц(?:а|ев)?|год(?:а)?|лет))\b',text,re.I)
        if duration:put('term',duration[1],duration[0])
    if state['scenario'] not in {'pretense_debt_loan','claim_debt_loan'}:return consumed
    for clause in re.split(r'(?<=[.!?])\s+(?=[А-ЯЁ])',text):
        clause=re.sub(r'^Я,\s*'+NAME+r',\s*','',clause)
        transfer=re.search(r'(?:'+DATE+r')\s+(?:я\s+)?передал[аи]?\s+('+NAME+r')\s+('+MONEY+r')\s+(банковским переводом|наличными|на карту)',clause,re.I)
        if not transfer:
            transfer=re.search(r'\b(?:дала|дал|передала|передал)\s+('+NAME+r')\s+('+MONEY+r')\s+(банковским переводом|наличными|на карту)(?:\s+'+DATE+r')?',clause)
        if transfer:
            put('recipient',transfer[1],transfer[0])
            put('transfer',transfer[0],transfer[0])
            if re.search(r'ничего не возвращено|не возвращал|платежей не было',text,re.I):put('amount',transfer[2],transfer[0])
        agreement=re.search(r'(?:письменный\s+)?договор(?:у|а)?\s+займа\s*№\s*[\w/-]+',clause,re.I)
        if agreement:put('agreement',re.sub(r'^договор[ау]\b','договор',agreement[0],flags=re.I),agreement[0])
        due=re.search(r'(?:вернуть|возврат\w*).{0,65}?(?:не позднее|до)\s+('+DATE+r')',clause,re.I)
        if due:put('due_date',due[1],due[0])
        if re.fullmatch(r'Ничего не возвращено[. ]*',clause,re.I):
            put('payments','Платежи в счёт возврата займа не поступали.',clause)
            put('facts','Заемные денежные средства не возвращены.',clause)
    if re.search(r'включи.{0,45}основной долг и неустойку|вернуть долг с неустойкой',text,re.I):
        put('requests','Прошу вернуть основной долг и уплатить договорную неустойку.',text)
    interest_free=re.search(r'\bЗа[её]м беспроцентный\b',text,re.I)
    agreement=state['fields'].get('agreement',{})
    if interest_free and agreement.get('status')=='filled' and not re.search(r'беспроцент',agreement['value'],re.I):
        value=agreement['value'].rstrip('. ')+'. '+interest_free[0]+'.'
        if set_field(state,'agreement',value,text):consumed.add('agreement')
    return consumed


def reuse_personal_signer(state):
    from app.services.document_scenarios import SCENARIOS
    from app.services.document_dialogue import conversational_value
    fields=state['fields'];sender=fields.get('sender',{})
    if state['scenario'].startswith('contract_') and state['scenario'] != 'contract_employment':
        context=' '.join([state.get('request',''),*state.get('user_turns',[])])
        available={f.key for f in SCENARIOS[state['scenario']].fields}
        for party, signer in [('sender','signature'),('recipient','counterparty_signature')]:
            person=fields.get(party,{})
            existing=fields.get(signer,{})
            if signer not in available or person.get('status')!='filled' or not re.fullmatch(NAME,person.get('value','')):continue
            # An organisation or an explicitly appointed representative still
            # needs its own signatory and authority; never replace that person.
            representation_context=re.sub(r'без\s+представител\w*|представител\w*\s+нет|(?:оба\s+)?действуем\s+лично', '', context, flags=re.I)
            if re.search(r'представител|доверенност|за\s+(?:меня|него|неё|нее)|от имени',representation_context,re.I):
                if existing.get('origin')=='contract_personal_signature':fields.pop(signer,None)
                continue
            if existing.get('status')=='filled' and existing.get('origin')!='contract_personal_signature':continue
            fields[signer]={'status':'filled','value':person['value'],'evidence':person.get('evidence') or person['value'],
                            'origin':'contract_personal_signature','inputs':[party]}
        return
    if not state['scenario'].startswith(('pretense_','claim_','complaint_','motion_','labor_','bailiff_')):return
    if 'signature' not in {f.key for f in SCENARIOS[state['scenario']].fields}:return
    person_name=re.sub(r',\s*(?:истец|ответчик)\s*$','',sender.get('value') or '',flags=re.I)
    # An individual entrepreneur is still a natural person for the signature
    # line.  Keep the legal prefix in the party requisite but sign with the
    # person's actual three-part name; organizations still require a named
    # representative and are deliberately not auto-filled.
    ip_match=re.fullmatch(r'ИП\s+(' + NAME + r')',person_name,flags=re.I)
    signer_name=ip_match[1] if ip_match else person_name
    if sender.get('status')!='filled' or not re.fullmatch(NAME,signer_name):return
    context=' '.join([state.get('request',''),*state.get('user_turns',[])])
    if re.search(r'представител|доверенност|от имени|подпишет',context,re.I):return
    signature=fields.get('signature',{})
    if signature.get('status')=='filled' and signature.get('origin')!='personal_author_signature' and not conversational_value(signature.get('value','')):return
    fields['signature']={'status':'filled','value':signer_name,'evidence':sender.get('evidence') or sender['value'],
                         'origin':'personal_author_signature','inputs':['sender']}


def repair_saved_dialogue(state):
    """One-time recovery from user evidence; never use assistant examples."""
    # This role check must run on every sanitisation pass.  New GigaChat
    # updates can arrive after the one-time legacy repair and can otherwise
    # reintroduce a phone/email into ``payment_details``.
    repair_contact_payment_fields(state)
    if state.get('fact_repair_version',0)>=1:return
    from app.services.document_addresses import collect_role_addresses
    from app.services.document_dialogue import conversational_value
    from app.services.document_case_facts import set_field
    fields=state['fields'];request=state.get('request','')
    from app.services.document_case_facts import DATE
    from app.services.document_export_contract import UNCERTAIN
    attachments=fields.get('attachments',{})
    if UNCERTAIN.search(attachments.get('value') or ''):
        attachments.update(status='needs_clarification',value=None,error=None)
    # Payment credentials previously requested by an unsafe clarification are
    # not necessary document content. Preserve the method, not expiry/CVV.
    for key in ('payment','payment_details'):
        item=fields.get(key,{})
        if re.search(r'срок действия|\b(?:cvv|cvc|пин)\b',item.get('value') or '',re.I):
            item.update(value='Банковским переводом; реквизиты будут сообщены отдельно.',status='filled',origin='payment_method_only')
    for key in ('sender','recipient','signature','response_term'):
        item=fields.get(key,{})
        if item.get('value') and conversational_value(item['value']):
            item.update(status='needs_clarification',value=None,error=None)
    if state['scenario'] in {'pretense_debt_loan','claim_debt_loan'}:
        agreement=fields.get('agreement',{})
        if (agreement.get('status')=='filled'
                and re.search(r'^\s*(?:составь|составить|подготовь|подготовить|нужен|нужна|прошу)\b',
                              agreement.get('value') or '', re.I)
                and not re.search(r'(?:№\s*[\w/-]+|\bот\s*'+DATE+r'|расписк\w*)',
                                  agreement.get('value') or '', re.I)):
            agreement.update(status='needs_clarification',value=None,error=None,
                             origin='repaired_request_heading')
        if re.search(r'договор\s+займа\s*№',request,re.I):
            item=fields.get('agreement',{})
            if item.get('value') and not re.search(r'договор|расписк',item['value'],re.I):item.update(status='needs_clarification',value=None)
        item=fields.get('transfer',{})
        if item.get('value') and re.fullmatch(r'на карту|банковским переводом',item['value'],re.I):item.update(status='needs_clarification',value=None)
        item=fields.get('facts',{})
        if item.get('value') and re.search(r'на личные нужды|наверное',item['value'],re.I):item.update(status='needs_clarification',value=None)
        item=fields.get('payments',{})
        if item.get('value') and re.fullmatch(r'на карту|банковским переводом',item['value'],re.I):item.update(status='needs_clarification',value=None)
        for source in dict.fromkeys([request, *state.get('user_turns', [])]):
            if source:
                collect_explicit_facts(state,source)
        from app.services.document_formula_intake import synchronize_formula_plan
        if not state.get('calculation_plan'):synchronize_formula_plan(state,request)
    for text in state.get('user_turns',[]):collect_role_addresses(state,text)
    from app.services.document_consumer_facts import prepare_consumer_facts
    prepare_consumer_facts(state)
    reuse_personal_signer(state)
    state['fact_repair_version']=1
