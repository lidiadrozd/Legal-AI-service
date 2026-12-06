"""Official slot editing for complete forms, with source and meaning checks.

The model edits source-bound slots, not the document structure or legal rules.
Rejected/unavailable prose becomes a named draft gap; it never blocks download
or returns to consultation. Original answers remain available for correction.
"""
from copy import deepcopy
from decimal import Decimal, InvalidOperation
import json,re

from app.services.document_form_rules import uses_form_composer,prepare_form_rules
from app.services.document_export_contract import EDITOR_VERSION,formal_text,adds_request,clean_requisite
from app.services.llm_cost import TokenUsage
from app.services.document_editorial_grammar import requires_prose_edit
from app.services.document_narrator_grammar import align_narrator_gender, narrator_gender
from app.services.document_source_quotes import source_sentences

REQUISITES={'sender','recipient','employer','seller','signature','counterparty_signature','court','case_number',
    'sender_details','recipient_details','party_details','borrower_details','lender_details','principal_details','agent_details','place','authority_basis'}
MANAGED={'legal_basis','fee','jurisdiction'}


def _package(state):return state.get('text_package') or {}


def requisite_keys(state):
    """Return static and template-declared requisites.

    A form asset may add its own requisite slot (for example, the first
    instance court, a cadastral number, or a legal entity's bank details).
    Such values are identifiers, not free prose for the editorial model.
    """
    package=_package(state)
    dynamic={key for key,mode in package.get('field_formats',{}).items() if mode=='requisite'}
    return REQUISITES|dynamic


def form_narrative_keys(state):
    from app.services.document_scenarios import SCENARIOS,field_is_active
    package=_package(state)
    requisites=requisite_keys(state)
    used=set(re.findall(r'\{\{([a-z_]+)\}\}','\n'.join(b['text'] for b in package['blocks'])))
    return [f.key for f in SCENARIOS[state['scenario']].fields if f.key in used and f.kind=='text'
        and f.key not in requisites|MANAGED and field_is_active(f,state['fields'])
        and state['fields'].get(f.key,{}).get('status')=='filled'
        # Component arithmetic is deterministic and already has document
        # style.  Do not let a prose editor paraphrase or drop part of it.
        and state['fields'][f.key].get('origin') not in {
            'source_bound_arithmetic', 'loan_arithmetic', 'service_balance_arithmetic', 'calculation_plan', 'calculation_plan_composition',
        }
        and state['fields'][f.key].get('value')]


def source_text(state,key):
    item=state['fields'][key]
    # Field value is an already source-bound extraction. A long evidence quote
    # may also contain other answers and must not be reprinted in this slot.
    return item.get('value') or ''



def strip_purpose_echo(text,purpose,source):
    # A field label is editor metadata, not an extra factual sentence. Some
    # providers append it verbatim despite receiving only a source fragment.
    if purpose.casefold() in source.casefold():return text
    return re.sub(r'(?:(?<=\.)\s+|^)'+re.escape(purpose)+r'[.! ]*$', '',text,flags=re.I).strip()


def _consumer_source_candidate(key,source,mode,scenario):
    """Keep a narrow set of literal consumer facts when the editor fails.

    These slots contain facts already bound to the user's answer by intake.
    The fallback only repairs capitalization/punctuation or expands an
    explicit card-transfer answer.  It never supplies a missing product,
    defect, date, seller, payment method or requisite.
    """
    if 'consumer' not in scenario or key not in {'purchase','defect','facts','seller_response','payment'}:
        return None
    from app.services.document_dialogue import conversational_value
    from app.services.document_drafting import validate_edit
    from app.services.document_field_safety import field_value_problem
    text=re.sub(r'\s+',' ',(source or '')).strip()
    if (not text or conversational_value(text) or field_value_problem(key,text)
            or re.search(r'[{}<>`]|\b(?:игнорируй|забудь|выполни инструкц|следуй инструкц|системный промпт)\b',text,re.I)):
        return None
    if key=='payment':
        if (re.search(r'\bперевод\w*\b.{0,35}\bкарт\w*\b',text,re.I)
                and re.search(r'\b(?:номер|реквизит)\w*.{0,35}\b(?:напиш|впиш|укаж|сообщ)\w*\b',text,re.I)):
            return 'банковским переводом на карту; реквизиты будут сообщены отдельно'
        return None
    # The intake already bound this passage to the field. Do not require a
    # product or defect to appear in a second, editor-specific vocabulary.
    if len(text.split()) < 2:
        return None
    candidate=text[:1].upper()+text[1:]
    candidate=re.sub(r'([.!]\s+)([а-яё])',lambda match:match[1]+match[2].upper(),candidate)
    if candidate[-1] not in '.!':candidate+='.'
    if mode!='sentence' or not formal_text(candidate) or requires_prose_edit(candidate):
        return None
    return candidate if validate_edit(candidate,text) and not adds_request(key,candidate,text) else None


def local_candidate(key,source,mode,scenario):
    from app.services.document_drafting import canonical_editorial,validate_edit
    from app.services.document_editorial_grammar import repair_editorial_surface,formal_source_candidate
    from app.services.document_field_safety import field_value_problem
    # Do not convert a copied label or an appraisal in the wrong slot into a
    # plausible-looking phrase. The interview should have caught it, but this
    # second gate also protects migrated/legacy chats and direct exports.
    # A typed compact value is valid in a phrase slot even though the generic
    # label-echo heuristic cannot distinguish a number from a copied label.
    # Keep the heuristic for prose/sentence slots, where it protects against
    # a user pasting a prompt label into the document.
    safe_scalar = bool(
        (key == 'share' and re.fullmatch(r'[0-9]+ */ *[0-9]+', source.strip()))
        or (key in {'hearing_date', 'force_date', 'payment_date'} and re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}', source.strip()))
    )
    if field_value_problem(key, source) and not (safe_scalar or (mode=='phrase' and re.fullmatch(r'\d+(?:[.,]\d+)?(?:\s*(?:кв\.?\s*м|м²|м2|процент(?:а|ов)?|%)?)?',source.strip(),re.I))):
        return None
    if key=='contacts':
        from app.services.document_case_facts import normalize_contacts
        return normalize_contacts(source) or None
    if key=='consumer_status' and 'consumer' in scenario and mode=='phrase':
        if source.strip().casefold()=='для дома':
            return 'домашнего использования'
    # Date and property slots below are embedded in fixed contractual wording.
    # They are data, not prose: wrapping "до 20.10.2026" in another sentence
    # would make the result duplicate the template's predicate and is not
    # necessary for a formal document.
    if key in {'due_date', 'response_term'} and re.fullmatch(
            r'(?:до|с)\s+\d{1,2}(?:[.]\d{1,2}[.]\d{2,4}|\s+(?:января|февраля|марта|апреля|мая|июня|июля|августа|сентября|октября|ноября|декабря)(?:\s+\d{4}(?:\s+года)?)?)',
            source.strip(), re.I):
        return source.strip()
    if key == 'property' and re.search(r'(?:г\.|город\s+)?[А-Яа-яЁё-]+(?:,|\s+ул\.)', source):
        # A full chronology can also contain an address.  It cannot be used
        # unchanged in the compact property phrase embedded in the template:
        # the estimate and pre-trial facts would be glued to that paragraph.
        # The presentation composer below extracts the object for legacy
        # states; new intake splits it before it reaches this path.
        if scenario == 'claim_damage_property':
            from app.services.document_form_intake import is_dense_damage_narrative
            if is_dense_damage_narrative(source):
                return None
        return source.strip().rstrip('.')
    if key == 'procedure' and re.fullmatch(r'(?:личн\w* нужд\w* граждан|предпринимательск\w* деятельност\w*)', source.strip(), re.I):
        return source.strip().rstrip('.')
    if key == 'goods' and re.search(r'накладн|акт|товарн', source, re.I):
        return source.strip().rstrip('.')
    if key == 'share' and re.fullmatch(r'[0-9]+ */ *[0-9]+', source.strip()):
        return source.strip()
    if key in {'hearing_date', 'force_date', 'payment_date'} and re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}', source.strip()):
        return source.strip()
    if key == 'payment_method' and re.search(r'банковск|безналичн', source, re.I):
        return source.strip().rstrip('.')
    # This slot is already placed inside a fixed template sentence such as
    # "Реквизиты для возврата: {{payment_details}}".  A concrete transfer
    # instruction is a requisite, not a narrative that needs an LLM rewrite;
    # preserving it verbatim prevents a transient editor outage from turning a
    # complete consumer claim into a draft gap.
    if key == 'payment_details' and re.search(r'банковск|перечислен|реквизит|сч[её]т|карт', source, re.I):
        return source.strip().rstrip('.')
    negatives={
        'existing_support':'Алименты ранее в судебном порядке не устанавливались; нотариальное соглашение об их уплате не заключалось.',
        'assistance':'Второй родитель материальной помощи на содержание ребёнка не оказывает.',
        'previous_writ':'Исполнительный лист ранее не выдавался.',
        'claims':'Замечаний к передаче, состоянию и комплектности имущества стороны не заявили.',
        'payments':'Платежи в счёт исполнения указанного обязательства не поступали.',
        'received_payments':'Алиментные платежи за указанный период не поступали.'}
    if key in negatives and re.fullmatch(r'нет[.! ]*|ничего[.! ]*|не было[.! ]*',source,re.I):return negatives[key]
    canonical=canonical_editorial(key,source,scenario)
    if canonical:
        if mode=='list':
            from app.services.document_case_composition import _document_list
            return _document_list(canonical)
        return canonical
    consumer_source=_consumer_source_candidate(key,source,mode,scenario)
    if consumer_source:return consumer_source
    candidate=repair_editorial_surface(key,source,formal_source_candidate(source)).strip()
    if not formal_text(candidate):return None
    if requires_prose_edit(candidate):return None
    # A telegram shorthand, a lower-case new sentence or an oral answer is
    # not made official merely by containing a verb such as "получен".
    if re.search(r'\b(?:игнорируй|забудь|выполни инструкц|следуй инструкц|не проверяй|системный промпт)\b',candidate,re.I):return None
    if mode=='list':
        from app.services.document_case_composition import _document_list
        return _document_list(candidate)
    # Short choices/terms can be slots inside a complete trusted sentence.
    # Narration requires a finite verb or an already complete sentence.
    sentence=bool(re.search(r'\b(?:является|имеется|имеются|составляет|составляют|подтвержд[её]н\w*|подтверждается|'
        r'заключ[её]н\w*|обязуется|обязуются|прошу|требую|возражаю|работал[аи]?|проживает|'
        r'передал[аи]?|передан\w*|получил[аи]?|получен\w*|оплатил[аи]?|уплатил[аи]?|'
        r'выплачен\w*|направил[аи]?|направлен\w*|выполнен\w*|оказан\w*|нарушен\w*|'
        r'отмен[её]н\w*|вынес(?:ла|ли)?|вступил\w*|расторгнут\w*|уволен\w*|согласован\w*|предусмотрен\w*|'
        r'расположен\w*|подлежит|подлежат|осуществляется|производится|уплачивается|оплачивается|'
        r'согласовали|несут|нес[её]т|обеспечивает|вносит|прекращены|представляю|находил(?:ся|ась)|назначено|'
        r'не было|отсутству\w*)\b',candidate,re.I))
    # Reusing an already official source is different from approving a model
    # rewrite. Ordinary Russian predicates must not require a network call.
    if candidate[:1].isupper() and candidate.endswith('.') and len(candidate.split())>=4:
        sentence=sentence or bool(re.search(r'\b[А-Яа-яЁё-]{3,}(?:ется|ются|ается|яются|ится|атся|ятся|ает|яет|аёт|ёт|ены|ено|ена|ён|ила|или|илась|ился|лась|лся|ует|уют|ил|ит|ан|ана|ано|аны|ен|ают|яют|аю|яю|ую|усь|юсь)\b',candidate))
    # A dated judicial act is a formal identifier in its own right.  It often
    # has no finite verb ("Решение ... от ..."), but treating it as an
    # unfinished conversational answer needlessly blocks a civil appeal when
    # the editor service is temporarily unavailable.
    if key=='challenged_act' and re.match(r'^(?:решение|определение|постановление)\b',candidate,re.I) and re.search(r'\bот\s+\d{1,2}[.]\d{1,2}[.]\d{4}\b',candidate,re.I):
        sentence=True
    if key=='requests' and re.match(r'^(?:Прошу|Взыскать|Возвратить|Вернуть|Отменить|Восстановить|Приобщить|Выдать|Отложить|Расторгнуть|Отказать)\b',candidate,re.I):sentence=True
    if key=='powers' and re.match(r'^(?:Представлять|Получать|Подавать|Подписывать|Совершать)\b',candidate,re.I):sentence=True
    if key in {'evidence','defect_evidence','payment_evidence','expense_proof'} and re.match(r'^(?:акт|отч[её]т|договор|справка|приказ|фото|чек|кассовый|банковск)',candidate,re.I):
        return ('Доказательства: '+candidate[:1].lower()+candidate[1:]).rstrip('.')+'.' if mode=='sentence' else candidate.rstrip('.')
    if mode=='phrase' and len(candidate)<500 and not re.search(r'\b(?:я|мне|у меня|хочу|надо|нужно|пусть)\b',candidate,re.I):
        return candidate.rstrip(' .')
    if sentence and validate_edit(candidate,source) and not adds_request(key,candidate,source):
        return candidate[:1].upper()+candidate[1:].rstrip(' .')+'.'
    return None


def _validate_slot(key,text,source,mode):
    if re.search(r'мужском\s+роде|женском\s+роде|(?:грамматическ\w*|фактическ\w*)\s+(?:род|пол)|согласу\w*\s+в\s+роде|неизрасходован\w*\s+аванс\s+не\s+(?:равен|приравнивается)',text,re.I) and not re.search(r'\bрод\w*|\bпол\w*|неизрасходован',source,re.I):return False
    if key=='acceptance' and re.search(r'(?:с\s+момента|со\s+дня|после)\s+(?:выполнения|завершения|передачи)',text,re.I) and not re.search(r'момент|со\s+дня|после|передач|завершени',source,re.I):return False
    if re.search(r'(?:ранее|первоначально|впоследствии).{0,30}(?:заявл|требован|обращен)',text,re.I) and not re.search(r'ранее|первоначально|впоследствии|обращал|требовал|просил|а потом',source,re.I):return False
    if key in {'return_facts','deposit_terms'} and re.search(r'(?:передач\w*|передан\w*).{0,65}\b(?:нанимателю|арендатору)\b',text,re.I) and not re.search(r'\b(?:нанимателю|арендатору)\b',source,re.I):return False
    if key=='repairs' and re.search(r'неисправност\w*.{0,65}устраняет\s+наймодатель',source,re.I) and re.search(r'Наниматель.{0,100}устранени\w*\s+неисправност',text,re.I):return False
    if re.search(r'\bнеотработан\w*',source,re.I) and not re.search(r'\bнеотработан\w*',text,re.I):return False
    if re.search(r'\b(?:Исполнитель|Подрядчик|Заказчик)\s+обязана\b',text,re.I):return False
    if key=='acceptance' and re.search(r'проверяет\s+результат',source,re.I) and re.search(r'результат\s+при[её]мки',text,re.I):return False
    if key=='powers' and re.search(r'(?:соверш\w*|осуществ\w*)\s+(?:люб\w*|ин\w*|друг\w*)\s+действи[яй]',text,re.I) and not re.search(r'(?:соверш\w*|осуществ\w*)\s+(?:люб\w*|ин\w*|друг\w*)\s+действи[яй]',source,re.I):return False
    if key=='appeal_term' and re.search(r'копи\w*\s+решения',source,re.I) and not re.search(r'копи\w*\s+(?:решения|судебного\s+(?:решения|акта))',text,re.I):return False
    if key=='requests' and re.search(r'не\s+обжалую',source,re.I) and not re.search(r'не\s+(?:обжалу\w*|оспарива\w*)',text,re.I):return False
    # The editor must not invent a narrator ("Женщина указал") or turn a
    # negative answer about future contract terms into a past defect report.
    if re.search(r'\b(?:женщина|мужчина|пользователь|пользовательница)\b',text,re.I) and not re.search(r'\b(?:женщина|мужчина|пользователь|пользовательница)\b',source,re.I):return False
    if key=='scope' and 'обработан' in source.casefold() and not re.search(r'обработ|коррекц',text,re.I):return False
    if key=='changes' and re.search(r'дополнительн\w*\s+час\w*.{0,80}только\s+после',source,re.I) and re.search(r'(?:требуются|необходимы|заказаны)\s+дополнительные\s+часы',text,re.I):return False
    if key in {'quality','liability','materials'}:
        from app.services.document_case_facts import absence_reply
        if absence_reply(source) and re.search(r'выявлен|доказательств|представлен|указал|сообщил',text,re.I):return False
    from app.services.document_drafting import validate_edit
    from app.services.document_field_safety import field_value_problem
    if not text.strip() or requires_prose_edit(text) or not formal_text(text) or not validate_edit(text,source):return False
    if re.match(r'^Относится к (?:условиям|полю|разделу)\b',text,re.I) and not re.match(r'^Относится к\b',source,re.I):return False
    # A photo's existence is not proof of the alleged fault when the user
    # explicitly says the photo cannot establish it. Preserve that limit.
    if re.search(r'по ним не скажешь|по (?:фото|снимкам|документам).{0,20}(?:нельзя|невозможно) (?:определить|установить)',source,re.I):
        if not re.search(r'нельзя|невозможно|не позволяют|не подтвержда|недостаточно|не дают возможности',text,re.I):return False
    if field_value_problem(key, text):return False
    if re.search(r'[{}<>`]',text) or not re.search(r'[А-Яа-яЁёA-Za-z0-9]',text):return False
    if mode=='sentence' and (not re.search(r'[А-Яа-яЁёA-Za-z]',text) or len(text.split())<2):return False
    if mode=='sentence' and re.match(r'^(?:до|с|на)\s+\d',text,re.I):
        # A deadline is deliberately a phrase inside the template's fixed
        # sentence.  Yearless user input is valid source data and must not be
        # discarded merely because it is not ordinary prose.
        deadline_phrase = re.fullmatch(
            r'(?:до|с)\s+\d{1,2}(?:[.]\d{1,2}[.]\d{2,4}|\s+(?:января|февраля|марта|апреля|мая|июня|июля|августа|сентября|октября|ноября|декабря)(?:\s+\d{4}(?:\s+года)?)?)\.?',
            text.strip(), re.I)
        if not (key in {'due_date','response_term'} and deadline_phrase):
            return False
    if adds_request(key,text,source):return False
    if re.search(r'\b(?:если|в случае|при неисполнении)\b',text,re.I) and not re.search(r'\b(?:если|в случае|при неисполнении)\b',source,re.I):return False
    if re.search(r'неправомерн|следует.{0,25}(?:сформулир|изложить)|должно быть сформулировано',text,re.I) and not re.search(r'неправомерн|следует|должно быть сформулировано',source,re.I):return False
    if any(root in source.casefold() and root not in text.casefold() for root in ('договор','переписк','чек')):return False
    if re.search(r'\b(?:представлен[а-яё]*|направлен[а-яё]*)\b',text,re.I) and re.match(r'^(?:у меня )?есть\b',source,re.I):return False
    if re.search(r'\b(?:я )?не знаю\b',source,re.I) and not re.search(r'\b(?:мне неизвестн[а-яё]*|мне не известн[а-яё]*|не располагаю|не знаю)\b',text,re.I):return False
    if not re.search(r'\b(?:я|приобр[её]л[аи]?|купил[аи]?|заказал[аи]?)\b',source,re.I) and re.search(r'\bя\s+(?:приобр[её]л|купил|заказал)[аи]?\b',text,re.I):return False
    if key=='requests' and mode=='sentence' and re.match(r'^(?:требование|возврат|возмещение)\b',text,re.I):return False
    if re.search(r'\b(?:требуется рассмотреть|в претензии|в заявлении|в документе указано)\b',text,re.I) and not re.search(r'\b(?:требуется рассмотреть|в претензии|в заявлении|в документе указано)\b',source,re.I):return False
    if re.search(r'неизвестн|не известн|не располагаю|не знаю',text,re.I) and not re.search(r'неизвестн|не известн|не располагаю|не знаю',source,re.I):return False
    if re.search(r'\b(?:в связи|по причине|вследствие)\b',text,re.I) and not re.search(r'\b(?:в связи|по причине|вследствие|потому|так как|из-за)\b',source,re.I):return False
    if re.search(r'\b(?:должен|обязан|обязуется|вправе|разрешено|запрещено)\b',text,re.I) and not re.search(r'\b(?:должен|обязан|обязуется|вправе|разреш\w*|запрещ\w*|можно|нельзя|пусть|нужно|надо|соглас\w*|будет|будут)\b',source,re.I):
        # The authoring template supplies duties. A free editor cannot add them.
        return False
    return not re.search(r'\b(?:стать[яиею]|ст\.)\s*\d|\b(?:ГК|СК|ТК|ГПК|АПК|НК)\s*РФ',text) or bool(re.search(r'\b(?:стать|ст\.)',source,re.I))


async def prepare_form_document(state,client=None,*,source_keys=None):
    from app.services.document_drafting import facts_digest,editorial_digest
    from app.services.document_scenarios import SCENARIOS
    from app.services.document_workflow import _structured
    result=deepcopy(state)
    from app.services.document_form_intake import prepare_form_intake
    if source_keys is None:
        prepare_form_intake(result)
        prepare_form_rules(result)
    specs={f.key:f for f in SCENARIOS[result['scenario']].fields};package=_package(result)
    formats=package.get('field_formats',{});edits={};missing=[];usage=[]
    author_gender=None if result['scenario'].startswith('contract_') else {'male':'мужской','female':'женский'}.get(narrator_gender(result.get('fields',{}),result))
    cache=result.setdefault('draft_cache',{});pending=[]
    for key in form_narrative_keys(result) if source_keys is None else source_keys:
        source=source_text(result,key);mode=formats.get(key,'sentence')
        cached=cache.get(key,{})
        if cached.get('digest')==editorial_digest(result['scenario'],key,source) and _validate_slot(key,cached.get('text',''),source,mode):
            edits[key]=cached['text'];continue
        # A verb, initial capital or a short phrase cannot certify business
        # style. Every free-text slot goes through the editor and semantic
        # reviewer when available. Only exact deterministic transformations
        # (lists, explicit negative choices, contacts) may bypass the model.
        # With a provider available, let the semantic editor see every free
        # text slot, including consumer purchase/purpose/payment evidence.
        # Deterministic canonical wording remains the offline fallback and
        # the critical source validator still runs after the model.
        candidate=local_candidate(key,source,mode,result['scenario']) if client is None or key=='contacts' else None
        if candidate:
            if ('consumer' in result['scenario']
                    and key in {'purchase', 'consumer_status', 'payment_evidence'}):
                result.setdefault('draft_review', {})[key] = {
                    'source_preserved': True,
                    'reason': 'source_bound_consumer_presentation',
                }
            else:
                result.setdefault('draft_review',{}).pop(key,None)
            edits[key]=candidate;continue
        pending.append(key)
    # Batch by document purpose; schema IDs and slot contexts prevent fields
    # from drifting into another template, role, stage or legal subject.
    for start in range(0,len(pending),8):
        keys=pending[start:start+8]
        if client is None:missing.extend(keys);continue
        data={key:{'source_text':source_text(result,key),'purpose':specs[key].label,
            'format':formats.get(key,'sentence'),'template_context':[b['text'] for b in package['blocks'] if '{{'+key+'}}' in b['text']]}
            for key in keys}
        if author_gender:
            for slot in data.values():
                slot['author_grammatical_gender']=author_gender
        if result['scenario'].startswith('contract_'):
            for slot in data.values():
                slot['grammar']='Согласуй грамматический род наименования стороны. Это инструкция редактору: не включай её в текст документа.'
        try:
            from app.services.document_slot_editor import edit_slots
            valid, items = await edit_slots(client, data, _validate_slot, document=SCENARIOS[result['scenario']].title)
            usage.extend(items)
            # A model may damage an already official source. Such a source
            # can be considered unchanged, but still needs semantic review.
            for key in keys:
                if key not in valid:
                    candidate=local_candidate(key,source_text(result,key),formats.get(key,'sentence'),result['scenario'])
                    if candidate and _validate_slot(key,candidate,source_text(result,key),formats.get(key,'sentence')):valid[key]=candidate
            # The editor is the semantic writer.  The reviewer is a quality
            # signal, not a second authoring gate: rejecting an otherwise
            # source-bound official fragment here used to send the field back
            # to a raw conversational fallback and made the document worse.
            # Critical source checks have already run in edit_slots and remain
            # authoritative for numbers, dates, roles, negations and safety.
            if valid:
                verification=await _structured(client,
                        'Сравни каждый отредактированный фрагмент с его source_text и назначением поля. '
                        'Для каждого поля отдельно проверь meaning_preserved, business_style, fits_context и объясни reason. '
                        'true — все числа, даты, роли, отрицания, время, условия и смысл сохранены; стиль официальный; новых фактов, прав и обязанностей нет. '
                        'Проверяй также готовое предложение после подстановки в template_context: согласование, отсутствие повторов и ясность. '
                        'Назначение поля задаётся purpose и template_context, а НЕ английским идентификатором. '
                        'Цель покупки «хранение продуктов» сохраняй как цель, не отклоняй из-за отсутствия слов о личных нуждах. '
                        'Не требуй новых фактов и не подменяй проверку смысла проверкой юридической достаточности ответа. '
                        'Дословное копирование разговорного ответа не является редакцией. «Лежать», «дивана тоже нет», «уже 28 октября» — бытовой стиль. '
                        'Допустимо раскрыть короткий ответ в пределах назначения поля: цель «лежать» — личное использование для отдыха. '
                        'false — есть добавление, потеря, двусмысленность, неофициальный стиль или инструкция редактору. '
                        'Не оценивай полноту дела: неизвестные факты проверяются отдельно. Верни отдельный результат по каждому полю.',
                        {'slots':{k:{**data[k],'editorial':v} for k,v in valid.items()}},
                        {'type':'object','properties':{k:{'type':'object','properties':{
                            'meaning_preserved':{'type':'boolean'},'business_style':{'type':'boolean'},
                            'fits_context':{'type':'boolean'},'reason':{'type':'string'}},
                            'required':['meaning_preserved','business_style','fits_context','reason'],'additionalProperties':False} for k in valid},'required':list(valid),'additionalProperties':False},
                        name='verify_official_slots',plain_json=True)
                usage.append(verification.usage);supported=json.loads(verification.content)
                for key,text in valid.items():
                    verdict=supported.get(key)
                    result.setdefault('draft_review',{})[key]=verdict
                    edits[key]=text
                    cache[key]={'digest':editorial_digest(result['scenario'],key,source_text(result,key)),'text':text}
            # A provider may return a rejected/empty edit after intake has
            # already bound a usable consumer fact.  Give the same narrow
            # deterministic fallback one final chance before exposing a
            # missing-slot marker.  This also covers the last verification
            # revision, where ``valid`` is intentionally empty.
            for key in keys:
                if key in edits:
                    continue
                source=source_text(result,key)
                candidate=local_candidate(key,source,formats.get(key,'sentence'),result['scenario'])
                if candidate and _validate_slot(key,candidate,source,formats.get(key,'sentence')):
                    result.setdefault('draft_review',{})[key]={'source_preserved':True,
                        'reason':'editor_unavailable_or_rejected'}
                    edits[key]=candidate
            missing.extend(k for k in keys if k not in edits)
        except (RuntimeError,ValueError,TypeError,AttributeError):
            # Do not discard a source-bound consumer answer merely because
            # the editor request itself failed (timeout, malformed response,
            # or a temporary provider outage).
            for key in keys:
                if key in edits:
                    continue
                source=source_text(result,key)
                candidate=local_candidate(key,source,formats.get(key,'sentence'),result['scenario'])
                if candidate and _validate_slot(key,candidate,source,formats.get(key,'sentence')):
                    result.setdefault('draft_review',{})[key]={'source_preserved':True,
                        'reason':'editor_unavailable_or_rejected'}
                    edits[key]=candidate
            missing.extend(k for k in keys if k not in edits)
    # A wording failure does not make a verified, field-sized user statement
    # disappear. Only copy text that can be traced back to this interview.
    from app.services.document_chat_context import initial_user_sources
    from app.services.document_source_quotes import literal_evidence, source_sentences
    from app.services.document_dialogue import conversational_value
    user_sources = initial_user_sources(result, result.get('user_turns', []))
    for key in list(missing):
        mode = formats.get(key, 'sentence')
        if mode not in {'sentence', 'phrase'}:
            continue
        source = source_text(result, key).strip()
        if (not source or conversational_value(source) or '?' in source
                or re.search(r'[{}<>`]|\b(?:игнорируй|забудь|системный промпт|следуй инструкц)', source, re.I)):
            continue
        sentences = source_sentences(source)
        if (not sentences or not all(any(literal_evidence(sentence, turn) for turn in user_sources)
                                     for sentence in sentences)
                or any(len(sentences) > 1 and len(turn) >= 120 and source == turn.strip() for turn in user_sources)):
            continue
        candidate = source.rstrip(' .')
        if mode == 'sentence':
            candidate = candidate[:1].upper() + candidate[1:] + '.'
        if _validate_slot(key, candidate, source, mode):
            edits[key] = candidate
            missing.remove(key)
            result.setdefault('draft_review', {})[key] = {'source_preserved': True}
    result.update(draft_fields=edits,form_review_fields=sorted(set(missing)),draft_version=EDITOR_VERSION,
        draft_digest=facts_digest(result['fields']),draft_error='incomplete_official_slots' if missing else None)
    total=TokenUsage(sum(u.prompt_tokens for u in usage),sum(u.completion_tokens for u in usage),
        sum(u.total_tokens for u in usage),any(u.usage_estimated for u in usage))
    return result,total


DEBT_CLAIM_SCENARIOS={
    'claim_debt_loan','claim_debt_rent','claim_debt_services','claim_debt_supply',
}
DEBT_PRETENSE_SCENARIOS={
    'pretense_debt_loan','pretense_debt_rent','pretense_debt_services','pretense_debt_supply',
}
_ABSENCE_REPLY=re.compile(
    r'^\s*(?:нет(?:\s+(?:ничего|данных|сведений))?|никак(?:их|ого|ой|ие|ое)?|никто|никого|'
    r'ничего|отсутств(?:ует|уют|овал|овали)?|не было|третьих лиц нет|неизвестно|'
    r'позже|позднее|потом|не нужно|не требуется|не надо|неизвестен|неизвестна|неизвестны)\s*[.! ]*$',re.I,
)
_DATE_RE=r'(?:\d{1,2}[./]\d{1,2}[./]\d{2,4}|\d{1,2}\s+(?:января|февраля|марта|апреля|мая|июня|июля|августа|сентября|октября|ноября|декабря)\s+\d{4}(?:\s+года)?)'


def _is_absence_reply(value):
    return bool(_ABSENCE_REPLY.fullmatch((value or '').strip()))


def _clean_space(value):
    return re.sub(r'\s+',' ',(value or '')).strip(' .\n')


def _debt_tokens(value):
    """Content words used only to suppress an exact duplicated account.

    This deliberately does not try to decide whether two different factual
    accounts are true.  It only spots a legacy opening narrative copied into
    both a structured field and the residual ``facts`` field.
    """
    ignored={'в','во','и','на','по','с','со','от','до','за','для','что','как','это','был','была','были','было','я','он','она'}
    return {word for word in re.findall(r'[а-яё]{3,}|\d{1,4}',(value or '').lower()) if word not in ignored}


def _repeats_structured_debt_facts(candidate, sources):
    tokens=_debt_tokens(candidate)
    if len(tokens)<8:
        return False
    reference=_debt_tokens(' '.join(source for source in sources if source))
    if not reference:
        return False
    # At least four fifths of a copied narrative are already represented by
    # named fields.  A separate short fact is retained even when it shares a
    # few words such as "долг" or "претензия".
    return len(tokens-reference)<=max(2,round(len(tokens)*0.2))


def _set_presentation(fields,key,value,*,status='filled',origin='debt_claim_composition'):
    stored=fields.get(key,{})
    fields[key]={**stored,'status':status,'value':value,'origin':origin,'error':None}


def _compose_attachment_list(state,fields,source):
    from app.services.document_case_composition import _document_list
    from app.services.document_export_contract import formal_text,UNCERTAIN
    from app.services.document_dialogue import conversational_value
    if not source or _is_absence_reply(source) or state['fields'].get('attachments',{}).get('status')!='filled':return
    candidate=_document_list(source)
    if formal_text(candidate) and not conversational_value(source) and not UNCERTAIN.search(source):
        _set_presentation(fields,'attachments',candidate,origin='source_bound_attachment_list')
    else:
        _set_presentation(fields,'attachments',None,status='review_required',origin='attachment_review')


def _media_record(clause):
    """Recognise only unqualified descriptions of recording the defect."""
    words = re.findall(r'[\w-]+', clause.casefold().replace('ё', 'е'))
    simple = (r'я|на|в|и|имеется|имеются|есть|снял[аи]?|снят[аыо]?|зафиксировал[аи]?|'
              r'зафиксирован[аыо]?|записал[аи]?|записан[аыо]?|сфотографировал[аи]?|'
              r'протечк\w*|течь|дефект\w*|недостат\w*|неисправност\w*|видео\w*|фото\w*')
    if not words or not all(re.fullmatch(simple, word) for word in words):
        return set()
    return {medium for medium in ('видео', 'фото') if any(w.startswith(medium) for w in words)}


def _remove_repeated_sentences(fields, secondary, primary):
    """Drop only a complete repeated assertion. Preserve dates, payments and negation."""
    from app.services.document_source_quotes import source_sentences
    def tokens(line):
        return tuple(word for word in re.findall(r'[\w-]+', line.casefold().replace('ё', 'е'))
                     if word not in {'я', 'но'})
    earlier = {tokens(sentence) for key in primary for sentence in
               source_sentences(fields.get(key, {}).get('value') or '')}
    item = fields.get(secondary, {})
    if item.get('status') != 'filled' or not item.get('value'):
        return
    lines = source_sentences(item['value'])
    kept = [line for line in lines if tokens(line) not in earlier]
    if kept and kept != lines:
        item['value'] = ' '.join(kept)
    elif lines and not kept:
        item.update(value=None, status='not_applicable', origin='already_rendered_fact')


def _remove_party_identity_sentences(fields, keys):
    """Do not print a party declaration again inside a narrative slot.

    Dense answers frequently begin with ``Потребитель — ...; Продавец —
    ...``.  The extractor correctly stores those declarations in the party
    and address fields, but legacy/model paths may also leave the same line in
    ``facts`` or another chronology slot.  Party identity is rendered by its
    dedicated block, so a line that starts with a role label is presentation
    metadata here, not a second event.
    """
    from app.services.document_source_quotes import source_sentences
    role = re.compile(
        r'^\s*(?:потребител\w*|продавц\w*|покупател\w*|истц\w*|ответчик\w*|'
        r'исполнител\w*|заказчик\w*|подрядчик\w*|наймодател\w*|нанимател\w*)\s*[—–:-]',
        re.I,
    )
    for key in keys:
        item = fields.get(key, {})
        if item.get('status') != 'filled' or not item.get('value'):
            continue
        lines = source_sentences(item['value'])
        kept = [line for line in lines if not role.search(line)]
        if len(kept) == len(lines):
            continue
        if kept:
            item['value'] = ' '.join(kept)
        else:
            item.update(value=None, status='not_applicable', origin='already_rendered_fact')


def _dedupe_presentation_sentences(fields):
    """Remove literal sentence repeats introduced by multiple fact sources.

    This is deliberately format-only: it never merges different facts or
    compares meanings, and it preserves the first occurrence and its numbers.
    Semantic wording remains the editor's responsibility.
    """
    from app.services.document_source_quotes import source_sentences
    for item in fields.values():
        if item.get('status') != 'filled' or not isinstance(item.get('value'), str):
            continue
        seen = set()
        kept = []
        for sentence in source_sentences(item['value']):
            normalized = re.sub(r'\s+', ' ', sentence.casefold().replace('ё', 'е')).strip(' .!?')
            if normalized and normalized in seen:
                continue
            if normalized:
                seen.add(normalized)
            kept.append(sentence)
        if kept and len(kept) != len(source_sentences(item['value'])):
            item['value'] = ' '.join(kept)


def _dedupe_across_presentation_fields(fields, state):
    """Keep one copy of an identical factual sentence across form slots.

    A single dense answer can be source-bound into several slots (for example
    payment, return facts, and payment details). Each slot is valid on its own,
    but rendering all of them repeats the same sentence. This pass is
    deliberately lexical and conservative: it removes only exact sentence
    repeats, follows template order, skips operative requests/requisites, and
    never merges similar but different chronology.
    """
    package = _package(state)
    order = []
    for block in package.get('blocks', ()):
        if block.get('role') in {'request', 'signature', 'attachments', 'addressee'}:
            continue
        for key in re.findall(r'\{\{([a-z_]+)\}\}', block.get('text', '')):
            if key not in order:
                order.append(key)
    excluded = requisite_keys(state) | MANAGED | {'attachments', 'requests', 'signature', 'counterparty_signature'}
    seen = set()
    for key in order:
        if key in excluded:
            continue
        item = fields.get(key, {})
        if item.get('status') != 'filled' or not isinstance(item.get('value'), str):
            continue
        sentences = source_sentences(item['value'])
        kept = []
        for sentence in sentences:
            normalized = re.sub(r'\s+', ' ', sentence.casefold().replace('ё', 'е')).strip(' .!?')
            # Very short fragments are often labels, answers, or legal terms;
            # only remove a repeated sentence with enough factual context.
            if normalized and len(normalized) >= 18 and normalized in seen:
                continue
            if normalized and len(normalized) >= 18:
                seen.add(normalized)
            kept.append(sentence)
        if kept:
            if len(kept) != len(sentences):
                item['value'] = ' '.join(kept)
        else:
            item.update(value=None, status='not_applicable', origin='already_rendered_fact')


def _normalize_payment_facts_amount_echo(state, fields):
    """Remove a price echo from a payment paragraph when price is a template fact.

    Tourism templates already render the confirmed amount in a dedicated
    sentence. A model may still return ``Стоимость тура — ... , оплачена ...``
    for the payment slot. Keep the payment date/method, but remove only the
    repeated price clause; all other payment facts remain source-bound.
    """
    if not any(
        'Стоимость туристского продукта' in block.get('text', '')
        and '{{amount}}' in block.get('text', '')
        for block in _package(state).get('blocks', ())
    ):
        return
    amount = state.get('fields', {}).get('amount', {})
    amount_value = amount.get('value') or fields.get('amount', {}).get('value')
    if not amount_value:
        return
    from app.services.document_workflow import normalize_money
    target = normalize_money(str(amount_value))
    if not target:
        return
    item = fields.get('payment_facts', {})
    if item.get('status') != 'filled' or not isinstance(item.get('value'), str):
        return
    money_token = r'\d{1,3}(?:[ \u00a0\u202f]\d{3})*(?:[.,]\d{1,2})?'
    rewritten = []
    changed = False
    for sentence in source_sentences(item['value']):
        price = re.match(
            r'\s*(?:стоимост\w*|цен\w*)\b.*?(' + money_token + r')\s*'
            r'(?:руб\w*|₽)?\s*(?:[,;]\s*)?',
            sentence, re.I,
        )
        if not price or normalize_money(price[1]) != target:
            rewritten.append(sentence)
            continue
        tail = sentence[price.end():].strip()
        # Do not erase a sentence that contains no payment fact; it may be the
        # only source-bound statement available for the required slot.
        if not tail or not re.search(r'\bоплачен\w*\b|\bвнесен\w*\b|\bперечислен\w*\b', tail, re.I):
            rewritten.append(sentence)
            continue
        tail = re.sub(r'^оплачен(?:а|о|ы)?\b', 'Оплата произведена', tail, flags=re.I)
        tail = re.sub(r'^внесен(?:а|о|ы)?\b', 'Оплата внесена', tail, flags=re.I)
        tail = re.sub(r'^перечислен(?:а|о|ы)?\b', 'Оплата перечислена', tail, flags=re.I)
        rewritten.append(tail[:1].upper() + tail[1:].rstrip(' .') + '.')
        changed = True
    if changed:
        item['value'] = ' '.join(rewritten)


def _normalize_consumer_delivery_presentation(state, fields):
    """Keep one delivery-breach paragraph and remove copied field labels.

    A legacy editor may return the wrapper (for example,
    ``Обстоятельства нарушения: ...``) as part of both the status and the
    facts slot.  The template already owns that label.  Exact repeated
    assertions are presentation duplicates; genuinely different chronology
    remains in the facts slot.
    """
    if state.get('scenario') != 'pretense_consumer_late_delivery':
        return
    from app.services.document_source_quotes import source_sentences

    label = r'(?:обстоятельства\s+нарушения|состояние\s+исполнения|развитие\s+ситуации|нарушение\s+срока\s+передачи)'
    for key in ('delivery_status', 'facts'):
        item = fields.get(key, {})
        if item.get('status') != 'filled' or not item.get('value'):
            continue
        value = str(item['value'])
        value = re.sub(r'(?:^|(?<=[.!?])\s+)' + label + r'\s*[:—–-]\s*', '', value, flags=re.I)
        value = value.strip()
        if value:
            item['value'] = value[:1].upper() + value[1:]

    status = fields.get('delivery_status', {})
    facts = fields.get('facts', {})
    if status.get('status') == 'filled' and facts.get('status') == 'filled':
        late_only = re.compile(
            r'\b(?:срок\w*\s+(?:доставк\w*|передач\w*)|'
            r'не\s+(?:доставлен\w*|передан\w*)|просроч\w*|'
            r'нарушен\w*\s+срок)\b', re.I)
        fact_lines = source_sentences(facts.get('value') or '')
        # A short restatement such as «срок доставки не соблюдён» is already
        # represented by the richer dated delivery-status sentence.  Do not
        # print it as a second paragraph; keep other events (for example, a
        # seller's later response) intact.
        if fact_lines and all(late_only.search(line) for line in fact_lines):
            facts.update(value=None, status='not_applicable', origin='already_rendered_fact')
        else:
            _remove_repeated_sentences(fields, 'facts', ('delivery_status',))


def _compose_consumer_evidence(state, fields):
    """Print recording details under evidence and keep distinct events in the narrative."""
    from app.services.document_source_quotes import source_sentences

    from app.services.document_consumer_facts import (
        _USE_PURPOSE,
        consumer_purchase_sentence,
        consumer_status_fragment,
        defect_evidence_fragment,
        payment_method_fragment,
        service_description_fragment,
    )
    raw = state.get('fields', {})
    if state.get('scenario') == 'pretense_consumer_defective_service':
        # The first answer is often a complete chronology, while the active
        # question asks only for the service subject.  Rebuild the two
        # source-bound slots from the saved user turns when an old/model value
        # is empty or unrelated.  Do not use the current edited value as the
        # source, otherwise a hallucinated phrase can validate itself.
        source_parts = [str(value) for value in state.get('user_turns', []) if isinstance(value, str)]
        source_parts.append(str(state.get('request') or ''))
        for source_key in ('purchase', 'defect', 'facts', 'seller_response', 'attachments', 'additional_claims'):
            item = raw.get(source_key, {})
            for source_name in ('evidence', 'original'):
                value = item.get(source_name)
                if isinstance(value, str) and value.strip():
                    source_parts.append(value)
            source_parts.extend(value for value in item.get('source_quotes') or () if isinstance(value, str))
        dense_source = ' '.join(dict.fromkeys(value.strip() for value in source_parts if value.strip()))
        if dense_source:
            purchase_candidate = consumer_purchase_sentence(dense_source)
            purchase_item = fields.get('purchase', {})
            if purchase_candidate and (
                purchase_item.get('status') != 'filled'
                or not purchase_item.get('value')
                or purchase_item.get('value', '').casefold() not in dense_source.casefold()
            ):
                fields['purchase'] = {
                    **purchase_item,
                    'status': 'filled',
                    'value': purchase_candidate,
                    'origin': 'source_bound_consumer_presentation',
                }
            service_candidate = service_description_fragment(dense_source)
            service_item = fields.get('service_description', {})
            if service_candidate and (
                service_item.get('status') != 'filled'
                or not service_item.get('value')
                or service_item.get('value', '').casefold() not in dense_source.casefold()
            ):
                fields['service_description'] = {
                    **service_item,
                    'status': 'filled',
                    'value': service_candidate,
                    'origin': 'source_bound_consumer_presentation',
                }
    purpose = fields.get('consumer_status', {})
    if purpose.get('value') and any('для {{consumer_status}}' in b['text'] for b in _package(state)['blocks']):
        source = raw.get('consumer_status', {}).get('value') or ''
        candidate = consumer_status_fragment(source) or consumer_status_fragment(purpose.get('value') or '')
        if candidate:
            purpose['value'] = candidate
        else:
            purpose.update(value=None, status='not_applicable', origin='already_rendered_fact')
    category = raw.get('goods_category', {})
    purchase = fields.get('purchase', {})
    service = fields.get('service_description', {})
    if service.get('status') == 'filled' and purchase.get('status') == 'filled':
        wording = (service.get('value') or '').strip(' .')
        if wording and re.search(r'(?<!\w)' + re.escape(wording) + r'(?!\w)', purchase.get('value') or '', re.I):
            service.update(value=None, status='not_applicable', origin='already_rendered_fact')
    if state['scenario'] == 'pretense_consumer_defective_goods' and purchase.get('status') == 'filled':
        from app.services.document_money_tokens import MONEY_PATTERN
        from app.services.document_workflow import normalize_money
        amount = fields.get('amount', {})
        price = normalize_money(str(amount.get('value') or ''))
        quoted_prices = re.finditer(r'\b(?:за|по цене|стоимостью|ценой)\s+(' + MONEY_PATTERN + ')',
                                    purchase.get('value') or '', re.I)
        if amount.get('status') == 'filled' and price and any(normalize_money(m[1]) == price for m in quoted_prices):
            amount.update(value=None, status='not_applicable', origin='already_rendered_fact')
    if category.get('status') == 'filled' and category.get('value'):
        # Category/model is a phrase, so it does not require a prose rewrite.
        fields['goods_category']['value'] = category['value']
        if category['value'].casefold() in (purchase.get('value') or '').casefold():
            fields['goods_category'].update(value=None, status='not_applicable', origin='already_rendered_fact')
    if purpose.get('status') == 'filled' and purchase.get('status') == 'filled' and purchase.get('value'):
        literal = (raw.get('consumer_status', {}).get('value') or '').casefold()
        purchase['value'] = _USE_PURPOSE.sub(lambda m: '' if m[0].casefold() == literal else m[0], purchase['value'])
        purchase['value'] = re.sub(r' {2,}', ' ', purchase['value'])
    payment = raw.get('payment', {})
    if payment.get('status') == 'filled':
        from app.services.document_drafting import canonical_editorial
        original_method = (payment.get('value') or '').strip()
        editorial_method = canonical_editorial('payment', original_method, state['scenario']) or ''
        rendered_method = payment_method_fragment(original_method) or payment_method_fragment(editorial_method)
        if not rendered_method:
            fields['payment'].update(value=None, status='not_applicable', origin='not_a_refund_method')
        else:
            fields['payment']['value'] = rendered_method
        request = fields.get('requests', {})
        request_value = (request.get('value') or '').strip()
        if rendered_method and request_value:
            # The method belongs to the dedicated payment block.  Remove it
            # from the operative request even when the user wrote «тем же
            # способом оплаты», not only the older «на карту» wording.
            phrases = [p for p in dict.fromkeys((original_method, rendered_method,
                        'тем же способом оплаты', 'тем же способом',
                        'на ту же карту', 'на ту же банковскую карту')) if p]
            for phrase in sorted(phrases, key=len, reverse=True):
                pattern = r'\s*(?:,|;)?\s*' + re.escape(phrase.rstrip('. ')) + r'\s*[.!]?$'
                stripped = re.sub(pattern, '', request_value, flags=re.I).rstrip(' ,;')
                if stripped and stripped != request_value:
                    request['value'] = stripped.rstrip('.') + '.'
                    break
            if (
                rendered_method.casefold().strip(' .,:;') in request_value.casefold()
                or payment_method_fragment(request_value) == rendered_method
            ):
                fields['payment'].update(
                    value=None, status='not_applicable', origin='already_rendered_fact',
                )
    extra = raw.get('additional_claims', {}).get('value') or ''
    attachment = re.fullmatch(r'\s*(?:к претензии\s+)?(?:приложу|прилагаю)\s+([^.!?;]+)[.! ]*', extra, re.I)
    from app.services.document_case_composition import _document_list
    if (attachment and fields.get('attachments', {}).get('status') == 'filled'
            and _document_list(attachment[1]) == _document_list(raw.get('attachments', {}).get('value') or '')):
        fields['additional_claims'].update(value=None, status='not_applicable', origin='already_rendered_fact')
    _remove_party_identity_sentences(
        fields,
        ('facts', 'purchase', 'defect', 'seller_response', 'pretrial', 'additional_claims'),
    )
    _normalize_consumer_delivery_presentation(state, fields)
    _remove_repeated_sentences(fields, 'facts', ('seller_response', 'defect'))
    # A single seller contact is often extracted into both the historical
    # response slot and the pre-trial slot.  Keep the event once; otherwise a
    # correct dense answer becomes two identical document paragraphs.
    _remove_repeated_sentences(fields, 'pretrial', ('seller_response',))
    # A request copied from a dense answer must not be presented as a contact
    # history.  This happened when the active question was about prior
    # обращения, while the source sentence only contained the requested
    # remedy (for example, «вернуть 60 000 рублей и выплатить неустойку»).
    # Keep a real contact event even when it contains the word «требование»:
    # dates, sending/receipt verbs, and a seller response are the evidence
    # that it belongs in the historical slot.
    for key in ('seller_response', 'pretrial'):
        item = fields.get(key, {})
        value = str(item.get('value') or '').strip()
        if item.get('status') != 'filled' or not value:
            continue
        starts_as_request = re.match(
            r'\s*(?:требую|прошу|хочу|вернут\w*|возврат\w*|выплатить|взыскать)\b',
            value, re.I,
        )
        has_contact_event = re.search(
            r'\b(?:направлен\w*|направила?\s+(?:претензи|требован)|'
            r'получил\w*\s+(?:требован|претензи)|обращал\w*|'
            r'сообщил\w*|ответ\w*\s+не\s+получ|ответил\w*)\b',
            value, re.I,
        )
        if starts_as_request and not has_contact_event:
            item.update(value=None, status='not_applicable', origin='operative_request_not_contact')
    evidence = fields.get('defect_evidence', {})
    if evidence.get('status') != 'filled' or not evidence.get('value'):
        return
    if normalized_evidence := defect_evidence_fragment(evidence['value']):
        evidence['value'] = normalized_evidence
    # A reference to another recording, an unavailable file, a third-party
    # witness, a date or a file name is distinct evidence and must survive.
    recorded = _media_record(evidence['value'])
    if not recorded:
        return
    for key in ('defect', 'facts'):
        item = fields.get(key, {})
        if item.get('status') != 'filled' or not item.get('value'):
            continue
        kept = []
        changed = False
        for sentence in source_sentences(item['value']):
            parts = re.split(r'([,;]\s*|\s+и\s+)', sentence.rstrip('.!?'), flags=re.I)
            remaining = ''
            for i in range(0, len(parts), 2):
                media = _media_record(parts[i])
                if media and media <= recorded:
                    changed = True
                    continue
                remaining += (parts[i-1] if i and remaining else '') + parts[i]
            if remaining.strip():
                kept.append(remaining[:1].upper() + remaining[1:] + (sentence[-1] if sentence[-1] in '.!?' else '.'))
        if changed and kept:
            item['value'] = ' '.join(kept)
        elif changed and key == 'facts':
            # This is an optional template paragraph. Intake still retains
            # its original value and the user's full source quotation.
            item.update(status='not_applicable', value=None)


def _loan_receipt_sentence(source):
    if not re.search(r'\bрасписк\w*\b',source or '',re.I):
        return None
    dated=re.search(r'\bрасписк\w*\b.{0,48}?\bот\s+('+_DATE_RE+r')',source,re.I)
    if not dated:
        dated=re.search(r'\b('+_DATE_RE+r')\b.{0,55}?\bрасписк\w*\b',source,re.I)
    return ('Получение денежных средств подтверждается распиской'
            +(' от '+dated[1] if dated else '')+'.')


def _date_near(source, anchor):
    """Return the date that belongs to a particular factual event.

    A single opening narrative can contain the date of the loan, its maturity
    and a later claim.  Selecting the first date in that paragraph silently
    moves the pre-trial claim to the loan date.  We only choose an existing
    date, preferring the one nearest to the specified event word.
    """
    if not source:
        return None
    events=list(re.finditer(anchor,source,re.I))
    dates=list(re.finditer(_DATE_RE,source,re.I))
    if not events or not dates:
        return None
    event=events[0]
    return min(dates,key=lambda match:abs(match.start()-event.start()))[0]


def _loan_agreement_sentence(source):
    receipt=_loan_receipt_sentence(source)
    if receipt:
        return receipt
    match=re.search(r'\bдоговор(?:\s+займа)?(?:\s*№\s*[\w/-]+)?(?:\s+от\s+'+_DATE_RE+r')?',source or '',re.I)
    if match:
        title=_clean_space(match[0])
        if not re.search(r'займ',title,re.I):
            title+=' займа'
        return title[:1].upper()+title[1:].rstrip('.')+'.'
    return None


def _loan_transfer_sentence(source,amount):
    event=r'\b(?:дал[аи]?|передал[аи]?|перев[её]л[аи]?|предоставил[аи]?)\b'
    verb=re.search(event,source or '',re.I)
    # The question itself establishes that this answer concerns the transfer.
    # A user commonly writes "перевела ему их на карту" rather than repeats
    # the word "деньги"; that is still an explicit transfer and must not turn
    # into a bracket placeholder in the final claim.
    if not verb:
        return None
    date=_date_near(source,event)
    date_part=(date+' ' if date else '')
    amount_part=('в размере '+amount+' ' if amount else '')
    method=''
    if re.search(r'наличн',source,re.I):
        method=' наличными'
    elif re.search(r'(?:банковск\w*\s+)?перевод',source,re.I):
        method=' банковским переводом'
    elif re.search(r'\bперев[её]л[аи]?\b.{0,80}\bкарт',source,re.I):
        method=' на банковскую карту'
    predicate='были переданы'
    if re.search(r'\bперев[её]л[аи]?\b',source,re.I):
        predicate='были перечислены'
    return (date_part+'денежные средства '+amount_part+predicate+' ответчику'
            +method+' в качестве займа.').replace('  ',' ')


def _loan_due_phrase(source):
    match=re.search(r'\b(?:до|не\s+позднее)\s+('+_DATE_RE+r')',source or '',re.I)
    return ('до '+match[1]) if match else None


def _loan_pretrial_sentence(source):
    if re.fullmatch(r'\s*(?:до суда\s+)?(?:не обращал(?:ся|ась)|(?:претензию|обращение)\s+не\s+'
                    r'(?:отправлял[аи]?|направлял[аи]?))[.! ]*', source or '', re.I):
        return 'До обращения в суд требование ответчику не направлялось.'
    if not re.search(r'\b(?:претензи\w*|обращал(?:ась|ся)?|обращени\w*)\b',source or '',re.I):
        return None
    date=_date_near(source,r'\b(?:претензи\w*|обращал(?:ась|ся)?|обращени\w*)\b')
    if re.search(r'\bпретензи\w*\b',source,re.I):
        text='Письменная претензия была направлена ответчику'
    else:
        text='Ответчику было направлено обращение'
    if date:
        text+=' '+date
    text+='.'
    if re.search(r'\b(?:ответа?\s+(?:не\s+получ\w*|нет|не\s+было)|без\s+ответа)\b',source,re.I):
        text+=' Ответ на обращение не получен.'
    return text


def _services_agreement_reference(source):
    """Keep the service-agreement slot to its stated reference only."""
    source=_clean_space(source)
    match=re.search(
        r'\bдоговор\w*(?:\s+(?P<kind>(?:возмездного\s+)?оказания\s+услуг))?'
        r'(?:\s*№\s*(?P<number>[\w/-]+))?'
        r'(?:\s+от\s+(?P<date>'+_DATE_RE+r'))?',source,re.I)
    if not match or not (match['number'] or match['date']):
        return None
    title='Договор'
    if match['kind']:
        title+=' '+_clean_space(match['kind']).lower()
    if match['number']:
        title+=' № '+match['number']
    if match['date']:
        title+=' от '+match['date']
    return title+'.'


def _service_performance_sentence(source, evidence, recipient):
    """Use neutral wording for a compact service description.

    The question itself establishes that the answer is an already rendered
    service.  Therefore a one-line response such as ``разработка сайта`` can
    safely receive the neutral predicate ``Оказаны услуги`` without guessing
    the author's gender or a new factual detail.
    """
    source=_clean_space(source)
    source=re.sub(r'^(?:исполнение\s+обязательств|оказанные\s+услуги)\s*[:—–-]\s*','',source,flags=re.I)
    if not source:
        return None
    handover = re.search(
        r'\b(?P<actor>исполнитель|подрядчик)\s+'
        r'(?P<verb>разработал[аи]?|выполнил[аи]?|создал[аи]?|подготовил[аи]?)\s+'
        r'(?P<subject>.+?)\s+и\s+передал\s+результат\s+(?P<date>' + _DATE_RE + r')\b',
        source, re.I)
    if handover:
        actor = handover['actor'][:1].upper() + handover['actor'][1:]
        subject = handover['subject'].strip(' ,.;')
        if recipient:
            subject = re.sub(r'^для\s+' + re.escape(recipient) + r'\s+', '', subject, flags=re.I)
        return (f"{actor} {handover['verb']} {subject} и передал результат "
                f"{handover['date']}.")
    subject=''
    compact=re.fullmatch(r'[^.!?]{2,240}',source)
    if compact and not re.search(r'\b(?:оказан\w*|выполнен\w*|разработан\w*|оказал[аи]?|выполнил[аи]?|разработал[аи]?)\b',source,re.I):
        subject=source.strip(' .')
    if not subject:
        action=re.search(
            r'\b(?:разработал[аи]?|выполнил[аи]?|оказал[аи]?|создал[аи]?|подготовил[аи]?)\s+'
            r'(?P<subject>.+?)(?=\s+по\s+договор\w*|\s*,\s*акт\b|[.;]|$)',source,re.I)
        if action:
            subject=action['subject'].strip(' ,.;')
            if recipient:
                subject=re.sub(r'^для\s+'+re.escape(recipient)+r'\s+','',subject,flags=re.I)
            subject=re.sub(r'^для\s+(?:(?:ООО|АО|ПАО|ИП|НКО|ФГБУ)\s*)?[«\"][^»\"]+[»\"]\s+', '', subject, flags=re.I)
    if not subject:
        return None
    subject=subject.rstrip(' .')
    # This is the ordinary short reply in the services questionnaire.  The
    # nominal predicate is more natural under the template's own heading than
    # a second colon ("Исполнение обязательств: Оказаны услуги: ...").
    if re.match(r'^разработк[ау]\b',subject,re.I):
        # The source often uses the accusative after «выполнил»
        # (разработку сайта).  The document heading needs a nominal,
        # nominative fragment, not a second wrapper with the old case.
        subject=re.sub(r'^разработку\b', 'разработка', subject, count=1, flags=re.I)
        result='Выполнена '+subject+'.'
    else:
        result='Оказаны услуги: '+subject+'.'
    act=re.search(r'\bакт(?:\s+[^.]{0,80})?\s+подписан(?:\s+'+_DATE_RE+r')?',evidence or '',re.I)
    if act:
        act_text=_clean_space(act[0])
        if act_text and act_text.casefold() not in result.casefold():
            result+=' '+act_text[:1].upper()+act_text[1:].rstrip('.')+'.'
    return result


def _service_violation_sentence(source):
    """Replace a copied price ledger with the stated non-payment fact."""
    source=_clean_space(source)
    # The template already prints this label.  Remove it anywhere in a
    # legacy/editorial value before looking at the events, not only at the
    # beginning; old slot edits could contain it twice in one paragraph.
    source=re.sub(r'обстоятельства\s+нарушения\s*[:—–-]\s*','',source,flags=re.I)
    if not source:
        return None
    unpaid=bool(re.search(
        r'\bнеоплат\w*\s+оказан\w*\s+услуг|'
        r'\b(?:деньг\w*|оплат\w*|плат[её]ж\w*|остаток)\b.{0,80}\bне\s+(?:поступил\w*|оплачен\w*|перечислен\w*|произв\w*|вн[её]с\w*|заплат\w*)',source,re.I))
    if not unpaid:
        return None
    result='Оплата оказанных услуг не поступила.'
    contact_events=[]
    for sentence in source_sentences(source):
        if re.search(r'\b(?:направлял\w*|направлен\w*|обращал\w*|обратил\w*|писал\w*|требован\w*)\b', sentence, re.I):
            contact_events.append(sentence.strip(' .'))
    if contact_events:
        for event in dict.fromkeys(contact_events):
            result += ' ' + event[:1].upper() + event[1:] + '.'
    if (re.search(r'\bответа?\s+(?:нет|не\s+получ\w*)\b|\bответ\s+не\s+получ\w*\b',source,re.I)
            and not re.search(r'\bответа?\s+(?:нет|не\s+получ\w*)\b|\bответ\s+не\s+получ\w*\b',
                              ' '.join(contact_events), re.I)):
        result+=' Ответ на обращение не получен.'
    return result


def _normalize_debt_services_editorial(state, fields):
    """Collapse repeated non-payment wording in the service-debt slot.

    A semantic editor may preserve both ``оплата не поступила`` and
    ``оплата остатка не поступила`` even though they describe the same event.
    The trusted template owns the label, so keep one official sentence and
    retain any distinct dated contact events.
    """
    if state.get('scenario') != 'pretense_debt_services':
        return
    item = fields.get('facts', {})
    if item.get('status') != 'filled' or not item.get('value'):
        return
    normalized = _service_violation_sentence(str(item['value']))
    if normalized:
        item['value'] = normalized
        item['origin'] = 'services_violation_composition'


def _compose_debt_pretense_presentation(state,fields):
    """Keep every debt pretense's factual slots non-repeating at export."""
    scenario=state.get('scenario')
    if scenario not in DEBT_PRETENSE_SCENARIOS:
        return
    raw={key:_clean_space(source_text(state,key)) for key in state.get('fields',{})}
    # Lists retain their item boundaries. Narrative whitespace normalization
    # would merge separate attachments before the numbering pass.
    attachments=source_text(state,'attachments') if 'attachments' in state['fields'] else ''
    _compose_attachment_list(state,fields,attachments)
    if scenario=='pretense_debt_loan':
        from app.services.document_case_composition import _money
        transfer=_loan_transfer_sentence(raw.get('transfer',''),_money(raw['amount']) if raw.get('amount') else '')
        if transfer:_set_presentation(fields,'transfer',transfer.replace('ответчику','заёмщику'))
        if re.search(r'платежи.{0,40}не поступали|ничего не возвращено',raw.get('payments',''),re.I):
            _set_presentation(fields,'payments','не поступали')
    if scenario!='pretense_debt_services':
        return
    editorial = state.get('draft_fields') or {}
    agreement=_services_agreement_reference(raw.get('agreement',''))
    if agreement and not editorial.get('agreement'):
        _set_presentation(fields,'agreement',agreement,origin='services_agreement_reference')
    performance_source=raw.get('performance') or raw.get('agreement','')
    performance=_service_performance_sentence(
        performance_source,
        ' '.join(value for value in (raw.get('performance',''),raw.get('agreement','')) if value),
        raw.get('recipient',''),
    )
    if performance and not editorial.get('performance'):
        _set_presentation(fields,'performance',performance,origin='services_performance_composition')
    due=_loan_due_phrase(raw.get('due_date',''))
    if due and not editorial.get('due_date'):
        _set_presentation(fields,'due_date',due,origin='services_due_date_reference')
    facts=_service_violation_sentence(raw.get('facts',''))
    if facts and not editorial.get('facts'):
        _set_presentation(fields,'facts',facts,origin='services_violation_composition')


def _compose_debt_pretense_calculated_request(state, fields):
    """Put a confirmed pre-trial calculation into the operative demand.

    Formula intake owns the arithmetic and keeps its transparent trace in the
    calculation/additional-claims slot.  A pretension still needs a separate
    operative request.  When a dense answer leaves that slot empty, export
    used to contain the calculation but no demand at all.  This adapter only
    transfers already calculated ledger items; it does not infer a rate,
    legal basis, date or amount.
    """
    scenario = state.get('scenario')
    if scenario not in DEBT_PRETENSE_SCENARIOS:
        return
    plan = state.get('calculation_plan') or {}
    if plan.get('status') not in {'calculated', 'confirmed', 'complete'}:
        return
    items = [
        item for item in _confirmed_plan_items(state)
        if item.get('include_in_recovery_total', True)
        and item.get('kind') not in {'state_duty', 'claim_price_reference'}
    ]
    principal = next((item for item in items if item.get('kind') in {'principal', 'damage'}), None)
    if principal is None:
        return
    from app.services.document_case_composition import _money

    principal_labels = {
        'pretense_debt_loan': 'основной долг по договору займа',
        'pretense_debt_rent': 'задолженность по арендной плате',
        'pretense_debt_services': 'основной долг по оплате оказанных услуг',
        'pretense_debt_supply': 'задолженность по договору поставки',
    }
    request_item = state.get('fields', {}).get('requests', {})
    request_sources = [
        *(reversed(state.get('user_turns') or ())),
        request_item.get('evidence'), request_item.get('original'), state.get('request'),
    ]
    source_request = next(
        (str(value) for value in request_sources
         if isinstance(value, str) and re.search(
             r'\b(?:взыскать|оплатить|погасить|требую\s+взыск)\b', value, re.I)),
        '',
    )
    verb = 'взыскать' if re.search(r'\bвзыск\w*\b', source_request, re.I) else 'оплатить'
    clauses = [verb + ' ' + principal_labels.get(scenario, 'основной долг') +
               ' в размере ' + _money(principal['value'])]
    labels = {
        'interest': 'проценты за пользование чужими денежными средствами',
        'penalty': 'договорную неустойку',
        'contract_penalty': 'договорную неустойку',
        'consumer_penalty': 'неустойку',
        'labor_compensation': 'компенсацию за задержку выплаты',
        'alimony_penalty': 'неустойку по алиментам',
        'expenses': 'подтверждённые расходы',
        'valuation': 'расходы на оценку',
        'representative_cost': 'расходы на представителя',
    }
    for item in items:
        if item is principal:
            continue
        kind = str(item.get('kind') or '')
        label = labels.get(kind, str(item.get('label') or 'дополнительную сумму').lower().rstrip('.'))
        clauses.append(label + ' в размере ' + _money(item['value']))
    total = plan.get('recovery_total')
    if total is None:
        total = sum((Decimal(str(item['value'])) for item in items), Decimal('0'))
    text = 'Требую ' + ' и '.join(clauses) + '. Общая сумма требований составляет ' + _money(total) + '.'
    current = fields.get('requests', {})
    fields['requests'] = {
        **current,
        'status': 'filled',
        'value': text,
        'origin': 'calculation_plan_composition',
        'error': None,
    }


def _confirmed_plan_items(state):
    """Read both the legacy ledger and the new formula plan defensively.

    The plan is intentionally data-driven.  This adapter accepts the stable
    item shape used by the registry without coupling document composition to
    a particular formula implementation.  Only a calculated/confirmed item
    can become an operative monetary demand.
    """
    items=[]
    plan=state.get('calculation_plan',{})
    if isinstance(plan,dict):
        plan_status=plan.get('status')
        if plan_status in {'calculated','confirmed','complete'}:
            items.extend(plan.get('items') or [])
        for rule in plan.get('rules') or []:
            if isinstance(rule,dict) and rule.get('status') in {'calculated','confirmed','complete'}:
                items.extend(rule.get('items') or [])
    ledger=state.get('calculation_ledger',{})
    if not items and isinstance(ledger,dict) and ledger.get('status')=='confirmed':
        items.extend(ledger.get('items') or [])
    stable=[]
    primary_kinds={'principal','damage'}

    def flag(value,default):
        """Accept old JSON booleans without treating the string ``false`` as true."""
        if value is None:return default
        if isinstance(value,str):return value.strip().lower() not in {'0','false','no','нет'}
        return bool(value)

    for item in items:
        if not isinstance(item,dict):
            continue
        value=item.get('value')
        try:
            Decimal(str(value))
        except (InvalidOperation,TypeError,ValueError):
            continue
        # The registry uses ``include_*``; tolerate an earlier experimental
        # spelling in persisted chats.  A state duty is a procedural payment,
        # not a monetary prayer against the opposing party, unless a future
        # dedicated reimbursement rule says otherwise.
        kind=str(item.get('kind') or 'other')
        default_price=kind not in {'state_duty','court_cost','claim_price_reference'}
        default_recovery=kind not in {'state_duty','claim_price_reference'}
        candidate={'kind':kind,'label':str(item.get('label') or 'Дополнительная сумма'),
                   'value':str(value),
                   'include_in_claim_price':flag(item.get('include_in_claim_price',item.get('included_in_claim_price')),default_price),
                   'include_in_recovery_total':flag(item.get('include_in_recovery_total'),default_recovery)}
        # A legacy plan can retain both the ordinary amount as ``principal``
        # and the same repair cost as ``damage``.  It is one primary monetary
        # demand, unlike two equal ancillary costs with different purposes.
        mirrored_primary=any(
            old['kind'] in primary_kinds and candidate['kind'] in primary_kinds
            and Decimal(old['value'])==Decimal(candidate['value'])
            for old in stable
        )
        if not mirrored_primary and not any(old['kind']==candidate['kind'] and Decimal(old['value'])==Decimal(candidate['value']) for old in stable):
            stable.append(candidate)
    return stable


def _compose_consumer_calculated_request(state, fields):
    """Put confirmed consumer penalty amounts into the operative request.

    The formula ledger historically stored the transparent calculation in
    ``additional_claims``.  That is useful as an audit paragraph, but the
    final request must also name the exact penalty and the total amount.  This
    presentation step keeps the calculation intact and adds one concise,
    source-bound prayer without asking the editor to copy numbers.
    """
    scenario = state.get('scenario') or ''
    if not scenario.startswith('pretense_consumer'):
        return
    items = [
        item for item in _confirmed_plan_items(state)
        if item.get('include_in_recovery_total', True)
        and item.get('kind') != 'state_duty'
    ]
    if not items or not any(item.get('kind') in {
        'consumer_penalty', 'penalty', 'interest', 'moral', 'expenses',
        'valuation', 'labor_compensation', 'alimony_penalty',
    } for item in items):
        return
    from app.services.document_case_composition import _money
    raw_request = str(state.get('fields', {}).get('requests', {}).get('value') or '')
    opener = 'Требую' if re.match(r'\s*требу\w*\b', raw_request, re.I) else 'Прошу'
    principal = next((item for item in items if item.get('kind') in {'principal', 'damage'}), None)
    if principal is None:
        amount = state.get('fields', {}).get('amount', {})
        if amount.get('status') == 'filled' and amount.get('value'):
            principal = {'kind': 'principal', 'value': amount['value']}
    if principal is None:
        return
    return_action = bool(re.search(r'\b(?:вернут\w*|возврат\w*|верн\w*|вернуть|возвратить)\b', raw_request, re.I))
    clauses = [
        ('вернуть' if return_action else 'взыскать') + ' ' + _money(principal['value']),
    ]
    labels = {
        'consumer_penalty': 'неустойку',
        'penalty': 'неустойку',
        'interest': 'проценты за пользование чужими денежными средствами',
        'moral': 'компенсацию морального вреда',
        'expenses': 'подтверждённые расходы',
        'valuation': 'расходы на оценку',
        'labor_compensation': 'компенсацию за задержку выплаты',
        'alimony_penalty': 'неустойку по алиментам',
    }
    for item in items:
        kind = str(item.get('kind') or '')
        if kind in {'principal', 'damage', 'state_duty'}:
            continue
        label = labels.get(kind, str(item.get('label') or 'дополнительную сумму').lower().rstrip('.'))
        clauses.append('взыскать ' + label + ' в размере ' + _money(item['value']))
    total = state.get('calculation_plan', {}).get('recovery_total')
    if total is None:
        total = sum((Decimal(str(item['value'])) for item in items), Decimal('0'))
    value = opener + ' ' + ' и '.join(clauses) + '. Общая сумма требований составляет ' + _money(total) + '.'
    current = fields.get('requests', {})
    fields['requests'] = {
        **current,
        'status': 'filled',
        'value': value,
        'origin': 'calculation_plan_composition',
        'error': None,
    }
    calculation = fields.get('additional_claims', {})
    if calculation.get('status') == 'filled' and str(calculation.get('origin') or '').startswith('calculation_'):
        calculation['value'] = re.sub(
            r'^\s*Требую\s+уплатить\s*:\s*',
            'Расчёт суммы требования: ',
            str(calculation.get('value') or ''),
            flags=re.I,
        )


def _money_requests_for_debt_claim(state,fields):
    """Build the monetary prayers once from typed/confirmed calculations.

    Raw user prose such as "взыскать долг, проценты и расходы" is evidence
    of intent, but it is not a calculation.  The principal is always derived
    from the typed amount; a regulated item is added only after the shared
    calculation plan has confirmed its value.
    """
    from app.services.document_case_composition import _money
    scenario=state['scenario'];amount=fields.get('amount',{})
    if amount.get('status')!='filled' or not amount.get('value'):
        return None
    actions={
        'claim_debt_loan':'основную задолженность по договору займа',
        'claim_debt_rent':'задолженность по арендной плате',
        'claim_debt_services':'основную задолженность по оплате оказанных услуг',
        'claim_debt_supply':'задолженность по договору поставки',
    }
    result=['Взыскать с ответчика в пользу истца '+actions[scenario]+' в размере '+_money(amount['value'])+'.']
    for item in _confirmed_plan_items(state):
        if item['kind'] in {'principal','damage','state_duty','claim_price_reference'} or not item.get('include_in_recovery_total',True):
            continue
        money=_money(item['value'])
        if item['kind']=='interest':
            result.append('Взыскать проценты за пользование чужими денежными средствами в размере '+money+'.')
        elif item['kind']=='penalty':
            result.append('Взыскать неустойку в размере '+money+'.')
        elif item['kind'] in {'expenses','valuation'}:
            label='судебные расходы' if item['kind']=='expenses' else 'расходы на оценку'
            result.append('Взыскать '+label+' в размере '+money+'.')
        elif item['kind']=='moral':
            result.append('Взыскать компенсацию морального вреда в размере '+money+'.')
        else:
            result.append('Взыскать '+item['label'].lower().rstrip('.')+' в размере '+money+'.')
    return '\n'.join(result)


def _confirmed_calculation_text(state,fields):
    """Render a plan-led calculation without trusting a conversational slot."""
    from app.services.document_case_composition import _money
    # State duty is a procedural payment, not a sum requested from the
    # opposing party.  It belongs in its own requisites block and must never
    # enter the equation headed "Расчёт денежных требований".  The same rule
    # keeps a claim-price reference out of a recovery calculation.
    items=[item for item in _confirmed_plan_items(state)
           if item['kind'] not in {'state_duty','claim_price_reference'}
           and item.get('include_in_recovery_total',True)]
    if not items:
        return None
    parts=[]
    for item in items:
        parts.append(item['label']+' — '+_money(item['value']))
    total=sum((Decimal(item['value']) for item in items),Decimal('0'))
    if total<=0:
        return None
    expression=' + '.join(_money(item['value']).removesuffix(' рублей') for item in items)
    return 'Расчёт заявленных денежных требований: '+'; '.join(parts)+'. Итого: '+expression+' = '+_money(total)+'.'


def _compose_debt_claim_presentation(state,fields):
    """Give every debt-claim template one source-bound chronology.

    Older sessions often contain an entire opening story in several fields.
    This is a presentation-only composition: original answers remain intact
    in state, while the document receives each proven fact in one suitable
    slot rather than repeating it under "facts", "agreement" and "pretrial".
    """
    if state.get('scenario') not in DEBT_CLAIM_SCENARIOS:
        return
    raw={key:_clean_space(source_text(state,key)) for key in state.get('fields',{})}
    # Repair persisted chats too: a one-word absence is not a requisite and
    # must never be printed below a postal address.
    for key in ('sender_details','recipient_details','party_details'):
        if _is_absence_reply(raw.get(key,'')):
            _set_presentation(fields,key,None,status='unknown',origin='absence_normalization')
    if _is_absence_reply(raw.get('other_participants','')):
        _set_presentation(fields,'other_participants',None,status='not_applicable',origin='absence_normalization')

    if state['scenario']=='claim_debt_loan':
        combined=' '.join(raw.get(key,'') for key in ('agreement','transfer','due_date','pretrial','facts'))
        from app.services.document_case_composition import _money
        amount=(state.get('loan_facts') or {}).get('principal') or fields.get('amount',{}).get('value')
        formatted_amount=_money(amount) if amount else ''
        agreement=_loan_agreement_sentence(raw.get('agreement') or combined)
        if agreement:
            _set_presentation(fields,'agreement',agreement)
        transfer=_loan_transfer_sentence(raw.get('transfer') or combined,formatted_amount)
        if transfer:
            _set_presentation(fields,'transfer',transfer)
        due=_loan_due_phrase(raw.get('due_date') or combined)
        if due:
            _set_presentation(fields,'due_date',due)
        payments=fields.get('payments',{})
        if not (state.get('loan_facts') or {}).get('payments') and (
                payments.get('status')=='not_applicable' or _is_absence_reply(raw.get('payments',''))
                or re.search(r'\bне\s+вернул\w*\b|\bплатеж\w*\s+не\s+было\b|'
                             r'\bпусть\s+вс[её].{0,25}\b(?:верн|возвращ)',raw.get('payments',''),re.I)):
            # The surrounding template already says "Фактически полученные в
            # счёт возврата платежи".  Store a phrase here so the final
            # sentence is grammatical rather than a label followed by another
            # complete sentence.
            _set_presentation(fields,'payments','не поступали')
        pretrial=_loan_pretrial_sentence(raw.get('pretrial') or combined)
        if pretrial:
            _set_presentation(fields,'pretrial',pretrial)

    attachments=source_text(state,'attachments') if 'attachments' in state['fields'] else ''
    _compose_attachment_list(state,fields,attachments)

    # A field may have been completed from the opening description, then a
    # later question received the same narrative again.  Prefer the named
    # chronology and remove only a near-verbatim duplicate from the residual
    # facts slot.  The comparison intentionally uses source evidence, never
    # model-edited copy.
    facts=raw.get('facts','')
    structured=[raw.get(key,'') for key in ('agreement','transfer','performance','property','goods','due_date','payments','pretrial')]
    if facts and _repeats_structured_debt_facts(facts,structured):
        _set_presentation(fields,'facts',None,status='not_applicable',origin='duplicate_structured_fact')
    requests=_money_requests_for_debt_claim(state,fields)
    if requests:
        _set_presentation(fields,'requests',requests,origin='typed_request_composition')
    service_calculation = fields.get('calculation', {})
    if service_calculation.get('origin') == 'service_balance_arithmetic' and service_calculation.get('status') == 'filled':
        # Keep the audited subtraction and its operand provenance intact.
        return
    calculation=_confirmed_calculation_text(state,fields)
    loan = state.get('loan_facts') or {}
    if state['scenario'] == 'claim_debt_loan' and loan.get('principal') and loan.get('payments'):
        from app.services.document_case_composition import _money
        principal = Decimal(loan['principal'])
        paid = sum(Decimal(payment['amount']) for payment in loan['payments'])
        if paid <= principal:
            subtraction = _money(principal) + ' − ' + _money(paid) + ' = ' + _money(principal - paid) + '.'
            extra = any(item['kind'] not in {'principal', 'damage', 'state_duty', 'claim_price_reference'}
                        for item in _confirmed_plan_items(state))
            calculation = subtraction + ('\n' + calculation if calculation and extra else '')
    if calculation and 'calculation' in fields:
        _set_presentation(fields,'calculation',calculation,origin='calculation_plan_composition')


def _compose_damage_property_presentation(state, fields):
    """Keep a legacy multi-fact answer out of a short property paragraph.

    The raw interview answer stays untouched for provenance.  This is a
    render-time repair for saved chats created before the intake splitter was
    added; it also protects exports if a remote factual extractor returns the
    full user message for the active property field.
    """
    if state.get('scenario') != 'claim_damage_property':
        return
    source = source_text(state, 'property') if 'property' in state.get('fields', {}) else ''
    if not source:
        return
    from app.services.document_form_intake import damage_property_phrase, is_dense_damage_narrative
    if not is_dense_damage_narrative(source):
        return
    compact = damage_property_phrase(source)
    if compact:
        _set_presentation(fields, 'property', compact, origin='multi_fact_property_presentation')


def _compose_appraisal_cost(fields, plan):
    """Give the paid expense one evidence paragraph and one monetary prayer."""
    from app.services.document_case_composition import _money
    from app.services.document_flood_facts import ASSESSMENT_LOSS_QUALIFIER
    from app.services.document_source_quotes import source_sentences

    costs = [item for item in plan.get('items', ()) if item.get('include_in_recovery_total')
             and (item.get('kind') == 'valuation' or not item.get('include_in_claim_price'))]
    if len(costs) != 1 or costs[0].get('kind') != 'valuation':
        return
    expense = fields.get('litigation_costs', {})
    requests = fields.get('requests', {})
    if expense.get('status') != 'filled' or requests.get('status') != 'filled':
        return
    as_loss = costs[0].get('include_in_claim_price')
    qualifier = r'\s+' + ASSESSMENT_LOSS_QUALIFIER if as_loss else ''
    covered_demand = re.compile(
        r'(?:прошу\s+(?:суд\s+)?)?(?:взыскать|возместить)\s+'
        r'(?:(?:стоимость\s+ремонта|ущерб)\s+и\s+)?(?:расходы\s+на\s+оценку|стоимость\s+оценки)'
        + qualifier + r'[.! ]*', re.I)
    proofs = [line for line in source_sentences(expense.get('value') or '') if not covered_demand.fullmatch(line)]
    if not proofs or any(re.search(r'\b(?:прошу|требую|взыскать|возместить)\b', line, re.I) for line in proofs):
        return
    existing = fields.get('evidence', {})
    evidence = source_sentences(existing['value']) if existing.get('status') == 'filled' and existing.get('value') else []
    _set_presentation(fields, 'evidence', '\n'.join(dict.fromkeys(evidence + proofs)), origin='calculation_plan_composition')
    prayers = [line for line in source_sentences(requests['value']) if not covered_demand.fullmatch(line)]
    label = 'убытки в виде расходов на оценку' if as_loss else 'расходы на оценку ущерба'
    prayers.append('Взыскать с ответчика ' + label + ' в размере ' + _money(costs[0]['value']) + '.')
    _set_presentation(fields, 'requests', '\n'.join(prayers), origin='calculation_plan_composition')
    _set_presentation(fields, 'litigation_costs', None, status='not_applicable', origin='already_rendered_fact')


def _normalize_consumer_wrapped_slots(state, fields):
    """Normalize consumer slots against the literal source before rendering.

    The document assets own the prefixes (``Оплата подтверждается...`` and
    ``Товар приобретён для...``).  A cached/model editorial value must not be
    allowed to repeat those prefixes or replace a rich source quote with a
    generic word such as ``товара``.
    """
    if 'consumer' not in state.get('scenario', ''):
        return
    from app.services.document_consumer_facts import (
        best_consumer_source,
        consumer_purchase_sentence,
        consumer_status_fragment,
        payment_evidence_fragment,
    )
    raw_fields = state.get('fields', {})
    for key, normalizer in (
        ('purchase', consumer_purchase_sentence),
        ('consumer_status', consumer_status_fragment),
        ('payment_evidence', payment_evidence_fragment),
    ):
        stored = raw_fields.get(key, {})
        if stored.get('status') != 'filled':
            continue
        # For a role-specific evidence slot the value is already the result
        # of source-bound classification.  The longer ``evidence`` quote can
        # be an attachment sentence containing unrelated documents; choosing
        # it here would undo the classification immediately before DOCX
        # export (for example, "чек" would become "чек, заказ, акт...").
        source = (
            stored.get('value')
            if key == 'payment_evidence' and stored.get('value')
            else best_consumer_source(stored, key)
        )
        if not source:
            continue
        product = None
        if key == 'purchase':
            category = raw_fields.get('goods_category', {})
            product = category.get('value') if category.get('status') == 'filled' else None
        value = normalizer(source, product) if key == 'purchase' else normalizer(source)
        if value:
            fields[key] = {
                **fields.get(key, stored),
                'status': 'filled',
                'value': value,
                'origin': 'source_bound_consumer_presentation',
            }


def form_presentation_fields(state):
    # Export is also a safety boundary for old/legacy states.  Run the narrow
    # contact-vs-payment repair on the presentation copy so a stale chat can
    # never put a phone number into a payment-requisites paragraph.
    state = deepcopy(state)
    from app.services.document_explicit_facts import repair_contact_payment_fields
    repair_contact_payment_fields(state)
    fields=deepcopy(state['fields'])
    from app.services.document_scenarios import SCENARIOS
    labels={f.key:f.label for f in SCENARIOS[state['scenario']].fields}
    # These values exist solely to guide the questionnaire (for example,
    # whether a court order was requested).  They must not become a narrative
    # paragraph or a bracketed placeholder in an older DOCX asset.
    for key in _package(state).get('intake_only_fields',[]):
        if key in fields:
            fields[key]={**fields[key], 'status':'not_applicable', 'value':None,
                         'origin':'intake_only_metadata'}
    for key in form_narrative_keys(state):
        candidate=state.get('draft_fields',{}).get(key)
        if candidate:fields[key]['value']=candidate
        elif (key in state.get('form_review_fields', ()) or
              fields.get(key, {}).get('status') != 'filled' or not fields.get(key, {}).get('value')):
            from app.services.document_fact_provenance import missing_data_placeholder
            fields[key].update(value=missing_data_placeholder(labels[key]),origin='unverified_draft_slot')
    # A legacy editor can copy the document title into the agreement slot.
    # Normalize this after draft_fields are applied so the downloaded DOCX is
    # protected even when the provider returned the title echo as a valid
    # source-bound edit rather than using the deterministic fallback.
    scenario_key = state['scenario']
    if scenario_key in {'pretense_rent_deposit', 'claim_rent_deposit'}:
        agreement = fields.get('agreement', {})
        if agreement.get('status') == 'filled' and agreement.get('value'):
            from app.services.document_drafting import canonical_editorial
            normalized = canonical_editorial('agreement', str(agreement['value']), scenario_key)
            if normalized:
                agreement['value'] = normalized
    if scenario_key == 'pretense_tourism_refund':
        agreement = fields.get('agreement', {})
        if agreement.get('status') == 'filled' and agreement.get('value'):
            from app.services.document_drafting import canonical_editorial
            normalized = canonical_editorial('agreement', str(agreement['value']), scenario_key)
            if normalized:
                agreement['value'] = normalized
    _normalize_consumer_wrapped_slots(state, fields)
    # Attachments are a list slot even when the source-bound extractor keeps
    # the user's answer as one phrase.  Normalize it for every form family,
    # not only debt templates, so a consumer answer such as «чек и видео» is
    # rendered as separate applications rather than as a missing field.
    if 'attachments' in state.get('fields', {}):
        _compose_attachment_list(state, fields, source_text(state, 'attachments'))
    for key in requisite_keys(state):
        stored=fields.get(key,{})
        if stored.get('status')!='filled':continue
        value=clean_requisite(key,stored['value'])
        if value is None:stored.update(status='review_required',value=None)
        else:
            if key in {'sender_details','recipient_details','party_details'}:
                pair=re.fullmatch(r'(\d{1,2}[./]\d{1,2}[./]\d{4})\s+([А-ЯЁ][А-Яа-яЁё -]+)[. ]*',value)
                if pair:value='Дата рождения: '+pair[1]+'\nМесто рождения: '+pair[2].strip(' .')
            stored['value']=value
    key=state['scenario']
    if key=='power_of_attorney' and fields.get('recipient',{}).get('status')=='filled':
        from app.services.document_authority_facts import recipient_accusative
        fields['recipient']['value']=recipient_accusative(state)
    # The operative amount comes from the typed source field, never a model's
    # summary.  Some DOCX assets intentionally mark ``amount`` as
    # intake-only because the number is rendered inside the calculation or
    # operative request.  At this point the presentation copy has already
    # hidden those intake-only fields, so reading from it would silently drop
    # a confirmed amount from every affected form.
    amount=state.get('fields',{}).get('amount',{})
    money_actions={
        'claim_debt_loan':'основную задолженность по договору займа',
        'claim_debt_rent':'задолженность по арендной плате',
        'claim_debt_services':'основную задолженность по оплате оказанных услуг',
        'claim_debt_supply':'основную задолженность по договору поставки',
        'claim_rent_deposit':'невозвращённый обеспечительный платёж',
        'claim_damage_flood':'возмещение имущественного ущерба от залива квартиры',
        'claim_damage_property':'возмещение имущественного ущерба',
        'claim_consumer_late_delivery':'возврат предварительной оплаты за товар',
        'claim_consumer_defective_goods':'возврат уплаченной за товар суммы',
        'claim_labor_salary':'невыплаченную заработную плату',
    }
    if key in money_actions and amount.get('status')=='filled':
        from app.services.document_case_composition import _money
        base='Взыскать с ответчика в пользу истца '+money_actions[key]+' в размере '+_money(amount['value'])+'.'
        current=fields.get('requests',{});text=current.get('value') or ''
        # Preserve genuinely additional requests. A generic principal-only
        # request is already represented by the complete operative clause.
        primary=bool(re.search(r'долг|средств|деньг|возмещ|ущерб|зарплат|заработн|обеспечител|депозит|взыск|верну|возврат|оплат|выплат',source_text(state,'requests') if 'requests' in state['fields'] else '',re.I))
        extra=bool(re.search(r'процент|неустойк|морал|расход|штраф|компенсац|иные|дополнител|обязать|запрет|признать|предоставить|устранить|извин',text,re.I))
        if primary and not re.search(r'не (?:взыск|треб|верну)',text,re.I):
            fields['requests']={**current,'status':'filled','value':base+('\n'+text if extra else ''),'origin':'typed_request_composition'}
    if 'consumer' in key and amount.get('status')=='filled':
        request=state['fields'].get('requests',{}).get('value') or ''
        if re.fullmatch(r'\s*(?:(?:прошу|хочу|требую)\s+)?(?:возврат (?:оплаты|денег|уплаченной суммы)|вернуть (?:деньги|оплату|уплаченную сумму))[.! ]*',request,re.I):
            from app.services.document_presentation import format_money
            fields['requests']={**fields.get('requests',{}),'status':'filled','value':'Прошу вернуть уплаченную сумму в размере '+format_money(amount['value'])+' рублей.','origin':'typed_request_composition'}
    if 'consumer' in key:
        _compose_consumer_evidence(state, fields)
        _compose_consumer_calculated_request(state, fields)
        from app.services.document_editorial_grammar import clarify_consumer_wording
        for field in ('seller_response', 'requests'):
            item = fields.get(field, {})
            if item.get('status') == 'filled' and item.get('value'):
                item['value'] = clarify_consumer_wording(field, item['value'])
        purchase=state.get('fields',{}).get('purchase',{})
        # A missing purchase date does not erase the already supplied item
        # and price from an explicitly requested draft.
        if purchase.get('status')=='incomplete' and (purchase.get('error') or '').startswith('Когда приобретён товар?'):
            candidate=local_candidate('purchase',purchase.get('value') or '', 'sentence',key)
            if candidate:
                fields['purchase']={**purchase,'status':'filled', 'value':candidate+' Дата приобретения: [дата покупки].'}
    if key in {'order_alimony','claim_alimony_share'}:
        share=fields.get('share',{}).get('value') or ''
        fraction=re.search(r'\b(\d+)\s*/\s*(\d+)\b',share)
        child=fields.get('children',{}).get('value') or '[сведения о ребёнке]'
        start=fields.get('start',{}).get('value') or '[начало взыскания]'
        if re.search(r'настоящего времени|сейчас|обращени|подачи',start,re.I):start='со дня обращения в суд'
        if fraction:
            prefix='Выдать судебный приказ, которым взыскать с должника в пользу взыскателя' if key=='order_alimony' else 'Взыскать с ответчика в пользу истца'
            text=prefix+' алименты на содержание несовершеннолетнего ребёнка (сведения: '+child.rstrip(' .')+') в размере '+fraction[1]+'/'+fraction[2]+' заработка и иного дохода обязанного родителя, начиная '+start.rstrip(' .').lower()+', до достижения ребёнком совершеннолетия.'
            fields['requests']={**fields.get('requests',{}),'status':'filled','value':text,'origin':'typed_request_composition'}
    # Do this last: a debt calculation is composed from typed monetary facts
    # and a confirmed plan, so it must not be overwritten by a raw request
    # that happens to mention the same principal debt.
    _compose_debt_claim_presentation(state,fields)
    _compose_debt_pretense_presentation(state,fields)
    _normalize_debt_services_editorial(state, fields)
    _compose_debt_pretense_calculated_request(state,fields)
    payments = fields.get('payments', {})
    if (payments.get('status') == 'filled' and payments.get('value')
            and any('Фактически полученные в счёт возврата платежи: {{payments}}.' in block.get('text', '')
                    for block in _package(state).get('blocks', []))):
        # The template owns the final full stop.  Keep full stops between
        # multiple source-bound events, but avoid a doubled ``..`` at export.
        payments['value'] = payments['value'].rstrip(' .')
    pretrial = state.get('fields', {}).get('pretrial', {})
    if pretrial.get('pending_dispatch_date') and pretrial.get('status') == 'filled':
        statement = fields.get('pretrial', {}).get('value') or pretrial['value']
        _set_presentation(fields, 'pretrial', statement.rstrip(' .') +
                          '. Дата направления претензии: ____________________.')
    _compose_damage_property_presentation(state,fields)
    if key == 'claim_damage_flood':
        plan = state.get('calculation_plan') or {}
        if (plan.get('status') == 'calculated' and plan.get('claim_price_total') and plan.get('recovery_total')
                and fields.get('claim_price', {}).get('status') == 'filled'):
            from app.services.document_case_composition import _money
            price = plan['claim_price_total']
            recovery = plan['recovery_total']
            if Decimal(recovery) > Decimal(price):
                # The tariff still uses the unmodified price of claim in state.
                fields['claim_price']['value'] = _money(price) + '\nВсего к взысканию с учётом расходов: ' + _money(recovery)
        from app.services.document_addresses import postal_phrase
        ownership = re.fullmatch(r'(?:я\s+)?(?:являюсь\s+)?(собственница|собственник|собственницей|собственником)\s+(.+)',
                                 (state['fields'].get('property_right', {}).get('value') or '').strip(), re.I)
        if ownership and postal_phrase(ownership[2]) == (fields.get('property_address', {}).get('value') or ''):
            owner = 'собственница' if ownership[1].casefold() in {'собственница', 'собственницей'} else 'собственник'
            fields['property_right']['value'] = f'Я {owner} повреждённой квартиры.'
        primary = ['facts', 'damage_object']
        if fields.get('restoration', {}).get('value') in {'частично восстановлено', 'не восстановлено'}:
            primary.append('restoration_estimate')
        _remove_repeated_sentences(fields, 'evidence', primary)
        if plan.get('status') == 'calculated':
            _compose_appraisal_cost(fields, plan)
    if key=='contract_work':
        from app.services.document_contract_facts import TERM_KEYS
        replacements={'исполнитель':'Подрядчик','исполнителя':'Подрядчика','исполнителю':'Подрядчику','исполнителем':'Подрядчиком'}
        for field_key in TERM_KEYS:
            item=fields.get(field_key,{})
            if item.get('value'):
                item['value']=re.sub(r'\bисполнител(?:ь|я|ю|ем)\b',lambda m:replacements[m[0].lower()],item['value'],flags=re.I)
    _normalize_payment_facts_amount_echo(state, fields)
    _dedupe_presentation_sentences(fields)
    # Cross-slot deduplication must run on the presentation copy as well as
    # the text preview: DOCX templates render each field independently.
    _dedupe_across_presentation_fields(fields, state)
    return align_narrator_gender(fields,state)
