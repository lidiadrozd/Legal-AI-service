import hashlib
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.services import nlp_service
from app.services.answer_norms import legal_quote_issues
from app.services.legal_sources import LegalSource, NormIdentity, load_legal_source_catalog
from app.services.llm_cost import TokenUsage


TK_KEY = "ru:197-fz:2001-12-30"
QUOTE = "При увольнении работнику выплачивается денежная компенсация за все неиспользованные отпуска."


def source(*, content_kind="statute_text", excerpt=QUOTE):
    legal = LegalSource(
        NormIdentity(TK_KEY, "127", "1"),
        "https://www.consultant.ru/document/cons_doc_LAW_34683/",
        "2026-05-25",
        "a" * 64,
        content_kind,
        excerpt,
    )
    return [{"citation_id": 1, "legal_source": legal, "text": QUOTE}]


def test_exact_visible_quote_is_required_for_curated_statute():
    offered = source()
    answer = f"ТК РФ, статья 127, часть 1 [Источник 1]: «{QUOTE}»"
    assert legal_quote_issues(answer, offered) == []
    assert legal_quote_issues("ТК РФ, статья 127 [Источник 1].", offered)
    assert legal_quote_issues(
        "ТК РФ, статья 127 [Источник 1]: «При увольнении положена компенсация за отпуск.»",
        offered,
    )


def test_summary_never_counts_as_direct_quote_but_can_be_disclosed():
    offered = source(content_kind="operator_summary", excerpt="")
    assert legal_quote_issues(f"ТК РФ, статья 127 [Источник 1]: «{QUOTE}»", offered)
    assert legal_quote_issues(
        "ТК РФ, статья 127 [Источник 1]. Точный текст нормы по доступной базе не подтверждён.",
        offered,
    ) == []
    assert legal_quote_issues(
        f"ТК РФ, статья 127 [Источник 1]: «{QUOTE}». "
        "Точный текст нормы по доступной базе не подтверждён.",
        offered,
    )


def test_consultation_sanitizer_removes_fabricated_quote_and_internal_warning():
    answer = (
        "**Кратко:** Ответ.\n\n"
        "**Ссылка на статью/статьи:**\n- ТК РФ, статья 91\n\n"
        "**Цитата из статьи:** «Рабочую неделю можно увеличить до 45 часов.»\n\n"
        "**Проверка цитаты:** точный текст нормы не подтверждён."
    )
    cleaned = nlp_service.sanitize_consultation_quotes(answer, [])
    assert "45 часов" not in cleaned
    assert "Проверка цитаты" not in cleaned
    assert "Цитата не приведена" in cleaned
    assert "статья 91" not in cleaned


def test_consultation_sanitizer_uses_only_curated_excerpt():
    offered = source()
    answer = (
        "**Кратко:** Компенсация положена. ТК РФ, статья 127 [Источник 1].\n\n"
        "**Ссылка на статью/статьи:**\n- ТК РФ, статья 91\n\n"
        "**Цитата из статьи:** «Выдуманная цитата.»\n\n"
        "**Проверка цитаты:** лишний блок."
    )
    cleaned = nlp_service.sanitize_consultation_quotes(answer, offered)
    assert "Выдуманная цитата" not in cleaned
    assert "Проверка цитаты" not in cleaned
    assert f"«{QUOTE}»" in cleaned
    assert "статья 127" in cleaned
    assert "статья 91" not in cleaned


def test_catalog_accepts_only_literal_short_statute_excerpt(tmp_path):
    document = tmp_path / "article.txt"
    document.write_text(QUOTE, encoding="utf-8")
    entry = {
        "file": document.name,
        "document_key": TK_KEY,
        "article": "127",
        "part": "1",
        "point": "",
        "source_url": "https://example.org/article",
        "revision": "v1",
        "content_kind": "statute_text",
        "verbatim_excerpt": QUOTE,
        "sha256": hashlib.sha256(document.read_bytes()).hexdigest(),
    }
    manifest = tmp_path / "legal_sources.json"
    manifest.write_text(json.dumps({"sources": [entry]}, ensure_ascii=False), encoding="utf-8")
    assert load_legal_source_catalog(tmp_path)[document.name].verbatim_excerpt == QUOTE

    entry["verbatim_excerpt"] = "Похожий, но отсутствующий в файле текст."
    manifest.write_text(json.dumps({"sources": [entry]}, ensure_ascii=False), encoding="utf-8")
    assert load_legal_source_catalog(tmp_path) == {}

    entry["content_kind"] = "operator_summary"
    manifest.write_text(json.dumps({"sources": [entry]}, ensure_ascii=False), encoding="utf-8")
    assert load_legal_source_catalog(tmp_path) == {}


@pytest.mark.asyncio
async def test_review_adds_source_excerpt_missing_from_draft(monkeypatch, mock_basis_review):
    from app.services.consultant_article_quotes import ArticleQuote
    offered = source()
    completion = SimpleNamespace(
        content="ТК РФ, статья 127 [Источник 1].",
        usage=TokenUsage(1, 2, 3, False),
    )
    item = offered[0]["legal_source"]
    candidate = ArticleQuote(item.norm, QUOTE, QUOTE, item.source_url, item.revision)
    reviewed = mock_basis_review([candidate], "Право на компенсацию предусмотрено ст. 127 ТК РФ.",
                                 [{"id": 1, "sentence": 1}])
    client = SimpleNamespace(chat_completion=AsyncMock(side_effect=[completion, reviewed]))
    monkeypatch.setattr(nlp_service, "get_gigachat_client", AsyncMock(return_value=client))
    monkeypatch.setattr(nlp_service.response_cache, "get", AsyncMock(return_value=None))
    monkeypatch.setattr(nlp_service.response_cache, "set", AsyncMock())
    result = await nlp_service.NLPService().generate_response(
        "Как рассчитывается отпуск?", {"rag_sources": offered},
    )
    assert client.chat_completion.call_count == 2
    assert f"«{QUOTE}»" in result.text
    assert "Текст нормы" not in result.text


@pytest.mark.asyncio
async def test_unverified_summary_fallback_does_not_quote_it(monkeypatch, mock_basis_review):
    offered = source(content_kind="operator_summary", excerpt="")
    completion = SimpleNamespace(
        content=f"ТК РФ, статья 127 [Источник 1]: «{QUOTE}»",
        usage=TokenUsage(1, 2, 3, False),
    )
    reviewed = mock_basis_review([], "Точный текст нормы по доступной базе не подтверждён.", [])
    explanation = "Проверьте свой отпускной стаж и количество уже использованных дней. Эти сведения можно запросить у работодателя."
    plain = SimpleNamespace(content=explanation, usage=TokenUsage(1, 2, 3, False))
    client = SimpleNamespace(chat_completion=AsyncMock(side_effect=[completion, reviewed, plain]))
    monkeypatch.setattr(nlp_service, "get_gigachat_client", AsyncMock(return_value=client))
    monkeypatch.setattr(nlp_service.response_cache, "get", AsyncMock(return_value=None))
    monkeypatch.setattr(nlp_service.response_cache, "set", AsyncMock())
    result = await nlp_service.NLPService().generate_response(
        "Как рассчитывается отпуск?", {"rag_sources": offered},
    )
    assert explanation in result.text and "цитат" not in result.text.casefold()
    assert not result.references
    assert f"«{QUOTE}»" not in result.text
