"""A missing source is a service problem, not a new factual question."""
from copy import deepcopy
from datetime import date
from decimal import Decimal
from unittest.mock import AsyncMock, Mock
from io import BytesIO
from docx import Document as WordDocument

import pytest

from app.services.document_conversation import conversational_interview_turn
from app.services.document_formula_registry import apply_plan_to_state, build_calculation_plan
from app.services.document_schema import formula_export_issues
from app.services.document_workflow import advance_interview
from complete_form_cases import make_state


def blocked_state(*, missing_end=False):
    state = make_state("claim_debt_loan")
    state.update(phase="collecting", last_questions=["calculation"])
    state["fields"]["amount"].update(value="150000.00")
    state["fields"]["due_date"].update(value="2026-09-30")
    state["fields"]["date"].update(value="2026-11-01")
    state["fields"]["requests"].update(value="Взыскать основной долг и проценты по статье 395 ГК РФ.")
    state["fields"]["calculation"] = {"status": "incomplete", "value": None}
    facts = {"principal": "150000.00", "start_date": "2026-10-01", "partial_payments": []}
    if not missing_end:
        facts["end_date"] = "2026-11-01"
    state["calculation_facts"] = {"civil_395": facts}
    state["formula_requested_rules"] = ["civil_395", "state_duty"]
    plan = build_calculation_plan(
        state["scenario"], fields=state["fields"], facts=state["calculation_facts"],
        requested=state["formula_requested_rules"], current="calculation",
    )
    apply_plan_to_state(state, plan)
    return state


@pytest.fixture
def no_model(monkeypatch):
    client = AsyncMock(side_effect=AssertionError("source control must not call the model"))
    for module in ("document_workflow", "document_conversation", "gigachat_client"):
        monkeypatch.setattr(f"app.services.{module}.get_gigachat_client", client)
    return client


@pytest.mark.asyncio
@pytest.mark.parametrize("message", ["Я уже отвечал", "Сделай файл", "Продолжить"])
async def test_source_blocker_does_not_reask_or_turn_control_into_facts(monkeypatch, no_model, message):
    state = blocked_state()
    before = deepcopy(state)
    source = Mock(side_effect=AssertionError("no implicit source retry"))
    monkeypatch.setattr("app.services.document_formula_rate_resolver.resolve_official_rate_data", source)

    updated, answer, _ = await conversational_interview_turn(state, message)

    assert updated["phase"] == "collecting"
    assert updated["last_questions"] == []
    assert "ставк" in answer.lower()
    assert "повтори проверку источника" in answer.lower()
    assert "Сначала нужно завершить расчёт всех" not in answer
    assert updated["calculation_facts"] == before["calculation_facts"]
    for key in ("amount", "due_date", "requests"):
        assert updated["fields"][key] == before["fields"][key]
    assert "pending_answer" not in updated
    assert formula_export_issues(updated)
    no_model.assert_not_called()
    source.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("message", ["Повтори проверку источника", "Повтори"])
async def test_explicit_retry_resumes_from_saved_facts_once(monkeypatch, no_model, message):
    from app.services.document_interest_395 import KeyRateUnavailable

    state = blocked_state()
    calls = []

    def unavailable(_end):
        calls.append(_end)
        raise KeyRateUnavailable("test source unavailable")

    monkeypatch.setattr("app.services.document_formula_rate_resolver.cbr_key_rate_history", unavailable)
    failed, answer, _ = await conversational_interview_turn(state, message)
    assert len(calls) == 1
    assert failed["calculation_plan"]["status"] == "review_required"
    assert "ставк" in answer.lower()
    assert failed["last_questions"] == []

    def available(_end):
        calls.append(_end)
        return ((date(2026, 1, 1), Decimal("10")),)

    monkeypatch.setattr("app.services.document_formula_rate_resolver.cbr_key_rate_history", available)
    updated, _, _ = await conversational_interview_turn(failed, message)

    assert len(calls) == 2
    for key, value in state["calculation_facts"]["civil_395"].items():
        assert updated["calculation_facts"]["civil_395"][key] == value
    assert updated["fields"]["amount"]["value"] == "150000.00"
    assert updated["calculation_plan"]["status"] == "calculated", [
        (r["id"], r["status"], r.get("review_reason")) for r in updated["calculation_plan"]["rules"]
    ]
    assert updated["calculation_plan"]["state_duty_total"] is not None
    assert not any(issue["code"] == "pending_calculation_plan" for issue in formula_export_issues(updated))
    assert updated["rate_data"]["civil_395"].get("source_error") is None
    no_model.assert_not_called()


@pytest.mark.asyncio
async def test_missing_date_still_asks_for_that_fact_without_a_model(monkeypatch, no_model):
    state = blocked_state(missing_end=True)
    state["official_rate_lookup"] = False

    updated, answer, _ = await conversational_interview_turn(state, "Продолжить")

    assert updated["calculation_plan"]["status"] == "needs_input"
    assert "дат" in answer.lower()
    rule = next(item for item in updated["calculation_plan"]["rules"] if item["id"] == "civil_395")
    assert rule["missing"] == ["end_date"]
    assert answer == rule["question"]
    assert "Сначала нужно завершить расчёт всех" not in answer
    assert "повтори проверку источника" not in answer.lower()
    no_model.assert_not_called()


@pytest.mark.asyncio
async def test_direct_export_and_automatic_delivery_report_source_blocker(client, db_session, no_model):
    from app.api.documents import interview_file_reply
    from app.models.chat import ChatSession
    from app.models.document import Document
    from sqlalchemy import select

    state = blocked_state()
    # A saved legacy session can still have phase=ready despite its plan.
    state["phase"] = "ready"
    chat = ChatSession(user_id=1, title="Source recovery regression", document_workflow=state)
    db_session.add(chat)
    await db_session.commit()
    before = deepcopy(chat.document_workflow["fields"])

    response = await client.post(f"/documents/interviews/{chat.id}/export")
    assert response.status_code == 409
    assert "ставк" in response.json()["detail"].lower()
    answer = await interview_file_reply(chat, 1, db_session, "fallback")
    assert "ставк" in answer.lower()
    assert chat.document_workflow["fields"]["amount"] == before["amount"]
    assert chat.document_workflow["fields"]["requests"] == before["requests"]
    assert not list((await db_session.execute(select(Document))).scalars())
    no_model.assert_not_called()


@pytest.mark.asyncio
async def test_deferred_duty_review_keeps_the_next_ordinary_question(no_model):
    state = make_state("claim_debt_loan")
    state.update(phase="collecting", last_questions=["sender_address"])
    state["fields"]["sender_address"] = {"status": "incomplete", "value": None}
    state["calculation_facts"] = {"state_duty": {"source_error": "Тариф требует проверки."}}
    state["formula_requested_rules"] = ["state_duty"]
    apply_plan_to_state(state, build_calculation_plan(
        state["scenario"], fields=state["fields"], facts=state["calculation_facts"],
        requested=["state_duty"],
    ))
    assert state["calculation_plan"]["deferred"]

    updated, answer, _ = await advance_interview(state, "Продолжить")

    assert updated["last_questions"] == ["sender_address"]
    assert "адрес" in answer.lower()
    assert updated.get("question_origin") != "calculation_review"
    assert formula_export_issues(updated)
    no_model.assert_not_called()


@pytest.mark.asyncio
async def test_explicit_unfinished_calculation_draft_download_keeps_interview_open(client, db_session, monkeypatch, tmp_path):
    from app.api.documents import interview_file_reply
    from app.models.chat import ChatSession
    from app.models.document import Document
    from sqlalchemy import select
    import re

    monkeypatch.setattr('app.api.documents._storage_root', lambda: tmp_path)
    state = blocked_state()
    state['user_turns'] = ['Основной долг 150000 рублей. Прошу взыскать основной долг и проценты по статье 395 ГК РФ.']
    for key in ('sender', 'recipient'):
        state['fields'][key] = {'status': 'unknown', 'value': None}
    state['fields']['amount'].update(evidence=state['user_turns'][0], original=state['user_turns'][0])
    state['fields']['requests'].update(evidence=state['user_turns'][0], original=state['user_turns'][0])
    # The loan case has a deterministic composer. No user authentication,
    # secrets or external rate endpoint are needed in this test.
    monkeypatch.setattr('app.services.gigachat_client.get_gigachat_client', AsyncMock(side_effect=RuntimeError('offline')))
    command = 'Подготовь черновик с незавершённым расчётом'
    state, answer, _ = await conversational_interview_turn(state, command)
    assert state['requested_calculation_draft']
    chat = ChatSession(user_id=1, title='Unfinished calculation', document_workflow=state)
    db_session.add(chat)
    await db_session.flush()
    reply = await interview_file_reply(chat, 1, db_session, answer)
    assert '/download)' in reply, reply
    assert 'requested_calculation_draft' not in chat.document_workflow
    assert chat.document_workflow['phase'] == 'collecting'
    assert formula_export_issues(chat.document_workflow)
    await db_session.commit()
    document = (await db_session.execute(select(Document))).scalar_one()
    assert document.generation_meta['review_status'] == 'incomplete_calculation'
    download = await client.get(f'/documents/{document.id}/download')
    assert download.status_code == 200
    content = '\n'.join(p.text for p in WordDocument(BytesIO(download.content)).paragraphs)
    assert 'Рабочий черновик' in content and 'ставк' in content.lower() and '395' in content
    assert 'Государственная пошлина. Расчёт не завершён' in content
    assert 'ожидает завершения' in content.lower() and '150000' in re.sub(r'\s+', '', content)
    assert (await client.post(f'/documents/interviews/{chat.id}/export')).status_code == 409


@pytest.mark.asyncio
async def test_explicit_retry_rebuilds_a_sparse_legacy_plan_from_saved_facts(no_model):
    state = make_state("claim_debt_loan")
    state.update(phase="collecting", last_questions=[], official_rate_lookup=False)
    state["fields"]["amount"].update(value="150000.00")
    state["calculation_plan"] = {
        "status": "review_required",
        "rules": [{
            "id": "state_duty", "label": "Государственная пошлина",
            "status": "review_required", "missing": [], "question": None,
            "review_reason": "Не удалось восстановить расчёт денежных требований для проверки госпошлины.",
            "system_action": "rebuild_calculation_plan",
        }],
        "unresolved_rule_ids": ["state_duty"],
    }

    updated, answer, _ = await conversational_interview_turn(state, "Повтори проверку расчёта")

    rule = next(item for item in updated["calculation_plan"]["rules"] if item["id"] == "state_duty")
    assert rule.get("system_action") != "rebuild_calculation_plan"
    assert updated["fields"]["amount"]["value"] == "150000.00"
    assert "восстановить расчёт денежных требований" not in answer.lower()
    no_model.assert_not_called()
