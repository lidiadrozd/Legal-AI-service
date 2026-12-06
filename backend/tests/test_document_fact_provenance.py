"""Export-boundary checks for identities, addresses, amounts and dates."""
from io import BytesIO
from pathlib import Path

import pytest
from docx import Document as DocxDocument

from app.services.document_fact_provenance import (
    audit_sensitive_fields,
    missing_data_placeholder,
    sanitize_sensitive_state,
)
from app.services.document_scenarios import SCENARIOS, render_scenario
from app.services.document_workflow import new_state


SCENARIO = "pretense_consumer_defective_goods"


def state_with(**values):
    scenario = SCENARIOS[SCENARIO]
    state = new_state("Составьте претензию продавцу")
    state.update(
        scenario=SCENARIO,
        phase="ready",
        fields={field.key: {"status": "unknown", "value": None} for field in scenario.fields},
    )
    state["fields"].update(values)
    return state


@pytest.mark.parametrize(
    ("key", "value", "evidence"),
    [
        ("sender", "Иванов Иван Иванович", None),
        ("recipient_address", "г. Москва, ул. Ленина, д. 1", None),
        ("amount", "7000.00", "Я заплатил 40 000 рублей"),
        ("date", "2026-11-16", "Дата документа 15.11.2026"),
    ],
)
def test_model_sensitive_fact_without_matching_user_evidence_is_removed(key, value, evidence):
    item = {"status": "filled", "value": value, "origin": "llm_extraction"}
    if evidence:
        item["evidence"] = evidence
    state = state_with(**{key: item})
    state["user_turns"] = [evidence or "Пользователь этого не сообщал"]

    safe, issues = sanitize_sensitive_state(state)

    assert safe["fields"][key]["status"] == "unknown"
    assert safe["fields"][key]["value"] is None
    assert safe["fields"][key]["rejected_value"] == value
    assert issues == [{
        "field": key,
        "code": "unsupported_sensitive_fact",
        "reason": "evidence_mismatch" if evidence else "missing_provenance",
    }]


def test_linked_literal_evidence_accepts_nbsp_money_and_identity():
    turn = "Покупатель Петров Алексей Сергеевич заплатил 40\u202f000 рублей."
    state = state_with(
        sender={
            "status": "filled", "value": "Петров Алексей Сергеевич",
            "evidence": "Петров Алексей Сергеевич", "origin": "model_extraction",
        },
        amount={
            "status": "filled", "value": "40000.00",
            "evidence": "40\u202f000 рублей", "origin": "model_extraction",
        },
    )
    state["user_turns"] = [turn]

    safe, issues = sanitize_sensitive_state(state)

    assert not issues
    assert safe["fields"]["sender"]["provenance_status"] == "verified_user_quote"
    assert safe["fields"]["amount"]["provenance_status"] == "verified_user_quote"


def test_deterministic_arithmetic_is_retained_with_explicit_inputs():
    state = state_with(
        amount={"status": "filled", "value": "40000.00"},
        claim_price={
            "status": "filled", "value": "480000.00",
            "origin": "arithmetic", "inputs": ["amount"],
        },
    )

    safe, issues = audit_sensitive_fields(state)

    assert not issues
    assert safe["claim_price"]["value"] == "480000.00"
    assert safe["claim_price"]["provenance_status"] == "verified_deterministic_derivation"


def test_derived_signature_is_removed_when_its_identity_input_is_rejected():
    state = state_with(
        sender={
            "status": "filled", "value": "Иванов Иван Иванович",
            "origin": "llm_extraction", "evidence": "Петров Алексей Сергеевич",
        },
        signature={
            "status": "filled", "value": "Иванов Иван Иванович",
            "origin": "personal_author_signature", "inputs": ["sender"],
        },
    )
    # Deliberately put the derived value first to prove that dict order cannot
    # bypass dependency validation.
    fields = state["fields"]
    state["fields"] = {"signature": fields["signature"], **{key: value for key, value in fields.items() if key != "signature"}}
    state["user_turns"] = ["Покупатель Петров Алексей Сергеевич"]

    safe, issues = sanitize_sensitive_state(state)

    assert {issue["field"] for issue in issues} == {"sender", "signature"}
    assert safe["fields"]["sender"]["status"] == "unknown"
    assert safe["fields"]["signature"]["status"] == "unknown"


def test_derived_signature_must_equal_its_verified_identity_input():
    state = state_with(
        sender={"status": "filled", "value": "Петров Алексей Сергеевич"},
        signature={
            "status": "filled", "value": "Иванов Иван Иванович",
            "origin": "personal_author_signature", "inputs": ["sender"],
        },
    )

    safe, issues = sanitize_sensitive_state(state)

    assert [issue["field"] for issue in issues] == ["signature"]
    assert safe["fields"]["signature"]["status"] == "unknown"


def test_legacy_unattributed_sensitive_value_is_preserved_and_marked():
    state = state_with(sender={"status": "filled", "value": "Петров Алексей Сергеевич"})

    safe, issues = sanitize_sensitive_state(state)

    assert not issues
    assert safe["fields"]["sender"]["value"] == "Петров Алексей Сергеевич"
    assert safe["fields"]["sender"]["provenance_status"] == "legacy_unattributed"


def test_render_audit_replaces_a_late_model_invention_with_named_placeholder():
    state = state_with()
    document_fields = dict(state["fields"])
    document_fields["recipient"] = {
        "status": "filled", "value": 'ООО «Выдуманный продавец»', "origin": "assistant_draft",
    }

    safe, issues = audit_sensitive_fields(state, document_fields)
    text = render_scenario(SCENARIOS[SCENARIO], safe)

    assert issues and issues[0]["field"] == "recipient"
    assert "Выдуманный продавец" not in text
    label = next(field.label for field in SCENARIOS[SCENARIO].fields if field.key == "recipient")
    assert missing_data_placeholder(label) in text


def test_render_audit_rejects_address_invented_inside_model_narrative():
    state = state_with(facts={
        "status": "filled", "value": "Холодильник перестал охлаждать.",
        "original": "Холодильник перестал охлаждать.",
        "evidence": "Холодильник перестал охлаждать.",
    })
    state["user_turns"] = ["Холодильник перестал охлаждать."]
    document_fields = dict(state["fields"])
    document_fields["facts"] = {
        **state["fields"]["facts"],
        "value": "Холодильник перестал охлаждать. Магазин находится по адресу г. Москва, ул. Ленина, д. 1.",
        "origin": "assistant_draft",
    }

    safe, issues = audit_sensitive_fields(state, document_fields)

    assert issues == [{
        "field": "facts", "code": "unsupported_sensitive_fact", "reason": "evidence_mismatch",
    }]
    assert safe["facts"]["status"] == "unknown"
    assert safe["facts"]["value"] is None


@pytest.mark.asyncio
@pytest.mark.parametrize("scenario", ["pretense_consumer_defective_goods", "claim_damage_flood"])
@pytest.mark.parametrize(("reply", "expected"), [
    ("сегодня", "2026-12-31"), ("завтра", "2027-01-01"), ("вчера", "2026-12-30"),
])
async def test_relative_date_after_invalid_dates_survives_export_on_another_day(scenario, reply, expected, monkeypatch):
    from datetime import date
    from unittest.mock import AsyncMock
    from app.services.document_conversation import conversational_interview_turn
    from app.services.document_docx_template import fill_docx_template
    from app.services.document_template_library import load_text_package

    template = SCENARIOS[scenario]
    state = new_state(template.title)
    state.update(scenario=scenario, phase="collecting", last_questions=["date"], turn_date="2026-12-31",
                 official_rate_lookup=False, text_package=load_text_package(template),
                 fields={f.key: {"status": "unknown", "value": None} for f in template.fields if f.key != "date"},
                 conversation=[{"role": "assistant", "content": "Какую дату документа указываем?"}])
    offline = AsyncMock(side_effect=RuntimeError("offline"))
    monkeypatch.setattr("app.services.document_conversation.get_gigachat_client", offline)
    monkeypatch.setattr("app.services.document_workflow.get_gigachat_client", offline)
    for invalid in ("12.11.8099", "30.02.2027"):
        state, _, _ = await conversational_interview_turn(state, invalid)
        assert state["fields"]["date"]["status"] == "incomplete"
        assert state["last_questions"] == ["date"]

    state, _, _ = await conversational_interview_turn(state, reply)
    assert state["fields"]["date"]["value"] == expected
    state["turn_date"] = "2027-01-04"
    safe_state, issues = sanitize_sensitive_state(state)
    fields, render_issues = audit_sensitive_fields(safe_state)
    assert "date" not in {i["field"] for i in issues + render_issues}
    doc = DocxDocument(BytesIO(fill_docx_template(state["text_package"], template, fields)))
    assert any(date.fromisoformat(expected).strftime("%d.%m.%Y") in p.text for p in doc.paragraphs)


def test_older_export_can_recover_today_without_reusing_the_current_day():
    state = state_with(date={"status": "unknown", "value": None, "origin": "source_bound_extraction",
                             "original": "сегодня", "evidence": "сегодня", "rejected_value": "2026-11-22",
                             "provenance_error": "evidence_mismatch"})
    state.update(user_turns=["сегодня"], turn_date="2026-11-24")
    recovered, issues = sanitize_sensitive_state(state)
    assert not issues
    assert recovered["fields"]["date"]["value"] == "2026-11-22"
    rendered = {**recovered["fields"], "date": {**recovered["fields"]["date"], "value": "2026-11-24"}}
    assert [i["field"] for i in audit_sensitive_fields(recovered, rendered)[1]] == ["date"]


def test_model_can_bind_today_in_a_labelled_narrative_only_to_its_own_turn():
    from app.services.document_workflow import FieldUpdate, apply_updates

    source = "Купила 3 ноября 2026 года. Дата документа — сегодня."
    state = state_with()
    state.update(turn_date="2026-11-22", user_turns=[source])
    update = FieldUpdate(key="date", status="filled", value="сегодня", evidence="Дата документа — сегодня.")
    captured = apply_updates(state, [update], source, latest_message=source, semantic_evidence=True)
    assert audit_sensitive_fields(captured)[0]["date"]["value"] == "2026-11-22"
    state.update(turn_date="2026-11-24", user_turns=[source, "Я уже отвечала"])
    replayed = apply_updates(state, [update], source, latest_message="", semantic_evidence=True)
    assert replayed["fields"]["date"]["value"] is None


@pytest.mark.asyncio
async def test_exported_docx_never_contains_unsupported_model_identity(
    db_session, test_user, monkeypatch, tmp_path,
):
    from app.api.documents import prepare_interview_file
    import app.api.documents as api
    from app.models.chat import ChatSession
    from app.models.document import Document as StoredDocument
    from app.services.document_template_library import load_text_package

    monkeypatch.setattr(api, "_storage_root", lambda: tmp_path)
    monkeypatch.setattr("app.services.document_quality.quality_issues", lambda _state: [])
    monkeypatch.setattr("app.services.document_drafting.narrative_keys", lambda _state: [])
    state = state_with(
        sender={
            "status": "filled", "value": "Иванов Иван Иванович",
            "origin": "llm_extraction", "evidence": "Петров Алексей Сергеевич",
        },
    )
    state.update(
        text_package=load_text_package(SCENARIOS[SCENARIO]),
        user_turns=["Покупатель Петров Алексей Сергеевич"],
        filename="provenance-test",
    )
    chat = ChatSession(user_id=test_user.id, title="Provenance QA", document_workflow=state)
    db_session.add(chat)
    await db_session.flush()

    result = await prepare_interview_file(chat, test_user.id, db_session)
    stored = await db_session.get(StoredDocument, result.document_id)
    docx = DocxDocument(BytesIO(Path(stored.file_path).read_bytes()))
    text = "\n".join(docx.element.itertext())

    assert "Иванов Иван Иванович" not in text
    assert "ДАННЫЕ ОТСУТСТВУЮТ" in text
    assert stored.generation_meta["fact_provenance_issues"][0]["field"] == "sender"
