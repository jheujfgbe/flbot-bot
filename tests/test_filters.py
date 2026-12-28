"""Тесты жёстких фильтров и классификации."""

from __future__ import annotations

from flbot.core.filters import FilterEngine, FilterRules
from flbot.models import Order


def make_order(**overrides) -> Order:
    fields = {
        "platform": "flru",
        "external_id": "1",
        "title": "Сделать парсер товаров",
        "description": "Нужен парсинг каталога на python",
        "url": "https://www.fl.ru/projects/1/",
        "category": "Программирование",
        "published_at": None,
    }
    fields.update(overrides)
    return Order(**fields)


def test_parser_order_passes_and_classified():
    verdict = FilterEngine(FilterRules()).check(make_order())
    assert verdict.ok
    assert verdict.risk == "low"
    assert any("Скрипты" in capability for capability in verdict.capabilities)


def test_vacancy_blocked():
    verdict = FilterEngine(FilterRules()).check(make_order(is_vacancy=True))
    assert not verdict.ok
    assert "вакансия" in verdict.reason


def test_video_blocked_by_risk():
    order = make_order(
        title="Сделать видео (9:16) про шапку ушанку",
        description="Нужны эффекты Kling, метель, снег",
    )
    verdict = FilterEngine(FilterRules()).check(order)
    assert not verdict.ok
    assert "не делает" in verdict.reason


def test_fraud_stoplist():
    order = make_order(description="Нужна накрутка отзывов в магазине")
    verdict = FilterEngine(FilterRules()).check(order)
    assert not verdict.ok
    assert "стоп-лист" in verdict.reason


def test_budget_bounds():
    rules = FilterRules(min_budget=1000)
    verdict = FilterEngine(rules).check(make_order(budget_min=100, budget_max=100))
    assert not verdict.ok
    rules = FilterRules(max_budget=500)
    verdict = FilterEngine(rules).check(make_order(budget_min=900, budget_max=900))
    assert not verdict.ok


def test_keywords():
    rules = FilterRules(include_any=["бот"])
    assert FilterEngine(rules).check(make_order(title="Нужен телеграм-бот")).ok
    assert not FilterEngine(rules).check(make_order()).ok
    rules = FilterRules(exclude=["спешно"])
    assert not FilterEngine(rules).check(make_order(description="Нужно спешно, горит")).ok


def test_english_filtered_when_ru_only():
    rules = FilterRules(languages=["ru"])
    order = make_order(title="Build a landing page", description="Need a simple HTML landing page")
    assert not FilterEngine(rules).check(order).ok


def test_kwork_partial_budget_overlap_is_display_only():
    engine = FilterEngine(FilterRules(min_budget=1000, max_budget=10000))
    for low, high in [(500, 1500), (10000, 30000), (500, 1000), (500, 30000)]:
        order = make_order(platform="kwork", budget_min=low, budget_max=high)
        assert engine.check(order).ok
        assert engine.budget_failure(order) is not None
        assert not engine.check(make_order(budget_min=low, budget_max=high)).ok
    for low, high in [(500, 999), (10001, 30000), (None, 500), (12000, None)]:
        assert not engine.check(make_order(platform="kwork", budget_min=low, budget_max=high)).ok
    exact = make_order(platform="kwork", budget_min=1000, budget_max=10000)
    assert engine.check(exact).ok
    assert engine.budget_failure(exact) is None


def test_kwork_display_cap_does_not_change_other_platforms():
    engine = FilterEngine(FilterRules(min_budget=1000, kwork_display_max=10000))
    order = make_order(platform="kwork", budget_min=15000, budget_max=30000)
    assert not engine.check(order).ok
    assert engine.budget_failure(order) is None
    assert engine.check(make_order(budget_min=15000, budget_max=30000)).ok
