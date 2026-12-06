import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest

from app.services import consultant_article_quotes as reader
from app.services.answer_norms import CODE_URLS, TK_KEY
from app.services.legal_sources import NormIdentity
from app.services.llm_cost import TokenUsage

ROOT = CODE_URLS[TK_KEY]
DETAIL = ROOT + "a" * 40 + "/"
NORM = NormIdentity(TK_KEY, "96")
EXCERPT = "Ночное время - время с 22 часов до 6 часов."
TOC = f'<div class="document-page__toc"><ul><li><a href="{DETAIL}">Статья 96. Работа в ночное время</a></li></ul></div>'
PAGE = f"""<h1>ТК РФ Статья 96. Работа в ночное время</h1>
    <div class="document-page__content">
    <div class="document-page__insert"><p>Что считается ночным временем.</p></div>
    <p>{EXCERPT}</p>
    <p>Продолжительность работы (смены) в ночное время сокращается на один час без последующей отработки.</p>
    </div><p>Посторонний текст страницы о ночном времени.</p>"""


@pytest.fixture
def mock_pages(monkeypatch):
    reader._PAGE_CACHE.clear()
    pages, calls = {ROOT: TOC, DETAIL: PAGE}, []

    def respond(request):
        url = str(request.url)
        calls.append(url)
        if url not in pages:
            raise httpx.ReadTimeout("offline fixture")
        return httpx.Response(200, text=pages[url])

    original_client = httpx.AsyncClient
    def make_client(**kwargs):
        return original_client(transport=httpx.MockTransport(respond), **kwargs)
    monkeypatch.setattr(reader.httpx, "AsyncClient", make_client)
    yield pages, calls
    reader._PAGE_CACHE.clear()


@pytest.mark.asyncio
async def test_selects_exact_sentence_from_linked_article_and_reuses_cached_pages(mock_pages):
    _, calls = mock_pages
    query = "Что считается ночным временем по ТК РФ?"
    first = await reader.find_article_quotes(query, [NORM])
    assert len(first) == 1
    assert first[0].norm == NORM and first[0].source_url == DETAIL
    assert first[0].excerpt == EXCERPT and EXCERPT in first[0].text
    assert await reader.find_article_quotes(query, [NORM]) == first
    assert calls == [ROOT, DETAIL]


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["timeout", "wrong_article", "different_law", "external_link"])
async def test_rejects_unverified_article_pages(mock_pages, failure):
    pages, calls = mock_pages
    if failure == "timeout":
        del pages[DETAIL]
    elif failure == "wrong_article":
        pages[DETAIL] = PAGE.replace("Статья 96", "Статья 96.1")
    else:
        other_url = DETAIL.replace("34683", "5142") if failure == "different_law" else DETAIL.replace("consultant.ru", "example.org")
        pages[ROOT] = TOC.replace(DETAIL, other_url)
    assert await reader.find_article_quotes("ночное время", [NORM]) == []
    if failure in {"different_law", "external_link"}:
        assert calls == [ROOT]


@pytest.mark.asyncio
async def test_full_document_layout(mock_pages):
    pages, calls = mock_pages
    pages[ROOT] = f"""<div class="document-page__content">
        <p>Трудовой кодекс Российской Федерации от 30.12.2001 N 197-ФЗ (ред. от 01.10.2026)</p>
        <p>Статья 96. Работа в ночное время</p><p>{EXCERPT}</p></div>"""
    quotes = await reader.find_article_quotes("ночное время", [NORM])
    assert [quote.excerpt for quote in quotes] == [EXCERPT]
    assert calls == [ROOT]


@pytest.mark.asyncio
async def test_question_without_article_number_finds_night_time_definition(mock_pages):
    pages, calls = mock_pages
    pay_url = ROOT + "b" * 40 + "/"
    pages[ROOT] = TOC.replace("</ul>", f'<li><a href="{pay_url}">Статья 154. Оплата труда в ночное время</a></li></ul>')
    quotes = await reader.find_question_quotes("Что считается ночным временем по ТК РФ?")
    assert [(item.norm, item.excerpt) for item in quotes] == [(NORM, EXCERPT)]
    assert calls == [ROOT, DETAIL]


@pytest.mark.asyncio
async def test_ambiguous_titles_do_not_select_an_article(mock_pages):
    pages, calls = mock_pages
    other = ROOT + "b" * 40 + "/"
    pages[ROOT] = TOC.replace("</ul>", f'<li><a href="{other}">Статья 97. Дежурство в ночное время</a></li></ul>')
    assert await reader.find_question_quotes("Что считается ночным временем по ТК РФ?") == []
    assert calls == [ROOT]


@pytest.mark.asyncio
async def test_question_with_explicit_reference_uses_requested_article(mock_pages):
    quotes = await reader.find_question_quotes("Процитируй статью 96 ТК РФ")
    assert [item.norm for item in quotes] == [NORM]


@pytest.mark.asyncio
@pytest.mark.parametrize(("query", "draft", "number", "title"), [
    ("Что делать, если у работодателя хранятся неправильные или неполные сведения обо мне?",
     "См. статью 66 ТК РФ.", "89",
     "Права работников в целях обеспечения защиты персональных данных, хранящихся у работодателя"),
    ("Когда выплачивают компенсацию за неиспользованный отпуск при увольнении?",
     "Срок установлен статьей 127 ТК РФ.", "140", "Сроки расчета при увольнении"),
])
async def test_basis_search_finds_uncited_article(mock_pages, query, draft, number, title):
    pages, _ = mock_pages
    url = ROOT + "b" * 40 + "/"
    heading = f"Статья {number}. {title}"
    pages[ROOT] = f'<div class="document-page__toc"><a href="{url}">{heading}</a></div>'
    sentence = "Здесь находится полный текст проверяемой нормы."
    pages[url] = f'<h1>{heading}</h1><div class="document-page__content"><p>{sentence}</p></div>'
    quotes = await reader.find_basis_candidates(query, draft)
    assert [(q.norm.article, q.source_url, q.text) for q in quotes] == [(number, url, sentence)]


@pytest.mark.asyncio
async def test_chat_shows_only_sourced_reply_if_model_connection_fails(mock_pages, monkeypatch):
    from app.services import nlp_service

    async def unavailable(*args, **kwargs):
        raise RuntimeError("model offline") from httpx.ConnectTimeout("offline fixture")

    client = SimpleNamespace(chat_completion=unavailable)
    monkeypatch.setattr(nlp_service, "get_gigachat_client", AsyncMock(return_value=client))
    monkeypatch.setattr(nlp_service.response_cache, "get", AsyncMock(return_value=None))
    result = await nlp_service.NLPService().generate_response("Что считается ночным временем по ТК РФ?")
    assert "GigaChat сейчас недоступен" in result.text
    assert EXCERPT in result.text and DETAIL in result.text
    assert result.usage.total_tokens == 0


@pytest.mark.asyncio
@pytest.mark.parametrize(("ask_deadline", "old_cache"), [(True, False), (True, True), (False, False)])
async def test_article_127_entitlement_and_article_140_payment_deadline(mock_pages, monkeypatch,
                                                                        ask_deadline, old_cache):
    from app.services import nlp_service

    pages, _ = mock_pages
    entitlement = "При увольнении работнику выплачивается денежная компенсация за все неиспользованные отпуска."
    deadline = ("При прекращении трудового договора выплата всех сумм, причитающихся работнику от "
                "работодателя, производится в день увольнения работника.")
    following_day = ("Если работник в день увольнения не работал, то соответствующие суммы должны быть "
                     "выплачены не позднее следующего дня после предъявления уволенным работником требования о расчете.")
    entitlement_url = ROOT + "2f173da324a5464ef649b88f7347b8a17d200dae/"
    deadline_url = ROOT + "274f022222909efcef192f7615b143e34309164f/"
    cases = [(127, entitlement_url, entitlement), (140, deadline_url, deadline + " " + following_day)]
    links = []
    for number, url, body in cases:
        title = f"Статья {number}."
        links.append(f'<li><a href="{url}">{title}</a></li>')
        pages[url] = f'<h1>{title}</h1><div class="document-page__content"><p>{body}</p></div>'
    pages[ROOT] = '<div class="document-page__toc"><ul>' + "".join(links) + '</ul></div>'

    if ask_deadline:
        query = ("В какой срок работодатель должен выплатить компенсацию за неиспользованный отпуск "
                 "при увольнении по ст. 127 ТК РФ, если работник отработал менее 3 месяцев?")
        # Even if the model repeats the attribution from the user's transcript.
        draft = "Компенсацию выплачивают в день увольнения. Этот срок установлен статьёй 127 ТК РФ."
    else:
        query = "Положена ли компенсация за неиспользованный отпуск при увольнении по ст. 127 ТК РФ?"
        draft = "По статье 127 ТК РФ работник имеет право на компенсацию за неиспользованный отпуск."
    wanted = "140" if ask_deadline else "127"
    excerpt = deadline if ask_deadline else entitlement
    corrected = "Срок выплаты определяет статья 140 ТК РФ. Расчёт производится в день увольнения." if ask_deadline else draft

    async def complete(messages, **kwargs):
        content = draft
        if (kwargs.get("structured_function") or {}).get("name") == "review_consultation_basis":
            sources = json.loads(messages[-1]["content"])["sources"]
            source = next((s for s in sources if s["article"] == wanted), None)
            if source is None:
                verdict = {"answer": "Требуется текст статьи.", "passages": [], "missing": [f"статья {wanted} ТК РФ"]}
            else:
                number = next(line.split(". ", 1)[0] for line in source["text"].splitlines()
                              if line.split(". ", 1)[1] == excerpt)
                verdict = {"answer": corrected, "passages": [{"id": source["id"], "sentence": int(number)}], "missing": []}
            content = json.dumps(verdict, ensure_ascii=False)
        return SimpleNamespace(content=content, usage=TokenUsage(1, 2, 3, False))

    legacy_key = nlp_service.build_cache_key(user_query=query, context=None, chat_history="",
                                             dialog_state="consultation-format-v7-article-links:")
    client = SimpleNamespace(chat_completion=AsyncMock(side_effect=complete))
    monkeypatch.setattr(nlp_service, "get_gigachat_client", AsyncMock(return_value=client))
    cache = {legacy_key: draft} if old_cache else {}
    monkeypatch.setattr(nlp_service.response_cache, "get", AsyncMock(side_effect=cache.get))
    monkeypatch.setattr(nlp_service.response_cache, "set", AsyncMock(side_effect=cache.__setitem__))
    result = await nlp_service.NLPService().generate_response(query)
    if ask_deadline:
        assert "Этот срок установлен статьёй 127" not in result.text
        assert deadline in result.text and deadline_url in result.text
        assert "140" in {r["legal_source"].norm.article for r in result.references}
    else:
        assert entitlement in result.text and entitlement_url in result.text
        assert "140" not in result.text
    if old_cache:
        calls = client.chat_completion.await_count
        repeated = await nlp_service.NLPService().generate_response(query)
        assert repeated.cached and repeated.text == result.text
        assert client.chat_completion.await_count == calls


@pytest.mark.asyncio
async def test_verified_review_selects_the_relevant_sentence_inside_the_same_article():
    from app.services.consultation_basis import review_consultation_basis

    entry = ("Трудовой договор вступает в силу со дня его подписания работником и работодателем, если "
             "иное не установлено настоящим Кодексом, другими федеральными законами, иными нормативными "
             "правовыми актами Российской Федерации или трудовым договором, либо со дня фактического "
             "допущения работника к работе с ведома или по поручению работодателя или его уполномоченного "
             "на это представителя.")
    next_day = ("Если в трудовом договоре не определен день начала работы, то работник должен приступить "
                "к работе на следующий рабочий день после вступления договора в силу.")
    quote = reader.ArticleQuote(NormIdentity(TK_KEY, "61"), entry + "\n" + next_day, next_day, DETAIL, "fixture")
    response = {"answer": "Со дня подписания сторонами.", "passages": [{"id": 1, "sentence": 1}], "missing": []}
    client = SimpleNamespace(chat_completion=AsyncMock(return_value=SimpleNamespace(
        content=json.dumps(response), usage=TokenUsage(1, 2, 3, False))))
    result, usage = await review_consultation_basis(client, "test", "Когда договор вступает в силу?",
                                                     "См. статью 61 ТК РФ.", [quote])
    assert result and [q.excerpt for q in result.quotes] == [entry] and usage.total_tokens == 3


@pytest.mark.asyncio
async def test_personal_data_question_can_request_the_missing_article(mock_pages):
    from app.services.consultation_basis import review_consultation_basis

    query = "Что делать, если у работодателя хранятся неправильные или неполные сведения обо мне?"
    draft = "Согласно статье 66 ТК РФ работодатель обязан вести трудовую книжку."
    excerpt = ("требование об исключении или исправлении неверных или неполных персональных данных, "
               "а также данных, обработанных с нарушением требований настоящего Кодекса или иного федерального закона.")
    text = "В целях обеспечения защиты персональных данных, хранящихся у работодателя, работники имеют право на:"
    pages, _ = mock_pages
    url = ROOT + "b" * 40 + "/"
    title = "Статья 89. Права работников в целях обеспечения защиты персональных данных, хранящихся у работодателя"
    pages[ROOT] = f'<div class="document-page__toc"><a href="{url}">{title}</a></div>'
    pages[url] = f'<h1>{title}</h1><div class="document-page__content"><p>{text}</p><p>{excerpt}</p></div>'
    wrong = reader.ArticleQuote(NormIdentity(TK_KEY, "66"), draft, draft, DETAIL, "fixture")

    async def complete(messages, **kwargs):
        sources = json.loads(messages[-1]["content"])["sources"]
        if len(sources) == 1:
            content = {"answer": "Требуется статья о персональных данных.", "missing": ["статья 89 ТК РФ"], "passages": []}
        else:
            assert sources[-1]["article"] == "89" and excerpt in sources[-1]["text"]
            content = {"answer": "Работник вправе потребовать исправления сведений.", "missing": [],
                       "passages": [{"id": sources[-1]["id"], "sentence": 2}]}
        return SimpleNamespace(content=json.dumps(content), usage=TokenUsage(1, 1, 2, False))

    result, usage = await review_consultation_basis(SimpleNamespace(chat_completion=complete), "test", query, draft, [wrong])
    assert result and [(q.norm.article, q.excerpt, q.source_url) for q in result.quotes] == [("89", excerpt, url)]
    assert usage.total_tokens == 4


@pytest.mark.asyncio
@pytest.mark.parametrize("invalid_quote", [False, True])
async def test_review_cannot_create_evidence_for_an_unverified_conclusion(invalid_quote):
    from app.services.consultation_basis import review_consultation_basis

    candidates = [reader.ArticleQuote(NORM, EXCERPT, EXCERPT, DETAIL, "fixture")] if invalid_quote else []
    passages = [{"id": 1, "sentence": 25}] if invalid_quote else []
    response = {"answer": "Текст статьи получить не удалось.", "passages": passages, "missing": []}
    client = SimpleNamespace(chat_completion=AsyncMock(return_value=SimpleNamespace(
        content=json.dumps(response), usage=TokenUsage(1, 2, 3, False))))
    result, _ = await review_consultation_basis(client, "test", "Вправе ли я запросить исправление сведений?",
                                                "Исправление по статье 89 ТК РФ.", candidates)
    if invalid_quote:
        assert result is None
    else:
        assert result is not None and not result.quotes


@pytest.mark.asyncio
@pytest.mark.parametrize("review_state", [
    "invalid", "unavailable", "no_passages", "missing_article", "verified", "correction", "no_explanation",
    "unavailable_article_text", "missing_corrected",
])
async def test_chat_keeps_explanation_when_quote_check_fails(monkeypatch, review_state):
    from app.services import consultation_basis, nlp_service

    question = "Как учитывается рабочее время при вахтовом методе?"
    explanation = "При вахтовом методе работодатель ведёт суммированный учёт рабочего времени."
    next_step = "Сверьте отработанные часы с графиком вахты и своим табелем."
    unsupported = "Это предложение придумано моделью."
    body = (f"**{question}**\n\n{explanation}\n\n"
            "**Ссылка на статья/статьи:**\n- [Статья](https://example.invalid/act) [Источник 8]\n\n"
            f"**Цитата из статьи:** «{unsupported}»\n\n**Что делать:**\n- {next_step}")
    verified = review_state == "verified"
    excerpt = "При вахтовом методе работы устанавливается суммированный учет рабочего времени."
    article = reader.ArticleQuote(NormIdentity(TK_KEY, "300"), excerpt, excerpt, DETAIL, "fixture")
    monkeypatch.setattr(consultation_basis, "find_basis_candidates", AsyncMock(return_value=[article] if verified else []))
    monkeypatch.setattr(consultation_basis, "find_article_quotes", AsyncMock(return_value=[]))
    corrected = "Попросите у работодателя график и сведения об учтённых часах за весь учётный период."
    review_body = body if verified else "Не удалось подтвердить ответ по доступным источникам."
    is_corrected = review_state in {"correction", "missing_corrected"}
    if review_state == "unavailable_article_text":
        review_body = "Текст статьи получить не удалось."
    if is_corrected:
        body = "Работодатель не обязан учитывать рабочее время."
        review_body = explanation + " " + corrected
    if review_state == "no_explanation":
        body = f"**Цитата из статьи:** «{unsupported}»"
    review = {"answer": review_body,
              "passages": [{"id": 1, "sentence": 1}] if verified else [],
              "missing": ["статья 300 ТК РФ"] if review_state in {"missing_article", "missing_corrected"} else []}
    replies = [
        SimpleNamespace(content=body, usage=TokenUsage(1, 2, 3, False)),
        RuntimeError("offline fixture") if review_state == "unavailable" else SimpleNamespace(
            content="broken response" if review_state == "invalid" else json.dumps(review),
            usage=TokenUsage(3, 4, 7, False)),
    ]
    if review_state == "no_explanation":
        replies.append(SimpleNamespace(content=explanation + " " + next_step, usage=TokenUsage(1, 4, 5, False)))
    client = SimpleNamespace(chat_completion=AsyncMock(side_effect=replies))
    monkeypatch.setattr(nlp_service, "get_gigachat_client", AsyncMock(return_value=client))
    monkeypatch.setattr(nlp_service.response_cache, "get", AsyncMock(return_value=None))
    cache_write = AsyncMock()
    monkeypatch.setattr(nlp_service.response_cache, "set", cache_write)

    result = await nlp_service.NLPService().generate_response(question)
    assert explanation in result.text
    assert (corrected if is_corrected else next_step) in result.text
    assert unsupported not in result.text and "example.invalid" not in result.text and "[Источник 8]" not in result.text
    assert "**Ссылка на статья/статьи:**" not in result.text
    if is_corrected or review_state == "no_explanation":
        assert "Работодатель не обязан учитывать рабочее время." not in result.text
    else:
        assert result.text.count(question) == 1
    if review_state == "no_explanation":
        assert client.chat_completion.await_count == 3
        assert result.usage.total_tokens == 15
    if verified:
        assert result.text.count("**Ссылка на статью/статьи:**") == result.text.count("**Цитата из статьи:**") == 1
        assert f"«{excerpt}»" in result.text and DETAIL in result.text
        assert [r["legal_source"].norm for r in result.references] == [article.norm]
        cache_write.assert_awaited_once()
    else:
        assert "**Цитата из статьи:**" not in result.text and not result.references
        assert "цитат" not in result.text.casefold()
        cache_write.assert_not_awaited()
