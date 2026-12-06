from decimal import Decimal

from app.services.document_calculation_ledger import collect_calculation_turn


def filled(value):
    return {"status": "filled", "value": value, "original": str(value), "evidence": str(value)}


def incomplete():
    return {"status": "incomplete", "value": None}


def test_dense_delivery_interval_uses_explicit_dates_and_full_requirement_total():
    state = {
        "scenario": "pretense_consumer_late_delivery",
        "revision": 0,
        "fields": {
            "amount": filled("80000"),
            "delivery_due": filled("2026-09-10"),
            "delivery_status": filled("03.10.2026 товар не доставлен"),
            "requests": incomplete(),
        },
    }

    changed = collect_calculation_turn(
        state,
        (
            "Потребитель — Алексеева Мария Викторовна. 01.09.2026 заказана стиральная машина, "
            "предоплата 80 000 рублей. Срок доставки — не позднее 10.09.2026. "
            "По состоянию на 03.10.2026 товар не доставлен. Требую вернуть 80 000 рублей "
            "предоплаты и выплатить неустойку 0,5% суммы предоплаты за каждый день просрочки. "
            "Рассчитать неустойку с 11.09.2026 по 03.10.2026 включительно — 23 календарных дня."
        ),
        "requests",
    )

    assert changed == {"requests"}
    facts = state["calculation_facts"]["consumer_delay_penalty"]
    assert facts["start_date"] == "2026-09-11"
    assert facts["end_date"] == "2026-10-03"
    assert facts["days"] == 23
    penalty = next(item for item in state["calculation_plan"]["items"] if item["kind"] == "consumer_penalty")
    assert Decimal(penalty["value"]) == Decimal("9200.00")
    assert state["calculation_plan"]["recovery_total"] == "89200.00"
    assert "Общая сумма требования составляет 89 200 рублей" in state["fields"]["additional_claims"]["value"]


def test_dense_service_interval_uses_explicit_dates_and_full_requirement_total():
    state = {
        "scenario": "pretense_consumer_defective_service",
        "revision": 0,
        "fields": {
            "amount": filled("18500"),
            "requests": incomplete(),
        },
    }

    changed = collect_calculation_turn(
        state,
        (
            "Ремонт стиральной машины стоил 18 500 рублей. Требую вернуть оплату и "
            "взыскать неустойку 3% цены услуги за каждый день просрочки. "
            "Срок возврата истёк 20.11.2026. Рассчитать неустойку с 21.11.2026 "
            "по 26.11.2026 включительно — 6 дней."
        ),
        "requests",
    )

    assert changed == {"requests"}
    facts = state["calculation_facts"]["consumer_delay_penalty"]
    assert facts["start_date"] == "2026-11-21"
    assert facts["end_date"] == "2026-11-26"
    assert facts["days"] == 6
    penalty = next(item for item in state["calculation_plan"]["items"] if item["kind"] == "consumer_penalty")
    assert Decimal(penalty["value"]) == Decimal("3330.00")
    assert state["calculation_plan"]["recovery_total"] == "21830.00"
    assert "Общая сумма требования составляет 21 830 рублей" in state["fields"]["additional_claims"]["value"]
