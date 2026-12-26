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


async def test_paid_bot_gives_users_the_same_automation_and_the_owner_none(tmp_path, monkeypatch):
    """Платный бот — та же автоматика, что в основном: у каждого пользователя своя и по умолчанию
    выключена. Нет её только у владельца платного бота: его кабинет Kwork ведёт основной бот,
    иначе с одного аккаунта уходило бы по отклику и по работе от каждого."""
    import asyncio

    from flbot.telegram import bot as bot_module
    from tests.test_auto_mode import exchange, job_recorder, offer, stub_sending
    from tests.test_bot_parts import GOOD_REPLY
    from tests.test_live_orders import message
    from tests.test_speed_lightning import drained
    from tests.test_subscription import assert_well_formed
    from tests.test_user_drafts import MINE, Named, approve, build, passed_order

    engine = Named()
    app, db = await build(tmp_path, engine)
    try:
        app.env = Env(telegram_bot_token=TOKEN, payment_text=OFFER)
        assert app.paid
        app.bot.chats: list[int] = []
        original = app.bot.send_message

        async def send_message(chat_id, text, reply_markup=None):
            app.bot.chats.append(chat_id)
            await original(chat_id, text, reply_markup=reply_markup)

        app.bot.send_message = send_message
        # так могло сохраниться в состоянии, пока автоматика в этой копии была у владельца
        await db.kv_set(bot_module.MODE_KV, "auto")
        await db.kv_set(bot_module.AUTO_KV, {name: True for name in bot_module.AUTO_SWITCHES})
        await app.restore_state()
        assert app.config.mode == "manual"
        assert not any(getattr(app.config.auto, name) for name in bot_module.AUTO_SWITCHES)
        assert not await app.automation_for(1) and await app.auto_line(1) is None

        # владельцу платного бота — ни «Авто», ни переключателей; кнопки из старого сообщения
        # (их писала основная копия бота) ничего не включают
        assert callbacks(await app.mode_panel(1)) == ["mode:manual", "mode:off"]
        assert "ведёт основной бот" in await app.mode_text(1)
        click = FakeCallback(1, "mode:auto")
        await app.cb_mode(click)
        assert app.config.mode == "manual" and bot_module.NO_AUTOMATION in click.answers
        click = FakeCallback(1, "cfg:auto_jobs")
        await app.cb_auto(click)
        assert not app.config.auto.auto_jobs and bot_module.NO_AUTOMATION in click.answers
        msg, shown = message(1)
        await app.cmd_help(msg)
        assert "ведёт основной бот" in shown[0][0] and "Молния" not in shown[0][0]
        assert_well_formed([shown[0][0]])

        # подписчик: всё как в основном боте — «Авто» и семь переключателей, по умолчанию выключены
        await approve(db, 5, MINE)
        assert await app.automation_for(5)
        assert callbacks(await app.mode_panel(5)) == [
            "mode:manual",
            "mode:auto",
            "mode:off",
            "cfg:auto_replies",
            "cfg:auto_jobs",
            "cfg:auto_delivery",
            "cfg:lightning",
            "cfg:auto_chat",
            "cfg:auto_kworks",
            "cfg:auto_samples",
            "cfg:pace",
            "cfg:price",
        ]
        auto = await app.person_auto(5)
        assert not any(getattr(auto, name) for name in bot_module.AUTO_SWITCHES)
        assert "Правила бирж запрещают программы-автоматизаторы" in await app.mode_text(5)
        await app.cb_mode(FakeCallback(5, "mode:auto"))
        await app.cb_auto(FakeCallback(5, "cfg:auto_replies"))
        await app.cb_auto(FakeCallback(5, "cfg:auto_jobs"))
        await app.cb_auto(FakeCallback(5, "cfg:pace"))  # темп коннектов — его собственный
        await app.cb_auto(FakeCallback(5, "cfg:price"))  # и цена в отклике — тоже
        assert await db.kv_get(f"{bot_module.AUTO_KV}:5") == {
            "auto_replies": True,
            "auto_jobs": True,
            "auto_delivery": False,
            "lightning": False,
            "auto_chat": False,
            "auto_kworks": False,
            "auto_samples": False,
            "connects_pace": 3,
            "price_level": "top",
        }
        assert app.config.mode == "manual"  # режим всего бота — по-прежнему владельца
        board = main_menu(is_owner=False, paused=False, persona_filled=True, subscription=True)
        assert BTN_MODE in [button.text for row in board.keyboard for button in row]

        # автоматика подписчика действует: подходящий заказ уходит сам, с его входа, под его анкету
        await passed_order(db, "1", "Сделать парсер товаров")
        await db.kv_set("sessions:5", {"kwork": True})
        app.registry = exchange()
        sent = stub_sending(app, monkeypatch)
        app.bot.sent.clear()
        assert await app.deliver() == 1
        assert app._queued == {(5, "kwork", "1")}
        app.spawn(app.sender_loop())
        await drained(app)
        assert sent == [(5, "1", GOOD_REPLY)] and "Пётр" in engine.prompts[-1]

        # заказчик оформил заказ из отклика — работу бот делает для того же подписчика и только
        monkeypatch.setattr(bot_module, "ROOT", tmp_path)
        runs = job_recorder(app, monkeypatch)
        await app.track_offers(5, [offer("sent")])
        app.bot.chats.clear()
        await app.track_offers(5, [offer("ordered")])
        await asyncio.sleep(0.05)
        assert runs == [(5, "1", True)]
        assert set(app.bot.chats) == {5}  # ни слова владельцу платного бота
        assert "Выполняю ТЗ сам" in "".join(app.bot.sent)
    finally:
        await db.close()


async def test_expired_subscription_stops_automation_and_cabinet_at_once(tmp_path, monkeypatch):
    """Подписка кончилась — автоматика человека останавливается тем же кругом, а не до
    перезапуска: ничего не отправляется, не берётся в работу и не сдаётся, кабинет не читается."""
    import asyncio

    from flbot.telegram import bot as bot_module
    from tests.test_auto_mode import exchange, job_recorder, kept, offer, stub_sending
    from tests.test_speed_lightning import drained, regular
    from tests.test_subscription import assert_well_formed, paid_until, said, subscriber
    from tests.test_user_drafts import MINE, approve, passed_order

    db = await Database.open(tmp_path / "bot.db")
    try:
        app = make_bot(db, payment_text=OFFER)
        await approve(db, 5, MINE)
        await db.kv_set("sessions:5", {"kwork": True})
        await app.cb_mode(FakeCallback(5, "mode:auto"))
        await app.cb_auto(FakeCallback(5, "cfg:auto_replies"))
        await app.cb_auto(FakeCallback(5, "cfg:auto_jobs"))
        app.registry = exchange()
        assert await app.cabinet_people() == [5]  # платный бот читает кабинеты подписчиков
        sent = stub_sending(app, monkeypatch)
        await kept(db, regular(), chat_id=5)
        app.spawn(app.sender_loop())
        assert await app.auto_act(5, regular()) == "auto_replies"  # подписан — работает

        await subscriber(db, paid_until("2026-10-06"))  # оплаченный день прошёл, пока отклик ждал
        assert not await app.served(5)
        await drained(app)
        assert sent == []  # стоявший в очереди отклик не ушёл
        assert await app.auto_act(5, regular()) is None  # и новый не поставится
        assert await app.cabinet_people() == []  # чужим входом без оплаты бот не пользуется

        monkeypatch.setattr(bot_module, "ROOT", tmp_path)
        runs = job_recorder(app, monkeypatch)
        await passed_order(db, "77", "Другой заказ")
        await app.track_offers(5, [offer("ordered", "77", title="Другой заказ")])
        await asyncio.sleep(0.05)
        assert runs == []  # оформленный заказ не берётся в работу за неплательщика
        assert not await app.maybe_deliver_auto(5, None, {"status": "ready"}, tmp_path)
        assert not any("Выполняю ТЗ сам" in text for text, _ in said(app, 5))

        # человек узнаёт, что именно остановилось; после продления — что заработало снова
        assert await app.check_subscriptions() == 1
        gone = said(app, 5)[-1][0]
        assert "Подписка закончилась" in gone and "Автоматика остановлена" in gone
        assert_well_formed([gone])
        renewed = FakeCallback(1, "usr:5:approve")
        renewed.message = None
        await app.cb_access(renewed)
        back = said(app, 5)[-1][0]
        assert "Подписка продлена" in back and "Автоматика снова работает" in back
        assert await app.auto_act(5, regular()) == "auto_replies"  # как была настроена
    finally:
        await db.close()


async def test_owner_gets_the_evening_summary_in_both_bots_and_the_button_anytime(tmp_path):
    """Вечерняя сводка приходит сама в обеих копиях бота; в платном к цифрам — сколько человек
    платит. Кнопка «📊 Сводка за день» — у владельца в обеих, у пользователя её нет."""
    from datetime import datetime

    from flbot.telegram import bot as bot_module
    from tests.test_live_orders import message
    from tests.test_subscription import assert_well_formed, paid_until, subscriber

    for payment in ("", OFFER):
        db = await Database.open(tmp_path / f"bot-{bool(payment)}.db")
        try:
            app = make_bot(db, payment_text=payment)
            if payment:
                await subscriber(db, paid_until("2099-01-01"))
                users = await db.kv_get(USERS_KEY)
                users["6"] = {"name": "Ожидающий", "status": PENDING}
                await db.kv_set(USERS_KEY, users)
            await app.stats.bump("sent", 3)
            now = datetime.now(bot_module.MSK).replace(hour=app.config.summary_hour)
            before = len(app.bot.sent)
            await app.scheduled_reports(now)
            assert len(app.bot.sent) == before + 1  # пришла сама — и в платном боте
            summary = app.bot.sent[-1]
            assert "Сводка за" in summary and "Откликов отправлено: 3" in summary
            assert ("Подписчиков: 1 · ждут решения: 1" in summary) is bool(payment)
            msg, shown = message(1)
            await app.cmd_home(msg)
            assert "home:summary" in callbacks(shown[0][1])
            await app.cb_home(FakeCallback(1, "home:summary"))  # и в любой момент — за кнопкой
            assert "Сводка за" in app.bot.sent[-1]
            assert_well_formed(app.bot.sent[before:])
            if payment:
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


def test_restart_waits_out_a_github_outage_and_cron_comes_every_two_hours():
    """15.12.2026 GitHub дважды за десять секунд ответил «HTTP 500» на команду перезапуска — шаг
    сдался, а подстраховка раз в шесть часов пропустила два слота из трёх: бот молчал 14 часов.
    Теперь шаг повторяет почти полчаса, а cron приходит в два раза чаще — и не в круглый час,
    когда GitHub всего задерживает."""
    for name, minute in (("bot.yml", "13"), ("users.yml", "23")):
        data = load_workflow(name)
        trigger = data.get("on", data.get(True))  # PyYAML читает ключ «on» как истину
        assert trigger["schedule"][0]["cron"] == f"{minute} */2 * * *"
        job = data["jobs"]["run"]
        assert job["timeout-minutes"] >= 340 + 30  # бот и повторы перезапуска должны влезть в задачу
        restart = next(step for step in job["steps"] if step.get("name", "").startswith("Перезапустить"))
        script = restart["run"]
        assert "for attempt in 1 2 3 4 5 6" in script and 'sleep "$rest"' in script
        assert script.rstrip().endswith("exit 1")  # сдаётся только после всех повторов — и запуск красный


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
