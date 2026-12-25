"""«🔕 Пауза» — молчание, о котором бот говорит сам. 25 декабря 2026 владелец написал «не доходят
сообщения»: уведомления у него стояли на паузе с шести утра, а на нажатие был один короткий ответ,
и тот исчезает через секунды. Теперь о паузе приходит отдельное сообщение с кнопкой возврата, а
спустя сутки молчания — одно напоминание в день."""

from __future__ import annotations

import time
from datetime import UTC, datetime, timedelta

from flbot.db import Database
from flbot.telegram import bot as bot_module
from tests.test_live_orders import Sender, keep, kwork
from tests.test_sessions_transfer import FakeCallback, callbacks, make_app
from tests.test_user_drafts import MINE, OWNER, USER, approve

DAY = bot_module.PAUSE_REMIND_SEC
REMINDER = "прошло отбор"  # строка, которой напоминание отличается от сообщения при включении
RESTORE = ["ntf:all", "ntf:best", "ntf:muted"]


def reminders(app, chat_id: int) -> list[str]:
    return [text for text in app.bot.texts(chat_id) if REMINDER in text]


async def test_pausing_says_so_in_a_message_that_stays(tmp_path):
    db = await Database.open(tmp_path / "bot.db")
    try:
        app = make_app(db)
        app.bot, app.owner_id = Sender(), OWNER
        click = FakeCallback(OWNER, "ntf:muted")
        await app.cb_notify(click)
        assert await app.user_notify_mode(OWNER) == "muted"
        text = app.bot.texts(OWNER)[-1]
        assert "Уведомления на паузе" in text and "заказы сюда не приходят" in text
        assert callbacks(app.bot.messages[-1][2]) == RESTORE
        assert "Готово: пауза" in click.answers  # и короткий ответ на нажатие тоже был
        # паузу запомнили с отметкой времени — сутки о ней не напоминают, потом напоминают
        assert abs(await db.kv_get(f"{bot_module.MUTED_AT_KV}:{OWNER}") - time.time()) < 5
        # вернул уведомления — отметок нет, напоминать не о чем
        await app.cb_notify(FakeCallback(OWNER, "ntf:all"))
        assert await app.user_notify_mode(OWNER) == "all"
        assert await db.kv_get(f"{bot_module.MUTED_AT_KV}:{OWNER}") is None
        assert await db.kv_get(f"{bot_module.PAUSE_REMIND_KV}:{OWNER}") is None
    finally:
        await db.close()


async def test_paused_person_gets_one_reminder_a_day_and_not_before_a_day(tmp_path):
    db = await Database.open(tmp_path / "bot.db")
    try:
        app = make_app(db)
        app.bot, app.owner_id = Sender(), OWNER
        app.pipeline.seen_ok = {"kwork": datetime.now(UTC)}
        now = datetime.now(UTC)
        await keep(db, kwork("1", "Первый"), now)
        await keep(db, kwork("2", "Второй"), now)
        await app.cb_notify(FakeCallback(OWNER, "ntf:muted"))
        sent = len(app.bot.texts(OWNER))
        assert await app.deliver() == 0  # пауза свежая — о ней только что написали
        assert len(app.bot.texts(OWNER)) == sent
        # сутки прошли, заказы шли
        await db.kv_set(f"{bot_module.MUTED_AT_KV}:{OWNER}", time.time() - DAY - 3600)
        assert await app.deliver() == 0
        assert len(reminders(app, OWNER)) == 1 and "прошло отбор 2 заказа" in reminders(app, OWNER)[0]
        assert callbacks(app.bot.messages[-1][2]) == RESTORE
        for _ in range(3):  # в тот же день — тишина, сколько бы кругов ни прошло
            await app.deliver()
        assert len(reminders(app, OWNER)) == 1
        await db.kv_set(f"{bot_module.PAUSE_REMIND_KV}:{OWNER}", time.time() - DAY - 60)
        await app.deliver()
        assert len(reminders(app, OWNER)) == 2  # прошли сутки — ещё одно
        # снял паузу — непоказанные заказы едут дайджестом, напоминаний больше нет
        await app.cb_notify(FakeCallback(OWNER, "ntf:all"))
        assert await app.deliver() == 2
        assert len(reminders(app, OWNER)) == 2
        assert await db.kv_get(f"{bot_module.MUTED_AT_KV}:{OWNER}") is None
    finally:
        await db.close()


async def test_pause_from_before_this_change_is_dated_by_the_last_card(tmp_path):
    """Паузу ставили и до отметки времени: когда она началась, подсказывает последняя карточка,
    которую человек получал. Заказов, которых он не видел, нет — напоминать не о чем."""
    db = await Database.open(tmp_path / "bot.db")
    try:
        app = make_app(db)
        app.bot, app.owner_id = Sender(), OWNER
        app.pipeline.seen_ok = {"kwork": datetime.now(UTC)}
        now = datetime.now(UTC)
        await keep(db, kwork("1", "Вчерашний"), now)
        await db.mark_delivered(OWNER, [("kwork", "1")])
        await db.conn.execute(
            "UPDATE deliveries SET created_at = ?",
            ((now - timedelta(hours=30)).isoformat(timespec="seconds"),),
        )
        await db.conn.commit()
        await db.kv_set("user_mode:1", "muted")  # так паузу ставили до этой правки
        assert await app.deliver() == 0 and app.bot.texts(OWNER) == []
        # пришёл новый заказ, а последняя карточка была больше суток назад — напоминание сразу
        await keep(db, kwork("2", "Свежий"), now)
        assert await app.deliver() == 0
        assert len(reminders(app, OWNER)) == 1 and "прошло отбор 1 заказ" in reminders(app, OWNER)[0]
        assert isinstance(await db.kv_get(f"{bot_module.MUTED_AT_KV}:{OWNER}"), float)
    finally:
        await db.close()


async def test_pause_with_a_recent_card_stays_silent_until_a_day_passes(tmp_path):
    db = await Database.open(tmp_path / "bot.db")
    try:
        app = make_app(db)
        app.bot, app.owner_id = Sender(), OWNER
        app.pipeline.seen_ok = {"kwork": datetime.now(UTC)}
        now = datetime.now(UTC)
        await keep(db, kwork("1", "Недавний"), now)
        await db.mark_delivered(OWNER, [("kwork", "1")])
        await db.kv_set("user_mode:1", "muted")
        await keep(db, kwork("2", "Свежий"), now)
        assert await app.deliver() == 0 and app.bot.texts(OWNER) == []
        dated = await db.kv_get(f"{bot_module.MUTED_AT_KV}:{OWNER}")
        assert isinstance(dated, float) and abs(dated - time.time()) < 5  # отсчёт — с той карточки
        # сутки прошли — напоминание
        await db.kv_set(f"{bot_module.MUTED_AT_KV}:{OWNER}", time.time() - DAY - 600)
        assert await app.deliver() == 0
        assert len(reminders(app, OWNER)) == 1
    finally:
        await db.close()


async def test_users_pause_from_the_mode_panel_is_dated_too(tmp_path):
    db = await Database.open(tmp_path / "bot.db")
    try:
        app = make_app(db)
        app.bot, app.owner_id = Sender(), OWNER
        await approve(db, USER, MINE)
        await app.cb_mode(FakeCallback(USER, "mode:off"))
        assert await app.user_notify_mode(USER) == "muted"
        assert isinstance(await db.kv_get(f"{bot_module.MUTED_AT_KV}:{USER}"), float)
        await app.cb_mode(FakeCallback(USER, "mode:auto"))  # снял с паузы
        assert await db.kv_get(f"{bot_module.MUTED_AT_KV}:{USER}") is None
        assert await db.kv_get(f"{bot_module.PAUSE_REMIND_KV}:{USER}") is None
    finally:
        await db.close()
