import pytest

from app.services import live_legal_sources as live
from app.services.answer_norms import CODE_URLS, TK_KEY
from app.services.consultant_article_quotes import ArticleQuote
from app.services.legal_sources import LegalSource, NormIdentity


@pytest.mark.asyncio
async def test_resolves_only_missing_articles_and_preserves_marker_ids(monkeypatch):
    verified = LegalSource(NormIdentity(TK_KEY, "136"), CODE_URLS[TK_KEY], "local", "a" * 64,
                           "statute_text", "Верифицированный текст.")
    summary = LegalSource(NormIdentity(TK_KEY, "96"), CODE_URLS[TK_KEY], "local", "b" * 64,
                          "operator_summary")
    existing = [{"citation_id": 7, "legal_source": verified}, {"citation_id": 3, "legal_source": summary}]

    async def lookup(query, norms):
        assert [norm.article for norm in norms] == ["91", "96"]
        return [ArticleQuote(norm, "Текст статьи.", "Текст статьи.", CODE_URLS[TK_KEY], "live") for norm in norms]

    monkeypatch.setattr(live, "find_article_quotes", lookup)
    items = await live.resolve_live_legal_sources(
        "Какие правила действуют?", "Статья 91 ТК РФ и статья 136 ТК РФ. [Источник 3]", existing)
    assert [item["citation_id"] for item in items] == [8, 3]
    assert all(item["legal_source"].has_verified_excerpt and item["origin"] == "live_source" for item in items)


def test_format_live_sources_contains_marker_scope_and_exact_quote():
    excerpt = "Заработная плата выплачивается не реже чем каждые полмесяца."
    source = LegalSource(NormIdentity(TK_KEY, "136", "6"), CODE_URLS[TK_KEY], "2026-10-01",
                         "b" * 64, "statute_text", excerpt)
    rendered = live.format_live_legal_sources([{"citation_id": 3, "legal_source": source}])
    assert "[Источник 3] ТК РФ, статья 136, часть 6" in rendered
    assert f"«{excerpt}»" in rendered
