import pytest

from app.services.document_drafting import _numbers, _protect_numbers, validate_edit


@pytest.mark.parametrize("separator", [" ", "\u00a0", "\u202f", "\u2009"])
@pytest.mark.parametrize("tail, expected", [
    (" рублей", "40000"),
    (",50 рублей", "40000.5"),
    (".50 ₽", "40000.5"),
    ("", "40000"),
])
def test_editorial_compares_the_whole_amount_across_typographic_spaces(separator, tail, expected):
    source = f"Цена 40{separator}000{tail}."
    candidate = f"Цена 40 000{tail}."

    assert _numbers(source) == {expected}
    assert validate_edit(candidate, source)


@pytest.mark.parametrize("separator", [" ", "\u00a0", "\u202f", "\u2009"])
@pytest.mark.parametrize("changed_amount", ["40 500", "40", "0", "40 000,01"])
def test_editorial_rejects_a_real_amount_change_or_a_trailing_fragment(separator, changed_amount):
    source = f"Цена 40{separator}000 рублей."

    assert not validate_edit(f"Цена {changed_amount} рублей.", source)


@pytest.mark.parametrize("separator", [" ", "\u00a0", "\u202f", "\u2009"])
def test_editorial_protects_one_literal_amount_including_all_groups_and_kopecks(separator):
    amount = f"1{separator}234{separator}567,89"
    source = f"Цена {amount} рублей."

    masked, values = _protect_numbers(source)

    assert masked == "Цена [ДАННЫЕ_A] рублей."
    assert values == {"[ДАННЫЕ_A]": amount}
    assert masked.replace("[ДАННЫЕ_A]", values["[ДАННЫЕ_A]"]) == source
    assert _numbers(source) == {"1234567.89"}


def test_date_and_identifier_protection_remain_independent_of_money_typography():
    source = "Договор № 18/2026 от 12.11.2026; цена 40\u202f000,50 рублей."

    masked, values = _protect_numbers(source)

    assert list(values.values()) == ["18/2026", "12.11.2026", "40\u202f000,50"]
    assert masked == "Договор № [ДАННЫЕ_A] от [ДАННЫЕ_B]; цена [ДАННЫЕ_C] рублей."
    assert validate_edit(source.replace("\u202f", " "), source)
    assert not validate_edit(source.replace("18/2026", "19/2026"), source)
    assert not validate_edit(source.replace("12.11.2026", "13.11.2026"), source)


def test_equivalent_date_and_money_units_still_compare_equal():
    source = "Оплата 40\u2009000 рублей до 12 ноября 2026 года."

    assert _numbers("Оплата 40 тыс. рублей до 12.11.2026.") == _numbers(source)
    assert validate_edit("Оплата 40 000 рублей до 12.11.2026.", source)
    assert not validate_edit("Оплата 40 000 рублей до 13.11.2026.", source)
