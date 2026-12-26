"""Коннекты Kwork — месячный запас откликов аккаунта (у новичка 30, каждое предложение стоит один,
докупить нельзя). Счётчик читается с биржи; серая кнопка «Предложить услугу» узнаётся с первого
захода; бот тратит запас по личному темпу (по умолчанию два в день, не потраченное не сгорает);
заказы Kwork встают в очередь первыми; биржа, куда владелец отправить не может, получает не больше
десяти писем за сутки."""

from __future__ import annotations

from datetime import date, datetime, timedelta
from types import SimpleNamespace

import pytest

from flbot.config import Env
from flbot.core.persona import save_persona
from flbot.core.pipeline import fair_order
from flbot.db import Database
from flbot.platforms import browser
from flbot.platforms.browser import Connects, SendResult
from flbot.telegram import bot as bot_module
from flbot.telegram.bot import BotApp
from tests.test_auto_mode import OWNER, exchange, kept, owner_app, stub_sending
from tests.test_bot_parts import GOOD_PARTS, PERSONA, _order, stub_chain, varied_chain
from tests.test_equal_exchanges import order
from tests.test_offer_form import OFFER, FakePage, element
from tests.test_sessions_transfer import TOKEN, FakeCallback, callbacks, make_app
from tests.test_speed_lightning import best, drained, regular
from tests.test_subscription import assert_well_formed

GENITIVE = "января февраля марта апреля мая июня июля августа сентября октября ноября декабря".split()
TOOLTIP = browser.CONNECTS_EXHAUSTED + " Отправка каждого предложения покупателю требует одного коннекта."
COUNTER = "Коннекты Осталось 0 из 30 Дата пополнения 22 декабря Настройка уведомлений Отправка каждого…"
MSK = bot_module.MSK


def in_days(count: int) -> str:
    """Дата пополнения через count дней — как её пишет Kwork: «22 декабря»."""
    day = datetime.now(MSK) + timedelta(days=count)
    return f"{day.day} {GENITIVE[day.month - 1]}"


async def refilled(app, left: int = 30) -> dict:
    """Остаток, прочитанный в день пополнения: темп считается с сегодня."""
    state = await app.save_connects(app.owner_id, Connects(left, 30, in_days(31)))
    state["since"] = datetime.now(MSK).date().isoformat()
    await app.db.kv_set(f"connects:{app.owner_id}", state)
    return state


def texts(markup) -> str:
    """Все надписи панели одним текстом — чтобы искать их частью строки."""
    return "\n".join(button.text for row in markup.inline_keyboard for button in row)


# --- чтение счётчика ---


def test_counter_text_becomes_left_total_and_refill_day():
    assert browser.parse_connects(COUNTER) == Connects(0, 30, "22 декабря")
    assert browser.parse_connects("Коннекты Осталось 17 из 50 Дата пополнения 3 января") == Connects(
        17, 50, "3 января"
    )
    assert browser.parse_connects("Коннекты") is None  # счётчика в тексте нет
    page = FakePage(browser.CONNECTS_URL, {browser.CONNECTS_BLOCK: [element(COUNTER)]})
    assert browser.read_connects(page) == Connects(0, 30, "22 декабря")
    assert browser.read_connects(FakePage(browser.CONNECTS_URL, {})) is None  # не дождались счётчика


def test_refill_day_becomes_a_real_date_in_the_future():
    assert bot_module.refill_date("22 декабря", datetime(2026, 12, 16).date()).isoformat() == "2026-12-22"
    assert bot_module.refill_date("1 января", datetime(2026, 12, 16).date()).isoformat() == "2027-01-01"
    assert bot_module.refill_date("5 мая", datetime(2026, 12, 16).date()).isoformat() == "2027-05-05"
    assert bot_module.refill_date("32 декабря", datetime(2026, 12, 16).date()) is None
    assert bot_module.refill_date("", datetime(2026, 12, 16).date()) is None
    assert bot_module.refill_date("скоро", datetime(2026, 12, 16).date()) is None


# --- темп коннектов: сколько в день бот тратит сам, и не потраченное не сгорает ---


def test_pace_counts_from_the_refill_day_and_the_quiet_days_carry_over():
    now = datetime(2026, 12, 23, 14, 0, tzinfo=MSK)
    assert bot_module.connects_left_today(None, now, 2) is None  # остаток неизвестен — ограничения нет
    stock = {"left": 30, "total": 30, "date": "2027-01-22", "auto_spent": 0}
    # в старой записи нет дня начала темпа: берём ту же дату месяцем раньше пополнения — 22 декабря
    assert bot_module.connects_since(stock, now.date()).isoformat() == "2026-12-22"
    assert bot_module.connects_since(stock | {"date": "2027-03-31"}, now.date()).isoformat() == "2027-02-28"
    # второй день: накопилось четыре, но за один день уходит не больше темпа плюс один
    assert bot_module.connects_left_today(stock, now, 2) == 3
    stock["auto_spent"] = 2
    assert bot_module.connects_left_today(stock, now, 2) == 2  # два потратил — осталось два
    stock["auto_spent"] = 4
    assert bot_module.connects_left_today(stock, now, 2) == 0  # норма на сегодня выбрана
    tomorrow = datetime(2026, 12, 24, 9, 0, tzinfo=MSK)
    assert bot_module.connects_left_today(stock, tomorrow, 2) == 2  # завтра — ещё два
    # тихие дни не сгорают: с начала цикла ничего не тратил — назавтра можно на один больше темпа
    quiet = stock | {"since": "2026-12-23", "auto_spent": 0}
    assert bot_module.connects_left_today(quiet, datetime(2026, 12, 25, 12, tzinfo=MSK), 2) == 3
    assert bot_module.connects_left_today(stock | {"left": 1, "auto_spent": 2}, now, 2) == 1  # больше остатка
    assert bot_module.connects_left_today(stock | {"left": 0}, now, 2) == 0
    assert bot_module.connects_left_today({"left": 30}, now, 2) == 2  # дат нет — темп с сегодня
    # по одному в день: сегодня один и вчерашний
    assert bot_module.connects_left_today(stock | {"auto_spent": 0}, now, 1) == 2
    assert bot_module.connects_until(stock, now, 2) == date(2027, 1, 7)  # тридцать по два — до 7 января
    assert bot_module.connects_until(stock | {"left": 29}, now, 2) == date(2027, 1, 6)
    assert bot_module.connects_until({"left": 0}, now, 2) is None
    assert bot_module.connects_until(None, now, 2) is None


# --- серая кнопка на странице заказа ---


def test_greyed_offer_button_is_recognised_by_its_tooltip():
    def page(disabled: bool, tip: str = "") -> FakePage:
        button = element("Предложить услугу")
        button["attrs"]["class"] = "kw-button projects-offer-btn disabled has-tooltip" if disabled else ""
        return FakePage(
            "https://kwork.ru/projects/1/view",
            {OFFER: [button], browser.TOOLTIP: [element(tip, visible=bool(tip))]},
        )

    live = page(False)
    assert browser._offer_blocked(live, browser._find_offer_button(live)) == ""
    empty = page(True, TOOLTIP)
    assert browser.CONNECTS_EXHAUSTED in browser._offer_blocked(empty, browser._find_offer_button(empty))
    mute = page(True)  # серая, а подсказки добыть не вышло
    assert browser._offer_blocked(mute, browser._find_offer_button(mute)) == browser.OFFER_DISABLED


def test_exhausted_connects_stop_before_the_form_and_are_not_a_broken_form():
    button = element("Предложить услугу")
    button["attrs"]["class"] = "projects-offer-btn disabled"
    page = FakePage(
        "https://kwork.ru/projects/1/view", {OFFER: [button], browser.TOOLTIP: [element(TOOLTIP)]}
    )
    with pytest.raises(browser.ConnectsExhausted):
        browser._open_offer_form(page)
    assert not [action for action in page.actions if action[0] == "click"]  # по серой кнопке не бьют
    page.elements[browser.TOOLTIP] = [element("Вы уже отправляли предложение по этому проекту")]
    with pytest.raises(browser.OfferBlocked) as other:
        browser._open_offer_form(page)
    assert not isinstance(other.value, browser.ConnectsExhausted)
    assert "уже отправляли" in str(other.value)


async def test_send_result_names_the_exhausted_connects(monkeypatch):
    import contextlib

    monkeypatch.setattr("playwright.sync_api.sync_playwright", contextlib.nullcontext)

    def exhausted(*args):
        raise browser.ConnectsExhausted(TOOLTIP)

    monkeypatch.setattr(browser, "_open_logged_in", exhausted)
    args = (None, "kwork", 1, "1", "Текст", 500, None, True, "Название")
    result = browser._run_offer_page(*args)
    assert result.no_connects and not result.sent and not result.closed and "коннект" in result.text
    assert result.text == browser.NO_CONNECTS


# --- остаток в базе: когда кончились, когда вернулись ---


async def test_refresh_reads_the_counter_once_in_a_while_and_tells_once(tmp_path, monkeypatch):
    db = await Database.open(tmp_path / "bot.db")
    try:
        app = make_app(db)
        app.owner_id = OWNER
        await app.refresh_connects(OWNER)  # входа на Kwork нет — читать нечего
        assert await app.connects_of(OWNER) is None
        await db.kv_set(f"sessions:{OWNER}", {"kwork": True})
        readings = iter(
            [Connects(0, 30, "22 декабря"), Connects(0, 30, "22 декабря"), Connects(30, 30, "1 января")]
        )

        async def read(sessions, chat_id):
            return next(readings)

        monkeypatch.setattr(bot_module, "read_connects", read)
        state = await app.refresh_connects(OWNER)
        assert (state["left"], state["total"], state["refill"]) == (0, 30, "22 декабря")
        assert state["date"].endswith("-12-22")  # «22 декабря» стало настоящей датой
        assert state["told"] and len(app.bot.sent) == 1
        assert "На Kwork кончились коннекты" in app.bot.sent[0] and "0 из 30" in app.bot.sent[0]
        assert "твоя месячная норма — 30" in app.bot.sent[0]
        assert "Пополнение — 22 декабря" in app.bot.sent[0] and "по два в день" in app.bot.sent[0]
        assert_well_formed(app.bot.sent)

        assert await app.refresh_connects(OWNER) == state  # свежий остаток перечитывать не нужно
        assert len(app.bot.sent) == 1
        again = await app.refresh_connects(OWNER, force=True)  # перечитали — а человек уже знает
        assert again["told"] and len(app.bot.sent) == 1

        back = await app.refresh_connects(OWNER, force=True)  # прошло пополнение
        assert back["left"] == 30 and not back["told"]
        assert back["since"] == datetime.now(MSK).date().isoformat()  # новый цикл — с сегодня
        assert back["auto_spent"] == 0
        assert len(app.bot.sent) == 2 and "Коннекты Kwork восстановились" in app.bot.sent[1]
        assert "30 из 30" in app.bot.sent[1] and "пополнение — 1 января" in app.bot.sent[1]
        assert "по два в день" in app.bot.sent[1] and "только на безупречные заказы" in app.bot.sent[1]
        assert_well_formed(app.bot.sent)
        assert await app.refresh_connects(OWNER) == back  # только что читали — не читаем
    finally:
        await db.close()


async def test_stale_stock_is_no_answer_until_it_is_read_again(tmp_path, monkeypatch):
    db = await Database.open(tmp_path / "bot.db")
    try:
        app = make_app(db)

        class Clock(datetime):
            moment = datetime(2026, 12, 22, 0, 15, tzinfo=MSK)  # ночь пополнения

            @classmethod
            def now(cls, tz=None):
                return cls.moment.astimezone(tz) if tz else cls.moment.replace(tzinfo=None)

        monkeypatch.setattr(bot_module, "datetime", Clock)
        state = await app.save_connects(OWNER, Connects(0, 30, "22 декабря"))
        assert app.connects_out(state) and await app.connects_gone(OWNER)  # только что читали: верим
        Clock.moment = datetime(2026, 12, 22, 6, 30, tzinfo=MSK)
        assert BotApp.connects_stale(state) and not app.connects_out(state)  # шесть часов прошло
        evening = {**state, "checked": "2026-12-21T22:50:00+03:00"}  # читали до полуночи
        Clock.moment = datetime(2026, 12, 22, 0, 15, tzinfo=MSK)
        assert BotApp.connects_stale(evening)  # а пополнение — сегодня: остаток с прошлого раза
        assert not app.connects_out({"left": 12, "total": 30}) and not app.connects_out(None)
    finally:
        await db.close()


# --- авто-отправка и коннекты ---


async def test_exhausted_connects_are_an_account_state_not_a_failure(tmp_path, monkeypatch):
    db = await Database.open(tmp_path / "bot.db")
    try:
        app = await owner_app(db, tmp_path)
        app.registry = exchange()
        item = regular()
        await kept(db, item)

        async def ran_out(chat_id, order, text):
            return SendResult(False, browser.NO_CONNECTS, no_connects=True)

        monkeypatch.setattr(app, "send_offer", ran_out)
        app.spawn(app.sender_loop())
        assert await app.auto_act(OWNER, item) == "auto_replies"  # остаток неизвестен — пробует
        await drained(app)
        assert app._auto_fails.get(OWNER, 0) == 0 and not app.cooling(OWNER, "kwork")  # не неудача
        assert app.config.auto.auto_replies  # и не повод выключать
        state = await app.connects_of(OWNER)
        assert state["left"] == 0 and state["told"]
        assert len(app.bot.sent) == 1 and "На Kwork кончились коннекты" in app.bot.sent[0]
        assert_well_formed(app.bot.sent)
        assert await db.count_delivered(OWNER) == 1
        assert (OWNER, "kwork", "1") not in await app.replied_keys(OWNER)

        # Теперь бот знает: заказ карточкой, без очереди и без новых писем об одном и том же
        await kept(db, regular("2"))
        assert await app.auto_act(OWNER, regular("2")) is None
        line = await app.auto_line(OWNER)
        assert "ждут коннекты Kwork (0)" in line  # норма неизвестна — только остаток
        note = await app.connects_note(OWNER)
        assert "коннекты исчерпаны (0)" in note  # норму и дату пополнения бот так и не узнал
    finally:
        await db.close()


async def test_auto_replies_spend_the_stock_by_the_daily_pace(tmp_path, monkeypatch):
    """По умолчанию бот тратит два коннекта в день: два безупречных заказа уходили бы — уходят два,
    третий приходит карточкой. Отклик человека кнопкой остаток уменьшает, а темп бота не трогает."""
    db = await Database.open(tmp_path / "bot.db")
    try:
        app = await owner_app(db, tmp_path)
        app.registry = exchange()
        monkeypatch.setattr(bot_module, "AUTO_GAP", 0)  # проверяем темп, а не паузу между отправками
        monkeypatch.setattr(bot_module, "AUTO_JITTER", 0)
        # ночь по Москве — один авто-отклик в час: тест про дневной темп, поэтому здесь день
        monkeypatch.setattr(app, "quiet_hours", lambda now=None: False)
        state = await refilled(app)
        assert state["refill"] == in_days(31) and await app.connects_allow(OWNER)
        assert bot_module.connects_left_today(state, datetime.now(MSK), 2) == 2  # день пополнения
        sent = stub_sending(app, monkeypatch)
        await kept(db, best())  # безупречные заказы: при неспешном темпе коннект уходит только на такой
        await kept(db, best("2"))
        await kept(db, best("3"))
        app.spawn(app.sender_loop())
        assert await app.auto_act(OWNER, best()) == "auto_replies"
        assert await app.auto_act(OWNER, best("2")) == "auto_replies"  # по два в день
        # Ждать не двух отправок, а пустой очереди: коннект списывается после отправки, и очередь,
        # брошенная на половине пути, изредка оставляла третий отклик возможным — а закрытая база
        # под ещё работающим отправителем падала «no active connection» (сбои 25.12.2026).
        await drained(app)
        assert [key for _, key, _ in sent] == ["1", "2"]
        assert await app.auto_act(OWNER, best("3")) is None  # третий — карточкой человеку
        after = await app.connects_of(OWNER)
        assert after["left"] == 28 and after["auto_spent"] == 2  # два коннекта ушли с остатка
        assert not await app.connects_allow(OWNER)  # норма на сегодня выбрана
        assert await app.auto_line(OWNER) == (
            f"⚡ Авто-отклики: работает · сегодня отправлено 2 из {app.config.auto.max_daily_replies}"
            " · коннекты 28 из 30, норма на сегодня выбрана"
        )
        assert "норма на сегодня выбрана" in await app.connects_note(OWNER)
        tomorrow = datetime.now(MSK) + timedelta(days=1)
        assert bot_module.connects_left_today(after, tomorrow, 2) == 2  # завтра — снова два

        await app.mark_replied(OWNER, "kwork", "77", auto=False)  # человек ответил сам, кнопкой
        manual = await app.connects_of(OWNER)
        assert manual["left"] == 27 and manual["auto_spent"] == 2  # свой коннект потратил он, а не бот
    finally:
        await db.close()


async def test_norm_used_up_while_the_order_waited_leaves_it_to_the_person(tmp_path):
    db = await Database.open(tmp_path / "bot.db")
    try:
        app = await owner_app(db, tmp_path)
        item = regular()
        await kept(db, item)
        state = await refilled(app)
        state["auto_spent"] = 2  # оба сегодняшних коннекта бот уже потратил
        await db.kv_set(f"connects:{OWNER}", state)
        await app.auto_send(OWNER, item, "auto_replies")
        assert "норма коннектов на сегодня выбрана" in app.bot.sent[0] and "Откликни сам" in app.bot.sent[0]
        assert app._auto_fails.get(OWNER, 0) == 0
    finally:
        await db.close()


async def test_cards_and_lists_do_not_offer_sending_that_cannot_work(tmp_path):
    db = await Database.open(tmp_path / "bot.db")
    try:
        app = await owner_app(db, tmp_path)
        item = regular()
        await kept(db, item)
        assert "send:kwork:1" in callbacks(await app.card_buttons(item, OWNER))
        await app.save_connects(OWNER, Connects(0, 30, "22 декабря"))
        assert "send:kwork:1" not in callbacks(await app.card_buttons(item, OWNER))
        assert await app.sendable_keys(OWNER, [item]) == set()
        click = FakeCallback(OWNER, "send:kwork:1")
        await app.cb_send(click)
        assert "исчерпаны коннекты (0 из 30, пополнение 22 декабря)" in click.answers[0]
        await app.send_digest(OWNER, [item])
        assert app.bot.sent[0].startswith("🔌 Kwork: коннекты исчерпаны (0 из 30, пополнение 22 декабря)")
        await app.send_digest(OWNER, [item, regular("2")])
        # строка о коннектах стоит под заголовком списка
        assert "🔌 Kwork: коннекты исчерпаны" in app.bot.sent[1].splitlines()[1]
        assert "Коннекты Kwork</b> — 0 из 30, пополнение 22 декабря" in await app.mode_text(OWNER)
    finally:
        await db.close()


async def test_manual_send_that_ran_out_of_connects_names_the_refill_day(tmp_path, monkeypatch):
    db = await Database.open(tmp_path / "bot.db")
    try:
        app = await owner_app(db, tmp_path)
        await app.save_connects(OWNER, Connects(0, 30, "22 декабря"))
        ran_out = SendResult(False, browser.NO_CONNECTS, no_connects=True)
        await app.report_send(OWNER, regular().order, ran_out)
        assert app.bot.sent[0].startswith("У аккаунта Kwork исчерпан лимит коннектов")
        assert "Пополнение — 22 декабря: тогда отклик снова уйдёт." in app.bot.sent[0]
        assert_well_formed(app.bot.sent)
    finally:
        await db.close()


# --- отбор под коннекты: на какой заказ стоит потратить предложение ---


async def test_a_crowded_order_is_not_worth_a_connect(tmp_path):
    """Без отзывов письмо в хвосте из десятков откликов никто не читает: коннект на него не тратится,
    заказ приходит карточкой — решает человек."""
    db = await Database.open(tmp_path / "bot.db")
    try:
        app = await owner_app(db, tmp_path)
        app.registry = exchange()
        top = app.config.auto.max_offers
        assert top == app.config.auto.lightning_max_offers  # один порог для обоих отправителей
        assert not app.auto_eligible(best(offers=top + 1), app.config.auto)
        assert app.auto_eligible(best(offers=top), app.config.auto)
        assert app.auto_eligible(best(offers=None), app.config.auto)  # биржа не сказала — не помеха
        assert await app.auto_act(OWNER, best(offers=top + 1)) is None
        app._queued.clear()
        assert await app.auto_act(OWNER, best(offers=top)) == "auto_replies"
    finally:
        await db.close()


async def test_scarce_connects_go_only_to_an_impeccable_order(tmp_path):
    """При неспешном темпе (до двух в день) сам уходит только отклик на точное совпадение без толпы
    конкурентов и с заказчиком, который нанимает. «Молния» — не исключение; быстрый темп — обычный отбор."""
    db = await Database.open(tmp_path / "bot.db")
    try:
        app = await owner_app(db, tmp_path, switches=("auto_replies", "lightning"))
        app.registry = exchange()
        assert not await app.connects_tight(OWNER)  # остаток неизвестен — строгого отбора нет
        assert await app.auto_act(OWNER, regular()) == "auto_replies"
        app._queued.clear()
        await refilled(app)
        assert await app.connects_tight(OWNER)
        module = bot_module
        fit, offers, hired = module.SCARCE_MIN_FIT, module.SCARCE_MAX_OFFERS, module.SCARCE_MIN_HIRED
        picky = best("6", offers=3)
        picky.order.raw.update(client_hired_pct=hired - 1, client_projects=12)  # с опытом, но редко нанимает
        turned_down = [
            regular("3"),  # по анкете на «шестёрку» — не точное совпадение
            best("4", fit=fit - 1, offers=3),  # даже «Молнии» этого мало
            best("5", offers=offers + 1),  # конкурентов больше, чем дозволено
            picky,
        ]
        for item in turned_down:
            assert await app.auto_act(OWNER, item) is None
            app._queued.clear()
        newbie = best("7", offers=offers)  # без опыта на бирже процента найма нет
        newbie.order.raw.update(client_hired_pct=0)
        assert await app.auto_act(OWNER, newbie) == "lightning"
        app._queued.clear()
        exact = best("8", fit=fit, offers=offers)
        exact.order.raw.update(client_hired_pct=hired, client_projects=12)
        assert await app.auto_act(OWNER, exact) == "lightning"
        app.config.auto.lightning = False
        app._queued.clear()
        assert await app.auto_act(OWNER, exact) == "auto_replies"
        app._queued.clear()
        app.config.auto.connects_pace = 3  # по три в день — отбор обычный
        assert not await app.connects_tight(OWNER)
        assert await app.auto_act(OWNER, regular("3")) == "auto_replies"
    finally:
        await db.close()


async def test_mode_text_explains_the_pace_and_the_strict_selection(tmp_path):
    db = await Database.open(tmp_path / "bot.db")
    try:
        app = await owner_app(db, tmp_path)
        panel = await app.mode_panel(OWNER)
        assert "cfg:pace" in callbacks(panel) and "по два в день" in texts(panel)
        text = await app.mode_text(OWNER)
        assert "Отбор строгий" not in text and "Коннекты Kwork" not in text  # остаток ещё не читали
        assert f"у заказа не больше {app.config.auto.max_offers} откликов" in text
        assert "почти без конкурентов отвечает быстро" in text
        state = await refilled(app)
        until = bot_module.connects_until(state, datetime.now(MSK), 2)
        text = await app.mode_text(OWNER)
        assert "🔌 <b>Коннекты Kwork</b> — 30 из 30" in text and "по два в день" in text
        assert f"хватит примерно до {until.day}" in text and "Темп меняется кнопкой ниже" in text
        assert "📉 <b>Отбор строгий</b> (темп не выше 2 в день)" in text
        assert f"⭐ от {bot_module.SCARCE_MIN_FIT}/10" in text and "кнопкой «📤»" in text
        assert_well_formed([text])

        click = FakeCallback(OWNER, "cfg:pace")  # по кругу: 2 → 3 → 1 → 2
        await app.cb_auto(click)
        assert app.config.auto.connects_pace == 3 and "по три в день" in click.answers[0]
        assert "запаса хватит" in click.answers[0] and "строже" not in click.answers[0]
        assert not await app.connects_tight(OWNER) and "Отбор строгий" not in await app.mode_text(OWNER)
        await app.cb_auto(FakeCallback(OWNER, "cfg:pace"))
        assert app.config.auto.connects_pace == 1 and await app.connects_tight(OWNER)
        panel = await app.mode_panel(OWNER)
        assert "по одному в день" in texts(panel)
        await app.cb_auto(FakeCallback(OWNER, "cfg:pace"))
        assert app.config.auto.connects_pace == 2

        await app.save_connects(OWNER, Connects(0, 30, "22 декабря"))  # пусто — строгий отбор ни при чём
        text = await app.mode_text(OWNER)
        assert "Коннекты Kwork</b> — 0 из 30" in text and "Отбор строгий" not in text
        click = FakeCallback(OWNER, "cfg:pace")
        await app.cb_auto(click)
        assert "запаса хватит" not in click.answers[0] and "по три в день" in click.answers[0]
        await app.save_connects(OWNER, Connects(0, 30, "22 декабря"))  # пусто — строгий отбор ни при чём
        assert "Коннекты Kwork</b> — 0 из 30" in await app.mode_text(OWNER)
        assert "Коннектов мало" not in await app.mode_text(OWNER)
    finally:
        await db.close()


# --- очередь и письма модели ---


def test_orders_of_the_exchange_that_can_send_go_first():
    orders = [order("freelancer", number, minutes=number) for number in range(5)]
    orders += [order("kwork", 100, offers=3, minutes=30), order("kwork", 101, offers=5, minutes=20)]
    orders += [order("flru", 200), order("mql5", 300)]
    queue = fair_order(orders, 4, first=("kwork",))
    assert [(item.platform, item.external_id) for item in queue[:2]] == [("kwork", "100"), ("kwork", "101")]
    assert {item.platform for item in queue[2:]} == {"freelancer", "flru"}  # дальше — по-прежнему по очереди
    assert len(fair_order(orders, 60, first=("kwork",))) == 9
    assert fair_order(orders, 4, first=()) == fair_order(orders, 4)  # без first ничего не меняется
    assert [item.platform for item in fair_order(orders, 2, first=("kwork",))] == ["kwork", "kwork"]


async def test_scan_writes_no_letter_for_kwork_while_the_connects_are_out(tmp_path):
    db = await Database.open(tmp_path / "bot.db")
    try:
        chain, engine = stub_chain(GOOD_PARTS)

        async def fetch(quick=False):
            return [_order()]

        app = make_app(db, chain)
        app.owner_id = OWNER
        app.config.mode, app.config.auto.auto_replies = "auto", True
        app.registry = SimpleNamespace(
            statuses={}, fetched={"kwork"}, fetch_orders=fetch, fresh_window=lambda platform: 5.0
        )
        await save_persona(db, OWNER, PERSONA)
        await db.kv_set("sessions:1", {"kwork": True})
        await app.save_connects(OWNER, Connects(0, 30, "22 декабря"))
        await app.run_scan()
        assert engine.calls == 0 and app._queued == set()  # модель не занята, в очередь ничего не встало
        saved = await db.get_order_full("kwork", "1")
        assert saved["decision"] and bot_module.CONNECTS_WAIT in saved["decision"]
        assert any("коннекты исчерпаны" in text for text in app.bot.sent)  # а человек узнал почему
    finally:
        await db.close()


async def test_exchange_without_sending_gets_a_daily_cap_of_letters(tmp_path, monkeypatch):
    db = await Database.open(tmp_path / "bot.db")
    try:
        monkeypatch.setattr(bot_module, "READONLY_DRAFTS_PER_DAY", 2)
        chain, engine = varied_chain()  # письма разные — контроль двойников не переспрашивает модель
        rows = [
            _order(platform="flru", external_id=str(number), title=f"Выгрузка {number}")
            for number in range(4)
        ]

        async def fetch(quick=False):
            return list(rows)

        app = make_app(db, chain)
        app.owner_id = OWNER
        app.registry = SimpleNamespace(
            statuses={}, fetched={"flru"}, fetch_orders=fetch, fresh_window=lambda platform: 5.0
        )
        await save_persona(db, OWNER, PERSONA)
        await app.run_scan()
        assert engine.calls == 2  # четыре заказа, лимит за сутки — два письма
        assert await app.readonly_left("flru") == 0 and await app.readonly_left("mql5") == 2
        for row in rows[2:]:
            saved = await db.get_order_full("flru", row.external_id)
            assert "лимит черновиков" in saved["decision"]
        assert await app.sendable_platforms() == ()  # входа на Kwork нет — отправлять неоткуда
        await db.kv_set("sessions:1", {"kwork": True})
        assert await app.sendable_platforms() == ("kwork",)
        app._sendable = ("kwork",)
        assert await app.readonly_left("kwork") is None  # с этой биржи владелец отправит сам — без лимита
    finally:
        await db.close()


async def test_paid_bot_keeps_kwork_first_because_subscribers_send_there(tmp_path):
    db = await Database.open(tmp_path / "bot.db")
    try:
        app = make_app(db)
        app.owner_id = OWNER
        assert await app.sendable_platforms() == ()  # личный бот: всё решает вход самого владельца
        app.env = Env(telegram_bot_token=TOKEN, payment_text="Подписка: 15 000 ₽ в месяц")
        assert await app.sendable_platforms() == ("kwork",)  # платный: там отправляют подписчики
    finally:
        await db.close()
