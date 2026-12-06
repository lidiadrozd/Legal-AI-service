"""Literal consumer facts shared by consumer letters and claims.

Keep the user's wording as evidence. Product classification here is ordinary
vocabulary, never a determination of the product's statutory legal category.
"""
import re
from copy import deepcopy
from datetime import date

from app.services.document_source_quotes import source_sentences
from app.services.document_money_tokens import MONEY_PATTERN, money_token_starts_here

_RECEIPT_PRESENT = re.compile(
    r'\b(?:(?:есть|имеется|сохранился)\s+(?:кассов\w*\s+|электронн\w*\s+)?чек|'
    r'(?:кассов\w*\s+|электронн\w*\s+)?чек\s+(?:есть|имеется|сохранился|имеются|сохранились)|'
    r'чек\b[^.!?]{0,80}\b(?:есть|имеется|имеются|сохранился|сохранились)\b)',
    re.I,
)
_RECEIPT_ABSENT = re.compile(
    r'\b(?:чека\s+нет|нет\s+(?:кассов\w*\s+|электронн\w*\s+)?чека|'
    r'(?:кассов\w*\s+|электронн\w*\s+)?чек\s+(?:не\s+сохранился|утерян|потерян))\b',
    re.I,
)

# A consumer delivery claim usually contains at least two different monetary
# roles in one answer: the contractual price and the amount actually paid in
# advance.  They must not be collapsed into the single ``amount`` slot that
# the legacy templates expose.
_PAID_MONEY_CONTEXT = re.compile(
    r'\b(?:предоплат\w*|аванс\w*|внес\w*|оплат\w*|уплат\w*|перечисл\w*|перевел\w*|'
    r'заплат\w*|отдал\w*|плат[её]ж\w*)\b',
    re.I,
)
_PRICE_MONEY_CONTEXT = re.compile(
    r'\b(?:цен\w*|стоимост\w*|полная\s+цен\w*|по\s+цен\w*)\b',
    re.I,
)
_CORRECTION_CONTEXT = re.compile(
    r'\b(?:исправь|замени|уточни|правильн\w*\s+сумм\w*|ошибк\w*\s+в\s+сумм\w*)\b',
    re.I,
)

_CONSUMER_GOODS = re.compile(
    r'\b(?:холодильн\w*|телевизор\w*|стиральн\w*\s+машин\w*|посудомоечн\w*\s+машин\w*|'
    r'пылесос\w*|микроволнов\w*\s+печ\w*|ноутбук\w*|телефон\w*|смартфон\w*|'
    r'планшет\w*|монитор\w*|фотоаппарат\w*|компьютер\w*|(?:электрическ\w*\s+)?чайник\w*|'
    r'диван\w*|мебел\w*|кроват\w*|шкаф\w*|кресл\w*|стол\w*|стул\w*|матрас\w*|товар\w*)\b',
    re.I,
)

_NUMERIC_DATE = re.compile(r'\b(\d{1,2})[./](\d{1,2})[./](\d{2,4})\b')
_PURCHASE_VERB = re.compile(r'\b(?:купил[аи]?|куплен[аоы]?|приобр[её]л[аи]?|приобрет[её]н[аоы]?|заказал[аи]?|заказан[аоы]?)\b', re.I)
_PURCHASE_SELLER = re.compile(
    r'\b(?:в|у)\s+(?:магазин\w*\s+)?((?:ООО|АО|ПАО|ЗАО|ОАО)\s*[«"][^»"\n]+[»"])', re.I,
)
_QUOTED_NAME = r'(?:«[^»\n]{1,100}»|"[^"\n]{1,100}")'
_RECEIPT_LOCATOR = re.compile(r'\bв\s+(?:(электронн\w*|кассов\w*)\s+)?чеке\b', re.I)
_UNCERTAIN_RECEIPT = re.compile(r'\b(?:если|возможно|кажется|например|вроде|допустим|не\s+(?:помню|уверен\w*))\b', re.I)
_SELLER_ON_RECEIPT = re.compile(
    r'^\s*[,:\-–—]?\s*(?:(?:в\s+качестве\s+продавца|продавцом|продавец)\s*'
    r'(?:(?:указан[ао]?|значится|записан[ао]?)\s*)?|(?:указан|значится)\s+продавец\s*)[:\-–—]?\s*'
    r'((?:ООО|АО|ПАО|ЗАО|ОАО)\s*' + _QUOTED_NAME + r')', re.I)
_BUYER_CLAUSE = re.compile(r',\s*(?:но|однако|а)\s+(?=(?:я\s+)?(?:хочу|прошу|требую)\b)', re.I)
_STORE_REPLY = re.compile(r'\b(?:продавец|магазин|в\s+магазине)\s+(?:предложил|отказал|согласился|ответил|принял)\w*\b', re.I)
_DOCUMENT_REQUEST_SENTENCE = re.compile(
    r'^\s*(?:составь(?:те)?|подготовь(?:те)?|нуж(?:ен|на|но)|'
    r'прошу\s+составить|помоги(?:те)?\s+составить)\b.*?'
    r'\b(?:иск(?:овое)?|претензи|заявлени|жалоб)\w*\b.*',
    re.I | re.S,
)


def _consumer_clean_text(value: str) -> str:
    return re.sub(r'\s+', ' ', str(value or '')).strip(' .;')


def _is_document_request_sentence(value: str) -> bool:
    """Do not turn the user's document title into a case fact.

    The opening command is part of routing, not evidence.  It used to be fed
    into the product/defect collector and produced values such as
    ``смартфона`` and ``Составь исковое заявление ...`` in factual slots.
    Only a standalone command is ignored; a command followed by a real
    chronology is still parsed sentence by sentence.
    """
    text = _consumer_clean_text(value)
    if not text or not _DOCUMENT_REQUEST_SENTENCE.fullmatch(text):
        return False
    # A single sentence can contain a command and a fact.  Keep it when it
    # carries an explicit transaction, party, date, amount or requested act.
    return not bool(re.search(
        r'\b(?:потребител\s*[—–:-]|продавец\s*[—–:-]|истец\s*[—–:-]|'
        r'ответчик\s*[—–:-]|договор\s*(?:№|номер)|\d{1,2}[./]\d{1,2}[./]\d{2,4}|'
        r'\d[\d\s]*\s*руб|требую\b|прилож\w*\b|оплат\w*\b|'
        r'купил\w*\b|куплен\w*\b|заказал\w*\b|перечисл\w*\b|'
        r'направлен\w*\b|получил\w*\s+(?:требован|претензи)\w*\b)'
        , text, re.I))


def consumer_status_fragment(source: str) -> str | None:
    """Return only the purpose fragment expected after a template wrapper.

    Consumer templates contain text such as ``Товар приобретён для
    {{consumer_status}}``.  The source-bound extractor can legitimately keep
    the complete sentence as evidence, but the export slot must contain only
    the complement after ``для``.  Keeping this conversion deterministic also
    prevents a model from copying the wrapper into the slot.
    """
    text = _consumer_clean_text(source)
    if not text:
        return None
    if re.search(
        r'^\s*(?:оплата|плат[её]ж|предоплата|аванс|стоимость|цена)\b.*\b(?:оплачен\w*|внесен\w*|перечислен\w*|картой|переводом)\b',
        text, re.I,
    ):
        return None
    if re.fullmatch(r'(?:да,?\s*)?лежать', text, re.I):
        return 'личного использования для отдыха'
    text = re.sub(
        r'^(?:товар|работа|услуга|приобретение)\s+(?:был\s+)?'
        r'(?:приобрет\w*|заказ\w*|использовал[аи]сь)\s+',
        '', text, flags=re.I,
    )
    text = re.sub(r'^приобретени[ея]\s+(?:товара|работы|услуги)\s+', '', text, flags=re.I)
    text = re.sub(r'^для\s+', '', text, flags=re.I)
    text = re.sub(r'^(?:да|нет)\s*[,;:]\s*', '', text, flags=re.I)
    simple_purpose = {
        'дома': 'домашнего использования',
        'себя': 'личного использования',
        'семьи': 'семейного использования',
        'личных': 'личных нужд',
        'семейных': 'семейных нужд',
        'в домашних целях': 'домашнего использования',
    }.get(text.casefold().strip(' .;'))
    if simple_purpose:
        return simple_purpose
    # A saved answer may still contain the complete wrapper sentence after a
    # failed editorial pass.  Extract its purpose rather than printing it
    # after the template's own words.
    purpose = _USE_PURPOSE.search(text) if '_USE_PURPOSE' in globals() else None
    if not purpose:
        purpose = re.search(
            r'\bдля\s+(?:личн\w*(?:\s*,?\s*не\s+предпринимательск\w*)?\s+'
            r'(?:нужд|пользовани\w*|использовани\w*)|дома|себя|семьи|'
            r'предпринимательской\s+деятельности|перепродажи|бизнеса)\b',
            text, re.I,
        )
    if purpose:
        text = re.sub(r'^для\s+', '', purpose[0], flags=re.I)
        compact = text.casefold().strip(' .;')
        text = {
            'дома': 'домашнего использования',
            'для дома': 'домашнего использования',
            'себя': 'личного использования',
            'семьи': 'семейного использования',
        }.get(compact, text)
    # Party/address declarations belong to the requisites ledger.  They must
    # never leak into the purpose slot when an older cached answer contains a
    # whole dense opening message.
    if re.search(
        r'^\s*(?:потребител\w*|продавц\w*|покупател\w*|истц\w*|ответчик\w*|'
        r'исполнител\w*|заказчик\w*|наймодател\w*|нанимател\w*|адрес)\s*[—–:-]',
        text, re.I,
    ):
        return None
    # A failed extraction may put an unrelated request, purchase or payment
    # sentence in this phrase slot.  It is safer to omit that slot than to
    # print a sentence after the template's own words.
    if re.search(
        r'\b(?:требую|прошу|хочу|купил\w*|куплен\w*|приобр[её]л\w*|заказ\w*|'
        r'оплат\w*|перечисл\w*|договор\w*|заказ\s*№|руб\w*|адрес\w*)\b',
        text, re.I,
    ):
        return None
    text = re.sub(r'\s+', ' ', text).strip(' .;')
    return text or None


def payment_evidence_fragment(source: str) -> str | None:
    """Return evidence names, without the sentence supplied by the template."""
    text = _consumer_clean_text(source)
    if not text:
        return None
    # A receipt sentence may also contain a packaging name or a seller
    # correction.  In the payment-evidence slot the document needs the fact
    # that a receipt exists; the seller belongs to the recipient slot and the
    # full source remains available as evidence.
    receipt_kind, receipt_seller = receipt_parties(text)
    if receipt_kind and receipt_seller:
        return receipt_kind
    text = re.sub(
        r'^(?:оплата|плат[её]ж)\s+(?:подтвержда(?:ется|ется)|подтверждена|'
        r'подтвержд[её]н)\s+(?:следующими\s+сведениями\s+и\s+документами|'
        r'следующими\s+документами|документами|сведениями)\s*[:—-]?\s*',
        '', text, flags=re.I,
    )
    text = re.sub(r'^подтверждение\s+оплаты\s*[:—-]?\s*', '', text, flags=re.I)
    text = re.sub(
        r'^(?:к\s+(?:иску|претензии|заявлению|документу)\s+)?'
        r'(?:приложу|прилагаю)\s+', '', text, flags=re.I,
    )
    text = re.sub(r'^(?:есть|имеется|имеются|сохранил[аи]?|сохранились)\s+', '', text, flags=re.I)
    text = re.sub(r'\s+(?:есть|имеется|имеются|сохранил[аи]?|сохранились)$', '', text, flags=re.I)
    text = _consumer_clean_text(text)
    return (text[:1].lower() + text[1:]) if text else None


def payment_method_fragment(source: str) -> str | None:
    """Extract only an explicit refund method from a rich user sentence.

    Payment *evidence* (a receipt/card transfer) and the requested *refund
    method* are different facts.  This helper is intentionally conservative:
    an ordinary sentence such as ``Оплата произведена картой`` must not be
    mistaken for a return instruction.
    """
    text = _consumer_clean_text(source)
    if not text:
        return None
    same = re.search(
        r'\b(?:тем|таким)\s+же\s+способом(?:\s*,?\s*которым\s+была\s+произведена\s+оплата)?\b',
        text, re.I,
    )
    if same:
        return 'тем же способом оплаты'
    if re.fullmatch(r'(?:переводом\s+|перечислением\s+)?на\s+(?:ту\s+же\s+)?(?:банковскую\s+)?карт\w*', text, re.I):
        return 'на ту же банковскую карту' if re.search(r'ту\s+же', text, re.I) else 'на банковскую карту'
    if re.fullmatch(r'банковским\s+переводом|переводом|перечислением|наличными', text, re.I):
        return 'наличными' if re.fullmatch(r'наличными', text, re.I) else 'банковским переводом'
    if not re.search(
        r'\b(?:вернут\w*|возврат\w*|получ\w*|перечисл\w*|перевест\w*|'
        r'верн\w*|способ\w*)\b', text, re.I,
    ):
        return None
    if re.search(r'\b(?:на\s+)?(?:ту|эту)\s+же\s+(?:банковск\w*\s+)?карт\w*\b', text, re.I):
        return 'на ту же банковскую карту'
    if re.search(r'\b(?:переводом|перечислением)\b[^.!?;]{0,35}\bкарт\w*\b', text, re.I):
        return 'переводом на банковскую карту'
    if re.search(r'\bналичн\w*\b', text, re.I):
        return 'наличными'
    if re.search(r'\b(?:банковск\w*\s+)?перевод\w*\b|\bперечисл\w*\b', text, re.I):
        return 'банковским переводом'
    if re.search(r'\bна\s+(?:банковскую\s+)?карт\w*\b', text, re.I):
        return 'на банковскую карту'
    return None


def _service_object_genitive(value: str) -> str:
    """Put common repair objects into the case used after ``ремонт``."""
    text = _consumer_clean_text(value)
    replacements = (
        (r'\bстиральн(?:ая|ую|ой)\s+машин(?:а|у|ы|ой)\b', 'стиральной машины'),
        (r'\bпосудомоечн(?:ая|ую|ой)\s+машин(?:а|у|ы|ой)\b', 'посудомоечной машины'),
        (r'\bмикроволнов(?:ая|ую|ой)\s+печ(?:ь|ь?)\b', 'микроволновой печи'),
        (r'\bтелевизор(?:а|у|ом)?\b', 'телевизора'),
        (r'\bхолодильник(?:а|у|ом)?\b', 'холодильника'),
        (r'\bноутбук(?:а|у|ом)?\b', 'ноутбука'),
        (r'\bпланшет(?:а|у|ом)?\b', 'планшета'),
        (r'\bсмартфон(?:а|у|ом)?\b', 'смартфона'),
        (r'\bтелефон(?:а|у|ом)?\b', 'телефона'),
        (r'\bкомпьютер(?:а|у|ом)?\b', 'компьютера'),
        (r'\bавтомобил(?:ь|я|ю|ем)\b', 'автомобиля'),
    )
    for pattern, replacement in replacements:
        if re.search(pattern, text, re.I):
            return re.sub(pattern, replacement, text, count=1, flags=re.I)
    return text


def service_description_fragment(source: str) -> str | None:
    """Extract a repair subject from a dense service-order message.

    A response to the service-subject question often says only that an item
    was handed to a service centre.  The subject is still explicit in that
    sentence.  This source-bound fallback prevents an editorial model from
    replacing it with an unrelated noun such as ``ремонт квартиры``.
    """
    text = _consumer_clean_text(source)
    if not text:
        return None
    for sentence in source_sentences(text):
        explicit = re.search(
            r'\b(?P<kind>ремонт\w*|чистк\w*|диагностик\w*|установк\w*|'
            r'обслуживан\w*)\s+(?P<object>[^.!?;,]+?)(?=\s+(?:стоил\w*|стоит\w*|'
            r'обош[её]л\w*|оплачен\w*|заказан\w*|выполнен\w*)\b|[,.;!?]|$)',
            sentence, re.I,
        )
        if explicit:
            prefix = sentence[:explicit.start()].casefold()
            if re.search(r'\b(?:после|стоимость|цена|срок)\b', prefix, re.I):
                continue
            phrase = _consumer_clean_text(explicit[0])
            if re.search(r'\b\d{1,2}[./]\d{1,2}[./]\d{2,4}\b', phrase):
                continue
            # The opening request can contain the word «ремонт», but it is
            # routing/instruction text, not the object handed to the service:
            # «... за некачественный ремонт и взыскании неустойки».  Do not
            # let that phrase outrank the later factual handover sentence.
            if re.search(
                r'\b(?:претензи\w*|требован\w*|возврат\w*|взыскан\w*|'
                r'неустойк\w*|некачествен\w*|компенсац\w*|деньг\w*)\b',
                phrase, re.I,
            ):
                continue
            return phrase
    if not re.search(r'\bремонт\w*\b', text, re.I):
        return None
    handed = re.search(
        r'\bпередан[аи]?\s+(?P<object>[^.!?;,]+?)(?=\s*,|\s*\.|$)',
        text, re.I,
    )
    if not handed:
        return None
    object_text = _consumer_clean_text(handed['object'])
    object_text = re.sub(r'^(?:в|на)\s+', '', object_text, flags=re.I)
    if not object_text or re.search(r'\b(?:заказ|квитанци|номер)\b', object_text, re.I):
        return None
    return 'ремонт ' + _service_object_genitive(object_text)


def defect_evidence_fragment(source: str) -> str | None:
    """Render a short evidence list in nominative case and sentence style."""
    text = _consumer_clean_text(source)
    if not text:
        return None
    items = _attachment_items(text) if '_attachment_items' in globals() else []
    if not items:
        return None
    normalized = []
    replacements = (
        (r'^переписк[ауеы]$', 'переписка'),
        (r'^фотографи[юя]$', 'фотографии'),
        (r'^фото$', 'фотографии'),
        (r'^видеозапис[ьи]$', 'видеозапись'),
        (r'^видео$', 'видеозапись'),
        (r'^акт\s+при[её]м(?:а|у)$', 'акт приёма'),
        (r'^акт\s+осмотр(?:а|у)$', 'акт осмотра'),
        (r'^акт\s+диагностик(?:и|у)$', 'акт диагностики'),
    )
    for item in items:
        value = _consumer_clean_text(item)
        for pattern, replacement in replacements:
            if re.fullmatch(pattern, value, re.I):
                value = replacement
                break
        # A full sentence (for example, an explanation of what a photo can
        # prove) needs prose editing, not noun-list case conversion.
        if re.search(r'\b(?:есть|имеет|имеются|можно|нельзя|подтвержда|зафиксирован)\w*\b', value, re.I):
            return None
        if not re.search(r'\b(?:фотограф|фото|виде|переписк|акт|заключен|экспертиз|чек|заказ-наряд)\w*\b', value, re.I):
            return None
        normalized.append(value)
    if not normalized:
        return None
    if len(normalized) == 1:
        result = normalized[0]
    elif len(normalized) == 2:
        result = normalized[0] + ' и ' + normalized[1]
    else:
        result = ', '.join(normalized[:-1]) + ' и ' + normalized[-1]
    return result[:1].upper() + result[1:]


_ATTACHMENT_ITEM_HEAD = (
    r'(?:кассов\w*\s+чек|электронн\w*\s+чек|чек\w*|'
    r'подтверждени\w*\s+(?:оплат\w*|перевод\w*|заказ\w*)|'
    r'документ\w*\s+об\s+оплат\w*|плат[её]жн\w*\s+поручен\w*|'
    r'банковск\w*\s+выписк\w*|квитанц\w*|акт\w*|фото\w*|'
    r'видео\w*|видеозапис\w*|переписк\w*|претензи\w*|'
    r'заключени\w*|экспертиз\w*|договор\w*|заказ\w*|гаранти\w*)'
)
_PAYMENT_ATTACHMENT_ITEM = re.compile(
    r'\b(?:кассов\w*\s+чек|электронн\w*\s+чек|чек\w*|'
    r'подтверждени\w*\s+(?:оплат\w*|перевод\w*)|'
    r'документ\w*\s+об\s+оплат\w*|плат[её]жн\w*\s+поручен\w*|'
    r'банковск\w*\s+выписк\w*|квитанц\w*\s+(?:об\s+)?оплат\w*)\b', re.I,
)
_DEFECT_ATTACHMENT_ITEM = re.compile(
    r'\b(?:акт\w*(?:\s+(?:осмотр\w*|диагностик\w*|при[её]м\w*|передач\w*))?|'
    r'фото\w*|видео\w*|видеозапис\w*|переписк\w*|претензи\w*|'
    r'заключени\w*|экспертиз\w*)\b', re.I,
)


def _attachment_items(source: str) -> list[str]:
    """Split an attachment answer without merging roles into one evidence quote."""
    text = re.sub(
        r'^(?:к\s+(?:претензии|иску|заявлению|документу)\s+)?'
        r'(?:приложу|прилагаю)\s+', '', str(source or '').strip(), flags=re.I,
    )
    text = re.sub(r'\s*(?:^|\n)\s*\d+[.)]\s*', '\n', text)
    text = re.sub(
        r'\s+и\s+(?=' + _ATTACHMENT_ITEM_HEAD + r'\b)', '\n', text, flags=re.I,
    )
    text = re.sub(r'\s*[,;]\s*', '\n', text)
    return [item.strip(' .') for item in text.splitlines() if item.strip(' .')]


def _attachment_role_fragment(source: str, role: str) -> str | None:
    """Return only attachment names supporting one semantic role.

    The complete list remains in ``attachments``.  Role-specific slots must
    not receive unrelated items such as a correspondence or an inspection
    act merely because they were mentioned in the same attachment sentence.
    """
    matcher = _PAYMENT_ATTACHMENT_ITEM if role == 'payment' else _DEFECT_ATTACHMENT_ITEM
    selected = []
    for item in _attachment_items(source):
        if not matcher.search(item):
            continue
        normalized = re.sub(r'\s+', ' ', item).strip(' .')
        marker = normalized.casefold()
        if marker not in {value.casefold() for value in selected}:
            selected.append(normalized)
    if not selected:
        return None
    return ', '.join(selected)


def consumer_purchase_sentence(source: str, product: str | None = None) -> str | None:
    """Make a complete purchase paragraph while preserving literal facts.

    ``purchase`` is inserted as a standalone body block, unlike phrase slots.
    This helper removes facts that have their own later blocks (delivery
    breach, correspondence and purpose) and turns a label-shaped answer into
    a normal sentence.  It never manufactures a price, date or seller.
    """
    text = _consumer_clean_text(source)
    if not text or re.fullmatch(r'(?:приобрет[её]нн?ый\s+)?товар:?\s*товар', text, re.I):
        text = ''
    if text:
        # A rich answer can contain the whole chronology.  The purchase block
        # receives only the order/transfer/payment part; defect, usage,
        # correspondence and remedy belong to their own slots.  Splitting on
        # the first known phrase was too brittle: it left fragments such as
        # "Заказан 03.11... передала ... Машина используется ...".
        clauses = [part.strip(' .;') for part in source_sentences(text)]
        kept = []
        for clause in clauses:
            is_purchase = re.search(
                r'\b(?:передал[аи]?|сдал[аи]?|заказал[аи]?|приобр[её]л[аи]?|купил[аи]?|'
                r'куплен[аоы]?|приобрет[её]н[аоы]?|дата\s+приобретения|заказ-наряд|заказ\s*№|договор\w*\s*№|сервисн\w*\s+центр|'
                r'ремонт\w*\s+(?:я\s+)?(?:оплатил|заказал)|оплатил[аи]?)\b',
                clause, re.I,
            )
            is_noise = re.search(
                r'\b(?:использу(?:ется|ется)|снова\s+перестал|неисправност|теч\w*|'
                r'обращал[аи]?|позвонил[аи]?|письм\w*|переписк\w*|осмотр\w*|'
                r'повторн\w*\s+ремонт|срок\s+и\s+результат|исполнитель\s+сообщил|'
                r'оплатил[аи]?|заплатил[аи]?|кассов\w*\s+чек|подтверждени\w*\s+оплат)\b', clause, re.I,
            )
            if is_purchase and not is_noise:
                kept.append(clause)
        if kept:
            text = '. '.join(kept)
        else:
            text = re.split(
                r'(?=\b(?:согласованн\w*\s+срок|по\s+состоянию\s+на|'
                r'товар\s+приобретал[аи]сь\s+для)\b)',
                text, maxsplit=1, flags=re.I,
            )[0].strip(' .;')
        text = re.sub(r'^товар\s*:\s*', '', text, flags=re.I).strip(' .;')
    if not text and product:
        text = _consumer_clean_text(product)
    if not text:
        return None
    # A short noun answer is still valid source data; the body block needs a
    # predicate, but the action is limited to the explicit fact that it was a
    # purchase/order, not a new legal conclusion.
    if re.fullmatch(r'(?:модульн\w*\s+)?[А-Яа-яЁёA-Za-z0-9«»"-]+(?:\s+[А-Яа-яЁёA-Za-z0-9«»"-]+){0,8}', text) and not re.search(
            r'\b(?:приобр[её]н|купил|купила|заказан|заказала|покупк|передан|доставлен)\w*\b', text, re.I):
        # A bare product name is not evidence that a purchase occurred.  It
        # may be an answer about the item only, or merely a correction to an
        # earlier question.  Add a predicate only when the same source also
        # contains an explicit order/payment context.
        if not re.search(r'\b(?:заказ\w*\s*(?:№|номер)?\s*[A-ZА-Я0-9]|цен\w*|стоимост\w*|предоплат\w*|аванс\w*)\b', text, re.I):
            return None
        text = 'Заказан ' + text
    elif re.match(r'^покупк\w*\s+', text, re.I):
        text = re.sub(r'^покупк\w*\s+', 'Приобретён ', text, flags=re.I)
    elif re.match(r'^\d{1,2}[./]\d{1,2}[./]\d{2,4}\b', text):
        # The date-led wording already describes the event.  Prefixing it
        # with "Заказан" creates the malformed output seen in exports.
        text = text[:1].upper() + text[1:]
    else:
        first = re.match(r'(?P<head>[^.!?]+)(?P<tail>[.!?].*)$', text)
        if (first and re.search(r'\b(?:заказ|стоимость|предоплат|аванс|цен)\w*\b', first['tail'], re.I)
                and not re.search(r'\b(?:приобр[её]н|купил|купила|заказан|заказала|покупк|передан|доставлен)\w*\b', first['head'], re.I)):
            head = first['head'].strip()
            text = 'Заказан ' + head[:1].lower() + head[1:] + first['tail']
    text = text[:1].upper() + text[1:]
    return text.rstrip(' .') + '.'


def _consumer_source_candidates(item: dict) -> list[str]:
    values = []
    if not isinstance(item, dict):
        return values
    for key in ('value', 'original', 'evidence'):
        value = item.get(key)
        if isinstance(value, str) and value.strip():
            values.append(value)
    for value in item.get('source_quotes') or ():
        if isinstance(value, str) and value.strip():
            values.append(value)
    return list(dict.fromkeys(values))


def best_consumer_source(item: dict, key: str) -> str:
    """Choose the richest user-bound quote when a legacy editor lost detail."""
    candidates = _consumer_source_candidates(item)
    if not candidates:
        return ''
    if item.get('origin') in {'llm_user_quote', 'purchase_date_answer'} and item.get('value'):
        return item['value']
    def score(value: str) -> tuple[int, int, int]:
        lowered = value.casefold()
        if key == 'purchase':
            return (
                4 * len(re.findall(MONEY_PATTERN, value, re.I))
                + 4 * len(re.findall(r'\b\d{1,2}[./]\d{1,2}[./]\d{2,4}\b', value))
                + (4 if re.search(r'\b(?:заказ|договор)\w*\s*(?:№|номер)?\s*[A-ZА-Я0-9]', value, re.I) else 0)
                + (3 if _CONSUMER_GOODS.search(value) else 0)
                - (10 if re.search(r'\bписал[аи]?\s+выше\b|\bпосмотр[иел]??\s+выше\b', value, re.I) else 0),
                len(value),
                1 if not re.search(r'\?', value) else 0,
            )
        if key == 'consumer_status':
            return (3 if re.search(r'\bдля\b|личн\w*|семейн\w*|предпринимател', lowered) else 0,
                    len(value), 1 if not re.search(r'\?', value) else 0)
        if key == 'payment_evidence':
            return (3 if re.search(r'чек|подтверждени|квитанц|перевод|договор', lowered) else 0,
                    len(value), 1 if not re.search(r'\?', value) else 0)
        return (0, len(value), 1 if not re.search(r'\?', value) else 0)
    return max(candidates, key=score)


def receipt_parties(sentence):
    """Identify a seller only when the receipt explicitly assigns that role."""
    locator = _RECEIPT_LOCATOR.search(sentence)
    if (not locator or '?' in sentence or _UNCERTAIN_RECEIPT.search(sentence)
            or _RECEIPT_ABSENT.search(sentence) or re.search(r'\bне\s*$', sentence[:locator.start()], re.I)):
        return None, None
    after = sentence[locator.end():]
    if not re.search(r'\b(?:продавц\w*|продавец|указан\w*|значится|написан\w*)\b', after, re.I):
        return None, None
    kind = locator[1] or ''
    receipt = ('электронный чек' if kind.lower().startswith('электронн') else
               'кассовый чек' if kind else 'чек')
    match = _SELLER_ON_RECEIPT.match(after)
    if not match or re.match(r'\s*(?:/|[,;]?\s*(?:(?:или|либо)\b|(?:и\s+)?(?:ООО|АО|ПАО|ЗАО|ОАО)\b))',
                             after[match.end():], re.I):
        return receipt, None
    return receipt, match[1]


def consumer_role_quote(key, quote, evidence, source):
    """Check a model's literal snippet against the roles assigned by its source sentence."""
    if key in {'payment', 'payment_method', 'payment_details'}:
        if (re.search(r'\b(?:за)?платил[аи]?\b|\bоплатил[аи]?\b', evidence, re.I)
                and not re.search(r'\b(?:возврат|верн|возвращ)\w*\b|'
                                  r'\b(?:прошу|хочу)\s+(?:перечислить|получить|перевести)\b|'
                                  r'\bна\s+(?:(?:эту|ту)\s+(?:же\s+)?)?карту,?\s+с\s+которой\b', evidence, re.I)):
            return None
    if key not in {'seller', 'recipient', 'goods_category', 'facts', 'seller_response', 'requests'}:
        return quote, evidence
    for sentence in source_sentences(source):
        if quote.casefold() not in sentence.casefold():
            continue
        if key in {'facts', 'seller_response', 'requests'}:
            parts = _BUYER_CLAUSE.split(sentence, maxsplit=1)
            if len(parts) == 2 and _STORE_REPLY.search(parts[0]):
                return (parts[-1] if key == 'requests' else parts[0]), sentence
            continue
        locator = _RECEIPT_LOCATOR.search(sentence)
        if not locator:
            if (key in {'recipient', 'seller'} and re.search(r'\bна\s+(?:коробке|упаковке|этикетке)\b', sentence, re.I)
                    and not re.search(r'\b(?:продавец|продавц\w*|продавал\w*)\b', sentence, re.I)):
                return None
            continue
        _, seller = receipt_parties(sentence)
        if key == 'goods_category':
            if (quote == sentence or re.fullmatch(r'(?:ООО|АО|ПАО|ЗАО|ОАО)\s*' + _QUOTED_NAME, quote, re.I)):
                return None
        elif seller:
            return seller, sentence
        elif (re.search(r'\b(?:продавцом|продавца|продавец)\b', sentence, re.I)
              and ('?' in sentence or _UNCERTAIN_RECEIPT.search(sentence) or _RECEIPT_ABSENT.search(sentence)
                   or re.search(r'\b(?:не|или|либо)\b|/', sentence, re.I)
                   or _SELLER_ON_RECEIPT.match(sentence[locator.end():]))):
            return None
    return quote, evidence
_USE_PURPOSE = re.compile(
    r'\bдля\s+(?:дома|себя|семьи|личн\w*(?:\s*,?\s*не\s+предпринимательск\w*)?\s+'
    r'(?:и\s+семейн\w*\s+)?(?:нужд|целей|пользовани\w*|использовани\w*)|'
    r'предпринимательской деятельности|перепродажи|бизнеса)\b', re.I,
)
_MODEL_BOUNDARY = re.compile(
    r'\b\d{1,2}(?:[./]\d{1,2}[./]\d{2,4}|\s+(?:января|февраля|марта|апреля|мая|июня|'
    r'июля|августа|сентября|октября|ноября|декабря))\b|'
    r'\s+(?:в|во|у|от|на|по|за|ценой|стоимостью|приобр[её]л\w*|купил\w*)\s+|[,;!?\n]',
    re.I,
)


def _product_model(product, source: str) -> str | None:
    """Keep model tokens together without treating a following calendar day as a model suffix."""
    tail = source[product.end():].lstrip()
    tail = re.sub(r'^(?:марка|модель|марки|модели)\s*[:—-]?\s+', '', tail, flags=re.I)
    quoted = re.match(r'(«[^»\n]{1,80}»|"[^"\n]{1,80}")', tail)
    if quoted:
        return quoted[0]
    label = _MODEL_BOUNDARY.split(tail, maxsplit=1)[0].strip(' .')
    if re.fullmatch(r'[A-Za-zА-ЯЁ][\w+-]*(?:\s+(?:[A-Za-zА-ЯЁ0-9][\w+-]*)){0,6}', label):
        if any(char.isdigit() for char in label) or len(label.split()) > 1:
            return label
    return None


def _named_product(source):
    return next((m for m in _CONSUMER_GOODS.finditer(source)
                 if not m[0].casefold().startswith('товар')), None)


def _consumer_category_field(available):
    """Use the universal form's category slot when no product slot exists."""
    if 'goods_category' in available:
        return 'goods_category'
    if 'category' in available:
        return 'category'
    return None


def _purchase_date_error(source: str) -> str | None:
    """Validate a purchase date without discarding the user's chronology."""
    match = _NUMERIC_DATE.search(source or '')
    if match:
        day, month, raw_year = match.groups()
        year = int(raw_year)
        if len(raw_year) == 2:
            year += 2000
        try:
            parsed = date(year, int(month), int(day))
        except ValueError:
            parsed = None
        if parsed is None or parsed.year < 1900 or parsed.year > date.today().year + 100:
            return ('Дата покупки выглядит невозможной. Сохранил остальные сведения о покупке. '
                    'Проверьте дату и укажите полный год, например: 08.09.2026. '
                    'Пример не является вашими данными.')
        return None
    words = re.search(
        r'\b(\d{1,2})\s+(января|февраля|марта|апреля|мая|июня|июля|августа|'
        r'сентября|октября|ноября|декабря)\s+(\d{4})(?:\s*года)?\b', source or '', re.I)
    if words:
        months = {
            'января': 1, 'февраля': 2, 'марта': 3, 'апреля': 4, 'мая': 5, 'июня': 6,
            'июля': 7, 'августа': 8, 'сентября': 9, 'октября': 10, 'ноября': 11, 'декабря': 12,
        }
        try:
            parsed = date(int(words[3]), months[words[2].lower()], int(words[1]))
        except ValueError:
            parsed = None
        if parsed is None or parsed.year < 1900 or parsed.year > date.today().year + 100:
            return ('Дата покупки выглядит невозможной. Сохранил остальные сведения о покупке. '
                    'Проверьте дату и укажите полный год, например: 08.09.2026. '
                    'Пример не является вашими данными.')
        return None
    return ('Когда приобретён товар? Укажите дату покупки; название товара и продавца повторять не нужно. '
            'Если дата неизвестна, так и напишите.')


def _active_purchase_answer(state, text: str) -> bool:
    """Whether a short turn is the literal answer to the purchase question.

    People normally omit the verb in this reply ("8.09.2026 в магазине ...")
    because the question already says what was purchased.  Requiring another
    "купила" made the deterministic collector miss the answer and left a gap
    whenever the provider was unavailable or conservative.
    """
    if (state.get('last_questions') or [None])[0] != 'purchase':
        return False
    if not re.search(r'\b\d{1,2}[./]\d{1,2}[./]\d{2,4}\b|\b\d{1,2}\s+[а-яё]+\s+\d{4}\b', text, re.I):
        return False
    return bool(_CONSUMER_GOODS.search(text) or re.search(r'\b(?:магазин|продавц|заказ|приобр|купил)\w*\b', text, re.I))


def complete_purchase_date(state, previous, reply):
    """A date-only reply completes the purchase already identified in the preceding question."""
    from dataclasses import replace
    from app.services.document_scenarios import SCENARIOS
    from app.services.document_workflow import normalize_field

    if (previous.get('status') != 'incomplete' or not previous.get('value')
            or previous.get('error') != _purchase_date_error(previous['value'])
            or 'purchase' in state.get('narrative_conflicts', {})):
        return
    spec = next(f for f in SCENARIOS[state['scenario']].fields if f.key == 'purchase')
    day = reply.strip().rstrip('.')
    iso, error = normalize_field(replace(spec, kind='date'), day)
    if error:
        return
    value = previous['value']
    if old_date := _NUMERIC_DATE.search(value):
        value = value[:old_date.start()] + day + value[old_date.end():]
    else:
        value = value.rstrip(' .') + '. Дата приобретения — ' + date.fromisoformat(iso).strftime('%d.%m.%Y') + '.'
    sources = [previous.get('evidence'), *(previous.get('source_quotes') or ()), reply]
    state['fields']['purchase'] = {**previous, 'value': value, 'status': 'filled', 'error': None,
                                  'origin': 'purchase_date_answer', 'source_quotes': list(dict.fromkeys(s for s in sources if s))}


def _purchase_subject(state) -> str | None:
    """Return only a product explicitly named earlier in this conversation."""
    # ``collect_explicit_facts`` appends the current answer before this
    # collector runs.  Inspect every available source; a date-only answer is
    # skipped naturally, while the earlier drafting request still contributes
    # its explicitly named product.
    sources = [*state.get('user_turns', []), state.get('request', '')]
    for source in reversed(sources):
        match = _CONSUMER_GOODS.search(source or '')
        if match and match[0].casefold() != 'товар':
            value = match[0]
            canonical = (
                ('холодильн', 'холодильник'), ('стиральн', 'стиральная машина'),
                ('посудомоечн', 'посудомоечная машина'), ('микроволнов', 'микроволновая печь'),
                ('телевизор', 'телевизор'), ('пылесос', 'пылесос'), ('ноутбук', 'ноутбук'),
                ('смартфон', 'смартфон'), ('телефон', 'телефон'),
                ('планшет', 'планшет'), ('монитор', 'монитор'), ('фотоаппарат', 'фотоаппарат'),
                ('компьютер', 'компьютер'),
            )
            lowered = value.casefold()
            return next((name for stem, name in canonical if stem in lowered), value)
    return None


def receipt_evidence(text: str) -> str | None:
    """Return the literal sentence in which the user says a receipt exists."""
    for sentence in source_sentences(text or ''):
        sentence = sentence.strip()
        if not _RECEIPT_ABSENT.search(sentence) and receipt_parties(sentence)[0]:
            return sentence
        present = _RECEIPT_PRESENT.search(sentence)
        if not present or _RECEIPT_ABSENT.search(sentence):
            continue
        if '?' not in sentence:
            return sentence
        # A person can answer and ask for guidance in one turn: "Есть чек,
        # а какие реквизиты указать?".  Keep the assertion before the comma,
        # but do not turn an actual question such as "чек есть?" into a fact.
        question = sentence.find('?')
        separator = re.search(r'[,;.]', sentence[present.end():question])
        if present.start() == 0 and separator:
            return sentence[:present.end()]
    return None


def _consumer_money_candidates(text: str) -> list[dict]:
    """Return money tokens with their literal semantic role.

    The template has one historical ``amount`` field, but the source may
    contain both a product price and a prepayment.  This small source-bound
    pass does not invent a value: it only labels a token using nearby words
    from the same sentence.  The contextual extractor remains responsible for
    the complete narrative; this is a guard against assigning the first
    number in a sentence to the wrong field.
    """
    candidates = []
    for sentence in source_sentences(text or ''):
        for match in re.finditer(MONEY_PATTERN, sentence, re.I):
            if not money_token_starts_here(sentence, match.start()):
                continue
            left = sentence[max(0, match.start() - 100):match.start()]
            right = sentence[match.end():match.end() + 100]
            context = f'{left} {right}'
            paid_match = _PAID_MONEY_CONTEXT.search(context)
            price_match = _PRICE_MONEY_CONTEXT.search(left)
            # "Не оплатила 10 000" is not evidence of a paid amount.
            negative_paid = bool(re.search(
                r'\bне\s+(?:' + _PAID_MONEY_CONTEXT.pattern + r')', context, re.I
            ))
            if paid_match and not negative_paid:
                role = 'paid'
            elif price_match:
                role = 'price'
            else:
                role = 'unspecified'
            candidates.append({
                'value': match[0],
                'evidence': sentence,
                'role': role,
            })
    return candidates


def _preferred_paid_amount(text: str) -> dict | None:
    """Choose an explicitly paid/prepaid amount only when its role is clear."""
    candidates = _consumer_money_candidates(text)
    paid = list(dict.fromkeys(item['value'] for item in candidates if item['role'] == 'paid'))
    if len(paid) == 1:
        return next(item for item in candidates if item['role'] == 'paid' and item['value'] == paid[0])
    if len(candidates) == 1:
        return candidates[0]
    return None


def preserve_richer_consumer_value(key: str, existing: dict, incoming: str) -> bool:
    """Prevent a short follow-up from replacing a richer source-bound answer."""
    if not isinstance(existing, dict) or existing.get('status') != 'filled':
        return False
    if not isinstance(incoming, str) or not incoming.strip() or _CORRECTION_CONTEXT.search(incoming):
        return False
    old = str(existing.get('value') or '')
    new = ' '.join(incoming.split())
    old_normalized = ' '.join(old.casefold().replace('ё', 'е').split())
    new_normalized = ' '.join(new.casefold().replace('ё', 'е').split())
    if len(new_normalized) >= len(old_normalized):
        return False
    if new_normalized and new_normalized in old_normalized:
        return True
    if key != 'purchase':
        return False
    # A purchase answer can be officially shortened only after preserving its
    # order number, dates and monetary roles.  If the incoming phrase lacks
    # such material, it is a confirmation, not a correction.
    old_dates = len(re.findall(r'\b\d{1,2}[./]\d{1,2}[./]\d{2,4}\b', old))
    new_dates = len(re.findall(r'\b\d{1,2}[./]\d{1,2}[./]\d{2,4}\b', new))
    old_money = len(re.findall(MONEY_PATTERN, old, re.I))
    new_money = len(re.findall(MONEY_PATTERN, new, re.I))
    old_order = bool(re.search(r'\b(?:заказ|договор)\w*\s*(?:№|номер)?\s*[A-ZА-Я0-9][\w/-]*', old, re.I))
    new_order = bool(re.search(r'\b(?:заказ|договор)\w*\s*(?:№|номер)?\s*[A-ZА-Я0-9][\w/-]*', new, re.I))
    return old_dates > new_dates or old_money > new_money or (old_order and not new_order)


def enforce_consumer_paid_amount(state: dict, text: str) -> bool:
    """Repair only an unambiguous price/prepayment role mismatch.

    This is a validation gate after contextual extraction, not a second
    narrative generator.  Explicit user corrections remain authoritative.
    """
    if 'consumer' not in state.get('scenario', ''):
        return False
    if not text or _CORRECTION_CONTEXT.search(text):
        return False
    candidate = _preferred_paid_amount(text)
    if not candidate:
        return False
    current = state.get('fields', {}).get('amount', {})
    if current.get('origin') in {'manual', 'manual_user', 'user_correction'}:
        return False
    from app.services.document_workflow import normalize_money
    target = normalize_money(candidate['value'])
    current_value = normalize_money(current.get('value') or '')
    # A price-only token must not replace an already identified payment.
    if candidate['role'] == 'price' and current_value and current_value != target:
        return False
    if current_value == target and current.get('status') == 'filled':
        return False
    from app.services.document_case_facts import set_field
    previous = deepcopy(current)
    if not set_field(state, 'amount', candidate['value'], candidate['evidence']):
        return False
    field = state['fields']['amount']
    field['origin'] = 'source_bound_payment_role'
    field['source_role'] = candidate['role']
    if previous:
        field['previous_value'] = previous.get('value')
        field['previous_evidence'] = previous.get('evidence')
        field['source_quotes'] = list(dict.fromkeys([
            *(previous.get('source_quotes') or []),
            *(x for x in (previous.get('evidence'), candidate['evidence']) if x),
        ]))
    return True


def _seller_field(state):
    from app.services.document_scenarios import SCENARIOS
    for spec in SCENARIOS[state['scenario']].fields:
        if (spec.key == 'seller'
                or (spec.key == 'recipient' and (
                    re.search(r'продавец|исполнитель', spec.label, re.I)
                    or 'consumer' in state.get('scenario', '')
                ))):
            return spec.key
    return None


def _product_at_seller(text):
    """A quoted item followed by a single identified company is two facts."""
    match = _PURCHASE_SELLER.search(text)
    if not match or text[match.end():].strip(' .'):
        return None
    product = text[:match.start()].strip()
    if re.fullmatch(_QUOTED_NAME, product):
        return product, match[1]
    return None


def collect_consumer_facts(state, text, put):
    if 'consumer' not in state.get('scenario', ''):
        return
    from app.services.document_money_tokens import find_money_quotes
    from app.services.document_explicit_facts import NAME
    from app.services.document_scenarios import SCENARIOS
    available = {spec.key for spec in SCENARIOS[state['scenario']].fields}

    # Consumer forms use two compatible vocabularies.  The pretense forms
    # expose focused slots (``consumer_status``, ``defect``,
    # ``goods_category``), while the universal court form uses
    # ``procedure``, ``defects`` and ``category``.  The extractor must not
    # silently discard a fact merely because the selected template uses the
    # other name.  Keep the mapping here, at the single source-bound intake
    # boundary, so both provider and offline paths write to the same ledger.
    source_put = put
    def put(key, value, evidence, status='filled'):
        target = key
        aliases = {
            'consumer_status': ('consumer_status', 'procedure'),
            'defect': ('defect', 'defects', 'violation', 'facts'),
            'goods_category': ('goods_category', 'category'),
            'defect_evidence': ('defect_evidence', 'evidence'),
            'payment_evidence': ('payment_evidence', 'evidence'),
        }
        for candidate in aliases.get(key, (key,)):
            if candidate in available:
                target = candidate
                break
        # The production writer accepts an optional status, while the small
        # source-bound writers used by unit tests intentionally expose the
        # original three-argument contract.  The consumer parser only emits
        # filled facts here, so the shorter call is the common safe shape.
        source_put(target, value, evidence)
    category_key = _consumer_category_field(available)
    if state['scenario'] == 'pretense_consumer_defective_service':
        _collect_service_facts(text, put)
    # Rich opening messages often assign both parties in one sentence
    # («Потребитель — ...; Продавец — ...»).  These labels are stronger than
    # the active question and must populate the party ledger immediately.
    company = r'(?:ООО|АО|ПАО|ЗАО|ОАО|ИП)\s*(?:«[^»\n]+»|"[^"\n]+")'
    labels = list(re.finditer(r'\b(потребител\w*|продав\w*)\s*[—–:-]\s*', text, re.I))
    for index, label in enumerate(labels):
        segment = text[label.end():labels[index + 1].start() if index + 1 < len(labels) else len(text)]
        if label[1].casefold().startswith('потребител'):
            party = re.match(r'(' + NAME + r')', segment.strip())
            field_key, address_key = 'sender', 'sender_address'
        else:
            party = re.match(r'(' + company + r'|' + NAME + r')', segment.strip(), re.I)
            field_key, address_key = _seller_field(state), 'recipient_address'
        if not party:
            continue
        party_value = party[1].strip(' .;,')
        if field_key:
            put(field_key, party_value, label[0] + party_value)
        address_source = source_sentences(segment)[0] if source_sentences(segment) else segment
        address = re.search(r'\bадрес\s*[:—-]\s*(.+)$', address_source, re.I | re.S)
        if address and address_key in available:
            address_value = address[1].strip(' .;,')
            if address_value:
                put(address_key, address_value, label[0] + address[0])
    receipt = receipt_evidence(text)
    if pair := _product_at_seller(text):
        seller_key = _seller_field(state)
        if seller_key and seller_key in state.get('last_questions', ()):
            put(seller_key, pair[1], text)
            put('goods_category', pair[0], text)
    # ``Составь исковое заявление ...`` is a routing command.  It is not a
    # purchase of the noun mentioned in the title and must never populate a
    # product, defect or category field.
    sentences = [sentence for sentence in source_sentences(text)
                 if not _is_document_request_sentence(sentence)]
    # Numbered demands are often split by the generic sentence tokenizer at
    # ``1.``, ``2.`` and so on.  Recover the complete operative list from the
    # original reply before iterating over those fragments; otherwise a long
    # first answer loses the requests field and the next question asks for it
    # again.  The stop markers are structural document facts, not legal
    # guesses.
    numbered_request = re.search(
        r'\b(?:требую|прошу|хочу)\s*:\s*(?P<value>.+?)'
        r'(?=\.\s+(?:к\s+(?:иску|претензии|заявлению)|прилож\w*|телефон\w*|дата\s+документ\w*)\b|$)',
        text or '', re.I | re.S,
    )
    if numbered_request and re.search(r'\b(?:вернуть|взыскать|возместить|компенсировать|применить|оплатить)\w*\b', numbered_request['value'], re.I):
        value = re.sub(r'\s+', ' ', numbered_request['value']).strip(' .;')
        value = re.sub(r'(?<!\d)\s*\d+\.\s*', '\n', value)
        value = re.sub(r'\n+', '\n', value).strip()
        put('requests', value, numbered_request[0])
    # Keep the whole contact chronology together.  A dense answer commonly
    # states the first complaint, transfer to a service centre and the later
    # seller answer in separate sentences; treating only the last verb as a
    # response loses the causal chain and makes the controller ask again.
    response_events = []
    pretrial_events = []
    situation_events = []
    purchase_clause = next((s for s in sentences if '?' not in s and _PURCHASE_VERB.search(s)), None)
    if purchase_clause is None and sentences and _active_purchase_answer(state, sentences[0]):
        source = sentences[0]
        # Keep the supplied wording and add only the product that the person
        # explicitly named earlier.  This is contextual ellipsis resolution,
        # not a guessed make, model, seller or purchase date.
        if not _CONSUMER_GOODS.search(source):
            product = _purchase_subject(state)
            if product:
                source = f'{source.rstrip(". ")}. Приобретённый товар: {product}.'
        put('purchase', source, sentences[0])
    for index, sentence in enumerate(sentences):
        if '?' in sentence:
            continue
        if re.search(
                r'(?:направлен\w*|направил\w*|направила\w*)[^.!?;]{0,110}претензи\w*|'
                r'претензи\w*[^.!?;]{0,110}(?:направлен\w*|направил\w*|направила\w*)|'
                r'\bпродав\w*\s+получил\w*\s+(?:(?:мо[её]его?|мо[её])\s+)?требован\w*|'
                r'\bобращал\w*\s+к\s+продав\w*',
                sentence, re.I):
            pretrial_events.append(sentence)
        if (not re.match(r'\s*(?:\d+\.\s*)?(?:требую|прошу|хочу|взыскать|вернуть|возместить|'
                         r'компенсировать|применить|оплатить)\b', sentence, re.I)
                and re.search(
                r'\b(?:срок\w*[^.!?;]{0,45}ист[её]к\w*|'
                r'по\s+состоянию\s+на[^.!?;]{0,80}(?:не\s+возвращ|не\s+достав|не\s+оплат|не\s+перечисл)|'
                r'(?:деньги|оплата|сумма|товар|заказ)\w*\s+не\s+(?:возвращ|достав|оплач|перечисл)|'
                r'просрочк\w*)\b', sentence, re.I)):
            situation_events.append(sentence)
        receipt_kind, receipt_seller = receipt_parties(sentence)
        if receipt_seller and (field_key := _seller_field(state)):
            put(field_key, receipt_seller, sentence)
        if sentence == purchase_clause:
            put('purchase', sentence, sentence)
            product = _named_product(sentence)
            if product and (model := _product_model(product, sentence)):
                if category_key:
                    put(category_key, f'{product[0].lower()} {model}', sentence)
            elif product and category_key == 'category':
                put(category_key, product[0].lower(), sentence)
            seller = _PURCHASE_SELLER.search(sentence)
            if not product:
                # A quoted model may follow either the item or the seller.
                # Exclude company names and titles following a document label.
                after_verb = _PURCHASE_SELLER.sub('', sentence[_PURCHASE_VERB.search(sentence).end():])
                models = [match[0] for match in re.finditer(_QUOTED_NAME, after_verb)
                          if not re.search(r'\b(?:магазин\w*|компани\w*|ООО|ПАО|АО|ИП|договор\w*)\s*$',
                                           after_verb[:match.start()], re.I)]
                if len(models) == 1:
                    put(category_key or 'goods_category', models[0], sentence)
            if seller and sentence != state.get('consumer_disputed_purchase') and (field_key := _seller_field(state)):
                put(field_key, seller[1], sentence)
            purpose = list(_USE_PURPOSE.finditer(sentence))
            if len(purpose) == 1 and not re.search(r'\bне\s*$', sentence[:purpose[0].start()], re.I):
                put('consumer_status', purpose[0][0], sentence)
            amounts = find_money_quotes(sentence)
            if len(amounts) == 1:
                put('amount', amounts[0], sentence)
        # The purpose and payment proof are often separate sentences in a
        # dense answer.  They must not depend on the purchase sentence having
        # a verb such as "купила".
        purpose = list(_USE_PURPOSE.finditer(sentence))
        if len(purpose) == 1 and not re.search(r'\bне\s*$', sentence[:purpose[0].start()], re.I):
            put('consumer_status', purpose[0][0], sentence)
        # The universal claim form calls this slot ``category``. Its meaning
        # is still available from the same sentence, so a user must not
        # restate an obvious product or defect just because the specialised
        # goods slot is absent.
        if category_key == 'category' and not state['fields'].get(category_key, {}).get('status'):
            product = _named_product(sentence)
            if product:
                put(category_key, product[0].lower(), sentence)
            elif re.search(r'неисправ\w*|недостат\w*|дефект\w*|сломал\w*|не\s+(?:работает|включается|держит)', sentence, re.I):
                put(category_key, 'товар с недостатком', sentence)
        if re.search(r'перестал\w*\s+\w+|не\s+(?:работает|охлаждает|включается|заряжается|держит\s+заряд)|'
                     r'(?:самопроизвольн\w*\s+)?выключа\w*|обнаружен\w*\s+(?:дефект|недостат)|'
                     r'\b(?:неисправ\w*|недостат\w*|дефект\w*|сломал\w*|теч[её]т\s+вода|протекает|протечка|стал[ао]?\s+гаснуть)\b', sentence, re.I):
            put('defect', sentence, sentence)
        if re.search(r'\b(?:не\s+(?:падал\w*|ронял\w*|ремонтировал\w*)|'
                     r'с\s+водой\s+не\s+контактировал\w*|пользовал\w*\s+по\s+инструкции)\b', sentence, re.I):
            use = re.split(r'[,;]\s*(?=[^,;]{0,40}\b(?:сня[лт]\w*\s+на\s+видео|сфотографир\w*))', sentence, maxsplit=1, flags=re.I)
            put('facts', use[0], sentence)
        refund = re.search(r'\b(?:хочу|прошу|требую)\b.{0,100}\b(?:получить|вернуть)\b.{0,45}'
                           r'\b(?:деньги|оплат\w*|уплаченн\w* сумм\w*|рубл\w*)\b', sentence, re.I)
        response_and_request = _BUYER_CLAUSE.split(sentence, maxsplit=1)
        if refund:
            put('requests', response_and_request[-1], sentence)
            if method := re.search(r'\bна\s+(?:карту|сч[её]т)\b[^.!?]*', sentence, re.I):
                put('payment', method[0], sentence)
            elif method := payment_method_fragment(sentence):
                put('payment', method, sentence)
        if receipt and sentence.strip().casefold() == receipt.strip().casefold():
            stated_kind = re.search(r'\b(?:электронн\w*|кассов\w*)\s+чек\b', sentence, re.I)
            put('payment_evidence', receipt_kind or (stated_kind[0] if stated_kind else 'чек'), sentence)
        if (re.search(r'\b(?:видео|видеозапис|фото|фотограф)\w*\b', sentence, re.I)
                and not re.search(r'\bне\s+(?:сня[лт]|снима|сфотографир)\w*|\b(?:видео|фото)\s+нет\b', sentence, re.I)
                and re.search(r'неисправ|недостат|дефект|не\s+(?:работает|охлаждает)|перестал|сня[лт]\w*\s+(?:это\s+)?на\s+видео', sentence, re.I)):
            evidence_clause = next((s.strip() for s in re.split('[,;]', sentence)
                                    if re.search(r'\b(?:сня[лт]\w*\s+на\s+видео|сфотографир\w*)', s, re.I)), sentence)
            put('defect_evidence', evidence_clause, sentence)
        if items := re.match(r'\s*(?:к\s+(?:претензии|иску|заявлению|документу)\s+)?(?:приложу|прилагаю)\s+(.+?)[.!]*$', sentence, re.I):
            put('attachments', items[1], sentence)
            if payment_items := _attachment_role_fragment(items[1], 'payment'):
                put('payment_evidence', payment_items, sentence)
            # An act of diagnostics/inspection, an expert report, a photo or a
            # video is also direct evidence of the defect.  Do not make the
            # person repeat that list merely because it was supplied in the
            # attachments sentence.
            if defect_items := _attachment_role_fragment(items[1], 'defect'):
                put('defect_evidence', defect_items, sentence)
        if (
            re.search(r'(?:направлен\w*|направил\w*|направила\w*|обращал\w*|обратил\w*)[^.!?;]{0,110}(?:продав\w*|магазин\w*|сервис\w*|претензи\w*)', sentence, re.I)
            or re.search(r'(?:продав\w*|магазин\w*|сервис\w*)[^.!?;]{0,110}(?:сообщил\w*|ответил\w*|отказал\w*|предложил\w*|не\s+назвал\w*|ответа\s+нет|не\s+получ\w*\s+ответ)', sentence, re.I)
            or re.search(r'\bпродав\w*\s+(?:получил\w*|получен\w*)\b', sentence, re.I)
            or re.search(r'\b(?:товар|заказ|машин\w*|ноутбук\w*|телефон\w*)\b[^.!?;]{0,50}\bпередан\w*\s+в\s+сервисн\w*\s+центр', sentence, re.I)
            or re.search(r'\b(?:ответа\s+нет|ответ\s+не\s+получ\w*)\b', sentence, re.I)
        ):
            response_events.append(sentence)
        if _STORE_REPLY.search(sentence):
            response = response_and_request[0]
            if len(response_and_request) > 1 and re.match(r'\d{1,2}\s+\w+', response):
                put('facts', response, sentence)
            if index and re.search(r'\b(?:прин[её]с\w*|обратил\w*|обращал\w*|отн[её]с\w*)\b.*?\b(?:магазин\w*|продавц\w*)\b',
                                   sentences[index-1], re.I):
                response = sentences[index-1] + ' ' + response
            response_events.append(response)
        if re.search(r'(?:к продавцу|в магазин).{0,15}(?:пока\s+)?не обращал|(?:пока\s+)?не обращал\w*.{0,20}(?:к продавцу|в магазин)|ни к кому не обращал', sentence, re.I):
            response_events.append(sentence)
        if re.match(r'\s*(?:Обнаружение неисправности|Дата обнаружения (?:недостатков|неисправности))\s*:',sentence,re.I):
            put('facts', sentence, sentence)
    if response_events:
        unique = []
        seen = set()
        for event in response_events:
            normalized = re.sub(r'\s+', ' ', event).strip()
            marker = normalized.casefold()
            if normalized and marker not in seen:
                seen.add(marker)
                unique.append(normalized)
        if unique:
            put('seller_response', ' '.join(unique), ' '.join(unique))
    if pretrial_events:
        unique = list(dict.fromkeys(re.sub(r'\s+', ' ', item).strip(' .') for item in pretrial_events))
        unique = [item for item in unique if item]
        if unique:
            put('pretrial', ' '.join(unique), ' '.join(unique))
    if situation_events:
        unique = []
        for item in situation_events:
            # The numbered demand may follow the deadline in the same source
            # fragment.  Keep the breach chronology in ``facts`` and leave
            # the operative request to the dedicated requests slot.
            item = re.split(r'\s+(?:требую|прошу|хочу)\s*:', item, maxsplit=1, flags=re.I)[0]
            item = re.sub(r'\s+', ' ', item).strip(' .')
            if item and item not in unique:
                unique.append(item)
        unique = [item for item in unique if item]
        if unique:
            put('facts', ' '.join(unique), ' '.join(unique))


def _collect_service_facts(text, put):
    from app.services.document_money_tokens import find_money_quotes

    sentences = source_sentences(text)
    services = [s for s in sentences if re.search(
        r'\b(?:сдал[аи]?|сдан[аио]?|передал[аи]?|передан[аио]?|заказал[аи]?|заказан[аио]?)\b', s, re.I
    ) and (_PURCHASE_SELLER.search(s) or re.search(
        r'\b(?:в\s+)?сервис(?:ный\s+центр)?\b', s, re.I
    ))]
    if len(services) == 1:
        service = services[0]
        following = sentences[sentences.index(service) + 1:sentences.index(service) + 2]
        ref = next((s for s in following if re.fullmatch(
            r'(?:номер\s+заказа|заказ\s*№|квитанция\s*№)\s*[:№]?\s*[\w/-]+\.?', s, re.I)), '')
        purchase = service + (' ' + ref if ref else '')
        # The order number can be in a different sentence; both remain in
        # the purchase field and the complete user turn is its provenance.
        put('purchase', purchase, text if ref else service)
        seller = _PURCHASE_SELLER.search(service)
        if seller:
            put('recipient', seller[1], service)
        # Do not decide the semantic subject of a service from a local noun
        # pattern.  A dense answer is sent to the contextual GigaChat
        # extractor, which must read the chronology and assign the object to
        # ``service_description``.  This collector keeps only the explicit
        # handover/order event and the party binding; presentation may use a
        # source-bound fallback only when the provider is unavailable.
    for index, sentence in enumerate(sentences):
        if re.search(r'\b(?:заплатил[аи]?|оплатил[аи]?|уплатил[аи]?|платил[аи]?|оплачен\w*)\b', sentence, re.I):
            amounts = find_money_quotes(sentence)
            if len(amounts) == 1:
                put('amount', amounts[0], sentence)
            proof = re.search(r'\b(?:квитанци[яю]|чек)\s+(?:сохранил\w*|есть|имеется)', sentence, re.I)
            if proof:
                put('payment_evidence', proof[0], sentence)
        if (re.search(r'\b(?:увидел[аи]?|обнаружил[аи]?|заметил[аи]?)\b[^.!?;]{0,65}\b(?:пятн\w*|развод\w*|дыр\w*|повреждени\w*)\b|'
                      r'\b(?:остались|появились|осталось|появилось)\s+(?:\w+\s+){0,2}(?:пятн[ао]|разводы)\b|'
                      r'\b(?:повредил\w*|поврежд[её]н\w*|полинял\w*|усадк\w*|оторвал\w*|оторван\w*|порвал\w*|порван\w*)\b',
                      sentence, re.I) and '?' not in sentence
                and not re.search(r'\bне\s+(?:увидел|обнаружил|заметил)\w*\b', sentence, re.I)):
            put('defect', sentence, sentence)
        if re.search(r'\b(?:сфотографировал[аи]?|снял[аи]?\s+на\s+видео)\b', sentence, re.I):
            put('defect_evidence', sentence, sentence)
        if re.search(r'\b(?:химчистк\w*|исполнитель|администратор)\s+(?:отказал\w*|предложил\w*|ответил\w*)\b', sentence, re.I):
            response = sentence
            following = sentences[index+1:index+2]
            if following and re.match(r'^(?:я\s+)?(?:отказал[а-я]*сь|согласил[а-я]*сь)\b', following[0], re.I):
                response += ' ' + following[0]
            put('seller_response', response, response)
        if comparison := re.search(r'\bпри\s+(?:сдаче|при[её]мке)[^,;.!?]*', sentence, re.I):
            put('facts', comparison[0], sentence)
        if photo := re.search(r'\b(?:видно|зафиксирован\w*)\s+на\s+(фото(?:графи\w*)?[^.!?;]*)', sentence, re.I):
            put('defect_evidence', photo[1], sentence)
        if re.match(r'\s*(?:стоимость|цену)\b.*\bне\s+(?:прошу|требую|заявляю)\b', sentence, re.I):
            # The user can decline the cost of an item while claiming a different extra expense.
            if re.search(r'\b(?:вернуть|взыскать|возместить)\s+только\b', text, re.I):
                put('additional_claims', sentence, sentence)


def supplement_consumer_narrative(state, text):
    """Fill omitted slots from literal statements without changing a resolved answer."""
    from app.services.document_case_facts import set_field
    from app.services.document_explicit_facts import collect_explicit_facts
    from app.services.document_scenarios import SCENARIOS

    if 'consumer' not in state.get('scenario', ''):
        return set()
    available = {spec.key for spec in SCENARIOS[state['scenario']].fields}
    filled = set()

    def put(key, value, evidence):
        if key not in available:
            return
        old = state['fields'].get(key, {})
        if (key in {'purchase', 'service_description', 'defect', 'seller_response', 'defect_evidence'}
                and state['scenario'] == 'pretense_consumer_defective_service'
                and old.get('origin') == 'llm_user_quote' and key not in state.get('narrative_decisions', {})
                and old.get('value') and old['value'].casefold() in value.casefold()
                and old['value'] != value and (key != 'purchase' or not _purchase_date_error(value))
                and (old.get('evidence') or '').casefold() in text.casefold()):
            if set_field(state, key, value, evidence):
                filled.add(key)
            return
        if (old.get('status') in {'filled', 'unknown', 'not_applicable', 'review_required'}
                or key in state.get('narrative_decisions', {})
                or old.get('origin') in {'manual', 'narrative_conflict', 'consumer_seller_conflict', 'consumer_seller_address'}):
            return
        if set_field(state, key, value, evidence):
            filled.add(key)

    # Reuse role-bound identification for an introduction in the same turn.
    if 'sender' in available and not state['fields'].get('sender', {}).get('value'):
        trial = deepcopy(state)
        if 'sender' in collect_explicit_facts(trial, text):
            author = trial['fields']['sender']
            put('sender', author['value'], author['evidence'])
    collect_consumer_facts(state, text, put)
    # The contextual model may have selected the product price for ``amount``
    # before the literal splitter sees the same turn.  Correct that only when
    # the source contains one unambiguous paid/prepaid amount.
    if enforce_consumer_paid_amount(state, text):
        filled.add('amount')
    return filled


def _seller_name_key(name):
    return re.sub(r'[\W_]+', '', name.casefold().replace('ё', 'е'))


def _purchase_seller_name(text):
    """Recognize one explicit seller in a narrative accidentally saved as the addressee."""
    if not _PURCHASE_VERB.search(text):
        return None
    readings = list(_PURCHASE_SELLER.finditer(text))
    if not readings:
        return None
    name = readings[0][1]
    companies = re.findall(r'\b(?:ООО|ПАО|АО|ОАО|ЗАО)\s*' + _QUOTED_NAME, text, re.I)
    if any(_seller_name_key(company) != _seller_name_key(name) for company in companies):
        return None
    # A negated, hypothetical or unresolved purchase cannot identify the addressee.
    if ('?' in text or re.search(r'\b(?:не\s+(?:покупал|купил|заказал|приобр)|возможно|например|либо)\w*', text, re.I)
            or any(re.search(r'\bне\s*$', text[:reading.start()], re.I) for reading in readings)):
        return None
    return name


def resolve_consumer_seller_choice(state, key, message):
    """Bind an ordinal or confirmation to the alternatives in the last question."""
    fields = state.get('fields', {})
    item = fields.get(key, {})
    origin = item.get('origin')
    if origin not in {'consumer_seller_conflict', 'consumer_seller_address'}:
        return False
    from app.services.document_case_facts import set_field
    from app.services.document_dialogue import asks_for_help, is_recall_request, leaves_blank
    text = message.strip(' .!')
    if leaves_blank(text):
        return set_field(state, key, None, message, 'unknown')
    if asks_for_help(text) or is_recall_request(text):
        return False
    if origin == 'consumer_seller_address':
        candidate = item.get('proposed_address')
        if candidate and re.fullmatch(r'(?:да|верно|правильно|подтверждаю|тот же|адрес тот же|да[, ]+верно)', text, re.I):
            return set_field(state, key, candidate, f'{candidate}\n{message}')
        if re.fullmatch(r'нет|другой|адрес другой', text, re.I):
            item.pop('proposed_address', None)
            item['error'] = 'Какой адрес указать для выбранного продавца?'
            return True
        return False
    choices = item.get('seller_choices') or []
    if len(choices) != 2:
        return False
    answer = re.split(r'[,;\n]|\.\s+(?=[А-ЯЁ])', text, maxsplit=1)[0].strip()
    ordinal = re.fullmatch(r'(?:вариант\s+)?(1|2|перв(?:ый|ого|ую)|втор(?:ой|ого|ую))(?:\s+(?:вариант|продавец|продавца|компанию))?', answer, re.I)
    if ordinal:
        selected = choices[0] if ordinal[1].casefold().startswith(('1', 'перв')) else choices[1]
    else:
        reply_name = _seller_name_key(answer)
        matches = [name for name in choices if reply_name in (
            _seller_name_key(name),
            _seller_name_key(re.sub(r'^(?:ООО|АО|ПАО|ЗАО|ОАО|ИП)\s+', '', name, flags=re.I)),
        )]
        selected = matches[0] if len(matches) == 1 else None
        if selected is None:
            # The person may explicitly supply a third, corrected legal name.
            if not re.fullmatch(r'(?:ООО|АО|ПАО|ОАО|ЗАО|ИП)\s+(?:«[^»]+»|"[^"]+"|[\w-]+(?: [\w-]+){0,4})', answer, re.I):
                # File/control requests have their own workflow. An ambiguous
                # acknowledgment by itself cannot select one of two names.
                from app.services.document_workflow import file_request_kind
                return not file_request_kind(message)
            selected = answer
    set_field(state, key, selected, f'{selected}\n{message}')
    confirm_address_after_seller_change(state, key, choices[0], selected)
    if (fields.get(key + '_address') or {}).get('origin') == 'consumer_seller_address':
        from app.services.document_addresses import collect_role_addresses
        collect_role_addresses(state, message)
    return True


def confirm_address_after_seller_change(state, key, previous_name, selected):
    if (not previous_name or not selected or 'consumer' not in state.get('scenario', '')
            or _seller_field(state) != key or _seller_name_key(selected) == _seller_name_key(previous_name)):
        return
    address = state.get('fields', {}).get(key + '_address', {})
    if address.get('status') == 'filled' and address.get('value'):
        previous = address['value']
        address.update(status='incomplete', value=None, proposed_address=previous,
                       origin='consumer_seller_address',
                       error=f'Для {selected} указать прежний адрес «{previous}»? Если адрес другой, напишите его.')


def _reconcile_purchase_seller(state, purchase):
    sentence = purchase.get('value') or ''
    match = _PURCHASE_SELLER.search(sentence)
    if not match or not _PURCHASE_VERB.search(sentence):
        return
    field_key = _seller_field(state)
    if not field_key:
        return
    recipient = state['fields'].get(field_key, {})
    previous = recipient.get('value') or ''
    if recipient.get('status') != 'filled' or not previous:
        return
    if _seller_name_key(previous) == _seller_name_key(match[1]):
        return
    # Keep the purchase date, item and price. The confirmed seller will
    # appear in the addressee slot; a disputed name must not survive in prose.
    purchase['value'] = re.sub(r'\s+', ' ', sentence[:match.start()] + sentence[match.end():]).strip()
    purchase['value'] = re.sub(r'\s+([.,;])', r'\1', purchase['value'])
    if sentence == state.get('consumer_disputed_purchase'):
        return
    state['consumer_disputed_purchase'] = sentence
    recipient.update(
        status='incomplete', value=None, origin='consumer_seller_conflict', seller_choices=[previous, match[1]],
        error=f'Какого продавца указать в документе — 1) {previous} или 2) {match[1]}?',
    )


def _paid_price_reference(key, clause, token):
    """A price and a separate expense can have the same numeric value."""
    before, after = clause[:token.start()], clause[token.end():]
    if re.search(r'\b(?:частичн\w*|часть|неустойк\w*|убыт\w*|расход\w*|доставк\w*|'
                 r'аванс\w*|задат\w*|предлаг\w*|предлож\w*|компенсац\w*|скидк\w*)\b', clause, re.I):
        return False
    if key == 'requests':
        # A numerical request follows the purchase price only when it actually
        # asks for that refund. Keep reductions, caps and independent claims.
        refund = re.search(r'\b(?:вернуть|возвратить|верните|возврат(?:ить)?|получить)\s+'
                           r'(?:(?:только|мне|уплаченн\w*|полную|сумму|стоимость|'
                           r'оплату|денег|денежных|средств|за|товар|услугу|в|размере)\s+)*$', before, re.I)
        return bool(refund and not re.search(r'\bне\s+(?:(?:прошу|хочу|требую)\s+)?$', before[:refund.start()], re.I)
                    and re.match(r'^\s*(?:(?:за\s+(?:услуг\w*|товар\w*|работ\w*|заказ\w*)|'
                                 r'на\s+(?:карту|сч[её]т)\b.*)\s*)*[.!?]*$', after, re.I))
    return bool((_PURCHASE_VERB.search(before) and re.search(r'\b(?:за|стоимостью|ценой|по цене)\s*$', before, re.I))
                or re.search(r'\b(?:за\s+(?:услугу|товар|работу)\s+)?(?:у|о|за)?платил[аи]?\s+'
                             r'(?:(?:картой|наличными)\s+)?$', before, re.I)
                or re.search(r'\b(?:цена|стоимость|оплата)\s+(?:услуги|товара|работы|заказа)\s*'
                             r'(?:(?:состав\w*)\s+|[-—:]\s*)?$', before, re.I))


def reprice_consumer_text(key, text, old_amount, new_amount):
    from app.services.document_money_tokens import MONEY_PATTERN, money_token_starts_here
    from app.services.document_presentation import format_money
    from app.services.document_workflow import normalize_money

    # Split on clause boundaries, while preserving decimals and every separator.
    parts = re.split(r'([.!?;]\s+|,\s+|\s+и\s+(?=(?:возместить|взыскать|вернуть|получить)\b)|\n+)', text, flags=re.I)
    for index in range(0, len(parts), 2):
        clause = parts[index]
        for token in reversed(list(re.finditer(MONEY_PATTERN, clause, re.I))):
            if (money_token_starts_here(clause, token.start()) and normalize_money(token[0]) == old_amount
                    and _paid_price_reference(key, clause, token)):
                number = format_money(new_amount)
                # Use the invariant currency sign for numbers where the case
                # depends on the surrounding verb/preposition.
                unit = ' ₽' if ',' in number or number.endswith(('1', '2', '3', '4')) else ' рублей'
                amount = number + unit
                parts[index] = parts[index][:token.start()] + amount + parts[index][token.end():]
    return ''.join(parts)


def sync_consumer_amount_correction(before, state, changed):
    """Update price-dependent facts once, keeping the original quotes for audit."""
    if 'consumer' not in state.get('scenario', ''):
        return
    old_amount = before['fields'].get('amount', {}).get('value')
    current = state['fields'].get('amount', {})
    if not old_amount or current.get('status') != 'filled' or old_amount == current['value']:
        return
    _sync_consumer_price_references(state, old_amount, changed)


def _sync_consumer_price_references(state, old_amount, changed):
    current = state['fields']['amount']
    current['price_references_synced'] = True
    for key in ('purchase', 'payment_evidence', 'facts', 'requests'):
        field = state['fields'].get(key, {})
        if key in changed or field.get('status') != 'filled' or not field.get('value'):
            continue
        value = reprice_consumer_text(key, field['value'], old_amount, current['value'])
        if value != field['value']:
            field.setdefault('price_reference', {'value': field['value'], 'amount': old_amount})
            field.update(value=value, origin='corrected_purchase_price',
                         source_quotes=list(dict.fromkeys([*(field.get('source_quotes') or []),
                                                          current['evidence']])))


def _repair_saved_price_correction(state):
    """Recover the old price of a legacy corrected draft from transaction evidence."""
    current = state['fields'].get('amount', {})
    if ('consumer' not in state['scenario'] or current.get('status') != 'filled'
            or current.get('origin') != 'user_correction' or current.get('price_references_synced')
            or not current.get('evidence')):
        return
    from app.services.document_workflow import normalize_money
    old_amounts = set()
    def collect(key, value, evidence):
        if key == 'amount' and (price := normalize_money(value)) and price != current['value']:
            old_amounts.add(price)
    for turn in dict.fromkeys([state.get('request') or '', *state.get('user_turns', ())]):
        collect_consumer_facts(state, turn, collect)
    if len(old_amounts) == 1:
        independent_edits = {k for k, item in state['fields'].items() if item.get('origin') == 'user_correction'}
        _sync_consumer_price_references(state, old_amounts.pop(), independent_edits)


def prepare_consumer_facts(state):
    if 'consumer' not in state.get('scenario', ''):
        return
    _repair_saved_price_correction(state)
    from app.services.document_scenarios import SCENARIOS
    has_model = any(f.key == 'goods_category' for f in SCENARIOS[state['scenario']].fields)
    fields = state['fields']
    seller_key = _seller_field(state)
    for key in ('goods_category', seller_key):
        saved = fields.get(key, {})
        quote = saved.get('value') or ''
        evidence = saved.get('evidence') or quote
        if (not quote or saved.get('status') != 'filled' or key in state.get('narrative_decisions', {})
                or str(saved.get('origin') or '').startswith('manual') or not _RECEIPT_LOCATOR.search(evidence)):
            continue
        checked = consumer_role_quote(key, quote, evidence, evidence)
        if checked and checked[0] != quote:
            saved.update(value=checked[0], original=checked[0], evidence=checked[1])
        elif checked is None and key == 'goods_category':
            # Recover the product from its own purchase evidence when an older
            # session put a seller's packaging / receipt sentence in this slot.
            del fields[key]
            purchase = fields.get('purchase', {})
            def recover_product(field, value, proof):
                if field == 'goods_category':
                    from app.services.document_case_facts import set_field
                    set_field(state, field, value, proof)
            collect_consumer_facts(state, purchase.get('evidence') or purchase.get('value') or '', recover_product)
    # A real source sentence can answer multiple questions. Older chats and
    # overly broad model quotes stored it as the value of each compact slot.
    # Reuse the intake splitter on the saved value; keep the full evidence.
    for key in ('consumer_status', 'goods_category', 'payment', seller_key):
        item = fields.get(key, {})
        source = item.get('value')
        if (item.get('status') != 'filled' or not source or not isinstance(source, str)
                or str(item.get('origin', '')).startswith('manual')):
            continue
        parts = []
        def capture(field, value, evidence):
            if field == key and value not in parts:
                parts.append(value)
        collect_consumer_facts(state, source, capture)
        if len(parts) == 1 and parts[0] != source and parts[0].casefold() in source.casefold():
            item.update(value=parts[0], original=parts[0])
    seller = fields.get(seller_key, {})
    if seller.get('origin') == 'consumer_seller_conflict':
        choices = seller.get('seller_choices') or []
        if (len(choices) == 2 and (company := _purchase_seller_name(choices[0]))
                and _seller_name_key(company) == _seller_name_key(choices[1])):
            from app.services.document_case_facts import set_field
            # Recover older sessions stopped at a choice between the same party and its purchase sentence.
            set_field(state, seller_key, choices[1], choices[0])
            seller = fields[seller_key]
            state.pop('consumer_disputed_purchase', None)
    if seller.get('status') == 'filled' and (company := _purchase_seller_name(seller.get('value') or '')):
        seller.update(value=company, original=seller.get('original') or seller['value'])
    if (seller.get('status') == 'filled' and seller.get('origin') != 'manual'
            and (pair := _product_at_seller(seller.get('value') or ''))):
        seller.update(value=pair[1], original=seller.get('original') or seller['value'])
        category = fields.get('goods_category', {})
        if has_model and not category.get('status'):
            from app.services.document_case_facts import set_field
            set_field(state, 'goods_category', pair[0], seller.get('evidence') or seller['original'])
    # A dense receipt sentence can be selected for the payment-evidence slot
    # by the contextual extractor even though it also names a seller.  Keep
    # the source sentence in evidence, but export only the evidence kind.
    # This prevents a role/name from leaking into a sentence such as
    # "Оплата подтверждается ..." while preserving the audit trail.
    payment_evidence = fields.get('payment_evidence', {})
    if payment_evidence.get('status') == 'filled':
        evidence = payment_evidence.get('evidence') or payment_evidence.get('value') or ''
        receipt_kind, _ = receipt_parties(evidence)
        if receipt_kind:
            payment_evidence.update(value=receipt_kind, original=receipt_kind)
        elif (fragment := payment_evidence_fragment(payment_evidence.get('value') or evidence)):
            payment_evidence.update(value=fragment, original=fragment)
    purchase=fields.get('purchase',{})
    if purchase.get('status')=='filled':
        # A model may select just the product phrase from a dated purchase
        # statement. Its own cited sentence already answers the date question.
        value = purchase.get('value') or ''
        if value and _purchase_date_error(value):
            for sentence in source_sentences(purchase.get('evidence') or ''):
                if value in sentence and _PURCHASE_VERB.search(sentence) and not _purchase_date_error(sentence):
                    purchase.update(value=sentence, original=sentence)
                    break
        _reconcile_purchase_seller(state, purchase)
        source=purchase.get('value') or ''
        if error := _purchase_date_error(source):
            purchase.update(status='incomplete',error=error)
    if not has_model:
        return
    category = fields.get('goods_category', {})
    if category.get('status') in {'unknown', 'not_applicable'}:
        return
    purchase = fields.get('purchase', {})
    source = purchase.get('value') or ''
    product = _named_product(source)
    if product:
        value=category.get('value') or ''
        generic=bool(re.fullmatch(r'бытовая техника|(?:продовольственные )?товары|продукты питания',value,re.I)
                     or _CONSUMER_GOODS.fullmatch(value)
                     or re.search(r'хранени[ея] продуктов',value,re.I))
        if category.get('origin')!='product_vocabulary' and category.get('status')=='filled' and not generic:return
        # A known product kind does not identify its make/model. Ask only for
        # that missing detail, not the already obvious household category.
        model_value = _product_model(product, source)
        fields['goods_category'] = {
            'status': 'filled' if model_value else 'incomplete',
            'value': product[0].lower()+' '+model_value if model_value else product[0].lower(),
            'evidence': source, 'origin': 'product_vocabulary', 'inputs': ['purchase'],
            'error':None if model_value else 'Какие марка и модель указаны на товаре или в чеке? Если не знаете, можно оставить их для уточнения.',
        }
    elif category.get('origin') == 'product_vocabulary':
        fields.pop('goods_category', None)
