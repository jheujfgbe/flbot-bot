"""Все биржи наравне: порог бюджета в рублях для любой валюты, правила понимают английские заказы,
общая витрина не кормит модель чужими профессиями, очередь чередует биржи, MQL5 читается там,
где витрина открыта."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from flbot.core.capabilities import rule_assess
from flbot.core.filters import FilterEngine, FilterRules, Verdict
from flbot.core.pipeline import Pipeline, Processed, fair_order, order_card, priority
from flbot.db import Database
from flbot.models import Order
from flbot.platforms.mql5 import JOB_URL, Mql5Adapter, page_url, parse_page
from tests.test_bot_parts import stub_chain

NOW = datetime(2026, 12, 13, 12, tzinfo=UTC)
RULES = FilterRules(min_budget=1000)


def make_order(**overrides) -> Order:
    fields = {
        "platform": "freelancer",
        "external_id": "1",
        "title": "Python Web Scraping Script",
        "description": "Scrape product prices into a CSV file",
        "url": "https://www.freelancer.com/projects/python/1",
        "category": "python",
        "currency": "USD",
        "budget_min": 50,
        "budget_max": 50,
        "free_to_reply": True,
    }
    fields.update(overrides)
    return Order(**fields)


# --- бюджет в одной валюте ---


def test_dollar_budget_is_compared_in_rubles():
    """Порог один и в рублях: заказ за $50 — это около 4 000 ₽, а не «меньше тысячи»."""
    verdict = FilterEngine(RULES).check(make_order())
    assert verdict.ok
    cheap = FilterEngine(RULES).check(make_order(budget_min=5, budget_max=5))
    assert not cheap.ok and "бюджет ниже 1 000 ₽" in cheap.reason
    ruble = FilterEngine(RULES).check(
        make_order(platform="kwork", currency="RUB", budget_min=900, budget_max=900)
    )
    assert not ruble.ok and "бюджет ниже 1 000 ₽" in ruble.reason


NBSP = "\u00a0"  # неразрывный пробел внутри сумм, как их печатает бот


def test_card_shows_rubles_next_to_foreign_money():
    assert make_order().budget_with_rub == f"50 $ · ≈ 4{NBSP}000 ₽"
    assert make_order(budget_min=30, budget_max=250).budget_with_rub == (
        f"от 30 до 250 $ · ≈ от 2{NBSP}400 до 20{NBSP}000 ₽"
    )
    ruble = make_order(platform="kwork", currency="RUB", budget_min=3000, budget_max=3000)
    assert ruble.budget_with_rub == f"3{NBSP}000 ₽" == ruble.budget_text
    # Сумма в десятки миллионов — ошибка витрины, пересчитывать её бессмысленно.
    silly = make_order(budget_min=42_644_907_640, budget_max=42_644_907_640)
    assert silly.budget_with_rub == silly.budget_text
    assert make_order(currency=None, budget_min=None, budget_max=None).budget_with_rub == "бюджет не указан"


def test_card_line_carries_the_ruble_equivalent():
    card = Processed(make_order(), Verdict(True))
    assert f"50 $ · ≈ 4{NBSP}000 ₽" in order_card(card)
    assert "Freelancer.com" in order_card(card)


# --- правила понимают английский ---

# Как их читает общая витрина (Freelancer.com): знакомая работа — только по названию заказа.
@pytest.mark.parametrize(
    ("title", "in_scope", "blocked"),
    [
        ("Python Web Scraping Script for E-commerce Prices", True, False),
        ("Develop My WordPress Business Website", True, False),
        ("Data Entry from PDFs", True, False),
        ("Beginner-Friendly English Article Writing", True, False),
        ("SEO Articles for Customer Questions", True, False),  # это тексты, а не продвижение
        ("Build a Rewards Earning Website", True, False),
        ("Convert PDF Data to Excel", True, False),
        ("Fix Website Login Issues", True, False),
        ("Build Online Video Editing Platform", True, False),  # разработка сервиса, не монтаж
        ("Build a Taxi Driver App", True, False),  # «driver» — не выездная работа
        ("Build AI Career Development Platform", True, False),  # «career» — не найм
        ("AI English Speaking Tutor App", True, False),  # приложение, а не уроки
        ("Offline Survey App and Dashboard", True, False),  # опрос — не участие в нём
        # профессия — клиент, а не задание: таких не отвергают, даже если работы в названии не узнали
        ("Add my logo to the website homepage", False, False),
        ("Houston Cooler, Freezer & HVAC Website", False, False),
        ("User-Friendly Accountant Portfolio Website", False, False),
        ("Pageant Show Coordination", False, False),  # чужая работа — правилам не узнать её
        ("Wedding Photo Culling and Retouching", False, True),
        ("Greek Gyros Shop Logo Design", False, True),
        ("International SEO for Kumbh Tourism", False, True),
        ("Licensed medical doctor to review and sign patient guides", False, True),
        ("Virtual Assistant Needed", False, True),
        ("Chilled-Water HVAC Shop Drawings", False, True),
        ("Handwritten Notes Typing Service", False, True),
        ("Full-Stack & Mobile Developers - AMERICAN CITIZENS ONLY", False, True),
        ("Buying a small live Android app or game", False, True),
        ("US/UK Web Design Sales Closer", False, True),
    ],
)
def test_english_orders_are_sorted_by_the_rules(title, in_scope, blocked):
    assessment = rule_assess(make_order(title=title, description=""), title_only=True)
    assert assessment.in_scope is in_scope, (title, assessment)
    assert assessment.undeliverable is blocked, (title, assessment.blocker)


def test_client_profession_in_the_title_does_not_reject_a_dev_order():
    """Там, где описание тоже читается (Kwork, FL.ru), сайт для вентиляционщиков — обычный заказ."""
    hvac = make_order(
        platform="flru", currency="RUB", title="Houston Cooler, Freezer & HVAC Website",
        description="Build a WordPress site",
    )
    assert rule_assess(hvac).in_scope


def test_russian_orders_are_not_hurt_by_english_keywords():
    """Слова, которыми называют клиента, а не его профессию, заказ не отвергают."""
    for title in (
        "Адаптивная вёрстка по Figma и интеграция с 1С-Битрикс",
        "Собрать в Elementor страницы сайта по макетам и текстам",  # в «Elementor» сидит «mentor»
    ):
        assessment = rule_assess(
            make_order(platform="kwork", currency="RUB", title=title, description="Сверстать страницы")
        )
        assert assessment.in_scope and not assessment.undeliverable, (title, assessment.blocker)
    seo_text = rule_assess(
        make_order(
            platform="flru", currency="RUB", title="Рерайт и SEO-тексты для сайта", description=""
        )
    )
    assert seo_text.in_scope and not seo_text.undeliverable
    seo_service = rule_assess(
        make_order(
            platform="flru", currency="RUB", title="SEO аудит/оптимизация сайта", description=""
        )
    )
    assert seo_service.undeliverable and "Реклама" in seo_service.blocker


def test_english_fraud_is_stopped():
    for text in ("Need fake reviews for my business", "Captcha bypass for a site", "Aviator prediction bot"):
        verdict = FilterEngine(RULES).check(make_order(title="Python Web Scraping Script", description=text))
        assert not verdict.ok and "стоп-лист" in verdict.reason, text
    protection = FilterEngine(RULES).check(
        make_order(title="Python Spam Filter for a Mail Server", description="Sort incoming letters")
    )
    assert protection.ok  # защита от спама — обычная разработка


# --- общая витрина ---


def test_common_showcase_skips_unrecognised_work_without_the_model():
    """На Freelancer.com в описании чего только нет: знакомая работа должна быть в самом названии."""
    vague = make_order(title="Pageant Show Coordination", description="Нужна таблица в Excel")
    verdict = FilterEngine(RULES).check(vague)
    assert not verdict.ok and "вне привычных категорий" in verdict.reason
    titled = vague.model_copy(update={"title": "Build a Scraper for Product Prices"})
    assert FilterEngine(RULES).check(titled).ok
    # На остальных биржах такой заказ, как и прежде, решает модель.
    elsewhere = vague.model_copy(update={"platform": "flru", "currency": "RUB", "budget_min": 2000})
    assert FilterEngine(RULES).check(elsewhere).ok


def test_showcase_list_is_configured_in_settings():
    assert FilterRules().scope_strict == ["freelancer"]
    assert FilterRules(scope_strict=[]).scope_strict == []


# --- очередь без приоритета Kwork ---


def order(platform: str, number: int, *, offers: int | None = None, minutes: int = 0) -> Order:
    return Order(
        platform=platform,
        external_id=str(number),
        title=f"Заказ {number}",
        currency="RUB",
        budget_min=3000,
        budget_max=3000,
        published_at=NOW - timedelta(minutes=minutes),
        raw={"offers": offers} if offers is not None else {},
    )


def test_queue_takes_one_order_from_each_exchange_in_turn():
    """Раньше Kwork стоял первым всегда; теперь плодовитая биржа не занимает очередь целиком."""
    orders = [order("kwork", number, offers=number) for number in range(1, 12)]  # 11 заказов Kwork
    orders += [order("flru", 20, minutes=1), order("mql5", 30, offers=3, minutes=2)]
    queue = fair_order(orders, 60)
    assert [item.platform for item in queue[:3]] == ["kwork", "flru", "mql5"]  # свежая биржа — первой
    assert [item.platform for item in queue[3:5]] == ["kwork", "kwork"]  # у FL.ru и MQL5 по одному заказу
    assert [item.external_id for item in queue if item.platform == "kwork"] == [
        str(number) for number in range(1, 12)
    ]  # внутри биржи — где меньше конкурентов
    assert len(queue) == 13


def test_queue_honours_the_limit_and_keeps_every_exchange():
    orders = [order("freelancer", number, minutes=number) for number in range(50)]
    orders += [order("kwork", 900, offers=4, minutes=40), order("flru", 901, minutes=45)]
    queue = fair_order(orders, 5)
    assert len(queue) == 5
    assert {item.platform for item in queue[:3]} == {"freelancer", "kwork", "flru"}


def test_priority_inside_an_exchange_counts_rivals_then_freshness():
    calm = order("mql5", 1, offers=2, minutes=30)
    busy = order("mql5", 2, offers=40, minutes=0)
    fresh = order("flru", 3, minutes=0)
    old = order("flru", 4, minutes=90)
    assert priority(calm) < priority(busy)
    assert priority(fresh) < priority(old)
    assert fair_order([busy, old, calm, fresh], 10)[:2] == [fresh, calm]  # свежая биржа — первой


async def test_pending_limit_is_per_exchange(tmp_path):
    """Предел — на биржу: иначе полтораста заказов Freelancer.com занимают весь список."""
    db = await Database.open(tmp_path / "bot.db")
    try:
        await db.add_orders([order("freelancer", number, minutes=number) for number in range(70)])
        await db.add_orders([order("kwork", 900, offers=4, minutes=40)])
        rows = await db.pending_orders(60)
        assert len([item for item in rows if item.platform == "freelancer"]) == 60
        assert len([item for item in rows if item.platform == "kwork"]) == 1
        pipeline = Pipeline(db, FilterEngine(RULES), stub_chain({})[0])
        queue = await pipeline.pending(FakeRegistry(), limit=5)
        assert len(queue) == 5 and {item.platform for item in queue[:2]} == {"freelancer", "kwork"}
    finally:
        await db.close()


class FakeRegistry:
    fetched = {"freelancer", "kwork"}

    async def fetch_orders(self, quick: bool = False) -> list[Order]:
        return []


# --- MQL5: открытая витрина ---


MQL5_PAGE = """
<div class="block-jobs-list__content">
<div class="job-item">
 <div class="job-item__title">
  <a href="/en/job/253260" data-fz-event="MQL5+Job+Order+Click">Scalping bot</a>
 </div>
 <div class="job-item__desc">
  <div class="job-item__line">
   <div class="job-item__left-part"><span class="budget">50 - 100 <span>USD</span></span></div>
   <div class="job-item__right-part"><div class="job-item__text"> bot that can trade gold </div></div>
  </div>
  <div class="job-item__line">
   <div class="job-item__left-part"><div class="job-item__count"><strong>12</strong> Applications</div></div>
   <div class="job-item__right-part">
    <span class="job-item__lang">MQL5</span>
    <span class="job-item__list-category">
     <a class="job-item__list-category-item" href="/en/job/expert">Experts</a>
    </span>
    <span class="job-item__list-skills"><span class="job-item__list-skills-item">MQL5</span></span>
    <time class="job-item__date" datetime="2026-12-13T12:04Z">2 hours ago</time>
   </div>
  </div>
 </div>
</div>
<div class="job-item">
 <div class="job-item__title"><span>DOUBLE MA AND DISPLAY ADDITIONS (personal job)</span></div>
</div>
<div class="job-item">
 <div class="job-item__title"><a href="/en/job/253259">MT5 Scanner Modification</a></div>
 <div class="job-item__desc"><div class="job-item__line">
  <div class="job-item__left-part"><span class="budget">30 <span>USD</span></span></div>
  <div class="job-item__right-part"><div class="job-item__text"> Modify an existing scanner </div></div>
 </div></div>
 <time class="job-item__date" datetime="2026-12-13T11:22Z">3 hours ago</time>
</div>
<div class="block-jobs-list__pagination"><a href="/en/job/page2">2</a></div>
"""


def test_mql5_reader_takes_the_open_english_showcase():
    """Русская витрина отдаёт лишь пять старых заказов, английская — полный список."""
    assert JOB_URL == "https://www.mql5.com/en/job"
    assert page_url(JOB_URL, 1) == JOB_URL
    assert page_url(JOB_URL, 2) == f"{JOB_URL}/page2"
    assert page_url("https://www.mql5.com/ru/job/", 3) == "https://www.mql5.com/ru/job/page3"


def test_mql5_page_is_parsed_in_english():
    orders = parse_page(MQL5_PAGE)
    assert [item.external_id for item in orders] == ["253260", "253259"]  # personal job — без ссылки
    first = orders[0]
    assert first.title == "Scalping bot" and first.url == "https://www.mql5.com/en/job/253260"
    assert (first.budget_min, first.budget_max, first.currency) == (50, 100, "USD")
    assert first.description == "bot that can trade gold" and first.category == "Experts"
    assert first.raw == {"offers": 12}
    assert first.published_at == datetime(2026, 12, 13, 12, 4, tzinfo=UTC)
    assert orders[1].raw == {} and orders[1].budget_max == 30
    checked = FilterEngine(FilterRules(min_budget=1000)).check(
        first, datetime(2026, 12, 13, 13, tzinfo=UTC)
    )
    assert checked.ok  # $50 — около 4 000 ₽; сам заказ правила отдали модели


async def test_mql5_reads_the_configured_pages_by_their_addresses():
    visited: list[str] = []

    class Http:
        async def get_text(self, url: str) -> str:
            visited.append(url)
            return MQL5_PAGE if url == JOB_URL else ""

    orders = await Mql5Adapter(Http(), pages=2).fetch_orders()
    assert visited == [JOB_URL, f"{JOB_URL}/page2"]
    assert [item.external_id for item in orders] == ["253260", "253259"]
