"""Скорость и «Молния»: быстрый обход, отправка без подтверждения, автоотправка лучших заказов,
экран «🏠 Главное», сводка за день, цена и срок в отклике."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from playwright.sync_api import Error as PlaywrightError

from flbot.config import Env, load_config
from flbot.core.filters import Verdict
from flbot.core.persona import save_persona
from flbot.core.pipeline import Processed, digest_line
from flbot.core.stats import TZ, Stats
from flbot.db import Database
from flbot.engine.proposal import DEADLINE_CHOICES, Assessment, days_problem, parse_answer, suggest_days
from flbot.models import Order
from flbot.platforms import browser
from flbot.platforms import kwork as kwork_module
from flbot.platforms.base import PlatformError
from flbot.platforms.browser import SendResult
from flbot.platforms.kwork import KworkAdapter
from flbot.platforms.registry import PlatformStatus, Registry
from flbot.telegram import bot as bot_module
from flbot.telegram.keyboards import digest_keyboard
from tests.test_bot_parts import (
    GOOD_PARTS,
    GOOD_REPLY,
    PERSONA,
    PerOrderEngine,
    _order,
    stub_chain,
    varied_chain,
)
from tests.test_live_orders import message
from tests.test_sessions_transfer import (
    SETTINGS_PATH,
    TOKEN,
    FakeCallback,
    callbacks,
    make_app,
)
from tests.test_subscription import assert_well_formed

REPLY = "Нужно собрать цены из каталога. Пишу парсер на Python и выгружаю в Excel. Срок два дня."


def best(key: str = "1", *, offers: int = 2, fit: int = 8, **fields) -> Processed:
    """Заказ, который «Молния» берёт: ясный, по анкете, бюджет 5 000–10 000 ₽, мало конкурентов."""
    order = _order(
        external_id=key,
        budget_min=fields.pop("budget_min", 5000),
        budget_max=fields.pop("budget_max", 10_000),
        currency="RUB",
        raw={"offers": offers},
        **fields,
    )
    assessment = Assessment(can_execute=True, fit=fit, clarity=8, hours=6, risk="low", days=2, proposal=REPLY)
    return Processed(order, Verdict(True), assessment)


def regular(key: str = "1", *, fit: int = 6, **fields) -> Processed:
    """Заказ для обычного авто-отклика и не для «Молнии»: по анкете на «шестёрку», конкурентов
    заметно, но не почти без них — выдержка обычная, а не как у «Молнии»."""
    return best(key, offers=8, fit=fit, **fields)


async def lightning_app(db: Database, *, window: float | None = 90.0, checked: bool = True):
    """Основной бот с включённой «Молнией»; checked — хозяин уже отправлял отклик через бота."""
    app = make_app(db)
    app.owner_id = 1
    app.config.auto.lightning = True
    await db.kv_set("sessions:1", {"kwork": True})
    if checked:
        await db.kv_set("send_ok:1", True)
    app.registry = SimpleNamespace(statuses={}, fetched={"kwork"}, fresh_window=lambda platform: window)
    return app


async def stored(db: Database, item: Processed) -> None:
    """Заказ в базе с готовым черновиком под анкету хозяина — как после круга скана."""
    platform, external_id = item.order.platform, item.order.external_id
    await db.add_orders([item.order])
    await db.save_decision(platform, external_id, passed=True, decision=item.to_dict())
    await db.save_proposal(platform, external_id, REPLY, persona_key="1")


async def drained(app) -> None:
    """Подождать, пока очередь «Молнии» опустеет, и остановить её разбор."""
    task = next(task for task in app._tasks if not task.done())
    for _ in range(500):
        if app._outbox.empty() and not app._queued:
            break
        await asyncio.sleep(0.01)
    await asyncio.sleep(0.05)
    task.cancel()


# --- цена и срок в отклике ---


def test_offer_price_stays_inside_the_budget_whatever_the_level():
    """Цена в отклике — всегда в пределах бюджета: настоящие отклики (2026-12-12) показали, что
    цену выше бюджета заказчик не читает (3 800 ₽ на заказ за 3 000). А минимум, который стоял
    всегда, забраковал владелец 25 декабря 2026 — «он берёт минимальную цену»: теперь середина."""

    def price(low, high, level="mid"):
        order = Order(platform="kwork", external_id="1", title="Т", budget_min=low, budget_max=high)
        return order.offer_price(level)

    assert price(1000, 3000) == 2000  # середина диапазона круглым числом
    assert price(5000, 10_000) == 7500
    assert price(10_000, 50_000) == 30_000
    assert price(1000, 1300) == 1150  # узкий диапазон — шаг мельче, не к границе
    assert price(5000, 5000) == 5000  # без диапазона уровень ничего не меняет
    assert price(15, 50) == 33  # долларовый заказ — целое число
    assert price(1000, 3000, "min") == 1000 and price(1000, 3000, "top") == 3000
    assert price(5000, 5000, "top") == 5000 and price(5000, 5000, "min") == 5000
    assert Order(platform="kwork", external_id="1", title="Т").offer_price("top") is None
    for low in (100, 500, 1000, 1500, 5000, 20_000):
        for high in (low, low * 1.2, low * 2, low * 3, low * 5):
            for level in ("min", "mid", "top"):
                assert low <= price(low, high, level) <= high, (low, high, level)
    assert price(None, 2000) == 2000  # один бюджет — его и называем
    assert price(None, None) is None


def test_deadline_is_short_but_realistic():
    assert suggest_days(None) == 1  # оценки часов нет — самый короткий
    assert suggest_days(6) == 2  # 6 часов работы с двойным запасом — два дня
    assert suggest_days(20) == 7
    assert suggest_days(120) == DEADLINE_CHOICES[-1]  # крупнее, чем предлагает биржа, — самый длинный
    assert days_problem(None, 20) is None  # срок не назван — код поставит свой
    assert days_problem(5, 20) is None
    assert days_problem(2, 20) == "срок 2 дн. нереален при оценке 20 ч — назови дольше, не меньше 5 дн."
    assert "не из списка" in days_problem(4, 2)  # у Kwork нет срока «4 дня»
    assert days_problem("soon", 2) is not None


def test_reply_must_name_the_price_the_bot_puts_in_the_form():
    terms = "Работу сдам за два дня, цена — {} ₽."

    def letter(amount: str) -> dict:
        reply = GOOD_REPLY.replace("Работу сдам за два дня, цена — 4 000 ₽.", terms.format(amount))
        return GOOD_PARTS | {"reply": reply}

    wrong = parse_answer(letter("4 000"), price=5000)
    assert any("ровно 5 000 ₽" in problem for problem in wrong.problems)
    right = parse_answer(letter("5 000"), price=5000)
    assert not any("ровно" in problem for problem in right.problems)


def test_promise_to_be_paid_only_for_the_result_is_stopped():
    """Настоящая модель написала «оплата только за результат» — обещание, которого бот не давал."""
    reply = GOOD_REPLY.replace(
        "Работу сдам за два дня, цена — 4 000 ₽.",
        "Работу сдам за два дня, цена 5 000 ₽, оплата только за результат.",
    )
    promise = parse_answer(GOOD_PARTS | {"reply": reply}, price=5000)
    assert any(problem.startswith("штамп") for problem in promise.problems)


def test_orders_with_a_crowd_of_replies_are_marked_as_late():
    line = digest_line(Processed(_order(raw={"offers": 31}), Verdict(True)), 1)
    assert "31" in line and "⏰ уже поздно" in line
    calm = digest_line(Processed(_order(raw={"offers": 3}), Verdict(True)), 1)
    assert "3" in calm and "поздно" not in calm


# --- счётчики и сводка ---


async def test_stats_keep_today_yesterday_week_and_total(tmp_path):
    db = await Database.open(tmp_path / "bot.db")
    try:
        stats = Stats(db)
        await stats.bump("shown", 3)
        await stats.bump("sent")
        await stats.bump("shown", 0)  # ноль не считается
        assert (await stats.snapshot())["today"] == {"shown": 3, "sent": 1, "auto": 0, "jobs": 0}
        # прошёл день: вчерашнее уходит в историю, счёт дня начинается заново, итог растёт
        yesterday = (datetime.now(TZ) - timedelta(days=1)).strftime("%Y%m%d")
        await db.kv_set("stats", {**(await db.kv_get("stats")), "day": yesterday})
        await stats.bump("jobs")
        shot = await stats.snapshot()
        assert shot["today"] == {"shown": 0, "sent": 0, "auto": 0, "jobs": 1}
        assert shot["yesterday"] == {"shown": 3, "sent": 1, "auto": 0, "jobs": 0}
        assert shot["week"] == {"shown": 3, "sent": 1, "auto": 0, "jobs": 1}
        assert shot["total"] == {"shown": 3, "sent": 1, "auto": 0, "jobs": 1}
    finally:
        await db.close()


async def test_two_counters_bumped_at_the_same_moment_are_both_kept(tmp_path):
    """Список заказов и авто-отклик считаются одновременно — из разных задач. Без очереди второй
    читал счётчик до записи первого, и авто-отклик пропадал из цифр дня."""
    db = await Database.open(tmp_path / "bot.db")
    try:
        stats = Stats(db)
        await asyncio.gather(*(stats.bump(field) for field in ("shown", "sent", "auto", "jobs", "auto")))
        assert (await stats.snapshot())["today"] == {"shown": 1, "sent": 1, "auto": 2, "jobs": 1}
        assert (await stats.snapshot())["total"] == {"shown": 1, "sent": 1, "auto": 2, "jobs": 1}
    finally:
        await db.close()


async def test_evening_summary_arrives_once_a_day(tmp_path):
    db = await Database.open(tmp_path / "bot.db")
    try:
        app = make_app(db)
        app.owner_id = 1
        await app.stats.bump("sent", 2)
        await app.stats.bump("auto")
        await db.add_orders([_order(), _order(external_id="2")])
        now = datetime.now(bot_module.MSK).replace(hour=app.config.summary_hour)
        await app.scheduled_reports(now + timedelta(hours=1))  # время сводки ещё не пришло
        assert app.bot.sent == []
        await app.scheduled_reports(now)
        await app.scheduled_reports(now)
        assert len(app.bot.sent) == 1
        assert "Сводка за" in app.bot.sent[0]
        assert "Новых заказов замечено: 2" in app.bot.sent[0]
        assert "Откликов отправлено: 2 — из них «Молнией» 1" in app.bot.sent[0]
        assert_well_formed(app.bot.sent)
        monday = now + timedelta(days=7 - now.weekday())
        await app.scheduled_reports(monday)  # в понедельник — ещё и цифры недели
        assert "Прошедшая неделя" in app.bot.sent[-1]
        assert_well_formed(app.bot.sent)
    finally:
        await db.close()


# --- быстрый обход ---


def test_quick_pass_reads_first_pages_of_chosen_categories_only():
    http = SimpleNamespace()
    adapter = KworkAdapter(http, {41: 3, 11: 3, 5: 2}, quick=[41, 11])
    assert adapter.plan() == [(41, 1), (41, 2), (41, 3), (11, 1), (11, 2), (11, 3), (5, 1), (5, 2)]
    assert adapter.plan(quick=True) == [(41, 1), (11, 1)]
    assert KworkAdapter(http, {41: 2}).plan(quick=True) == [(41, 1)]  # без списка — все первые


def test_real_settings_read_sites_in_the_quick_pass_and_know_every_category():
    """Замер по настоящей базе 2026-12-09: конкуренты на Kwork набирают десятки откликов за час, а
    «Создание сайта» и «Доработка сайта» ждали полного обхода (4–10 минут) — родительская рубрика
    «Разработка и IT» покрывает лишь часть их заказов. Теперь они в быстром обходе; рубрики
    «Мобильные приложения», «Тесты» и «Сервера» читаются тоже — раньше их заказы бот не видел."""
    settings = load_config(SETTINGS_PATH)
    adapter = KworkAdapter(SimpleNamespace(), settings.kwork.categories, quick=settings.kwork.quick)
    quick_pages = {category for category, _ in adapter.plan(quick=True)}
    assert {41, 11, 37, 38, 5} <= quick_pages <= set(settings.kwork.categories)
    assert {39, 81, 255} <= set(settings.kwork.categories)
    assert all(category in kwork_module.CATEGORY_TITLES for category in settings.kwork.categories)


async def test_a_broken_category_page_stops_only_its_own_pages(monkeypatch):
    loaded = []

    def load(page, category, number):
        loaded.append((category, number))
        if (category, number) in {(41, 1), (11, 2)}:
            raise PlaywrightError("Timeout")
        return category, []

    monkeypatch.setattr(KworkAdapter, "_load", staticmethod(load))
    monkeypatch.setattr(kwork_module, "launch_browser", lambda p, headless: SimpleNamespace(
        new_page=lambda **kwargs: object(), close=lambda: None
    ))
    monkeypatch.setattr(kwork_module.time, "sleep", lambda seconds: None)
    adapter = KworkAdapter(SimpleNamespace(), {41: 2, 11: 2, 5: 1})
    assert await adapter.fetch_orders() == []  # заказов нет, но и ошибки нет: две категории прочитаны
    # вторые страницы сломанных категорий не грузятся, целые читаются до конца
    assert loaded == [(41, 1), (11, 1), (11, 2), (5, 1)]
    # быстрый обход — только первые страницы; Playwright синхронный, ему нужен отдельный поток
    assert await asyncio.to_thread(adapter._fetch_pages, True) == [(11, []), (5, [])]
    with pytest.raises(PlatformError):  # не загрузилась ни одна категория — биржа сама не отвечает
        await KworkAdapter(SimpleNamespace(), {41: 1}).fetch_orders()


async def test_quick_pass_processes_only_what_just_appeared(tmp_path):
    db = await Database.open(tmp_path / "bot.db")
    try:
        chain, engine = varied_chain()
        app = make_app(db, chain)
        app.owner_id = 1
        app.config.auto.lightning = False
        await save_persona(db, 1, PERSONA)
        old, new = _order(title="Старый", external_id="1"), _order(title="Новый", external_id="2")
        await db.add_orders([old, new])
        await db.conn.execute(
            "UPDATE orders SET fetched_at = ? WHERE external_id = '1'",
            ((datetime.now(UTC) - timedelta(minutes=30)).isoformat(timespec="seconds"),),
        )
        await db.conn.commit()

        async def fetch(quick=False):
            return [old, new]

        app.registry = SimpleNamespace(statuses={}, fetched={"kwork"}, fetch_orders=fetch)
        await app.run_scan(quick=True)
        assert engine.calls == 1  # быстрый обход — только заказ, замеченный только что
        await app.run_scan()
        assert engine.calls == 2  # накопившееся разбирает полный обход
    finally:
        await db.close()


async def test_new_orders_jump_ahead_of_a_backlog_during_a_long_scan(tmp_path, monkeypatch):
    db = await Database.open(tmp_path / "bot.db")
    try:
        engine = PerOrderEngine()
        chain, _ = stub_chain(GOOD_PARTS)
        chain.engines = [engine]
        app = make_app(db, chain)
        app.owner_id = 1
        app.config.auto.lightning = False
        await save_persona(db, 1, PERSONA)
        backlog = [_order(title=f"Старый {number}", external_id=str(number)) for number in (1, 2, 3)]
        await db.add_orders(backlog)
        new = _order(title="Свежий", external_id="9")
        readings = 0

        async def fetch(quick=False):
            return backlog

        async def fresh():
            nonlocal readings
            readings += 1
            if readings == 1:  # появился во время обхода — в первом чтении его ещё не было
                await db.add_orders([new])
                return [new]
            return []

        app.registry = SimpleNamespace(statuses={}, fetched={"kwork"}, fetch_orders=fetch)
        monkeypatch.setattr(app, "fresh_orders", fresh)
        monkeypatch.setattr(app, "quick_overdue", lambda: True)
        await app.run_scan()
        assert engine.calls == 4
        assert "Свежий" in engine.prompts[0]  # зашёл вперёд накопившихся, не стал ждать конца обхода
        assert "Старый 1" in "".join(engine.prompts[1:])
    finally:
        await db.close()


async def test_exchange_freshness_is_the_gap_between_two_good_reads():
    class Probe:
        id, title, quick, reads = "kwork", "Kwork", True, 0

        async def fetch_orders(self, quick=False):
            self.reads += 1
            if self.reads == 3:
                raise RuntimeError("капча")
            return []

    registry = Registry(SimpleNamespace())
    registry.statuses = {"kwork": PlatformStatus(Probe())}
    await registry.fetch_orders(quick=True)
    assert registry.fresh_window("kwork") is None  # первое чтение: сравнивать не с чем
    await registry.fetch_orders(quick=True)
    assert 0 <= registry.fresh_window("kwork") < 5
    await registry.fetch_orders(quick=True)
    assert registry.fetched == set()  # не прочиталось — время не сдвигается
    await registry.fetch_orders(quick=True)
    assert 0 <= registry.fresh_window("kwork") < 5


# --- «Молния» ---


async def test_lightning_takes_only_clear_orders_with_few_rivals(tmp_path):
    db = await Database.open(tmp_path / "bot.db")
    try:
        app = await lightning_app(db)
        assert await app.auto_act(1, best()) == "lightning"
        assert await app.auto_act(1, best("2", offers=40)) is None  # конкурентов уже полно
        assert not app.lightning_eligible(best(budget_min=1500, budget_max=2000), app.config.auto)
        assert not app.lightning_eligible(best(fit=6), app.config.auto)  # соответствие анкете ниже порога
        uncertain = best()
        uncertain.assessment.risk = "medium"
        assert not app.lightning_eligible(uncertain, app.config.auto)
        assert await app.auto_act(1, uncertain) is None
        elsewhere = best()
        elsewhere.order.platform = "flru"  # отправка подключена только для Kwork
        assert not app.lightning_eligible(elsewhere, app.config.auto)
        app.config.auto.lightning = False
        assert await app.auto_act(1, best()) is None  # переключатель выключен — ничего не шлёт
    finally:
        await db.close()


async def test_lightning_sends_without_waiting_for_a_manual_first_reply(tmp_path, monkeypatch):
    """Раньше «Молния» ждала первого отклика руками: владелец включал авто-режим, а бот просил
    отправить отклик самому. Теперь первая настоящая отправка может быть авто."""
    db = await Database.open(tmp_path / "bot.db")
    try:
        app = await lightning_app(db, checked=False)
        await stored(db, best())
        sent: list[tuple[int, str]] = []

        async def send(chat_id, order, text):
            sent.append((chat_id, order.external_id))
            return SendResult(True, "ок")

        monkeypatch.setattr(app, "send_offer", send)
        app.spawn(app.sender_loop())
        assert await app.auto_act(1, best()) == "lightning"
        await drained(app)
        assert sent == [(1, "1")]
        assert not any("ждёт тебя" in text for text in app.bot.sent)
        assert await db.kv_get("send_ok:1") is True  # вход проверен автоотправкой, а не руками
        assert "Молния</b> — отклик уже ушёл" in app.bot.sent[0]
    finally:
        await db.close()


async def test_lightning_leaves_alone_what_is_old_or_already_answered(tmp_path):
    db = await Database.open(tmp_path / "bot.db")
    try:
        for window in (None, bot_module.AUTO_FRESH_SEC + 1):
            app = await lightning_app(db, window=window)
            assert await app.auto_act(1, best()) is None  # биржу давно не читали: заказ висел часами
        app = await lightning_app(db)
        await db.kv_set("replied:1", [["kwork", "1"]])
        assert await app.auto_act(1, best()) is None  # хозяин уже откликнулся сам
        assert await app.auto_act(1, best("2")) == "lightning"
        assert await app.auto_act(1, best("2")) is None  # уже стоит в очереди — второго раза не надо
        assert app._queued == {(1, "kwork", "2")} and app._outbox.qsize() == 1
        assert app.bot.sent == []  # о поставленном в очередь хозяину пишет отправка, а не отбор
        app._queued.clear()
        for _ in range(app.config.auto.max_daily_replies):
            app.count_reply(1, "kwork")
        assert await app.auto_act(1, best("2")) is None  # лимит за сутки выбран
    finally:
        await db.close()


async def test_lightning_sends_reports_and_counts_it_as_its_own(tmp_path, monkeypatch):
    db = await Database.open(tmp_path / "bot.db")
    try:
        app = await lightning_app(db)
        item = best()
        await stored(db, item)
        sent: list[tuple[int, str, str]] = []

        async def send(chat_id, order, text):
            sent.append((chat_id, order.external_id, text))
            return SendResult(True, "ок")

        monkeypatch.setattr(app, "send_offer", send)
        app.spawn(app.sender_loop())
        await app.auto_act(1, item)
        await drained(app)
        assert sent == [(1, "1", REPLY)]
        assert ("kwork", "1") in await app.replied_keys(1)
        assert await db.count_delivered(1) == 1  # списком этот заказ больше не приходит
        assert app.replies_left(1, "kwork") == app.config.auto.max_daily_replies - 1
        numbers = (await app.stats.snapshot())["today"]
        assert numbers["auto"] == 1 and numbers["sent"] == 0
        assert any("Молния</b> — отклик уже ушёл" in text for text in app.bot.sent)
        assert_well_formed(app.bot.sent)
        assert "Молния: работает · сегодня отправлено 1 из" in await app.auto_line(1)
    finally:
        await db.close()


async def test_auto_sending_stops_itself_only_after_three_failures_in_a_row(tmp_path, monkeypatch):
    """Две неудачи подряд 10 декабря 2026 года выключили авто-отклики владельца на три дня — из-за
    временного сбоя (Kwork не открылся с сервера), о котором он не вспомнил. Теперь первые две дают
    паузу и возвращаются сами, и только третья подряд выключает — да и тогда «Главное» напоминает."""
    db = await Database.open(tmp_path / "bot.db")
    try:
        app = await lightning_app(db)
        for number in ("1", "2", "3"):
            await stored(db, best(number))
        attempts: list[str] = []

        async def send(chat_id, order, text):
            attempts.append(order.external_id)
            return SendResult(False, "Страница заказа не открылась: TimeoutError")

        monkeypatch.setattr(app, "send_offer", send)
        await app.auto_send(1, best("1"), "lightning")
        assert attempts == ["1"] and app.config.auto.lightning  # одна неудача — не повод выключаться
        assert not await app.replied_keys(1)  # неудачная отправка откликом не считается
        low, high = (part * 60 for part in bot_module.PAUSES[0])
        assert low <= app.cooling(1, "kwork") <= high  # первая — пауза на полчаса-час
        assert "подождёт до" in app.bot.sent[-1] and "вернётся сама" in app.bot.sent[-1]
        await app.auto_send(1, best("2"), "lightning")
        assert attempts == ["1"]  # пока пауза — бирже, которая только что отказала, не шлём
        assert "не стала отправлять отклик" in app.bot.sent[-1] and app._auto_fails[1] == 1
        assert_well_formed(app.bot.sent)
        app._cooldown.clear()  # первая пауза прошла
        await app.auto_send(1, best("2"), "lightning")
        assert attempts == ["1", "2"] and app.config.auto.lightning  # вторая — ещё работает
        low, high = (part * 60 for part in bot_module.PAUSES[1])
        assert low <= app.cooling(1, "kwork") <= high  # но пауза уже на три-шесть часов
        assert "2-я подряд" in app.bot.sent[-1] and "вернётся сама" in app.bot.sent[-1]
        app._cooldown.clear()  # и эта прошла
        await app.auto_send(1, best("3"), "lightning")
        assert attempts == ["1", "2", "3"]
        assert not app.config.auto.lightning  # три подряд — выключилась сама
        assert (await db.kv_get(bot_module.AUTO_KV))["lightning"] is False  # и осталась выключенной
        assert "3-я неудача подряд" in app.bot.sent[-1]
        assert (await app.stats.snapshot())["today"]["auto"] == 0
        assert_well_formed(app.bot.sent)
        assert await app.auto_line(1) == bot_module.AUTO_STOPPED_HINT  # «Главное» напоминает, не молчит
        await app.cb_auto(FakeCallback(1, "cfg:lightning"))
        assert app.config.auto.lightning and app._auto_fails[1] == 0  # включил снова — счёт заново
        assert "Молния: работает" in await app.auto_line(1)  # и напоминание ушло
    finally:
        await db.close()


async def test_daily_limit_and_a_crash_are_told_apart(tmp_path, monkeypatch):
    db = await Database.open(tmp_path / "bot.db")
    try:
        app = await lightning_app(db)
        await stored(db, best("1"))
        await stored(db, best("2"))
        for _ in range(app.config.auto.max_daily_replies):
            app.count_reply(1, "kwork")  # лимит за сутки выбран
        await app.auto_send(1, best("1"), "lightning")
        assert app._auto_fails.get(1, 0) == 0 and app.bot.sent == []  # лимит — не неудача

        async def boom(chat_id, order, text):
            raise RuntimeError("браузер упал")

        monkeypatch.setattr(app, "send_offer", boom)
        app._replies["count"]["kwork"] = {}
        app._auto_log.clear()  # и за час лимит не выбран
        app.spawn(app.sender_loop())
        await app.auto_act(1, best("2"))
        await drained(app)
        assert app._auto_fails.get(1, 0) == 1 and app.config.auto.lightning  # одна авария — ещё работает
        assert "сбой внутри бота" in app.bot.sent[-1]
    finally:
        await db.close()


async def test_lightning_asks_the_owner_when_kwork_did_not_confirm(tmp_path, monkeypatch):
    monkeypatch.setattr(browser, "_learned", {"phrase": ""})  # выученная надпись — общая для процесса
    db = await Database.open(tmp_path / "bot.db")
    try:
        app = await lightning_app(db)
        item = best()
        await stored(db, item)

        async def send(chat_id, order, text):
            return SendResult(
                False,
                "Kwork не подтвердил отправку",
                unconfirmed=True,
                after_text="Много текста страницы. Ваше предложение   успешно отправлено заказчику.",
            )

        monkeypatch.setattr(app, "send_offer", send)
        await app.auto_send(1, item, "lightning")
        assert app._auto_fails.get(1, 0) == 0  # вопрос хозяину — не неудача
        assert not await app.replied_keys(1)
        token = app._unconfirmed[(1, "kwork", "1")][0]
        await app.cb_sent_answer(FakeCallback(1, f"sentok:{token}"))
        assert ("kwork", "1") in await app.replied_keys(1)
        assert (await app.stats.snapshot())["today"]["auto"] == 1  # заслуга «Молнии», не человека
        assert app.replies_left(1, "kwork") == app.config.auto.max_daily_replies - 1
        # надпись Kwork выучена: следующую отправку бот узнает сам
        assert await db.kv_get(bot_module.SEND_PROOF_KV) == "Ваше предложение успешно отправлено"
        assert "узнаю по надписи" in app.bot.sent[-1]
        assert_well_formed(app.bot.sent)
    finally:
        await db.close()


async def test_lightning_switch_is_saved_and_the_paid_owner_has_none(tmp_path):
    db = await Database.open(tmp_path / "bot.db")
    try:
        app = await lightning_app(db)
        app.config.auto.lightning = False
        app._auto_fails[1] = bot_module.MAX_AUTO_FAILS
        await app.cb_auto(FakeCallback(1, "cfg:lightning"))
        assert app.config.auto.lightning and app._auto_fails[1] == 0  # включил снова — счёт заново
        assert (await db.kv_get(bot_module.AUTO_KV))["lightning"] is True
        assert "cfg:lightning" in callbacks(await app.mode_panel(1))
        assert "Молния" in await app.mode_text(1)

        paid = make_app(db)
        paid.env = Env(telegram_bot_token=TOKEN, payment_text="Подписка: 15 000 ₽ в месяц")
        paid.owner_id = 1
        paid.config.auto.lightning = True
        # владелец платного бота: его кабинет Kwork ведёт основной бот — с одного аккаунта два
        # бота не отправляют
        assert paid.paid and not await paid.automation_for(1)
        assert "cfg:lightning" not in callbacks(await paid.mode_panel(1))
        assert "Молния" not in await paid.mode_text(1) and await paid.auto_line(1) is None
        assert await paid.automation_for(5)  # а у подписчика платного бота «Молния» есть
        assert "cfg:lightning" in callbacks(await paid.mode_panel(5))
        assert "Молния" in await paid.mode_text(5)
    finally:
        await db.close()


# --- отправка из списка ---


def test_digest_rows_carry_a_send_button_for_what_can_be_sent():
    item = best()
    board = digest_keyboard("d1", 0, 1, [item], 0, ready_keys={"kwork:1"}, sendable_keys={"kwork:1"})
    assert "send:kwork:1" in callbacks(board) and "card:kwork:1" in callbacks(board)
    plain = digest_keyboard("d1", 0, 1, [item], 0)
    assert "send:kwork:1" not in callbacks(plain) and "card:kwork:1" in callbacks(plain)


async def test_order_waiting_for_lightning_is_not_offered_for_a_second_reply(tmp_path):
    db = await Database.open(tmp_path / "bot.db")
    try:
        app = await lightning_app(db)
        await stored(db, best())
        assert await app.sendable_keys(1, [best()]) == {"kwork:1"}
        app._queued.add((1, "kwork", "1"))
        assert await app.sendable_keys(1, [best()]) == set()
        assert await app.deliver() == 0 and app.bot.sent == []  # о нём напишет автоотправка
        click = FakeCallback(1, "send:kwork:1")
        await app.cb_send(click)  # кнопкой второй раз не отправить, пока заказ в очереди
        assert "Уже отправляю сам" in click.answers[-1]
        app._queued.clear()
        assert await app.deliver() == 1
    finally:
        await db.close()


async def test_the_very_first_reply_is_shown_before_it_goes(tmp_path, monkeypatch):
    db = await Database.open(tmp_path / "bot.db")
    try:
        app = await lightning_app(db, checked=False)
        await stored(db, best())
        await stored(db, best("2"))
        prepared, submitted = [], []

        async def prepare(sessions, platform, chat_id, external_id, text, price, days, title=""):
            prepared.append((text, price, days))
            return SendResult(False, "Форма заполнена", needs_confirm=True)

        async def submit(sessions, platform, chat_id, external_id, text, price, days, title=""):
            submitted.append(text)
            return SendResult(True, "ок")

        monkeypatch.setattr(bot_module, "prepare_offer", prepare)
        monkeypatch.setattr(bot_module, "submit_offer", submit)
        await app.cb_send(FakeCallback(1, "send:kwork:1"))
        # снимок и подтверждение; цена — середина бюджета
        assert prepared == [(REPLY, 7500, 2)] and submitted == []
        token = app._pending_send[1]["token"]
        await app.cb_send_go(FakeCallback(1, f"sendgo:{token}"))
        assert submitted == [REPLY]
        assert (await app.stats.snapshot())["today"]["sent"] == 1
        assert "Отправка проверена" in app.bot.sent[-1] and "одним касанием" in app.bot.sent[-1]
        assert_well_formed(app.bot.sent)

        await app.cb_send(FakeCallback(1, "send:kwork:2"))
        assert len(prepared) == 1 and len(submitted) == 2  # дальше — одним касанием
        await db.kv_set("oneshot:1", False)
        await stored(db, best("3"))
        await app.cb_send(FakeCallback(1, "send:kwork:3"))
        assert len(prepared) == 2 and len(submitted) == 2  # кто выключил — снова видит снимок
    finally:
        await db.close()


# --- «🏠 Главное» ---


async def test_home_screen_tells_what_is_waiting(tmp_path):
    db = await Database.open(tmp_path / "bot.db")
    try:
        app = await lightning_app(db, checked=False)
        await stored(db, best())
        await db.kv_set("user_mode:1", "muted")
        text, muted = await app.home_text(1)
        assert muted
        assert "Уведомления: пауза" in text
        assert "Открытых заказов: 1" in text and "Готовы к отклику: 1" in text
        assert "Молния: работает · сегодня отправлено 0 из" in text
        assert "🧭 Ассистент: " in text  # совет — одной строкой прямо в «Главном»
        assert_well_formed([text])
        msg, shown = message(1)
        await app.cmd_home(msg)
        assert callbacks(shown[0][1]) == [
            "home:orders",
            "home:reply",
            "home:jobs",
            "home:inwork",  # три раздела — каждая кнопка строкой
            "home:chats",
            "home:side",
            "home:notify",
            "ast:step",  # «🧭 Ассистент»: кнопка ведёт к совету с его кнопкой
            "home:summary",  # вечерняя сводка приходит сама, но попросить можно в любой момент
        ]
        labels = [button.text for row in shown[0][1].inline_keyboard for button in row]
        assert "🔔 Уведомления (пауза)" in labels and "📊 Сводка за день" in labels
        assert "🧭 Ассистент" in labels and "💬 Чат с заказчиком" in labels
        await app.cb_home(FakeCallback(1, "home:orders"))
        assert any("Сделать парсер товаров" in text for text in app.bot.sent)  # список открытых заказов
    finally:
        await db.close()


async def test_login_loss_is_not_a_send_failure(tmp_path, monkeypatch):
    from unittest.mock import AsyncMock

    db = await Database.open(tmp_path / "bot.db")
    try:
        app = await lightning_app(db)
        item = best("1")
        await stored(db, item)
        send = AsyncMock(return_value=SendResult(False, "Kwork просит войти: сессия не сработала"))
        monkeypatch.setattr(app, "send_offer", send)
        await app.auto_send(1, item, "lightning")
        assert not await app.can_send("kwork", 1)
        await app.auto_send(1, item, "lightning")
        assert send.await_count == 1
        assert not app.cooling(1, "kwork") and not app._auto_fails.get(1)
        monkeypatch.setattr(app.sessions, "check", AsyncMock(return_value=(True, "OK")))
        await app.check_session("kwork", 1)
        assert await app.can_send("kwork", 1)
        monkeypatch.setattr(app, "draft_for_send", AsyncMock(return_value=(None, "Модель перегружена")))
        await app.auto_send(1, item, "lightning")
        assert not app.cooling(1, "kwork") and not app._auto_fails.get(1)
        assert send.await_count == 1
    finally:
        await db.close()
