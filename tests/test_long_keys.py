"""Кнопки заказа и предел Telegram — 64 байта на callback_data. Freelancer.com даёт заказам
id-«слаги» по полсотни знаков: со всей кнопкой список заказов не уходил в чат (BUTTON_DATA_INVALID),
а после трёх неудач заказы помечались показанными. Длинный id в кнопке укорачивается, а бот
разворачивает его обратно до обработчиков."""

from __future__ import annotations

from flbot.core.filters import Verdict
from flbot.core.pipeline import Processed
from flbot.db import Database
from flbot.engine.proposal import Assessment
from flbot.models import Order
from flbot.telegram import bot as bot_module
from flbot.telegram import keyboards
from flbot.telegram.keyboards import (
    CALLBACK_BYTES,
    SHORT_MARK,
    SHORT_TAIL,
    card_keyboard,
    case_keyboard,
    confirm_send_keyboard,
    digest_keyboard,
    fit_key,
    job_keyboard,
    order_key,
    sent_answer_keyboard,
    tz_keyboard,
)
from tests.test_tz_files import Click, callbacks

LONG_ID = "build-a-modern-responsive-website-for-my-small-business-with-online-store-40870345"
SHORT = f"freelancer:{SHORT_MARK}{LONG_ID[-SHORT_TAIL:]}"


def item_of(platform: str, external_id: str) -> Processed:
    order = Order(
        platform=platform,
        external_id=external_id,
        title="Сделать сайт для магазина",
        description="Нужен сайт-каталог с корзиной.",
        url=f"https://www.freelancer.com/projects/php/{external_id}",
        budget_min=300,
        budget_max=800,
        currency="USD",
        free_to_reply=True,
    )
    assessment = Assessment(
        can_execute=True, fit=8, clarity=8, hours=6, risk="low", days=5, proposal="Письмо"
    )
    return Processed(order, Verdict(True, "", "low", (), True), assessment)


def limits(markup) -> None:
    for data in callbacks(markup):
        assert len(data.encode()) <= CALLBACK_BYTES, data


def test_short_keys_are_used_only_when_the_whole_button_does_not_fit():
    assert fit_key("card:", "kwork:3273795") == "kwork:3273795"
    assert fit_key("card:", f"freelancer:{'x' * 48}") == f"freelancer:{'x' * 48}"  # ровно влезает
    assert fit_key("card:", f"freelancer:{'x' * 49}") == f"freelancer:~{'x' * SHORT_TAIL}"
    assert fit_key("pers:add:", f"freelancer:{LONG_ID}") == SHORT
    assert len(f"pers:add:{SHORT}".encode()) <= CALLBACK_BYTES


def test_every_order_keyboard_fits_and_the_long_one_is_shortened():
    long, short = item_of("freelancer", LONG_ID), item_of("kwork", "3273795")
    data = callbacks(digest_keyboard("ab12cd34", 0, 1, [long, short], 0, sendable_keys={order_key(short)}))
    limits(digest_keyboard("ab12cd34", 0, 1, [long, short], 0, sendable_keys={order_key(short)}))
    assert f"card:{SHORT}" in data and "card:kwork:3273795" in data and "send:kwork:3273795" in data
    assert f"card:freelancer:{LONG_ID}" not in data and "📤" not in [
        button.text for row in digest_keyboard("ab12cd34", 0, 1, [long], 0).inline_keyboard for button in row
    ]
    card = card_keyboard(long, drafted=True, can_send=False, files=2)
    limits(card)
    assert {data.split(":", 1)[0] for data in callbacks(card)} >= {
        "text",
        "redo",
        "files",
        "tz",
        "run",
        "hide",
    }
    assert "draft" in {
        data.split(":", 1)[0] for data in callbacks(card_keyboard(long, drafted=False))
    }
    assert all(data.endswith(f":{SHORT}") for data in callbacks(card))
    key = order_key(long)
    for markup in (
        tz_keyboard(key, edited=True),
        confirm_send_keyboard(key),
        sent_answer_keyboard(key),
        case_keyboard(key),
        job_keyboard(key, finished=False, deliver=True),
        card_keyboard(long, drafted=True, can_send=True),
    ):
        limits(markup)
        assert all(SHORT in data for data in callbacks(markup) if data != "noop"), callbacks(markup)
    limits(card_keyboard(short, drafted=False))


async def test_a_shortened_button_opens_the_order_card(tmp_path, monkeypatch):
    from tests.test_tz_files import make

    app, db, _engine, _order = await make(tmp_path, monkeypatch, drafted=True)
    long = item_of("freelancer", LONG_ID)
    await db.add_orders([long.order])
    await db.save_decision("freelancer", LONG_ID, passed=True, decision=long.to_dict())
    click = Click(1, f"card:{SHORT}")

    async def as_aiogram(event, data):  # как оборачивает aiogram: данные уходят обработчику именованными
        return await app.cb_card(event, **data)

    answer = await app.expand_short_key(as_aiogram, click, {})  # как настоящий диспетчер
    assert answer is None and click.answers == [None]  # карточка показана, а не «Заказ уже не найден»
    assert "Сделать сайт для магазина" in "".join(app.bot.sent)


def test_a_button_telegram_would_refuse_is_dropped_instead_of_failing_the_message():
    kept = keyboards.fitted(
        [
            [keyboards.InlineKeyboardButton(text="длинная", callback_data="x" * (CALLBACK_BYTES + 1))],
            [keyboards.InlineKeyboardButton(text="короткая", callback_data="card:kwork:1")],
        ]
    )
    assert [[button.text for button in row] for row in kept.inline_keyboard] == [["короткая"]]


async def test_the_bot_unfolds_a_shortened_id_before_the_handlers_see_it(tmp_path):
    db = await Database.open(tmp_path / "bot.db")
    try:
        app = bot_module.BotApp.__new__(bot_module.BotApp)  # нужно только поле db
        app.db = db
        await db.add_orders([item_of("freelancer", LONG_ID).order, item_of("kwork", "1").order])
        seen = []

        async def handler(event, data):  # как aiogram: событие и данные — позиционными
            seen.append(event.data)
            return "ok"

        click = Click(1, f"card:{SHORT}")
        assert await app.expand_short_key(handler, click, {}) == "ok"
        assert seen == [f"card:freelancer:{LONG_ID}"]  # обработчик получил полный ключ
        assert click.data == f"card:freelancer:{LONG_ID}"
        click = Click(1, "card:kwork:1")  # обычный ключ бот не трогает
        await app.expand_short_key(handler, click, {})
        assert seen[-1] == "card:kwork:1"
    finally:
        await db.close()


async def test_an_ambiguous_or_unknown_short_id_stays_as_it_is(tmp_path):
    db = await Database.open(tmp_path / "bot.db")
    try:
        app = bot_module.BotApp.__new__(bot_module.BotApp)
        app.db = db
        twin = "another-site-" + LONG_ID[-30:]
        await db.add_orders([item_of("freelancer", LONG_ID).order, item_of("freelancer", twin).order])
        seen = []

        async def handler(event, data):
            seen.append(event.data)

        click = Click(1, f"card:{SHORT}")
        await app.expand_short_key(handler, click, {})
        assert seen == [f"card:{SHORT}"]  # два заказа с таким хвостом — не угадываем
        click = Click(1, f"send:freelancer:~{'z' * SHORT_TAIL}")
        await app.expand_short_key(handler, click, {})
        assert seen[-1] == f"send:freelancer:~{'z' * SHORT_TAIL}"
    finally:
        await db.close()
