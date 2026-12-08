"""Вторая копия бота (платная, для пользователей): тот же код, другие секреты, доступ по подписке."""

from __future__ import annotations

import importlib
import re
from types import SimpleNamespace

import pytest
import yaml

from flbot import statestore
from flbot.config import ROOT, Env, load_config
from flbot.core.filters import FilterEngine
from flbot.core.pipeline import Pipeline
from flbot.db import Database
from flbot.platforms import session_store, vault
from flbot.telegram.access import APPROVED, PENDING, USERS_KEY, AccessGuard
from flbot.telegram.bot import BotApp
from flbot.telegram.keyboards import BTN_MODE, main_menu, request_access_keyboard
from tests.test_sessions_transfer import (
    SETTINGS_PATH,
    TOKEN,
    FakeCallback,
    FakeSender,
    callbacks,
)

OFFER = (
    "💳 <b>Подписка — 15 000 ₽ в месяц</b>\n\n"
    "Переведи на карту Т-Банка по номеру телефона, в комментарии укажи свой ID: <code>{chat_id}</code>.\n"
    "Нажми кнопку ниже — владелец проверит поступление и включит подписку."
)


def make_bot(db: Database, *, payment_text: str = "") -> BotApp:
    config = load_config(SETTINGS_PATH)
    pipeline = Pipeline(db, FilterEngine(config.filters), object())
    env = Env(telegram_bot_token=TOKEN, payment_text=payment_text)
    app = BotApp(env, config, db, pipeline)
    app.bot = FakeSender()
    app.sent_with_keys: list[tuple[int, str, object]] = []

    async def send_message(chat_id: int, text: str, reply_markup=None) -> None:
        app.bot.sent.append(text)
        app.sent_with_keys.append((chat_id, text, reply_markup))

    app.bot.send_message = send_message
    app.owner_id = 1  # владелец уже есть: первым написал он
    return app


def buttons(markup) -> list[str]:
    return [button.text for row in markup.inline_keyboard for button in row]


def event(user_id: int, data: str | None = None):
    return SimpleNamespace(from_user=SimpleNamespace(id=user_id, is_bot=False), data=data)


async def nothing(event, data) -> str:
    return "прошёл к боту"


def test_each_copy_keeps_its_state_on_its_own_branch(monkeypatch):
    assert statestore.BRANCH == "state"  # у первого бота ветка по умолчанию
    monkeypatch.setenv("STATE_BRANCH", "state-users")
    try:
        assert importlib.reload(statestore).BRANCH == "state-users"
    finally:
        monkeypatch.delenv("STATE_BRANCH")
        importlib.reload(statestore)
    assert statestore.BRANCH == "state"


@pytest.mark.skipif(
    not Env().telegram_bot_token, reason="нужен .env первого бота: сверяем с его ключевой парой"
)
def test_paid_copy_reads_the_same_session_files_as_the_first_bot():
    assert Env(telegram_bot_token="токен-этого-бота").session_key == "токен-этого-бота"
    seeded = Env(telegram_bot_token="токен-этого-бота", session_seed="токен-первого-бота")
    assert seeded.session_key == "токен-первого-бота"
    # установщик входа шифрует файлы открытым ключом из кода — ключевой парой первого бота
    first = Env()
    assert session_store.PUBLIC_KEY == vault.session_keys(first.session_key)[1]


async def test_newcomer_of_the_paid_bot_sees_the_price_and_his_own_id(tmp_path):
    db = await Database.open(tmp_path / "bot.db")
    try:
        app = make_bot(db, payment_text=OFFER)
        guard = AccessGuard(app)
        assert await guard(nothing, event(5), {}) is None  # к боту не прошёл
        chat, text, markup = app.sent_with_keys[-1]
        assert chat == 5 and "<code>5</code>" in text and "15 000 ₽ в месяц" in text
        assert buttons(markup) == ["💳 Я оплатил"]
        assert markup.inline_keyboard[0][0].callback_data == "req:5"

        owner = event(1)
        assert await guard(nothing, owner, {}) == "прошёл к боту"  # владельца не останавливаем
        assert len(app.sent_with_keys) == 1
    finally:
        await db.close()


async def test_newcomer_of_the_free_bot_still_asks_for_access(tmp_path):
    db = await Database.open(tmp_path / "bot.db")
    try:
        app = make_bot(db)
        await AccessGuard(app)(nothing, event(5), {})
        chat, text, markup = app.sent_with_keys[-1]
        assert chat == 5 and "личный бот" in text and "{chat_id}" not in text
        assert buttons(markup) == ["🙋 Запросить доступ"]
        assert buttons(request_access_keyboard(5))[0] == "🙋 Запросить доступ"
    finally:
        await db.close()


async def test_payment_claim_reaches_the_owner_and_he_opens_the_door(tmp_path):
    db = await Database.open(tmp_path / "bot.db")
    try:
        app = make_bot(db, payment_text=OFFER)
        click = FakeCallback(5, "req:5")
        click.from_user = SimpleNamespace(id=5, full_name="Иван Петров", username="ivan")
        await app.cb_access(click)
        assert (await db.kv_get(USERS_KEY))["5"]["status"] == PENDING
        assert click.answers == ["Заявка отправлена"]
        # владельцу — кто заплатил и под каким именем в Telegram: так проще сверить с банковским
        # уведомлением, где указано имя отправителя
        notice = [text for chat, text, _ in app.sent_with_keys if chat == 1][-1]
        assert "Иван Петров" in notice and "@ivan" in notice and "оплатил подписку" in notice
        assert "Проверь поступление" in notice
        panel, keyboard = await app.access_panel()
        assert "Иван Петров" in panel and "«Я оплатил»" in panel
        assert buttons(keyboard) == ["✅ Пустить", "🚫 Отказать"]

        approve = FakeCallback(1, "usr:5:approve")
        approve.message = None
        await app.cb_access(approve)
        info = (await db.kv_get(USERS_KEY))["5"]
        assert info["status"] == APPROVED and info["handle"] == "@ivan"
        opened = [text for chat, text, _ in app.sent_with_keys if chat == 5][-1]
        assert "Подписка открыта до" in opened and "Анкета" in opened
        assert "до" in approve.answers[-1]  # владелец видит, до какого числа открыл
        # а теперь заявителя пускает сам сторож — без новых сообщений
        passed = await AccessGuard(app)(nothing, event(5), {})
        assert passed == "прошёл к боту"
        assert sum(1 for chat, _, _ in app.sent_with_keys if chat == 5) == 1
    finally:
        await db.close()


async def test_paid_bot_does_everything_by_buttons(tmp_path):
    """Платный бот — без «Молнии» и автоматики: заказы списком, отклик и работу запускают кнопками."""
    from datetime import datetime

    from flbot.core.persona import save_persona
    from flbot.telegram import bot as bot_module
    from tests.test_bot_parts import GOOD_PARTS, PERSONA, _order, stub_chain
    from tests.test_live_orders import message
    from tests.test_subscription import assert_well_formed

    db = await Database.open(tmp_path / "bot.db")
    try:
        chain, engine = stub_chain(GOOD_PARTS)
        app = make_bot(db, payment_text=OFFER)
        app.pipeline.chain = chain
        assert app.paid and not app.automation
        # так могло сохраниться в состоянии, пока автоматика в этой копии ещё была
        await db.kv_set(bot_module.MODE_KV, "auto")
        await db.kv_set(
            bot_module.AUTO_KV, {"auto_replies": True, "auto_jobs": True, "lightning": True}
        )
        await app.restore_state()
        assert app.config.mode == "manual"  # авто-режим в этой копии не действует
        assert not any(
            (app.config.auto.auto_replies, app.config.auto.auto_jobs, app.config.auto.lightning)
        )
        assert await app.auto_line(1) is None  # авто-отправки в этой копии нет

        # ни «Авто», ни переключателей — ни у владельца, ни у пользователя платного бота
        assert callbacks(await app.mode_panel(1)) == ["mode:manual", "mode:off"]
        assert callbacks(await app.mode_panel(5)) == ["mode:manual", "mode:off"]
        assert "Автоматика в этом боте выключена" in await app.mode_text(1)
        assert "Молния" not in await app.mode_text(1) and "Молния" not in await app.mode_text(5)
        board = main_menu(is_owner=False, paused=False, persona_filled=True, subscription=True)
        assert BTN_MODE in [button.text for row in board.keyboard for button in row]  # режим — у каждого
        # кнопки из старого сообщения (их писала основная копия бота) ничего не включают
        click = FakeCallback(1, "mode:auto")
        await app.cb_mode(click)
        assert app.config.mode == "manual" and bot_module.NO_AUTOMATION in click.answers
        click = FakeCallback(1, "cfg:auto_jobs")
        await app.cb_auto(click)
        assert not app.config.auto.auto_jobs and bot_module.NO_AUTOMATION in click.answers
        click = FakeCallback(1, "mode:off")
        await app.cb_mode(click)
        assert app.paused  # ручной режим и пауза остаются

        msg, shown = message(1)
        await app.cmd_help(msg)
        help_text = shown[0][0]
        assert "Автоматика в этом боте выключена" in help_text and "Молния" not in help_text

        # круг скана: черновик пишет, а авто-режим и «Молния» не запускаются — что бы ни было в настройках
        await app.cb_mode(FakeCallback(1, "mode:manual"))
        await save_persona(db, 1, PERSONA)
        app.config.mode, app.config.auto.auto_replies = "auto", True  # как будто так в settings.yaml
        app.config.auto.lightning = True
        await db.kv_set("sessions:1", {"kwork": True})

        async def fetch(quick=False):
            return [_order()]

        app.registry = SimpleNamespace(
            statuses={}, fetched={"kwork"}, fetch_orders=fetch, fresh_window=lambda platform: 5.0
        )
        await app.run_scan()
        assert engine.calls == 1 and app._outbox.empty() and not app._queued  # ничего не ушло само

        # вечерняя сводка не приходит сама — она за кнопкой в «🏠 Главное»
        await app.stats.bump("sent", 3)
        now = datetime.now(bot_module.MSK).replace(hour=app.config.summary_hour)
        before = len(app.bot.sent)
        await app.scheduled_reports(now)
        assert len(app.bot.sent) == before
        msg, shown = message(1)
        await app.cmd_home(msg)
        assert callbacks(shown[0][1]) == [
            "home:orders", "home:reply", "home:jobs", "home:notify", "home:summary",
        ]
        await app.cb_home(FakeCallback(1, "home:summary"))
        assert "Сводка за" in app.bot.sent[-1] and "Откликов отправлено: 3" in app.bot.sent[-1]
        assert_well_formed(app.bot.sent[before:])
        msg, shown = message(5)
        await app.cmd_home(msg)  # пользователю — цифры бота не показываем
        assert "home:summary" not in callbacks(shown[0][1])
    finally:
        await db.close()


def load_workflow(name: str) -> dict:
    return yaml.safe_load((ROOT / ".github" / "workflows" / name).read_text(encoding="utf-8"))


def bot_step(data: dict) -> dict:
    return next(step for step in data["jobs"]["run"]["steps"] if "timeout 340m" in (step.get("run") or ""))


def test_second_bot_runs_on_its_own_secrets_state_and_queue():
    first, second = load_workflow("bot.yml"), load_workflow("users.yml")
    assert second["name"] == "flbot-users"
    assert first["concurrency"]["group"] != second["concurrency"]["group"]  # не встают друг за другом
    env = bot_step(second)["env"]
    assert env["TELEGRAM_BOT_TOKEN"] == "${{ secrets.USERS_BOT_TOKEN }}"
    assert env["LLM_API_KEY"] == "${{ secrets.USERS_LLM_API_KEY }}"
    assert env["SESSION_SEED"] == "${{ secrets.USERS_SESSION_SEED }}"
    assert env["PAYMENT_TEXT"] == "${{ secrets.PAYMENT_TEXT }}"
    assert env["STATE_BRANCH"] == "state-users"
    steps = second["jobs"]["run"]["steps"]
    for step in steps:
        if "statestore" in (step.get("run") or ""):
            assert step["env"]["STATE_BRANCH"] == "state-users"
            assert step["env"]["TELEGRAM_BOT_TOKEN"] == "${{ secrets.USERS_BOT_TOKEN }}"
    # первый бот ничего из этого не получает: он остаётся личным и бесплатным
    assert "PAYMENT_TEXT" not in bot_step(first)["env"] and "SESSION_SEED" not in bot_step(first)["env"]


def test_both_copies_restart_themselves_the_same_checked_way():
    def restart(data: dict) -> str:
        return next(
            step["run"]
            for step in data["jobs"]["run"]["steps"]
            if step.get("name", "").startswith("Перезапустить")
        )

    first, second = restart(load_workflow("bot.yml")), restart(load_workflow("users.yml"))
    assert first == second  # один и тот же проверенный в бою шаг
    for data in (load_workflow("bot.yml"), load_workflow("users.yml")):
        step = next(s for s in data["jobs"]["run"]["steps"] if s.get("name", "").startswith("Перезапустить"))
        assert step["env"]["WORKFLOW_NAME"] == "${{ github.workflow }}"


def test_repository_holds_no_tokens_and_no_payment_details():
    """Репозиторий публичный: токен бота и номер карты для оплаты в нём оказаться не должны."""
    token = re.compile(r"\b\d{9,10}:[A-Za-z0-9_-]{35}\b")
    phone = "".join(("8", "995", "967", "28", "04"))
    folders = ["flbot", "tests", "config", ".github"]
    files = [
        path
        for folder in folders
        for path in (ROOT / folder).rglob("*")
        if path.is_file() and "__pycache__" not in path.parts
    ]
    files += [
        path
        for path in ROOT.iterdir()
        if path.is_file() and path.suffix in {".md", ".bat", ".ps1", ".toml", ".example", ".txt"}
    ]
    leaks = []
    for path in files:
        try:
            text = path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        if token.search(text) or phone in text.replace(" ", "").replace("-", ""):
            leaks.append(path.relative_to(ROOT).as_posix())
    assert leaks == []
