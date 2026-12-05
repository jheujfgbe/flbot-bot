"""Подписка (платная копия бота): оплата открывает доступ на месяц; напоминание, окончание, продление."""

from __future__ import annotations

import asyncio
import time
from datetime import datetime
from html.parser import HTMLParser
from types import SimpleNamespace

from flbot.db import Database
from flbot.telegram.access import (
    APPROVED,
    PENDING,
    RENEW,
    TZ,
    USERS_KEY,
    AccessGuard,
    access_info,
    approved_ids,
    decide_access,
    due_subscriptions,
    extended_until,
    plural_days,
    request_access,
    subscription_end,
    until_text,
)
from flbot.telegram.keyboards import BTN_SUBSCRIPTION
from tests.test_second_bot import OFFER, buttons, event, make_bot, nothing
from tests.test_sessions_transfer import FakeCallback

ENDED = "2026-10-06 10:00"  # давно прошедший день: подписка с таким началом уже кончилась


def moment(text: str) -> float:
    """Секунды для момента по Москве: «2026-12-06 14:30»."""
    return datetime.fromisoformat(text).replace(tzinfo=TZ).timestamp()


def paid_until(text: str) -> float:
    """Конец оплаченного дня: «2026-12-06» — последняя секунда этих суток."""
    return moment(f"{text} 23:59:59")


def day(until: float) -> str:
    return datetime.fromtimestamp(until, TZ).strftime("%d.%m.%Y %H:%M:%S")


async def subscriber(db, until: float | None, **flags) -> float | None:
    """Подписчик №5 (Иван Петров) в списке доступа с оплаченным сроком до `until`."""
    info = {"name": "Иван Петров", "handle": "@ivan", "status": APPROVED, **flags}
    if until is not None:
        info["until"] = until
    users = await db.kv_get(USERS_KEY, {})
    users["5"] = info
    await db.kv_set(USERS_KEY, users)
    return until


def payer(click: FakeCallback) -> FakeCallback:
    click.from_user = SimpleNamespace(id=5, full_name="Иван Петров", username="ivan")
    return click


def owner_presses(data: str) -> FakeCallback:
    return FakeCallback(1, data)


def said(app, chat_id: int) -> list[tuple[str, object]]:
    return [(text, markup) for chat, text, markup in app.sent_with_keys if chat == chat_id]


def test_one_payment_opens_a_calendar_month_up_to_the_end_of_the_day():
    assert day(subscription_end(moment("2026-12-06 14:30"))) == "06.01.2027 23:59:59"
    assert day(subscription_end(moment("2027-01-31 10:00"))) == "28.02.2027 23:59:59"
    assert day(subscription_end(moment("2026-12-31 10:00"))) == "31.01.2027 23:59:59"


def test_early_renewal_adds_a_month_to_the_paid_term():
    paid_through = subscription_end(moment("2026-12-06 14:30"))  # до 6 января
    # оплатил заранее — месяц пристёгивается к прежнему концу, оплаченные дни не сгорают
    assert extended_until(paid_through, now=moment("2026-12-20 09:00")) == subscription_end(paid_through)
    # срок уже прошёл — месяц считают от дня новой оплаты
    late = moment("2027-02-10 09:00")
    assert extended_until(paid_through, now=late) == subscription_end(late)


def end_year(until: float) -> int:
    return datetime.fromtimestamp(until, TZ).year


def assert_well_formed(texts: list[str]) -> None:
    """Телеграм не примет сообщение с кривым тегом, а бот шлёт молча — значит, человек не узнает."""
    problems = []

    class Check(HTMLParser):
        def __init__(self, text: str) -> None:
            super().__init__(convert_charrefs=False)
            self.text, self.stack = text, []

        def handle_starttag(self, tag, attrs) -> None:
            self.stack.append(tag)

        def handle_endtag(self, tag) -> None:
            if not self.stack or self.stack.pop() != tag:
                problems.append(f"лишний </{tag}>: {self.text[:80]}")

    for text in texts:
        check = Check(text)
        check.feed(text)
        check.close()
        if check.stack:
            problems.append(f"не закрыт <{check.stack[-1]}>: {text[:80]}")
    assert problems == []


def test_dates_and_day_counts_are_written_in_russian():
    end = subscription_end(moment("2026-12-06 14:30"))  # до 6 января следующего года
    year = "" if end_year(end) == datetime.now(TZ).year else f" {end_year(end)}"
    assert until_text(end) == f"6 января{year}"
    counts = (1, 2, 3, 4, 5, 11, 12, 14, 21, 22)
    assert [plural_days(count) for count in counts] == [
        "день", "дня", "дня", "дня", "дней", "дней", "дней", "дней", "день", "дня",
    ]


async def test_expired_subscription_closes_the_door_and_stops_digests(tmp_path):
    db = await Database.open(tmp_path / "bot.db")
    try:
        app = make_bot(db, payment_text=OFFER)
        await subscriber(db, subscription_end(moment(ENDED)))
        assert await approved_ids(db) == []
        assert await AccessGuard(app)(nothing, event(5), {}) is None  # к боту не прошёл
        chat, text, markup = app.sent_with_keys[-1]
        assert chat == 5 and "Подписка закончилась" in text and "<code>5</code>" in text
        assert buttons(markup) == ["💳 Я оплатил"]
    finally:
        await db.close()


async def test_three_days_before_the_end_the_subscriber_is_reminded_once(tmp_path):
    db = await Database.open(tmp_path / "bot.db")
    try:
        app = make_bot(db, payment_text=OFFER)
        await subscriber(db, paid_until("2026-12-06"))  # оплачен до 6 декабря
        assert await app.check_subscriptions(now=moment("2026-12-03 12:00")) == 0  # рано: почти четыре дня
        assert await app.check_subscriptions(now=moment("2026-12-04 09:00")) == 1
        text, markup = said(app, 5)[-1]
        assert "Подписка заканчивается" in text and "6 декабря" in text and "2 дня" in text
        assert "<code>5</code>" in text and buttons(markup) == ["💳 Я оплатил"]
        assert len(said(app, 1)) == 0  # владельца пустыми напоминаниями не будим
        assert await app.check_subscriptions(now=moment("2026-12-05 14:00")) == 0  # один раз
        assert len(said(app, 5)) == 1
    finally:
        await db.close()


async def test_when_the_subscription_ends_both_sides_are_told_once(tmp_path):
    db = await Database.open(tmp_path / "bot.db")
    try:
        app = make_bot(db, payment_text=OFFER)
        await subscriber(db, paid_until("2026-10-06"))  # давно прошедший день
        assert await app.check_subscriptions(now=moment("2026-10-07 00:01")) == 1
        text, markup = said(app, 5)[-1]
        assert "Подписка закончилась" in text and "<code>5</code>" in text
        assert buttons(markup) == ["💳 Я оплатил"]
        (owner_text, _), = said(app, 1)
        assert "Иван Петров" in owner_text and "@ivan" in owner_text and "кончилась подписка" in owner_text
        assert await app.check_subscriptions(now=moment("2026-10-07 00:02")) == 0
        assert len(said(app, 5)) == 1 and len(said(app, 1)) == 1
        assert await app.audience() == [1]  # дайджесты ему больше не уходят
    finally:
        await db.close()


async def test_expiry_does_not_ask_to_pay_again_while_a_renewal_is_pending(tmp_path):
    db = await Database.open(tmp_path / "bot.db")
    try:
        app = make_bot(db, payment_text=OFFER)
        await subscriber(db, paid_until("2026-10-06"), **{RENEW: True})  # продление уже заявлено
        assert await app.check_subscriptions(now=moment("2026-10-07 00:01")) == 1
        text, markup = said(app, 5)[-1]
        assert "на проверке" in text and markup is None  # платить второй раз не предлагают
        (owner_text, _), = said(app, 1)
        assert "кончилась подписка" in owner_text and "есть заявка на продление" in owner_text
    finally:
        await db.close()


async def test_renewal_keeps_the_subscriber_working_until_the_owner_confirms(tmp_path):
    db = await Database.open(tmp_path / "bot.db")
    try:
        app = make_bot(db, payment_text=OFFER)
        paid_through = await subscriber(db, subscription_end(time.time() + 10 * 24 * 3600))
        await app.cb_access(payer(FakeCallback(5, "req:5")))
        info = (await db.kv_get(USERS_KEY))["5"]
        assert info["status"] == APPROVED and info[RENEW] is True  # статус не тронут
        assert await AccessGuard(app)(nothing, event(5), {}) == "прошёл к боту"
        notice, markup = said(app, 1)[-1]
        assert "Иван Петров" in notice and "оплатил продление подписки" in notice
        assert buttons(markup) == ["✅ Продлить на месяц", "🚫 Отказать"]
        approve = owner_presses("usr:5:approve")
        await app.cb_access(approve)
        info = (await db.kv_get(USERS_KEY))["5"]
        assert info["until"] == subscription_end(paid_through)  # месяц — к прежнему концу
        assert RENEW not in info
        assert "Подписка продлена до" in said(app, 5)[-1][0]
        assert "до" in approve.answers[-1]
        panel, keyboard = await app.access_panel()
        assert "Иван Петров — до" in panel  # продлённый вернулся в список действующих
        assert buttons(keyboard) == ["🚫 Закрыть доступ — Иван Петров"]
    finally:
        await db.close()


async def test_declined_renewal_keeps_what_was_paid(tmp_path):
    db = await Database.open(tmp_path / "bot.db")
    try:
        app = make_bot(db, payment_text=OFFER)
        paid_through = await subscriber(db, subscription_end(time.time() + 10 * 24 * 3600), **{RENEW: True})
        refuse = owner_presses("usr:5:deny")
        await app.cb_access(refuse)
        info = (await db.kv_get(USERS_KEY))["5"]
        assert info["status"] == APPROVED and info["until"] == paid_through and RENEW not in info
        assert await approved_ids(db) == [5]
        text, _ = said(app, 5)[-1]
        assert "Продление не подтверждено" in text and f"остаётся до {until_text(paid_through)}" in text
        # кнопка «Отказать» из старого сообщения не может ни вычеркнуть подписчика, ни «продлить» его
        sent_before = len(said(app, 5))
        await app.cb_access(owner_presses("usr:5:deny"))
        info = (await db.kv_get(USERS_KEY))["5"]
        assert info["status"] == APPROVED and info["until"] == paid_through
        assert len(said(app, 5)) == sent_before  # подписчику ничего нового не ушло
    finally:
        await db.close()


async def test_expired_subscriber_pays_again_and_returns(tmp_path):
    db = await Database.open(tmp_path / "bot.db")
    try:
        app = make_bot(db, payment_text=OFFER)
        await subscriber(db, subscription_end(moment(ENDED)), expired=True)
        await app.cb_access(payer(FakeCallback(5, "req:5")))
        info = (await db.kv_get(USERS_KEY))["5"]
        assert info[RENEW] is True and info["status"] == APPROVED
        assert await AccessGuard(app)(nothing, event(5), {}) is None  # до решения не пускает
        assert "на проверке" in said(app, 5)[-1][0]
        notice, _ = said(app, 1)[-1]
        assert "оплатил продление" in notice and "кончилась" in notice
        await app.cb_access(owner_presses("usr:5:approve"))
        info = (await db.kv_get(USERS_KEY))["5"]
        assert "expired" not in info and RENEW not in info
        assert await approved_ids(db) == [5]
        assert await AccessGuard(app)(nothing, event(5), {}) == "прошёл к боту"
    finally:
        await db.close()


async def test_personal_bot_keeps_access_without_a_term(tmp_path):
    db = await Database.open(tmp_path / "bot.db")
    try:
        app = make_bot(db)  # личный бот: без PAYMENT_TEXT доступ по заявке и без срока
        await subscriber(db, None)
        assert await approved_ids(db) == [5]
        assert await AccessGuard(app)(nothing, event(5), {}) == "прошёл к боту"
        far_ahead = time.time() + 400 * 24 * 3600
        assert await due_subscriptions(db, now=far_ahead) == []
        assert await app.check_subscriptions(now=far_ahead) == 0
        assert await request_access(db, 7, "Пётр") == "request"
        info = await decide_access(db, "7", "approve")
        assert info["status"] == APPROVED and "until" not in info
        # а в платной копии та же кнопка открывает месяц
        await request_access(db, 9, "Сидор")
        info = await decide_access(db, "9", "approve", paid=True, now=moment("2026-12-06 14:30"))
        assert info["until"] == subscription_end(moment("2026-12-06 14:30"))
    finally:
        await db.close()


async def test_subscriber_sees_the_term_and_how_to_renew(tmp_path):
    db = await Database.open(tmp_path / "bot.db")
    try:
        app = make_bot(db, payment_text=OFFER)
        paid_through = await subscriber(db, subscription_end(time.time() + 10 * 24 * 3600))

        def rows(markup) -> list[str]:
            return [button.text for row in markup.keyboard for button in row]

        assert BTN_SUBSCRIPTION in rows(app.menu(5))  # у пользователя платной копии
        assert BTN_SUBSCRIPTION not in rows(app.menu(1))  # у владельца подписки нет
        assert BTN_SUBSCRIPTION not in rows(make_bot(db).menu(5))  # и в личном боте

        shown: list[tuple[str, object]] = []

        async def answer(text: str, reply_markup=None) -> None:
            shown.append((text, reply_markup))

        await app.cmd_subscription(SimpleNamespace(chat=SimpleNamespace(id=5), answer=answer))
        text, markup = shown[-1]
        assert f"до {until_text(paid_through)} включительно" in text and "<code>5</code>" in text
        assert buttons(markup) == ["💳 Я оплатил"]
        assert f"до {until_text(paid_through)}" in await app.subscription_line(5)
        await subscriber(db, paid_through, **{RENEW: True})
        await app.cmd_subscription(SimpleNamespace(chat=SimpleNamespace(id=5), answer=answer))
        text, markup = shown[-1]
        assert "на проверке" in text and markup is None  # заявка уже есть — кнопка не нужна
    finally:
        await db.close()


async def test_owner_panel_shows_who_pays_till_when(tmp_path):
    db = await Database.open(tmp_path / "bot.db")
    try:
        app = make_bot(db, payment_text=OFFER)
        active = subscription_end(time.time() + 10 * 24 * 3600)
        ended = subscription_end(moment(ENDED))
        users = await db.kv_get(USERS_KEY, {})
        users.update(
            {
                "5": {"name": "Иван", "handle": "@ivan", "status": APPROVED, "until": active},
                "6": {"name": "Пётр", "handle": "", "status": APPROVED, "until": active, RENEW: True},
                "7": {"name": "Сидор", "handle": "", "status": APPROVED, "until": ended},
                "8": {"name": "Гость", "handle": "", "status": PENDING},
            }
        )
        await db.kv_set(USERS_KEY, users)
        panel, keyboard = await app.access_panel()
        assert "Иван — до" in panel and "Пётр — просит продление" in panel
        assert "Сидор (кончилась" in panel and "Гость — оплатил, ждёт подтверждения" in panel
        labels = buttons(keyboard)
        assert "✅ Пустить" in labels and "✅ Продлить на месяц" in labels
        assert "🚫 Закрыть доступ — Иван" in labels and "🗑 Убрать из списка — Сидор" in labels
    finally:
        await db.close()


async def test_every_message_the_subscription_sends_is_well_formed(tmp_path):
    db = await Database.open(tmp_path / "bot.db")
    try:
        app = make_bot(db, payment_text=OFFER)
        await AccessGuard(app)(nothing, event(5), {})  # предложение новичку
        await app.cb_access(payer(FakeCallback(5, "req:5")))  # оплата
        await app.cb_access(owner_presses("usr:5:approve"))  # владелец пустил
        await app.cb_access(payer(FakeCallback(5, "req:5")))  # оплатил продление
        await app.cb_access(owner_presses("usr:5:deny"))  # не подтверждено
        await app.cb_access(payer(FakeCallback(5, "req:5")))  # оплатил снова
        await app.cb_access(owner_presses("usr:5:approve"))  # подтверждено
        until = (await access_info(db, 5))["until"]
        await app.check_subscriptions(now=until - 2 * 24 * 3600)  # напоминание
        await app.check_subscriptions(now=until + 2 * 24 * 3600)  # окончание
        await subscriber(db, paid_until("2026-10-06"), **{RENEW: True})  # продление на проверке
        await app.check_subscriptions(now=time.time())
        texts = [text for _, text, _ in app.sent_with_keys]
        texts.append((await app.access_panel())[0])
        texts.append(await app.subscription_line(5))
        assert len(texts) >= 10
        assert_well_formed(texts)
    finally:
        await db.close()


async def test_scan_loop_checks_subscriptions_every_round(tmp_path):
    db = await Database.open(tmp_path / "bot.db")
    try:
        app = make_bot(db, payment_text=OFFER)
        calls: list[str] = []

        async def scan() -> None:
            calls.append("scan")

        async def broken_check() -> int:
            calls.append("subscriptions")
            raise RuntimeError("сбой в проверке подписок")

        app.run_scan = scan
        app.check_subscriptions = broken_check
        task = asyncio.create_task(app._poll(interval=3600, jitter=0))
        try:
            for _ in range(100):  # перед первым кругом цикл спит 3 секунды
                if calls:
                    break
                await asyncio.sleep(0.1)
        finally:
            task.cancel()
        # проверка идёт перед каждым кругом, и её сбой сканированию не мешает
        assert calls == ["subscriptions", "scan"]
    finally:
        await db.close()
