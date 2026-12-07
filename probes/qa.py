"""QA-прогон бота: тесты → нажатие всех кнопок в обеих копиях бота → отчёт о багах.

    python -m probes.qa            тесты и клик-тур
    python -m probes.qa --fast     только клик-тур (около полуминуты)
    python -m probes.qa --live     ещё и живая форма отклика Kwork — без отправки

Клик-тур играет за владельца, подписчика и человека без доступа: посылает боту каждую кнопку
меню и нажимает каждую кнопку под сообщениями — через настоящий диспетчер бота, со сторожем
доступа. Проверяется, что у кнопки есть маршрут, бот не молчит и не падает, тексты — корректный
HTML нужной длины, кнопки — не длиннее лимита Telegram, чужие заказы никому не показываются,
а в платном боте нет автоматики.

Ничего не уходит на настоящий Telegram и на биржи: у бота подставная сетевая сессия и временная
база. Кнопки, которые открывают браузер или запускают работу по ТЗ, не нажимаются — у них
проверяется только маршрут.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import subprocess
import sys
import tempfile
import time
import traceback
from dataclasses import dataclass, field
from datetime import UTC, datetime
from html.parser import HTMLParser
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from aiogram.dispatcher.event.bases import UNHANDLED  # noqa: E402
from aiogram.types import CallbackQuery, Chat, Message, User  # noqa: E402

from flbot.config import Env, load_config  # noqa: E402
from flbot.core.filters import FilterEngine, Verdict  # noqa: E402
from flbot.core.persona import Persona, save_persona  # noqa: E402
from flbot.core.pipeline import Pipeline, Processed  # noqa: E402
from flbot.db import Database  # noqa: E402
from flbot.engine.chain import Chain  # noqa: E402
from flbot.engine.proposal import Assessment  # noqa: E402
from flbot.models import Order  # noqa: E402
from flbot.telegram.access import APPROVED, USERS_KEY, subscription_end  # noqa: E402
from flbot.telegram.bot import BotApp  # noqa: E402
from flbot.telegram.keyboards import (  # noqa: E402
    BTN_FILTERS,
    BTN_HELP,
    BTN_HOME,
    BTN_JOBS,
    BTN_LOGS,
    BTN_MODE,
    BTN_NOTIFY,
    BTN_ORDERS,
    BTN_PERSONA,
    BTN_PERSONA_DONE,
    BTN_SCAN,
    BTN_SESSIONS,
    BTN_STATUS,
    BTN_SUBSCRIPTION,
    BTN_USERS,
)

OWNER, SUBSCRIBER, EXPIRED, NEWCOMER, GUEST = 1, 5, 6, 7, 8
OFFER = (
    "💳 <b>Подписка — 9 000 ₽ в месяц</b>\n\n"
    "Переведи с комментарием <code>{chat_id}</code> и нажми кнопку ниже."
)
ORDER_TITLES = (
    "Сделать бота для отчётов",
    "Сверстать страницу в Tilda",
    "Скрипт выгрузки в Excel",
    "Парсер каталога товаров",
    "Лендинг по макету",
    "Перевод документов",
    "Настройка CRM-формы",
    "Доработка Telegram-бота",
    "Таблица с формулами",
)
# Письма модели-заглушки: по одному на каждый новый заказ — контроль двойников бракует повторы.
LETTERS = (
    "Здравствуйте! Соберу из каталога таблицу с товарами: название, артикул, цена, наличие и ссылка "
    "на карточку. Формат — Excel, чтобы можно было фильтровать и сортировать по любому столбцу.\n\n"
    "Один момент учту сразу: каталог подгружает список товаров частями при прокрутке, поэтому "
    "просто сохранить страницу мало — заберу данные запросами, с паузами между обращениями.\n\n"
    "Пишу парсеры на Python, такие выгрузки делаю в pandas. Работу сдам за два дня, цена — 6 000 ₽.\n\n"
    "В таблице нужны все разделы каталога или только выбранные?",
    "Добрый день! Сделаю лендинг для вашей студии по макету: первый экран с формой, блок с ценами "
    "и галерея работ. На телефоне блоки встанут в один столбец, кнопки останутся крупными.\n\n"
    "Форму заявки подключу к вашему Telegram, чтобы заявки не терялись в почте. Если макета нет, "
    "сначала пришлю структуру страницы на согласование.\n\n"
    "Соберу страницу за два дня, стоимость обсудим в переписке. Напишите, есть ли у вас готовый "
    "текст и картинки или подготовить их тоже?",
    "Переведу справки и свидетельства с английского на русский так, чтобы структура каждого "
    "документа осталась прежней — печати, подписи и таблицы встанут на свои места.\n\n"
    "Терминам и названиям учреждений сделаю список в конце, чтобы вы могли сверить их с оригиналом. "
    "Если какой-то лист читается плохо, отсканируйте его ещё раз в большем разрешении.\n\n"
    "Работу сдам за два дня. В каком формате нужны файлы — Word или PDF?",
    "Настрою бота для оповещений: таблица в Google Sheets проверяется каждые десять минут, и о новых "
    "строках бот пишет в ваш чат. Пока таблица пустая, бот молчит и не мешает.\n\n"
    "Перед стартом понадобятся ссылка на таблицу и список получателей: как их взять, пришлю "
    "инструкцией из двух шагов. Запущу за два дня и покажу, как добавлять людей в рассылку.\n\n"
    "Сколько человек должны получать уведомления?",
)
PERSONA = Persona(name="Александр", skills=["python", "боты", "сайты"])
# Нажимать нельзя: открывают браузер с настоящим входом на биржу или запускают работу по ТЗ.
DANGEROUS = ("send:", "sendgo:", "run:", "fix:", "ses:login:", "ses:check")
TEXT_LIMIT, CAPTION_LIMIT, CALLBACK_LIMIT = 4096, 1024, 64
HTML_TAGS = frozenset(
    "a b blockquote code del em i ins pre s span strike strong tg-emoji tg-spoiler u".split()
)
AUTOMATION_WORDS = ("Молния", "Авто-отклики", "Авто-выполнение", "🤖 Авто")
OWN_BUTTONS = (BTN_USERS, BTN_MODE, BTN_LOGS)
PERSONA_BUTTONS = (BTN_PERSONA, BTN_PERSONA_DONE, "/persona")


@dataclass
class Bug:
    scenario: str
    kind: str
    what: str
    detail: str = ""

    def line(self) -> str:
        return f"[{self.kind}] {self.scenario}: {self.what}" + (
            f"\n      {self.detail}" if self.detail else ""
        )


@dataclass
class Scenario:
    name: str
    actor: int
    paid: bool = False
    inside: bool = True  # человек пользуется ботом; иначе — у него доступа нет


@dataclass
class Report:
    scenario: Scenario
    messages: int = 0
    pressed: int = 0
    skipped: int = 0
    bugs: list[Bug] = field(default_factory=list)
    said: list[str] = field(default_factory=list)  # что бот сказал самому человеку


# --- подставной Telegram: настоящие объекты бота, вместо сети — память ---


class Stage:
    """Сетевая сессия бота без сети: отвечает на методы Telegram и запоминает всё отправленное."""

    def __init__(self) -> None:
        self.out: list[Message] = []  # всё, что бот отправил (исправленное — в новом виде)
        self.alerts: list[str] = []  # всплывающие ответы на нажатия
        self.edits = 0  # сколько раз бот правил или удалял свои сообщения
        self._last = 0

    def mark(self) -> int:
        """Отметка «что уже было»: по ней видно, изменилось ли что-то после нажатия."""
        return len(self.out) * 1000 + self.edits

    def incoming(self, chat_id: int, text: str, bot) -> Message:
        """Сообщение человека боту."""
        self._last += 1
        message = self._make(bot, chat_id, self._last, text)
        return message

    def _make(self, bot, chat_id: int, message_id: int, text: str = "", **extra) -> Message:
        message = Message.model_construct(
            message_id=message_id,
            date=datetime.now(UTC),
            chat=Chat(id=chat_id, type="private"),
            from_user=User(id=chat_id, is_bot=False, first_name="QA"),
            text=text,
            **extra,
        )
        message._bot = bot
        return message

    async def __call__(self, bot, method, timeout=None):
        name = type(method).__name__
        chat_id = getattr(method, "chat_id", None)
        if name in {"SendMessage", "SendDocument", "SendPhoto"}:
            self._last += 1
            extra = {"reply_markup": getattr(method, "reply_markup", None)}
            if name != "SendMessage":
                extra["caption"] = getattr(method, "caption", None)
            sent = self._make(bot, chat_id, self._last, getattr(method, "text", None) or "", **extra)
            self.out.append(sent)
            return sent
        if name in {"EditMessageText", "EditMessageReplyMarkup"}:
            target = self._find(chat_id, method.message_id)
            if target is None:
                raise LookupError(f"бот правит несуществующее сообщение {chat_id}/{method.message_id}")
            change = {"reply_markup": method.reply_markup}
            if name == "EditMessageText":
                change["text"] = method.text
            fresh = target.model_copy(update=change)  # сообщение неизменяемое — правка это копия
            fresh._bot = target._bot
            self.out[self.out.index(target)] = fresh
            self.edits += 1
            return fresh
        if name == "DeleteMessage":
            target = self._find(chat_id, method.message_id)
            if target is not None:
                self.out.remove(target)
                self.edits += 1
            return True
        if name == "AnswerCallbackQuery":
            self.alerts.append(method.text or "")
            return True
        if name == "GetMe":
            return User(id=42, is_bot=True, first_name="qa_bot", username="qa_bot")
        if name == "SendChatAction":
            return True
        raise LookupError(f"QA не знает метод Telegram {name}")

    def _find(self, chat_id: int, message_id: int) -> Message | None:
        return next(
            (m for m in self.out if m.chat.id == chat_id and m.message_id == message_id), None
        )

    async def close(self) -> None:
        return None


def install(app: BotApp) -> Stage:
    """Подключает подставную сессию: настоящий бот, настоящий диспетчер, без сети."""
    stage = Stage()
    app.bot.session = stage
    return stage


async def dispatch(app: BotApp, kind: str, event) -> object:
    """Как настоящий диспетчер: сначала сторож доступа, затем первый подошедший обработчик.

    Возвращает UNHANDLED, если ни один обработчик не подошёл.
    """
    observer = getattr(app.dp, kind)

    async def call(update, **kwargs):
        return await observer.trigger(update, bot=app.bot)

    return await observer.wrap_outer_middleware(call, event, {})


async def first_handler(app: BotApp, kind: str, event):
    """Первый обработчик, под который событие подходит, — или None."""
    for handler in getattr(app.dp, kind).handlers:
        matched, _ = await handler.check(event, handler=handler, bot=app.bot)
        if matched:
            return handler
    return None


# --- проверки ---


class HtmlCheck(HTMLParser):
    """Корректность HTML, который Telegram примет: знакомые теги, парные, без голых &."""

    def __init__(self, text: str) -> None:
        super().__init__(convert_charrefs=False)
        self.text = text
        self.stack: list[str] = []
        self.problems: list[str] = []

    def handle_starttag(self, tag, attrs) -> None:
        if tag not in HTML_TAGS:
            self.problems.append(f"незнакомый тег <{tag}>")
        self.stack.append(tag)

    def handle_endtag(self, tag) -> None:
        if not self.stack or self.stack.pop() != tag:
            self.problems.append(f"лишний или не на месте </{tag}>")

    def handle_data(self, data) -> None:
        if re.search(r"&(?!#\d+;|#x[0-9a-fA-F]+;|\w+;)", data):
            self.problems.append("голый & — Telegram такое сообщение не примет")

    def result(self) -> list[str]:
        self.feed(self.text)
        self.close()
        if self.stack:
            self.problems.append(f"не закрыт <{self.stack[-1]}>")
        return self.problems


def text_problems(text: str, limit: int) -> list[str]:
    problems = HtmlCheck(text).result() if text else []
    if text and len(text) > limit:
        problems.append(f"длинное сообщение: {len(text)} знаков при лимите {limit}")
    if text and "{chat_id}" in text:
        problems.append("не подставлен ID: {chat_id}")
    return problems


def button_problems(button) -> list[str]:
    if button.text is None or not str(button.text).strip():
        return ["кнопка без подписи"]
    if getattr(button, "callback_data", None) is not None:
        data = str(button.callback_data)
        if len(data.encode()) > CALLBACK_LIMIT:
            return [f"callback_data длиннее {CALLBACK_LIMIT} байт Telegram: {data[:50]}…"]
        return []
    if getattr(button, "url", None) and not str(button.url).startswith(
        ("http://", "https://", "tg://")
    ):
        return [f"странная ссылка у кнопки «{button.text}»: {button.url}"]
    return []


def inline_buttons(message: Message) -> list:
    rows = getattr(message.reply_markup, "inline_keyboard", None)
    return [button for row in rows or [] for button in row]


def callbacks_of(message: Message | None) -> list[str]:
    rows = getattr(getattr(message, "reply_markup", None), "inline_keyboard", None)
    return [str(button.callback_data) for row in rows or [] for button in row]


# --- данные для тура ---


class Model:
    """Модель-заглушка: на каждый новый заказ — своё письмо из набора."""

    id = "qa-stub"

    def __init__(self) -> None:
        self.calls = 0
        self.titles: list[str] = []

    def status(self) -> str:
        return "заглушка QA"

    async def complete(self, system: str, user: str, *, timeout_sec: int = 90) -> str:
        self.calls += 1
        found = re.search(r"^Заголовок: (.*)$", user, re.M)
        title = found.group(1) if found else ""
        if title not in self.titles:
            self.titles.append(title)
        letter = LETTERS[min(self.titles.index(title), len(LETTERS) - 1)]
        answer = {
            "can_execute": True,
            "reason": "",
            "clarity": 8,
            "hours": 6,
            "fit": 8,
            "risk": "low",
            "flags": [],
            "days": 2,
            "reply": letter,
        }
        return json.dumps(answer, ensure_ascii=False)


def build_app(db: Database, scenario: Scenario) -> BotApp:
    config = load_config(ROOT / "config" / "settings.yaml")
    chain = Chain(Env(llm_api_key=""), timeout_sec=5)
    chain.engines = [Model()]
    pipeline = Pipeline(db, FilterEngine(config.filters), chain)
    # Токен только выглядит как токен: бот никуда не ходит, ключей и секретов тут нет.
    env = Env(telegram_bot_token=f"{'1' * 10}:{'q' * 35}", payment_text=OFFER if scenario.paid else "")
    app = BotApp(env, config, db, pipeline)
    app.owner_id = OWNER
    app.register()
    return app


async def seed(db: Database, app: BotApp, scenario: Scenario, folder: Path) -> None:
    """Заказы с черновиками, работа, анкета и вход на биржу — как у бота, которым пользуются."""
    actor = scenario.actor if scenario.inside else OWNER
    now = datetime.now(UTC).isoformat(timespec="seconds")
    for number, title in enumerate(ORDER_TITLES, start=1):
        order = Order(
            platform="kwork",
            external_id=str(number),
            title=title,
            description="Нужно сделать по описанию. Подробности вышлю в переписке.",
            url=f"https://kwork.ru/projects/{number}",
            budget_min=5000,
            budget_max=10_000,
            currency="RUB",
            category="Скрипты, боты и mini apps",
            free_to_reply=True,
            raw={"offers": 3},
        )
        await db.add_orders([order])
        await db.conn.execute(
            "UPDATE orders SET fetched_at = ?, seen_at = ? WHERE platform = ? AND external_id = ?",
            (now, now, order.platform, order.external_id),
        )
        draft = LETTERS[number % len(LETTERS)] if number <= 3 else ""
        assessment = Assessment(
            can_execute=True, fit=8, clarity=8, hours=6, risk="low", days=2, proposal=draft
        )
        item = Processed(order, Verdict(True, "", "low", (), True), assessment)
        await db.save_decision("kwork", order.external_id, passed=True, decision=item.to_dict())
        if draft:
            await db.save_proposal("kwork", order.external_id, draft, persona_key=str(actor))
    work = folder / f"job-{re.sub(r'[^а-яa-z0-9]+', '-', scenario.name.lower())}"
    work.mkdir()
    (work / "README.txt").write_text("Готово", encoding="utf-8")
    await db.job_upsert(
        "kwork",
        "2",
        status="ready",
        folder=str(work),
        review={"ok": True, "summary": "Скрипт и README на месте", "issues": []},
    )
    await save_persona(db, actor, PERSONA)
    await db.kv_set(f"sessions:{actor}", {"kwork": True})
    await db.kv_set(f"send_ok:{actor}", True)
    if scenario.actor == SUBSCRIBER:
        await db.kv_set(USERS_KEY, {str(SUBSCRIBER): {"status": APPROVED, "until": subscription_end()}})
    elif scenario.actor == EXPIRED:
        expired = subscription_end(time.time() - 40 * 86_400)
        await db.kv_set(USERS_KEY, {str(EXPIRED): {"status": APPROVED, "until": expired}})


async def tour(scenario: Scenario, folder: Path) -> Report:
    report = Report(scenario)
    db = await Database.open(folder / f"{scenario.actor}.db")
    app = build_app(db, scenario)
    stage = install(app)
    actor = scenario.actor
    try:
        await seed(db, app, scenario, folder)

        def bug(kind: str, what: str, detail: str = "") -> None:
            report.bugs.append(Bug(scenario.name, kind, what, detail))

        checked: set[int] = set()  # id уже проверенных сообщений; правка сообщения — новый объект

        def inspect() -> None:
            """Всё новое в чатах: тексты, кнопки, чужие заказы, автоматика."""
            for message in stage.out:
                if id(message) in checked:
                    continue
                checked.add(id(message))
                shown = message.text or message.caption or ""
                for problem in text_problems(shown, CAPTION_LIMIT if message.caption else TEXT_LIMIT):
                    bug("текст", f"{problem}: «{shown[:90]}»")
                for button in inline_buttons(message):
                    for problem in button_problems(button):
                        bug("кнопка", problem)
                if not scenario.inside and message.chat.id != OWNER:
                    if any(title in shown for title in ORDER_TITLES):
                        bug("чужое", "человеку без доступа показан заказ", shown[:90])
                if scenario.paid and any(word in shown for word in AUTOMATION_WORDS):
                    bug("автоматика", "в платном боте показана автоматика", shown[:90])
                if actor != OWNER and message.chat.id == actor and "Панель владельца" in shown:
                    bug("чужое", "пользователю показана панель владельца", shown[:90])
                if message.chat.id == actor:
                    report.said.append(shown)  # что человек видел — по мере появления

        def say(text: str) -> object:
            return dispatch(app, "message", stage.incoming(actor, text, app.bot))

        # 1. Меню: каждая кнопка панели и каждая команда — через сторожа доступа и диспетчер.
        if scenario.inside:
            menu = sorted(
                {BTN_HOME, BTN_SCAN, BTN_STATUS, BTN_HELP, BTN_ORDERS, BTN_JOBS, BTN_SESSIONS,
                 BTN_FILTERS, BTN_NOTIFY, BTN_SUBSCRIPTION, *(OWN_BUTTONS if actor == OWNER else ())}
            )  # fmt: skip
            catchalls = app.dp.message.handlers[-2:]  # on_document и on_text: за ними последнее слово
            for text in [*menu, "/start", "/help", "/status", "/orders", "/subscription"]:
                if not text.startswith("/"):  # у команды маршрут проверит сам диспетчер ниже
                    handler = await first_handler(app, "message", stage.incoming(actor, text, app.bot))
                    if handler is None or handler in catchalls:
                        bug("маршрут", f"кнопка «{text}» ни к чему не ведёт, кроме общего приёма текста")
                mark = stage.mark()
                if await say(text) is UNHANDLED:
                    bug("маршрут", f"«{text}»: диспетчер не нашёл обработчика")
                inspect()
                if stage.mark() == mark:
                    bug("молчит", f"на «{text}» бот ничего не ответил")
            for text in PERSONA_BUTTONS:  # анкета: вопрос, выход — чтобы не мешала дальше
                mark = stage.mark()
                await say(text)
                inspect()
                if stage.mark() == mark:
                    bug("молчит", f"на «{text}» бот ничего не ответил")
                await say("стоп")
        else:
            mark = stage.mark()
            await say("/start")
            inspect()
            if stage.mark() == mark:
                bug("молчит", "человек без доступа написал боту — и не получил ни слова")

        # 2. Кнопки под сообщениями: каждую найденную в своём чате — нажать (кроме опасных).
        mine = [message for message in stage.out if message.chat.id == actor]
        pressed: set[str] = set()
        for _ in range(400):
            pending = [
                (button, message)
                for message in mine
                for button in inline_buttons(message)
                if getattr(button, "callback_data", None) is not None
                and str(button.callback_data) not in pressed
            ]
            if not pending:
                break
            button, message = pending[0]
            data = str(button.callback_data)
            pressed.add(data)
            click = CallbackQuery.model_construct(
                id=str(len(pressed)),
                from_user=User(id=actor, is_bot=False, first_name="QA", username="qa"),
                chat_instance="qa",
                data=data,
                message=message,
            )
            click._bot = app.bot
            if data.startswith(DANGEROUS):
                # Отправить отклик, запустить работу, открыть браузер — смотрим только маршрут.
                report.skipped += 1
                if scenario.inside and await first_handler(app, "callback_query", click) is None:
                    bug("маршрут", f"кнопка «{button.text}» ({data}) не обрабатывается")
                continue
            before = (stage.mark(), len(stage.alerts))
            report.pressed += 1
            try:
                answer = await dispatch(app, "callback_query", click)
            except Exception:  # noqa: BLE001 — упавший обработчик и есть баг
                bug("упало", f"кнопка «{button.text}» ({data})", traceback.format_exc(limit=3)[-400:])
                continue
            inspect()
            mine = [m for m in stage.out if m.chat.id == actor]
            if scenario.inside and answer is UNHANDLED:
                bug("маршрут", f"кнопка «{button.text}» ({data}) не обрабатывается")
            if (stage.mark(), len(stage.alerts)) == before:
                bug("молчит", f"кнопка «{button.text}» ({data}): ни ответа, ни сообщения")

        # 3. Что должно быть именно так. Смотрим на всё, что человек видел: первое сообщение
        # бот мог потом убрать — например, цену подписки после «Я оплатил».
        joined = "\n".join(report.said)
        if not scenario.inside and scenario.paid and "9 000 ₽" not in joined:
            bug("доступ", "человеку без доступа не показана цена подписки")
        if scenario.actor == EXPIRED and "Подписка закончилась" not in joined:
            bug("доступ", "у подписчика с истёкшим сроком нет сообщения об этом")
        if not scenario.inside and not scenario.paid and "личный бот" not in joined:
            bug("доступ", "гость основного бота не узнал, как запросить доступ")
        if scenario.inside and actor == OWNER:
            panel = next((m for m in stage.out if (m.text or "").startswith("🎛")), None)
            if scenario.paid and sorted(callbacks_of(panel)) != ["mode:manual", "mode:off"]:
                bug(
                    "автоматика",
                    "в платном боте панель режима — не «ручной + пауза»",
                    str(callbacks_of(panel)),
                )
            home = next((m for m in stage.out if (m.text or "").startswith("🏠")), None)
            if ("home:summary" in callbacks_of(home)) != scenario.paid:
                bug("автоматика", "кнопка сводки не там, где должна быть", str(callbacks_of(home)))
    finally:
        for task in list(app._tasks):
            task.cancel()
        await db.close()
    report.messages = len(stage.out)
    return report


SCENARIOS = (
    Scenario("владелец — основной бот", OWNER),
    Scenario("владелец — платный бот", OWNER, paid=True),
    Scenario("подписчик — платный бот", SUBSCRIBER, paid=True),
    Scenario("подписчик с истёкшей подпиской", EXPIRED, paid=True, inside=False),
    Scenario("новичок — платный бот", NEWCOMER, paid=True, inside=False),
    Scenario("гость — основной бот", GUEST, inside=False),
)


def self_check() -> list[str]:
    """Проверки сами должны ловить заведомо сломанное — иначе чистый отчёт ничего не значит."""
    cases = (
        ("незакрытый тег", lambda: text_problems("<b>Жирный текст", TEXT_LIMIT)),
        ("чужой закрывающий тег", lambda: text_problems("Текст</b>", TEXT_LIMIT)),
        ("незнакомый тег", lambda: text_problems("<h1>Заголовок</h1>", TEXT_LIMIT)),
        ("голый &", lambda: text_problems("Бюджет & сроки", TEXT_LIMIT)),
        ("длинное сообщение", lambda: text_problems("а" * (TEXT_LIMIT + 1), TEXT_LIMIT)),
        ("не подставленный ID", lambda: text_problems("Ваш код: {chat_id}", TEXT_LIMIT)),
        ("длинная кнопка", lambda: button_problems(SimpleNamespace(text="кнопка", callback_data="x" * 65))),
        ("кнопка без подписи", lambda: button_problems(SimpleNamespace(text="", callback_data="x"))),
    )
    blind = [name for name, check in cases if not check()]
    if blind:
        print(f"  ✘ самопроверка: не ловит — {', '.join(blind)}")
    else:
        print("  ✔ самопроверка: проверки ловят заведомо сломанное")
    return [f"самопроверка: проверки не ловят — {name}" for name in blind]


def run_tests() -> list[str]:
    """ruff и pytest; возвращается список найденных проблем (пустой — всё зелёное)."""
    problems = []
    for name, command in (
        ("ruff", [sys.executable, "-m", "ruff", "check", "flbot", "tests", "probes", "--output-format", "concise"]),  # noqa: E501
        ("pytest", [sys.executable, "-m", "pytest", "-q", "--no-header", "-p", "no:cacheprovider"]),
    ):
        started = time.monotonic()
        try:
            done = subprocess.run(
                command,
                cwd=ROOT,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=900,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            problems.append(f"{name} не запустился: {exc}")
            continue
        lines = (done.stdout + done.stderr).strip().splitlines()
        print(f"  {'✔' if done.returncode == 0 else '✘'} {name} за {time.monotonic() - started:.0f} с"
              f" — {(lines[-1:] or ['(пусто)'])[0]}")
        if done.returncode != 0:
            problems.append(f"{name}: {(lines[-1:] or ['?'])[0]}")
            print("\n".join(lines[-25:]))
    return problems


def main() -> int:
    parser = argparse.ArgumentParser(description="QA-прогон бота")
    parser.add_argument("--fast", action="store_true", help="без тестов: только клик-тур")
    parser.add_argument("--live", action="store_true", help="ещё и живая форма отклика Kwork")
    args = parser.parse_args()
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    print(f"QA flbot — {datetime.now():%d.%m.%Y %H:%M}")
    problems: list[str] = [] if args.fast else run_tests()
    problems += self_check()
    reports: list[Report] = []
    with tempfile.TemporaryDirectory(prefix="flbot-qa-") as folder:
        for scenario in SCENARIOS:
            try:
                report = asyncio.run(tour(scenario, Path(folder)))
            except Exception:  # noqa: BLE001 — не прошедший тур сам по себе баг
                report = Report(scenario)
                report.bugs.append(
                    Bug(scenario.name, "упало", "тур не дошёл до конца", traceback.format_exc(limit=4)[-600:])
                )
            reports.append(report)
            mark = "✔" if not report.bugs else "✘"
            print(
                f"  {mark} {scenario.name}: сообщений {report.messages} · нажато {report.pressed}"
                f" · только маршрут {report.skipped}"
                + (f" · багов {len(report.bugs)}" if report.bugs else "")
            )
    if args.live:
        from probes.check_offer_form import main as check_form

        problems += check_form()
    bugs = [bug.line() for report in reports for bug in report.bugs]
    print()
    if problems or bugs:
        print(f"НАЙДЕНО ПРОБЛЕМ: {len(problems) + len(bugs)}")
        print("\n".join(f"  {n}. {line}" for n, line in enumerate([*problems, *bugs], start=1)))
        return 1
    print("Багов не найдено: все кнопки отвечают." + ("" if args.fast else " Тесты зелёные."))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
