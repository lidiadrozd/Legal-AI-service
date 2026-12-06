import pytest

from app.services.document_workflow import FieldUpdate, apply_updates, new_state, normalize_money


@pytest.mark.parametrize("separator", [" ", "\u00a0", "\u202f", "\u2009"])
@pytest.mark.parametrize("tail, expected", [
    (" рублей", "40000.00"),
    (",50 рублей", "40000.50"),
    (".50 ₽", "40000.50"),
    (",5 руб.", "40000.50"),
    ("", "40000.00"),
])
def test_typographic_thousands_separators_keep_the_whole_money_value(separator, tail, expected):
    assert normalize_money(f"40{separator}000{tail}") == expected


@pytest.mark.parametrize("raw, expected", [
    ("40000 рублей", "40000.00"),
    ("1\u202f234\u202f567,89 рублей", "1234567.89"),
    ("1\u00a0234\u2009567.89 ₽", "1234567.89"),
    ("40,5 тыс. рублей", "40500.00"),
    ("1,5 млн рублей", "1500000.00"),
    ("40\u202f000 рублей ежемесячно", "40000.00"),
])
def test_money_units_and_multiple_groups_remain_supported(raw, expected):
    assert normalize_money(raw) == expected


@pytest.mark.parametrize("raw", [
    "40 00 рублей", "4000 000 рублей", "40\u202f00 рублей", "40\u200900 рублей",
    "40\t000 рублей", "40\n000 рублей", "40\u200b000 рублей",
    "40 000 или 50 000 рублей", "40 000,00,50 рублей", "40 000,123 рублей",
    "+7 999 123 45 67", "8\u202f999\u202f123\u202f45\u202f67", "телефон 89991234567",
    "долг: 40000, договор № 50000", "случайные цифры 12345", "-40\u202f000 рублей",
    "0 рублей", "1000000000000001 рублей",
])
def test_invalid_groups_phones_and_ambiguous_values_are_not_coerced_to_money(raw):
    assert normalize_money(raw) is None


def test_narrow_space_answer_fills_amount_and_keeps_literal_evidence():
    state = new_state("Подготовь претензию о возврате займа")
    state.update(scenario="pretense_debt_loan", phase="collecting", last_questions=["amount"])
    answer = "40\u202f000 рублей"

    updated = apply_updates(state, [FieldUpdate(key="amount", status="filled", value=answer, evidence=answer)], answer)

    assert updated["fields"]["amount"]["status"] == "filled"
    assert updated["fields"]["amount"]["value"] == "40000.00"
    assert updated["fields"]["amount"]["original"] == answer
    assert updated["fields"]["amount"]["evidence"] == answer
    assert updated["fields"]["amount"]["error"] is None
    assert state["fields"] == {}


@pytest.mark.parametrize("money, expected", [
    ("40 000 рублей", "40000.00"),
    ("40\u00a0000 рублей", "40000.00"),
    ("40\u202f000 рублей", "40000.00"),
    ("40\u2009000 рублей", "40000.00"),
    ("40\u202f500 рублей", "40500.00"),
    ("40\u202f500,75 рублей", "40500.75"),
    ("1\u202f234\u202f567.89 рублей", "1234567.89"),
])
def test_initial_fridge_purchase_intake_keeps_all_amount_groups_without_a_model(money, expected):
    from app.services.document_form_intake import collect_form_turn
    from app.services.document_scenarios import SCENARIOS
    from app.services.document_template_library import load_text_package

    prompt = f"Я купил холодильник 12 ноября 2026 года в ООО «Магазин» за {money}. Он не охлаждает."
    state = new_state(prompt)
    state.update(scenario="pretense_consumer_defective_goods", phase="collecting")
    state["text_package"] = load_text_package(SCENARIOS[state["scenario"]])

    consumed = collect_form_turn(state, prompt, None)

    assert "amount" in consumed
    assert state["fields"]["amount"]["status"] == "filled"
    assert state["fields"]["amount"]["value"] == expected
    assert money in state["fields"]["amount"]["evidence"]
    assert state["fields"]["amount"]["origin"] == "source_bound_extraction"


@pytest.mark.parametrize("money", [
    "40\u202f50 рублей", "4000 500 рублей", "40\u200b500 рублей", "40\t500 рублей",
    "40  500 рублей", "-40\u202f500 рублей", "40\u202f500,123 рублей",
    "40\u202f500 рублей или 45\u202f500 рублей",
])
def test_consumer_price_never_uses_a_trailing_group_or_selects_an_ambiguous_price(money):
    from app.services.document_consumer_facts import collect_consumer_facts

    captured = {}
    collect_consumer_facts(
        {"scenario": "pretense_consumer_defective_goods"},
        f"Купил холодильник за {money}",
        lambda key, value, evidence: captured.update({key: value}),
    )

    assert "amount" not in captured
