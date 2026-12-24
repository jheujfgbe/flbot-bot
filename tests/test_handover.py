"""«📦 Как сдать заказ»: пояснение по шагам — каким оно бывает при каждом состоянии работы, кому
какое, и откуда открывается: кнопка под работой, «❓ Помощь», «🎓 Новичку»."""

from __future__ import annotations

from types import SimpleNamespace

from flbot.config import Env
from flbot.core import newbie
from flbot.core.handover import HandoverFacts, handover_text
from flbot.telegram import bot as bot_module
from flbot.telegram.access import APPROVED, USERS_KEY, subscription_end
from flbot.telegram.keyboards import guide_keyboard
from tests.test_rework import job_app
from tests.test_tz_files import TOKEN, Click, Note, callbacks

STEPS = (
    (1, "Проверь работу"),
    (2, "Отправь заказчику"),
    (3, "Сдай работу в заказе на Kwork"),
    (4, "Дождись проверки"),
    (5, "Отметь в боте"),
)
SEND_BUTTON = "«📤 Отправить заказчику в чат Kwork»"


def test_the_five_steps_are_always_there_in_the_same_order():
    text = handover_text(HandoverFacts())
    places = [text.index(f"{number}. <b>{name}</b>") for number, name in STEPS]
    assert places == sorted(places)
    # главное объяснение: почему чата мало и где деньги
    assert "заказ не считается сданным" in text and "деньги остаются у биржи" in text
    assert "Письмо в чате — не сдача" in text and "на баланс Kwork" in text
    assert "«🔧 Доработать»" in text and "\n✅ " not in text  # ничего ещё не сделано
    # срока проверки в тексте нет: биржа его меняет, точный — в самом заказе
    waiting = text.split("4. <b>Дождись проверки</b>")[1].split("\n\n")[0]
    assert "срок показывает сам заказ" in waiting and "автоматически" in waiting
    assert not any(phrase in waiting for phrase in ("3 дня", "5 дней", "три дня", "пять дней"))


def test_the_send_step_names_the_way_that_is_actually_available():
    fresh = handover_text(HandoverFacts())
    assert "Входа на Kwork у бота нет" in fresh and "🌐 Биржи" in fresh and SEND_BUTTON not in fresh
    button = handover_text(HandoverFacts(login=True, can_deliver=True))
    assert SEND_BUTTON in button and "подтверди" in button
    unknown = handover_text(HandoverFacts(status="ready", login=True))
    assert "не знает чата заказчика" in unknown and SEND_BUTTON not in unknown
    sent = handover_text(HandoverFacts(login=True, can_deliver=True, delivered=True))
    assert "\n✅ 2. <b>Отправь заказчику</b>" in sent
    assert "После доработки кнопка отправки вернётся" in sent
    done = handover_text(HandoverFacts(status="done"))
    assert "\n✅ 5. <b>Отметь в боте</b>" in done and "Отмечено: заказ сдан" in done
    assert "«✅ Сдано заказчику» под работой" not in done  # уже отметили


def test_the_general_order_from_the_beginner_screen_needs_no_job():
    general = handover_text(HandoverFacts())
    assert "от готовой работы до оплаты" in general and "Работа:" not in general
    # работы нет: есть вход — рассказ про кнопку, нет входа — про ручную отправку
    assert SEND_BUTTON in handover_text(HandoverFacts(login=True))
    assert SEND_BUTTON not in general


def test_auto_delivery_is_offered_only_to_those_who_can_switch_it_on():
    assert "Авто-сдача" in handover_text(HandoverFacts(automation=True))
    assert "«Сдать работу» на Kwork — всё равно за тобой" in handover_text(HandoverFacts(automation=True))
    assert "Авто-сдача" not in handover_text(HandoverFacts())
    assert "Авто-сдача" not in handover_text(HandoverFacts(status="done"))


def test_title_and_state_are_escaped():
    text = handover_text(
        HandoverFacts(), title="Сделать <b>сайт</b> & приложение", state="готова, ждёт проверки"
    )
    assert "«Сделать &lt;b&gt;сайт&lt;/b&gt; &amp; приложение»" in text
    assert "Работа: готова, ждёт проверки." in text


async def test_the_button_under_finished_work_explains_this_very_job(tmp_path, monkeypatch):
    app, db, _ = await job_app(tmp_path, monkeypatch, login=True)
    try:
        await app.cb_job(Click(1, "how:kwork:1"))
        text = app.bot.sent[-1]
        assert text.startswith(
            "📦 <b>Как сдать заказ</b> — «Сделать парсер товаров»\nРабота: готова, ждёт проверки."
        )
        assert SEND_BUTTON in text and "Авто-сдача" in text
        assert "deliver:kwork:1" in callbacks(app.bot.markups[-1])

        # без входа на Kwork — честно про ручную отправку, без кнопки отправки
        await db.kv_set("sessions:1", {"kwork": False})
        await app.cb_job(Click(1, "how:kwork:1"))
        assert "Входа на Kwork у бота нет" in app.bot.sent[-1] and SEND_BUTTON not in app.bot.sent[-1]
        assert not any(data.startswith("deliver:") for data in callbacks(app.bot.markups[-1]))

        # работа уже ушла заказчику — второй шаг с галочкой
        await db.kv_set("sessions:1", {"kwork": True})
        await db.kv_set("delivered:1", {"kwork:1": 1.0})
        await app.cb_job(Click(1, "how:kwork:1"))
        assert "\n✅ 2. <b>Отправь заказчику</b>" in app.bot.sent[-1]

        # сдано заказчику — пятый шаг с галочкой; отправки и «Сдано» нет, доработка остаётся
        await db.job_upsert("kwork", "1", status="done")
        await app.cb_job(Click(1, "how:kwork:1"))
        assert "Работа: сдана заказчику." in app.bot.sent[-1]
        assert "✅ 5. <b>Отметь в боте</b>" in app.bot.sent[-1]
        data = callbacks(app.bot.markups[-1])
        assert {"fix:kwork:1", "zip:kwork:1", "how:kwork:1"} <= set(data)
        assert not any(item.startswith(("deliver:", "done:")) for item in data)
        assert len(app.bot.sent) == 4  # пояснение приходит новым сообщением: отчёт о работе цел
    finally:
        await db.close()


async def test_help_and_the_beginner_screen_lead_to_the_steps(tmp_path, monkeypatch):
    app, db, _ = await job_app(tmp_path, monkeypatch, login=True)
    try:
        help_note = Note(1, "❓ Помощь")
        await app.cmd_help(help_note)
        assert "«📦 Как сдать заказ» под работой и в «🎓 Новичку»" in help_note.answers[0]
        assert "«🔧 Доработать»: напиши правки своими словами" in help_note.answers[0]
        start = Note(1, "🎓 Новичку")
        await app.cmd_newbie(start)
        assert "nb:hand" in callbacks(start.sheets[-1]) and "6. <b>Заказ и оплата</b>" in start.answers[0]
        assert "nb:hand" in callbacks(guide_keyboard(newbie.KWORK))
        card = newbie.guide_text(newbie.KWORK, logged=True, sendable=True, done=[])
        assert "Сдай работу и получи оплату" in card and "«📦 Как сдать заказ»" not in card
        # шаг сдачи — шаг бота: первым неподмеченным шагом карточки он не становится
        assert newbie.next_step(newbie.KWORK, ["reg", "profile", "payout"]) is None
    finally:
        await db.close()


async def test_the_steps_from_the_beginner_screen_open_in_the_same_message(tmp_path, monkeypatch):
    app, _db, _ = await job_app(tmp_path, monkeypatch, login=True)
    edits: list[tuple[str, object]] = []

    class OldMessage:
        """Сообщение, под которым нажата кнопка: пояснение должно встать в него же."""

        chat = SimpleNamespace(id=1)

        async def edit_text(self, text, reply_markup=None):
            edits.append((text, reply_markup))

        async def answer(self, text, reply_markup=None):
            await app.bot.send_message(1, text, reply_markup=reply_markup)

    class DeletedMessage(OldMessage):
        async def edit_text(self, text, reply_markup=None):
            raise RuntimeError("message to edit not found")

    monkeypatch.setattr(bot_module, "Message", OldMessage)
    click = Click(1, "nb:hand")
    click.message = OldMessage()
    await app.cb_newbie(click)
    assert len(edits) == 1 and click.answers == [None]
    text, markup = edits[0]
    assert text.startswith("📦 <b>Как сдать заказ</b> — от готовой работы до оплаты")
    assert SEND_BUTTON in text and "Работа:" not in text
    assert callbacks(markup) == ["nb:start"]  # вход есть — вести на панель входа некуда
    assert not app.bot.sent
    click.message = DeletedMessage()  # сообщение с кнопкой удалили — пояснение придёт новым
    await app.cb_newbie(click)
    assert app.bot.sent[-1].startswith("📦 <b>Как сдать заказ</b>")
    back = Click(1, "nb:start")  # «◀️ К новичку» возвращает на экран новичка
    await app.cb_newbie(back)
    assert "Новичку: с чего начать" in app.bot.sent[-1]


async def test_paid_bot_tells_the_way_without_the_automation_it_does_not_give(tmp_path, monkeypatch):
    app, db, _ = await job_app(tmp_path, monkeypatch)  # входа на Kwork нет
    try:
        app.env = Env(telegram_bot_token=TOKEN, payment_text="Подписка: 500 ₽")
        await db.kv_set(USERS_KEY, {"5": {"status": APPROVED, "until": subscription_end()}})
        await app.show_handover(1, "kwork:1")
        owner_text = app.bot.sent[-1]
        await app.show_handover(5, "kwork:1")
        subscriber_text = app.bot.sent[-1]
        for text in (owner_text, subscriber_text):
            assert "Сдай работу в заказе на Kwork" in text and "Входа на Kwork у бота нет" in text
        assert "Авто-сдача" not in owner_text  # владельцу платного бота автоматики не положено
        assert "Авто-сдача" in subscriber_text
        await app.cb_newbie(Click(5, "nb:hand"))
        assert callbacks(app.bot.markups[-1]) == ["nb:login", "nb:start"]  # без входа — сразу к панели входа
    finally:
        await db.close()
