from copy import deepcopy
from datetime import date
from decimal import Decimal
import json
from unittest.mock import Mock

import pytest

from app.services.document_formula_intake import synchronize_formula_plan


def filled(value):
    return {"status": "filled", "value": value, "original": value, "evidence": value}


def rate_state():
    return {
        "scenario": "pretense_debt_services",
        "official_rate_lookup": True,
        "formula_requested_rules": ["civil_395"],
        "fields": {
            "amount": filled("50000.00"),
            "due_date": filled("2026-09-30"),
            "date": filled("2026-10-30"),
            "requests": filled("Прошу вернуть долг за оказанные услуги."),
        },
        "calculation_facts": {
            "civil_395": {
                "start_date": "2026-10-01",
                "end_date": "2026-10-30",
                "partial_payments": [],
                "evidence": ["Частичных платежей не было."],
            },
        },
    }


def verified_rates(rule_ids, facts, fields):
    result = {}
    for rule_id in rule_ids:
        data = facts[rule_id]
        days = (date.fromisoformat(data["end_date"]) - date.fromisoformat(data["start_date"])).days
        result[rule_id] = {
            "rate_source": "Official CBR test history",
            "rate_periods": [{
                "days": days, "annual_rate": "10", "day_divisor": 365,
                "source": "Official CBR test history",
            }],
        }
    return result


@pytest.fixture
def source(monkeypatch):
    mocked = Mock(side_effect=verified_rates)
    monkeypatch.setattr(
        "app.services.document_formula_rate_resolver.resolve_official_rate_data", mocked,
    )
    return mocked


def rule(state):
    return next(item for item in state["calculation_plan"]["rules"] if item["id"] == "civil_395")


def test_unchanged_success_survives_serialization_and_does_not_repeat_lookup(source):
    state = rate_state()
    synchronize_formula_plan(state)
    first_value = rule(state)["items"][0]["value"]
    state = json.loads(json.dumps(state))

    synchronize_formula_plan(state)
    synchronize_formula_plan(state)

    assert source.call_count == 1
    assert rule(state)["status"] == "calculated"
    assert rule(state)["items"][0]["value"] == first_value
    assert state["calculation_facts"]["civil_395"]["evidence"] == ["Частичных платежей не было."]


def test_unchanged_source_failure_is_not_retried_by_service_synchronization(source):
    state = rate_state()
    source.side_effect = None
    source.return_value = {"civil_395": {"source_error": "Источник временно недоступен.", "source_error_detail": "KeyRateUnavailable"}}

    synchronize_formula_plan(state)
    facts = deepcopy(state["calculation_facts"])
    synchronize_formula_plan(state)
    synchronize_formula_plan(state)

    assert source.call_count == 1
    assert rule(state)["status"] == "review_required"
    assert rule(state)["system_action"] == "retry_key_rate_history"
    assert state["calculation_facts"] == facts
    assert state["fields"]["amount"]["value"] == "50000.00"


def test_explicit_retry_clears_failure_and_following_finish_does_not_repeat_it(source):
    state = rate_state()
    source.side_effect = [
        {"civil_395": {"source_error": "Источник временно недоступен.", "source_error_detail": "KeyRateUnavailable"}},
        verified_rates({"civil_395"}, state["calculation_facts"], state["fields"]),
    ]
    synchronize_formula_plan(state)
    facts = deepcopy(state["calculation_facts"])

    synchronize_formula_plan(state, "Повтори проверку источника", retry_sources=True)
    synchronize_formula_plan(state)

    assert source.call_count == 2
    assert state["calculation_facts"] == facts
    assert rule(state)["status"] == "calculated"
    assert "source_error" not in state["rate_data"]["civil_395"]
    assert "source_error_detail" not in state["rate_data"]["civil_395"]
    assert "source_error" not in rule(state)["inputs"]
    assert state["fields"]["amount"]["value"] == "50000.00"
    assert "397,26" in state["fields"]["requests"]["value"]


@pytest.mark.parametrize("changed", ["amount", "due_date", "date", "partial_payments"])
def test_changed_inputs_invalidate_success_even_when_the_new_source_attempt_fails(source, changed):
    state = rate_state()
    synchronize_formula_plan(state)
    if changed == "partial_payments":
        state["calculation_facts"]["civil_395"][changed] = [{"date": "2026-10-10", "amount": "5000"}]
    else:
        state["fields"][changed] = filled({
            "amount": "60000.00", "due_date": "2026-10-02", "date": "2026-10-31",
        }[changed])
    source.side_effect = None
    source.return_value = {"civil_395": {"source_error": "Источник временно недоступен."}}

    synchronize_formula_plan(state)
    synchronize_formula_plan(state)

    assert source.call_count == 2
    assert rule(state)["status"] == "review_required"
    assert not rule(state)["items"]
    assert "rate_periods" not in state["rate_data"]["civil_395"]
    assert "rate_periods" not in rule(state)["inputs"]


def test_explicit_retry_of_a_success_does_not_retain_segments_when_the_source_fails(source):
    state = rate_state()
    synchronize_formula_plan(state)
    source.side_effect = None
    source.return_value = {"civil_395": {"source_error": "Источник временно недоступен."}}

    synchronize_formula_plan(state, retry_sources=True)
    synchronize_formula_plan(state)

    assert source.call_count == 2
    assert rule(state)["status"] == "review_required"
    assert "rate_periods" not in state["rate_data"]["civil_395"]


def test_unbound_legacy_source_data_requires_a_fresh_lookup(source):
    state = rate_state()
    state["rate_data"] = {"civil_395": {"rate_periods": [{"days": 999, "annual_rate": "90", "source": "old"}]}}

    synchronize_formula_plan(state)

    assert source.call_count == 1
    assert state["rate_data"]["civil_395"]["rate_periods"][0]["days"] == 29


def test_new_period_retries_a_cached_failure_without_an_explicit_retry(source):
    state = rate_state()
    source.side_effect = None
    source.return_value = {"civil_395": {"source_error": "Нет истории за указанный период."}}
    synchronize_formula_plan(state)
    state["fields"]["date"] = filled("2026-10-31")
    source.side_effect = verified_rates

    synchronize_formula_plan(state)
    synchronize_formula_plan(state)

    assert source.call_count == 2
    assert rule(state)["status"] == "calculated"
    assert state["rate_data"]["civil_395"]["rate_periods"][0]["days"] == 30
    assert "source_error" not in state["rate_data"]["civil_395"]


def test_imported_periods_keep_existing_registry_validation_without_source_lookup(source):
    state = rate_state()
    imported = {"rate_periods": [{"days": 29, "annual_rate": "10", "day_divisor": 365}]}
    state["calculation_facts"]["civil_395"].update(deepcopy(imported))

    synchronize_formula_plan(state)
    synchronize_formula_plan(state, retry_sources=True)

    assert source.call_count == 0
    assert rule(state)["status"] == "review_required"
    assert rule(state)["system_action"] == "verify_key_rate_history"
    assert state["calculation_facts"]["civil_395"]["rate_periods"] == imported["rate_periods"]


def test_lookup_opt_out_remains_offline_even_for_explicit_retry(source):
    state = rate_state()
    state["official_rate_lookup"] = False

    synchronize_formula_plan(state, retry_sources=True)

    assert source.call_count == 0
    assert rule(state)["status"] == "review_required"


@pytest.mark.parametrize("rule_id", ["civil_395", "labor_delay_236"])
@pytest.mark.parametrize("payments", [
    [{"date": "2026-10-10", "amount": "60000"}],
    [{"date": "2026-09-10", "amount": "1000"}],
    [{"date": "2026-10-10", "amount": "-1000"}],
    [{"date": "2026-10-10"}],
    [{"date": "2026-10-10", "amount": "30000"}, {"date": "2026-10-11", "amount": "30000"}],
    "неразобранный платёж",
])
def test_invalid_payment_facts_are_input_errors_and_never_load_a_source(monkeypatch, rule_id, payments):
    from app.services.document_formula_rate_resolver import resolve_official_rate_data

    load = Mock(side_effect=AssertionError("Invalid payment facts must not fetch source history"))
    monkeypatch.setattr("app.services.document_formula_rate_resolver._history_segments", load)
    facts = {rule_id: {
        "principal": "50000", "start_date": "2026-10-01", "end_date": "2026-10-30",
        "partial_payments": payments,
    }}

    result = resolve_official_rate_data({rule_id}, facts, {})

    assert result[rule_id]["input_error"]
    assert "source_error" not in result[rule_id]
    assert "rate_periods" not in result[rule_id]
    load.assert_not_called()


def test_corrected_payment_clears_cached_input_error_before_calculating(monkeypatch):
    state = rate_state()
    state["calculation_facts"]["civil_395"]["partial_payments"] = [{"date": "2026-10-10", "amount": "60000"}]
    load = Mock(return_value=((date(2026, 1, 1), Decimal("10")),))
    monkeypatch.setattr("app.services.document_formula_rate_resolver.cbr_key_rate_history", load)

    synchronize_formula_plan(state)
    synchronize_formula_plan(state)

    assert rule(state)["status"] == "needs_input"
    assert rule(state)["missing"] == ["partial_payments"]
    assert not rule(state).get("system_action")
    assert "input_error" in state["rate_data"]["civil_395"]
    load.assert_not_called()

    state["calculation_facts"]["civil_395"]["partial_payments"] = [{"date": "2026-10-10", "amount": "5000"}]
    synchronize_formula_plan(state)
    synchronize_formula_plan(state)

    load.assert_called_once()
    assert rule(state)["status"] == "calculated"
    assert "input_error" not in state["rate_data"]["civil_395"]
    assert "input_error" not in rule(state)["inputs"]
    assert "source_error" not in rule(state)["inputs"]
