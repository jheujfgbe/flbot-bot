"""Прогон панели бота подставным Telegram: нажимает кнопки и показывает, что ушло бы в чат.

Ничего не отправляет настоящему Telegram и не трогает рабочую базу.
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace

from flbot.config import BotConfig, Env
from flbot.core.filters import FilterEngine
from flbot.core.pipeline import Pipeline
from flbot.db import Database
from flbot.engine.chain import Chain
from flbot.models import Order

sys.stdout.reconfigure(encoding="utf-8", errors="replace")


class FakeBot:
    def __init__(self) -> None:
        self.sent: list[tuple[str, str, object]] = []

    async def send_message(self, chat_id, text, reply_markup=None, **kwargs):
        OUT.append((chat_id, text, reply_markup))

    async def get_me(self):
        return SimpleNamespace(username="fake_bot")

    async def send_document(self, chat_id, document, caption=None, **kwargs):
        OUT.append((chat_id, f"[документ {getattr(document, 'path', document)}]", None))

    async def send_photo(self, chat_id, photo, **kwargs):
        OUT.append((chat_id, "[фото]", None))


OUT: list[tuple] = []


def fake_message(chat_id: int, text: str):
    message = SimpleNamespace(
        chat=SimpleNamespace(id=chat_id),
        from_user=SimpleNamespace(id=chat_id, full_name="Владелец"),
        text=text,
    )

    async def answer(message_text, reply_markup=None, **kwargs):
        OUT.append((chat_id, message_text, reply_markup))

    message.answer = answer
    return message


def fake_callback(chat_id: int, data: str, message):
    answers = []

    async def answer(text="", show_alert=False, **kwargs):
        answers.append((text, show_alert))

    return SimpleNamespace(
        data=data, from_user=SimpleNamespace(id=chat_id, full_name="Владелец"),
        message=message, answer=answer, answers=answers,
    )


def describe(reply_markup) -> str:
    if reply_markup is None:
        return "—"
    rows = getattr(reply_markup, "inline_keyboard", None) or getattr(reply_markup, "keyboard", [])
    out = []
    for row in rows:
        out.append(" | ".join(b.text for b in row))
    return "\n      ".join(out)


async def main() -> None:
    db = await Database.open(Path(":memory:"))
    config = BotConfig()
    chain = Chain(Env(llm_api_key=""), 10, 5)
    app_bot = __import__("flbot.telegram.bot", fromlist=["BotApp"]).BotApp(
        Env(telegram_bot_token="123:abc"), config, db, Pipeline(db, FilterEngine(config.filters), chain)
    )
    app_bot.bot = FakeBot()
    app_bot.owner_id = 100
    app_bot.username = "fake_bot"
    await db.kv_set("owner_chat_id", 100)
    await db.kv_set("persona:100", {"name": "Александр", "skills": ["python"]})
    await app_bot.persona(100)
    app_bot.register()

    await db.add_orders([
        Order(platform="kwork", external_id="3275761", title="Сделать парсинг соц сети",
              description="Нужен сбор постов.", url="https://kwork.ru/projects/3275761",
              budget_min=500, budget_max=1500, currency="RUB", free_to_reply=True),
        Order(platform="flru", external_id="5530669", title="А4 стикерпак",
              description="Сделать стикерпак.", url="https://www.fl.ru/projects/5530669/",
              free_to_reply=True),
    ])
    for key in (("kwork", "3275761"), ("flru", "5530669")):
        await db.save_decision(*key, passed=True, decision={
            "assessment": {"can_execute": True, "clarity": 7, "fit": 8, "hours": 3, "risk": "low",
                           "flags": [], "proposal": "", "problems": []},
            "note": None, "declined": None, "in_scope": True, "rule_risk": "low",
        })

    print("=== 📋 Логи (кнопка) ===")
    await app_bot.cmd_logs(fake_message(100, "📋 Логи"))
    for _, text, markup in list(OUT):
        print(text, "\n   кнопки:", describe(markup))

    print("\n=== 📋 Последние строки ===")
    message = fake_message(100, "x")
    await app_bot.cb_logs(fake_callback(100, "log:tail", message))
    for _chat, text, _ in OUT[-1:]:
        print(text[:300])

    print("\n=== 🌐 Биржи (кнопка) ===")
    OUT.clear()
    await app_bot.cmd_sessions(fake_message(100, "🌐 Биржи"))
    for _, text, markup in list(OUT):
        print(text, "\n   кнопки:", describe(markup))

    print("\n=== ✅ Проверить все (входа нет) ===")
    OUT.clear()
    session_message = fake_message(100, "🌐 Биржи")
    callback = fake_callback(100, "ses:check:all", session_message)
    # edit_text подменяем, чтобы увидеть перерисованную панель
    edits = []
    session_message.edit_text = lambda text, reply_markup=None, **kw: edits.append((text, reply_markup))
    callback.message = session_message
    await app_bot.cb_session(callback)
    print("ответ на нажатие:", callback.answers)
    for text, markup in edits:
        print(text[:400], "\n   кнопки:", describe(markup))

    print("\n=== 🔓 Войти — kwork (окно НЕ открываем, только текст) ===")
    opened = []
    app_bot.sessions.open_login = lambda platform: opened.append(platform) or "🖥 Открыл окно входа на Kwork."
    session_message = fake_message(100, "🌐 Биржи")
    callback = fake_callback(100, "ses:login:kwork", session_message)
    await app_bot.cb_session(callback)
    print("open_login вызван для:", opened)
    for _chat, text, _ in list(OUT):
        print(text)

    print("\n=== Отправка отклика без входа ===")
    order_message = fake_message(100, "x")
    callback = fake_callback(100, "send:kwork:3275761", order_message)
    await app_bot.cb_send(callback)
    print("ответ:", callback.answers)

    print("\n=== Доступ: панель владельца с заявкой ===")
    await db.kv_set("users", {"200": {"name": "Иван", "status": "pending"}})
    message = fake_message(100, "👥 Доступ")
    await app_bot.cmd_users(message)
    for _chat, text, markup in list(OUT):
        print(text, "\n   кнопки:", describe(markup))
    print("\n=== ✅ Пустить Ивана ===")
    callback = fake_callback(100, "usr:200:approve", message)
    message.edit_text = lambda text, reply_markup=None, **kw: None
    await app_bot.cb_access(callback)
    print("ответ:", callback.answers, "| пользователи:", await db.kv_get("users"))
    print("Иван получил:", [t for chat, t, _ in OUT if chat == 200][-1][:80])
    await db.close()


asyncio.run(main())
