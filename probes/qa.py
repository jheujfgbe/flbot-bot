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
import os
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
from aiogram.types import CallbackQuery, Chat, Document, File, Message, PhotoSize, User  # noqa: E402

from flbot.config import Env, load_config  # noqa: E402
from flbot.core.assistant import NUMBERS_HEAD  # noqa: E402
from flbot.core.filters import FilterEngine, Verdict  # noqa: E402
from flbot.core.persona import Persona, save_persona  # noqa: E402
from flbot.core.pipeline import Pipeline, Processed  # noqa: E402
from flbot.db import Database  # noqa: E402
from flbot.engine.chain import Chain  # noqa: E402
from flbot.engine.proposal import Assessment  # noqa: E402
from flbot.models import Order  # noqa: E402
from flbot.telegram import bot as bot_module  # noqa: E402
from flbot.telegram.access import APPROVED, USERS_KEY, subscription_end  # noqa: E402
from flbot.telegram.bot import BotApp  # noqa: E402
from flbot.telegram.keyboards import (  # noqa: E402
    BTN_ASSISTANT,
    BTN_CHATS,
    BTN_FILTERS,
    BTN_HELP,
    BTN_HOME,
    BTN_INWORK,
    BTN_JOBS,
    BTN_KWORKS,
    BTN_LOGS,
    BTN_MODE,
    BTN_NOTIFY,
    BTN_ORDERS,
    BTN_PERSONA,
    BTN_PERSONA_DONE,
    BTN_SCAN,
    BTN_SESSIONS,
    BTN_SIDE,
    BTN_START,
    BTN_STATUS,
    BTN_SUBSCRIPTION,
    BTN_USERS,
)
from tests.sample_files import tiny_docx  # noqa: E402

OWNER, SUBSCRIBER, EXPIRED, NEWCOMER, GUEST, MEMBER = 1, 5, 6, 7, 8, 9  # MEMBER — пользователь основного бота
TZ_TEXT = "Только первый экран и форма, корзина не нужна"  # чем человек заменяет ТЗ в туре
STORY = "Меня зовут QA. Делаю ботов на python и парсеры сайтов. Хочу от 3000 за заказ, 4 часа в день."
THEME = "бот записи для барбершопа"  # тема, которой человек задаёт кворк текстом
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
# Что модель-заглушка придумывает по анкете из рассказа (QA): кворк и пример работы. Латинских
# названий инструментов, кроме python, в текстах нет — подписчику без стека владельца годится.
KWORK = {
    "type": "Чат-боты",
    "title": "Сделаю бота на python для приёма заявок",
    "description": (
        "Напишу бота, который принимает заявку, проверяет, что все поля заполнены, и присылает "
        "вам уведомление с контактами заказчика. Кнопки и тексты — под вашу задачу, команды — "
        "те, что удобны вашим клиентам.\n\n"
        "В цену входит настройка команд, связь с вашей таблицей или чатом и проверка на телефоне. "
        "Если старый бот есть и его надо поправить — тоже возьмусь."
    ),
    "instruction": (
        "Опишите словами, что бот должен делать: какие кнопки нужны, что человек вводит руками и "
        "куда приходит заявка. Пришлите пример текста, если он уже есть, и скажите, в каком чате "
        "бот должен работать. Если бота для этого ещё нет, помогу его создать — там пара шагов."
    ),
    "volume": "1 бот",
    "price": 1500,  # первые кворки — недорогие и быстрые: заглушка проходит проверку «для старта»
    "days": 1,
    "languages": ["Python"],
    "platforms": ["Telegram"],
    "cover_tag": "Чат-бот",
    "cover_title": "Бот для заявок",
    "cover_subtitle": "Заявка из анкеты — вам в чат",
}
SAMPLE_WORK = {
    "title": "Пример: бот записи для барбершопа",
    "category": "Разработка и IT",
    "section": "Создание сайта",
    "attribute": "Новый сайт",
    "screens": [
        {
            "kind": "bot",
            "heading": "Бот записи",
            "subheading": "Записи за неделю",
            "items": [
                "Клиент: Здравствуйте, хочу записаться",
                "Бот: Выберите мастера: Антон или Игорь",
                "Клиент: К Антону на завтра",
                "Бот: Свободно 18:00 и 19:30. Какое время удобнее?",
                "Клиент: В 19:30",
            ],
            "numbers": [["Записей за неделю", "38"], ["Переносов", "2"], ["Средний чек", "1 200 ₽"]],
        },
        {
            "kind": "dashboard",
            "heading": "Записи по мастерам",
            "numbers": [["Записей", "384"], ["Клиентов", "212"], ["Средний чек", "1 200 ₽"]],
            "table": [["Мастер", "Записей"], ["Антон", "128"], ["Игорь", "116"], ["Марат", "140"]],
        },
    ],
}
# Другие сюжеты того же бота — для «🔄 Другой вариант» и «✨ Сразу 5 кворков»: (название, что делает).
# В анкете тура python, боты и сайты (её рассказывают позже), поэтому все варианты — про ботов,
# но с разными словами: проверка бракует кворк, слишком похожий названием на уже придуманные.
# За тур один человек получает больше десяти разных кворков — сюжетов должно хватить на всех.
KWORK_THEMES = (
    ("Создам бота с напоминаниями о встречах", "напоминает о встрече, уроке или приёме"),
    ("Напишу бота для опросов и голосований", "проводит опросы: задаёт вопросы и считает голоса"),
    ("Соберу бота-тест с вопросами и баллами", "проводит тесты: задаёт вопросы и подводит итог"),
    ("Разработаю бота учёта заказов в таблице", "ведёт учёт заказов: принимает заявку и пишёт в таблицу"),
    ("Настрою бота-викторину с призами", "проводит викторину: считает очки и называет победителя"),
    ("Сделаю бота рассылки сообщений по расписанию", "делает рассылку по расписанию: готовит текст и "
     "отправляет его в нужный час"),
    ("Настрою бота приёма оплат и чеков", "принимает оплату и присылает чек"),
    ("Соберу бота регистрации гостей на мероприятие", "записывает гостей на мероприятие и выдаёт билет"),
    ("Разработаю бота отчётов по продажам за неделю", "собирает продажи за неделю и присылает отчёт"),
    ("Сделаю бота записи на консультацию", "показывает свободные часы и записывает на консультацию"),
    ("Напишу бота ежедневника с задачами", "хранит задачи и напоминает о них в срок"),
    ("Соберу бота анонимных отзывов для команды", "принимает анонимные отзывы и собирает их в список"),
)


def kwork_variant(avoided: list[str]) -> dict:
    """Кворк-заглушка: первый, чьего названия нет в списке «уже есть»; заняты все — снова первый."""
    for title, what in KWORK_THEMES:
        if title not in avoided:
            return {
                **KWORK,
                "title": title,
                "description": (
                    f"Настрою бота на python, который {what}: без ручной работы и потерянных "
                    "записей. Кнопки и тексты — под вашу задачу, команды — те, что удобны вашим "
                    "клиентам.\n\n"
                    "В цену входит настройка команд, связь с вашей таблицей или чатом и проверка на "
                    "телефоне. Если старый бот есть и его надо поправить — тоже возьмусь."
                ),
                "instruction": (
                    "Опишите словами, что бот должен делать: какие кнопки нужны, что человек вводит "
                    "руками и куда приходят данные. Пришлите пример текста, если он уже есть, и "
                    "скажите, в каком чате бот должен работать. Если бота для этого ещё нет, помогу "
                    "его создать — там пара шагов."
                ),
                "cover_title": title.split(":")[0][:30],
            }
    return kwork_variant([])


def other_sample() -> dict:
    data = json.loads(json.dumps(SAMPLE_WORK))
    data["title"] = "Пример: бот напоминаний об оплате"
    first, second = data["screens"]
    first.update(
        heading="Бот напоминаний",
        subheading="Оплаты за неделю",
        items=[
            "Клиент: Добрый день, что у меня по счёту?",
            "Бот: Счёт №214 на 4 800 ₽, срок до пятницы",
            "Клиент: Можно часть сейчас?",
            "Бот: Да. Сколько списываем сегодня?",
            "Клиент: Две тысячи",
            "Бот: Готово: остаток 2 800 ₽, напомню в четверг",
        ],
        numbers=[["Напоминаний", "54"], ["Оплачено", "41"], ["Просрочек", "3"]],
    )
    second.update(
        heading="Оплаты по неделям",
        numbers=[["Счетов", "96"], ["Оплачено", "78"], ["В среднем", "3 400 ₽"]],
        table=[
            ["Неделя", "Выставлено", "Оплачено"],
            ["1", "24", "22"],
            ["2", "25", "19"],
            ["3", "22", "20"],
            ["4", "25", "17"],
        ],
    )
    return data
# Нажимать нельзя: открывают браузер с настоящим входом на биржу или запускают работу по ТЗ.
# «fix:» только открывает панель правок, но дальше тур стал бы писать в неё свои слова.
DANGEROUS = ("send:", "sendgo:", "run:", "fix:", "fixgo:", "ses:login:", "ses:check", "kw:form:", "kw:go:")
DANGEROUS += ("pf:form:", "pf:go:")
# …и всё, что пишет заказчику на Kwork или ходит туда за файлами: ответ в чат, свои слова,
# сдача работы в чат. В туре эти кнопки не появляются — их маршруты проверяются отдельно.
DANGEROUS += ("chat:send:", "chat:go:", "chat:draft:", "chat:own:", "deliver:", "files:")
# …и страница входа с телефона: открывает настоящий браузер на сервере.
DANGEROUS += ("ses:phone:", "ses:ph:")
# …и «▶️ Выполнить» стороннего ТЗ: запускает работу исполнителя.
DANGEROUS += ("sec:side:run",)
# …и «✅ Поставить все на Kwork» с «🏠 Главное»: та же публикация кворков, что и «kw:go:».
DANGEROUS += ("home:publish",)
CHAT_ROUTES = (
    "chat:send:customer",
    "chat:draft:customer",
    "chat:own:customer",
    "chat:go:customer",
    "chat:no:customer",
    "deliver:kwork:1",
    "files:kwork:1",
)
# «📥 Взять с Kwork» тур нажимает: кабинет продавца в туре подменён пустым (см. tour), и кнопка
# должна повернуть на «сделаю кворки сам», а не ходить на биржу.
# «Другой вариант» каждый раз придумывает новое — нажимается по одному разу на кворк и на пример.
GENERATIVE = ("kw:more:", "pf:more:")
TEXT_LIMIT, CAPTION_LIMIT, CALLBACK_LIMIT = 4096, 1024, 64
HTML_TAGS = frozenset(
    "a b blockquote code del em i ins pre s span strike strong tg-emoji tg-spoiler u".split()
)
AUTOMATION_WORDS = (
    "Молния",
    "Авто-отклики",
    "Авто-выполнение",
    "Авто-сдача",
    "Авто-ответы в чате",
    "Авто-кворки",
    "Авто-примеры",
    "🤖 Авто",
)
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
        self.files: dict[str, bytes] = {}  # файлы, которые «человек прислал» боту
        # Адресная часть сессии: боту перед скачиванием файла нужно «локальная ли она» и адрес.
        # Токен в адрес подставляет сам бот — сессия его не запоминает.
        self.api = SimpleNamespace(is_local=False, file_url=lambda token, path: f"https://qa.invalid/{path}")
        self._last = 0

    def mark(self) -> int:
        """Отметка «что уже было»: по ней видно, изменилось ли что-то после нажатия."""
        return len(self.out) * 1000 + self.edits

    def incoming(self, chat_id: int, text: str, bot) -> Message:
        """Сообщение человека боту."""
        self._last += 1
        message = self._make(bot, chat_id, self._last, text)
        return message

    def incoming_file(self, chat_id: int, bot, name: str, data: bytes) -> Message:
        """Документ, который человек прислал боту: сам файл лежит в подставной сессии."""
        self._last += 1
        file_id = f"doc{self._last}"
        self.files[file_id] = data
        return self._make(
            bot,
            chat_id,
            self._last,
            document=Document(
                file_id=file_id, file_unique_id=file_id, file_name=name, file_size=len(data)
            ),
        )

    def incoming_photo(self, chat_id: int, bot, data: bytes) -> Message:
        self._last += 1
        file_id = f"photo{self._last}"
        self.files[file_id] = data
        return self._make(
            bot,
            chat_id,
            self._last,
            photo=[PhotoSize(file_id=file_id, file_unique_id=file_id, width=640, height=480)],
        )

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
            if name == "SendPhoto":  # фото — фиктивное, но сообщение про него знает
                extra["photo"] = [
                    PhotoSize(
                        file_id=f"photo{self._last}", file_unique_id=f"photo{self._last}", width=1920,
                        height=1280,
                    )
                ]
            sent = self._make(bot, chat_id, self._last, getattr(method, "text", None) or "", **extra)
            self.out.append(sent)
            return sent
        if name in {"EditMessageText", "EditMessageCaption", "EditMessageReplyMarkup"}:
            target = self._find(chat_id, method.message_id)
            if target is None:
                raise LookupError(f"бот правит несуществующее сообщение {chat_id}/{method.message_id}")
            if name == "EditMessageText" and target.photo:
                raise Exception("Bad Request: there is no text in the message to edit")  # как Telegram
            change = {"reply_markup": method.reply_markup}
            if name == "EditMessageText":
                change["text"] = method.text
            elif name == "EditMessageCaption":
                change.update(caption=method.caption, text=None)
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
        if name == "GetFile":
            return File(
                file_id=method.file_id,
                file_unique_id=method.file_id,
                file_size=len(self.files.get(method.file_id, b"")),
                file_path=f"qa/{method.file_id}",
            )
        if name == "SendChatAction":
            return True
        raise LookupError(f"QA не знает метод Telegram {name}")

    async def stream_content(self, *, url: str, timeout: int = 30, chunk_size: int = 65536, **_):
        """Скачивание файла из Telegram — частями, как по-настоящему."""
        data = self.files.get(url.rsplit("/", 1)[-1], b"")
        for start in range(0, len(data), chunk_size):
            yield data[start : start + chunk_size]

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
        self.market: list[str] = []  # запросы «придумай кворк / пример» — с темой или без
        self.asked = ""  # последний вопрос к ассистенту — с цифрами человека

    def status(self) -> str:
        return "заглушка QA"

    async def complete(self, system: str, user: str, *, timeout_sec: int = 90) -> str:
        self.calls += 1
        if system.startswith("Ты — личный ассистент на бирже Kwork"):  # оценка рубрик
            # Спокойную рубрику оцениваем выше родной: туру нужна кнопка «кворки сюда».
            rubrics = [
                {"category": category, "fit": 85 if "Юзабилити" in category else 80, "hours": 2,
                 "why": "типичный заказ — отчёт по чек-листу", "idea": "Проверю сайт на ошибки"}
                for category in re.findall(r"^— (.+?): заказов в день", user, re.M)
            ]
            return json.dumps({"rubrics": rubrics}, ensure_ascii=False)
        if system.startswith("Ты — личный ассистент фрилансера"):  # род вопроса, когда его слов мало
            self.asked = user
            return json.dumps({"kind": "numbers" if "оформлено" in user else "other"}, ensure_ascii=False)
        if system.startswith("Ты помогаешь фрилансеру выставить услуги"):  # идеи услуг по анкете
            return json.dumps(
                {"ideas": ["бот записи клиентов для барбершопа", "бот напоминаний об оплате"]},
                ensure_ascii=False,
            )
        if system.startswith(("Ты помогаешь фрилансеру выставить услугу", "Ты помогаешь фрилансеру собрать портфолио")):  # noqa: E501
            self.market.append(user)  # кворк по анкете или пример работы
            if "услугу" in system[:40]:
                # «уже есть» — список названий, которые нельзя повторять; заглушка берёт другой сюжет
                avoided = re.findall(r"^— (.+)$", user, re.M)
                return json.dumps(KWORK if not avoided else kwork_variant(avoided), ensure_ascii=False)
            if "уже есть — придумай заметно друг" in user:
                return json.dumps(other_sample(), ensure_ascii=False)
            return json.dumps(SAMPLE_WORK, ensure_ascii=False)
        if system.startswith("Ты помогаешь фрилансеру"):  # анкета из рассказа
            return json.dumps(
                {
                    "name": "QA",
                    "skills": ["ботов на python", "парсеры сайтов"],
                    "tools": ["python"],
                    "cases": [],
                    "rates": "от 3000 за заказ",
                    "hours": "4 часа в день",
                },
                ensure_ascii=False,
            )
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
    # Заказ Freelancer.com с длинным id-«слагом»: в кнопку он не влезает (предел Telegram — 64 байта),
    # в кнопке стоит укороченный — тур проверяет, что бот разворачивает его до обработчиков.
    slug = "build-a-modern-responsive-website-for-my-small-business-with-online-store-40870345"
    long_id = Order(
        platform="freelancer",
        external_id=slug,
        title="Собрать интернет-магазин на Tilda",
        description="Каталог на 300 товаров, корзина, приём оплаты. Подробности в переписке.",
        url=f"https://www.freelancer.com/projects/php/{slug}",
        budget_min=300,
        budget_max=800,
        currency="USD",
        free_to_reply=True,
    )
    await db.add_orders([long_id])
    await db.conn.execute(
        "UPDATE orders SET fetched_at = ?, seen_at = ? WHERE platform = ? AND external_id = ?",
        (now, now, long_id.platform, long_id.external_id),
    )
    item = Processed(
        long_id,
        Verdict(True, "", "low", (), True),
        Assessment(can_execute=True, fit=8, clarity=8, hours=6, risk="low", days=2, proposal=LETTERS[1]),
    )
    await db.save_decision("freelancer", slug, passed=True, decision=item.to_dict())
    await db.save_proposal("freelancer", slug, LETTERS[1], persona_key=str(actor))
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
    elif scenario.actor == MEMBER:  # доступ открыл владелец, без подписки
        await db.kv_set(USERS_KEY, {str(MEMBER): {"status": APPROVED}})
    elif scenario.actor == EXPIRED:
        expired = subscription_end(time.time() - 40 * 86_400)
        await db.kv_set(USERS_KEY, {str(EXPIRED): {"status": APPROVED, "until": expired}})


async def tour(scenario: Scenario, folder: Path) -> Report:
    report = Report(scenario)
    db = await Database.open(folder / f"{scenario.actor}.db")
    app = build_app(db, scenario)
    stage = install(app)
    actor = scenario.actor
    # Файлы заказов из диалога бот кладёт в <ROOT>/data/tz — в туре это временная папка.
    real_root, bot_module.ROOT = bot_module.ROOT, folder
    # Кабинет продавца на Kwork в туре пуст: «📥 Взять с Kwork» должен сам сделать кворки, а не
    # ходить на биржу.
    real_reader, bot_module.read_seller_kworks = bot_module.read_seller_kworks, (lambda s, c: [])
    try:
        await seed(db, app, scenario, folder)

        def bug(kind: str, what: str, detail: str = "") -> None:
            report.bugs.append(Bug(scenario.name, kind, what, detail))

        # id уже проверенных сообщений; правка сообщения — новый объект. Проверенные держим в
        # списке: подставная сессия при правке заменяет объект, освобождённый id легко достаётся
        # следующему сообщению — и тогда оно осталось бы непроверенным.
        checked: set[int] = set()
        kept: list[Message] = []

        def inspect() -> None:
            """Всё новое в чатах: тексты, кнопки, чужие заказы, автоматика."""
            for message in stage.out:
                if id(message) in checked:
                    continue
                checked.add(id(message))
                kept.append(message)
                shown = message.text or message.caption or ""
                for problem in text_problems(shown, CAPTION_LIMIT if message.caption else TEXT_LIMIT):
                    bug("текст", f"{problem}: «{shown[:90]}»")
                for button in inline_buttons(message):
                    for problem in button_problems(button):
                        bug("кнопка", problem)
                if not scenario.inside and message.chat.id != OWNER:
                    if any(title in shown for title in ORDER_TITLES):
                        bug("чужое", "человеку без доступа показан заказ", shown[:90])
                if scenario.paid and actor == OWNER and any(word in shown for word in AUTOMATION_WORDS):
                    # В платном боте автоматика — у пользователей; владельцу она не положена: его
                    # кабинет на Kwork ведёт основной бот, иначе с одного аккаунта уходило бы вдвое.
                    bug("автоматика", "владельцу платного бота показана автоматика", shown[:90])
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
                 BTN_ASSISTANT, BTN_FILTERS, BTN_NOTIFY, BTN_SUBSCRIPTION, BTN_KWORKS, BTN_MODE,
                 BTN_START, BTN_INWORK, BTN_CHATS, BTN_SIDE,
                 *(OWN_BUTTONS if actor == OWNER else ())}
            )  # fmt: skip
            catchalls = app.dp.message.handlers[-3:]  # on_document, on_media и on_text: они последние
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
        forms: set[str] = set()  # какие кнопки формы на Kwork встретились (их не нажимают)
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
            if data.startswith(("kw:form:", "pf:form:")):
                forms.add(data.split(":")[0])
            click = CallbackQuery.model_construct(
                id=str(len(pressed)),
                from_user=User(id=actor, is_bot=False, first_name="QA", username="qa"),
                chat_instance="qa",
                data=data,
                message=message,
            )
            click._bot = app.bot
            # «Другой вариант» каждый раз добавляет новую карточку с такой же кнопкой — по одному
            # разу на кворк и на пример.
            stem = data.rsplit(":", 1)[0] + ":"
            once = data.startswith(GENERATIVE) and any(
                other.rsplit(":", 1)[0] + ":" == stem for other in pressed - {data}
            )
            if data.startswith(DANGEROUS) or once:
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
            if "~" in data and any("не найден" in alert for alert in stage.alerts[before[1]:]):
                # кнопка с укороченным id заказа: бот должен был развернуть его до обработчика
                bug("кнопка", f"кнопка с длинным id заказа не нашла заказ ({data})")
            if data == "nb:persona":  # «📝 Анкета» у новичка включает рассказ о себе — выходим из него
                await say("стоп")
                inspect()

        # 2a. Кнопки чата с заказчиком, файлов с заказа и сдачи работы в туре не появляются —
        # чтобы не ходить на Kwork настоящим входом, — проверяем только, что они маршрутизируются.
        for data in CHAT_ROUTES:
            probe = CallbackQuery.model_construct(
                id="route",
                from_user=User(id=actor, is_bot=False, first_name="QA", username="qa"),
                chat_instance="qa",
                data=data,
            )
            probe._bot = app.bot
            if scenario.inside and await first_handler(app, "callback_query", probe) is None:
                bug("маршрут", f"кнопка ({data}) не обрабатывается")

        # 2b. Файлы и правка ТЗ: документ без заказа ждёт и присоединяется кнопкой; в режиме
        # правки текст сообщения становится заданием, фото — файлом заказчика.
        def mine() -> list[Message]:
            return [m for m in stage.out if m.chat.id == actor]

        def last_text() -> str:
            return (mine()[-1].text or "") if mine() else ""

        def find(prefix: str) -> tuple[str, Message] | None:
            """Последняя кнопка с таким началом данных и сообщение, на котором она висит."""
            for message in reversed(mine()):
                for data in callbacks_of(message):
                    if data.startswith(prefix):
                        return data, message
            return None

        async def click(prefix: str) -> str:
            """Нажать кнопку (последнюю подходящую) и вернуть текст последнего сообщения."""
            found = find(prefix)
            if found is None:
                return ""
            data, message = found
            before = (stage.mark(), len(stage.alerts))
            click_query = CallbackQuery.model_construct(
                id=f"tz-{len(stage.alerts)}",
                from_user=User(id=actor, is_bot=False, first_name="QA", username="qa"),
                chat_instance="qa",
                data=data,
                message=message,
            )
            click_query._bot = app.bot
            await dispatch(app, "callback_query", click_query)
            inspect()
            if (stage.mark(), len(stage.alerts)) == before:
                bug("молчит", f"кнопка «{data}»: ни ответа, ни сообщения")
            return last_text()

        if scenario.inside:
            # 2a. Анкета из рассказа: одним сообщением о себе — черновик, и он не сохраняется сам.
            await dispatch(app, "message", stage.incoming(actor, "стоп", app.bot))  # закрыть вопросы анкеты
            inspect()
            mark = stage.mark()
            await dispatch(app, "message", stage.incoming(actor, BTN_PERSONA, app.bot))
            inspect()
            shown = last_text()
            if stage.mark() == mark or "своими словами" not in shown or find("pers:ask") is None:
                bug("анкета", "«📝 Анкета» не предложила рассказать о себе своими словами", shown[:160])
            mark = stage.mark()
            await dispatch(app, "message", stage.incoming(actor, STORY, app.bot))
            inspect()
            shown = last_text()
            saved = [m.text or "" for m in stage.out if "Анкета сохранена" in (m.text or "")]
            if stage.mark() == mark or "Вот что получилось из рассказа" not in shown or "QA" not in shown:
                bug("анкета", "рассказ о себе не превратился в черновик анкеты", shown[:160])
            if saved:
                bug("анкета", "анкета сохранилась без подтверждения человека")
            if " Flutter" in shown:
                bug("анкета", "в анкету попало то, чего не было в рассказе", shown[:160])
            if find("pers:save") is None:
                bug("анкета", "у черновика анкеты нет кнопки «✅ Всё верно, сохранить»")
            elif "Анкета сохранена" not in await click("pers:save"):
                bug("анкета", "«✅ Всё верно, сохранить» не сохранила анкету", last_text()[:160])

        if scenario.inside:
            mark = stage.mark()
            document = stage.incoming_file(actor, app.bot, "ТЗ заказчика.docx", tiny_docx("Сделать то-то"))
            await dispatch(app, "message", document)
            inspect()
            if stage.mark() == mark or "убрал в ожидание" not in last_text():
                bug("файлы", "документ без заказа не принят в ожидание", last_text()[:120])
            if find("att") is None:
                bug("файлы", "у ждущего файла нет кнопки «📎 К заказу», хотя заказ уже открывали")
            elif "Добавил:" not in await click("att"):
                bug("файлы", "файл не присоединился к заказу кнопкой", last_text()[:120])
            if find("tz:") is None:
                bug("файлы", "на карточках заказа нет кнопки «✏️ ТЗ и файлы»")
            else:
                panel = await click("tz:")
                if "ТЗ и файлы" not in panel:
                    bug("файлы", "кнопка «✏️ ТЗ и файлы» не открыла панель правки", panel[:120])
                mark = stage.mark()
                await dispatch(app, "message", stage.incoming(actor, TZ_TEXT, app.bot))
                inspect()
                shown = last_text()
                if stage.mark() == mark or f"твой, {len(TZ_TEXT)} знаков" not in shown:
                    bug("файлы", "текст в режиме правки не стал заданием заказа", shown[:120])
                mark = stage.mark()
                await dispatch(app, "message", stage.incoming_photo(actor, app.bot, b"\xff\xd8jpeg"))
                inspect()
                shown = last_text()
                if "Добавил: фото.jpg" not in shown or "не прочтёт" not in shown:
                    bug("файлы", "фото в режиме правки не стало файлом заказчика", shown[:120])
                card = await click("tzdone:")
                labels = [button.text for button in inline_buttons(mine()[-1])]
                if TZ_TEXT not in card or "✏️ ТЗ и файлы ✓" not in labels:
                    bug("файлы", "после «✅ Готово» карточка не показывает поправленное ТЗ", card[:160])
                card = await click("tzreset:")
                if "Вернул" not in card or TZ_TEXT in card:
                    bug("файлы", "«↩️ Вернуть исходное ТЗ» не вернуло задание с биржи", card[:160])

        if scenario.inside:
            # 2c. Кворки и примеры работ: придуманы по анкете ещё в шаге 2, там же покручены цена
            # и срок и выпрошен другой вариант; форма на Kwork — только кнопкой человека, в туре её
            # не нажимают. Здесь — что карточки были настоящими, тема текстом и карточка из панели.
            model = app.pipeline.chain.engines[0]
            said = "\n".join(report.said)

            def captions() -> list[str]:
                return [m.caption or "" for m in mine() if m.photo]

            if {"kw", "pf"} - forms:
                bug("кворки", "нет кнопки «Заполнить форму» у кворка или у примера", str(sorted(forms)))
            for piece in (
                "🛒 <b>Кворк</b>",
                "🖼 <b>Пример работы</b>",
                "📝 <b>Описание</b>",
                "📋 <b>Что нужно от заказчика</b>",
                "🎬 <b>Кадры примера</b>",
            ):
                if piece not in said:
                    bug("кворки", "после «Придумать» нет кусочка карточки", piece)
            if "Заказчику 1 500 ₽" not in said or "Заказчику 2 000 ₽" not in said:
                bug("кворки", "кнопка цены не сменила цену на карточке кворка")
            if "срок: 2 дня" not in said:
                bug("кворки", "кнопка срока не сменила срок на карточке кворка")
            weak = next((text for text in report.said if "⚠️ Модель не исправила" in text), "")
            if weak:
                bug("кворки", "придуманное не прошло проверку по анкете", weak[-200:])
            if len(captions()) < 6:  # две обложки кворка + по два кадра у двух примеров
                bug("кворки", "мало картинок: обложка кворка и кадры примера", str(len(captions())))
            if find("kw:hint") is None:
                bug("кворки", "нет кнопки «💡 Кворк на свою тему»")
            else:
                asked = await click("kw:hint")
                if "Напиши одним сообщением" not in asked:
                    bug("кворки", "«💡 Кворк на свою тему» не попросил написать тему", asked[:120])
                mark, calls = stage.mark(), model.calls
                await dispatch(app, "message", stage.incoming(actor, THEME, app.bot))
                inspect()
                if stage.mark() == mark or not captions() or "🛒 <b>Кворк</b>" not in captions()[-1]:
                    bug("кворки", "тема текстом не превратилась в карточку кворка", last_text()[:120])
                if model.calls == calls or f"({THEME})" not in (model.market[-1] if model.market else ""):
                    bug("кворки", "тема текстом не дошла до модели")
            mark = stage.mark()
            await dispatch(app, "message", stage.incoming(actor, BTN_KWORKS, app.bot))
            inspect()
            panel = last_text()
            if stage.mark() == mark or "Кворков ждут решения: 1" not in panel or find("kw:show:") is None:
                bug("кворки", "панель «🛒 Кворки» не показывает кворк на заданную тему", panel[:200])
            elif "📝 <b>Описание</b>" not in await click("kw:show:"):
                bug("кворки", "кнопка кворка на панели не показала карточку", last_text()[:120])

        if scenario.inside:
            # 2d. Автоматика личная и по умолчанию выключена — в обеих копиях бота: переключатель
            # гаснет и включается кнопкой, и о включении человек читает, что именно бот будет
            # делать. Владельцу платного бота она не положена: его кабинет на Kwork ведёт основной
            # бот, иначе с одного аккаунта уходило бы по отклику и по работе от каждого.
            await dispatch(app, "message", stage.incoming(actor, BTN_MODE, app.bot))
            inspect()
            allowed = not (scenario.paid and actor == OWNER)
            panel = next((m for m in reversed(mine()) if (m.text or "").startswith("🎛")), None)
            keys = callbacks_of(panel) if panel else []
            if ("mode:auto" in keys) != allowed or ("cfg:auto_jobs" in keys) != allowed:
                bug("автоматика", "панель режима не такая, как в этой копии бота", str(keys))
            found = find("cfg:auto_jobs") if allowed else None
            switch = CallbackQuery.model_construct(
                id="switch",
                from_user=User(id=actor, is_bot=False, first_name="QA", username="qa"),
                chat_instance="qa",
                data="cfg:auto_jobs",
                message=found[1] if found else None,  # без кнопки — как из старого сообщения
            )
            switch._bot = app.bot
            alerts: list[str] = []
            for _ in range(3):  # после шага 2 переключатель включён: выключить, включить, выключить
                before = len(stage.alerts)
                await dispatch(app, "callback_query", switch)
                inspect()
                alerts.append(stage.alerts[-1] if len(stage.alerts) > before else "")
            auto = await app.person_auto(actor)
            if allowed:
                if "Авто-выполнение ТЗ включено" not in "\n".join(alerts) or (
                    "Авто-выполнение ТЗ: выключено" not in "\n".join(alerts)
                ):
                    bug("автоматика", "переключатель не сказал, что включил и что выключил", str(alerts))
                if auto.auto_jobs:
                    bug("автоматика", "переключатель остался включён, хотя тур его погасил")
            elif "автоматика — у подписчиков" not in "\n".join(alerts) or auto.auto_jobs:
                bug("автоматика", "владелец платного бота смог включить автоматику", str(alerts))

        if scenario.inside:
            # 2e. Личный ассистент: совет по цифрам этого человека — с кнопкой, которая его закрывает;
            # разбор ниш по заказам, что бот сам прочитал за неделю; пять кворков в спокойную рубрику,
            # где бот справится (на биржу и они уходят после кнопки человека); разговор текстом —
            # ответ по его же цифрам. Владельцу платного бота автоматика не предлагается — это ловит
            # общий смотр «автоматика» выше.
            calm = "Юзабилити, тесты и помощь"
            await db.add_orders(
                [
                    Order(
                        platform="kwork",
                        external_id=f"calm-{number}",
                        title=f"Проверить сайт №{number} на ошибки",
                        description="Нужен отчёт: что сломано и где. Подробности вышлю в переписке.",
                        url=f"https://kwork.ru/projects/9{number}",
                        budget_min=2000,
                        budget_max=3000,
                        currency="RUB",
                        category=calm,
                        free_to_reply=True,
                        raw={"offers": 3},
                    )
                    for number in range(1, 9)
                ]
            )
            model = app.pipeline.chain.engines[0]
            mark = stage.mark()
            await dispatch(app, "message", stage.incoming(actor, BTN_ASSISTANT, app.bot))
            inspect()
            shown = last_text()
            if stage.mark() == mark or "🧭 <b>Ассистент</b>" not in shown or "👉 <b>" not in shown:
                bug("ассистент", "«🧭 Ассистент» не показал цифры и главный совет", shown[:160])
            screen = await click("ast:niches:fresh")
            niche = [data for data in callbacks_of(mine()[-1]) if data.startswith("ast:niche:")]
            if "🔍 <b>Ниша под нас</b>" not in screen or calm not in screen or not niche:
                bug("ассистент", "разбор ниш не показал спокойную рубрику с кнопкой кворков", screen[:200])
            else:
                prompts = len(model.market)
                await click(niche[0])
                drafts = await app.market_items(bot_module.KW, actor)
                made = [item for item in drafts.values() if item["draft"].get("category") == calm]
                if len(made) != 5:
                    bug("ассистент", "кворки для рубрики не сделались или сделались не там", str(len(made)))
                if not any(f"рубрику «{calm}»" in prompt for prompt in model.market[prompts:]):
                    bug("ассистент", "рубрика не дошла до модели, которая придумывала кворки")
                if not any(f"Рубрика: {calm}" in (m.caption or "") for m in mine() if m.photo):
                    bug("ассистент", "на карточке кворка не видно, в какую рубрику он встанет")
                if "5 кворков ждут решения" not in "\n".join(report.said[-6:]):
                    bug("ассистент", "партия кворков для рубрики не доложила, что готова")
            asked = await click("ast:chat")
            if "Задай вопрос" not in asked:
                bug("ассистент", "«💬 Спросить» не пригласил задать вопрос", asked[:120])
            model.asked = ""
            mark = stage.mark()
            await dispatch(app, "message", stage.incoming(actor, "почему меня не берут?", app.bot))
            inspect()
            shown = last_text()
            advice = await app.assistant_step(actor)
            # Спрашивал, что делать, — посчитанный совет и ничьи слова больше: живьём модель в свободном
            # ответе советовала другой шаг и звала к кнопкам, которых в боте нет.
            if stage.mark() == mark or not shown.startswith(f"{advice.title}. "):
                bug("ассистент", "на вопрос «что делать» не пришёл посчитанный совет", shown[:160])
            if model.asked:
                bug("ассистент", "ясный по словам вопрос ушли к модели", model.asked[:120])
            mark = stage.mark()
            await dispatch(app, "message", stage.incoming(actor, "заказов оформлено много?", app.bot))
            inspect()
            shown = last_text()
            if (
                stage.mark() == mark
                or not shown.startswith(f"{NUMBERS_HEAD}\n")
                or "оформлено заказов" not in shown
            ):
                bug("ассистент", "вопрос о числах не получил в ответ цифры этого человека", shown[:160])
            if "заказов оформлено много?" not in model.asked or "Откликов отправлено" in model.asked:
                bug("ассистент", "род вопроса модель узнаёт по одним словам — без цифр человека")
            mark = stage.mark()
            await dispatch(app, "message", stage.incoming(actor, "а какая у тебя модель?", app.bot))
            inspect()
            shown = last_text()
            if stage.mark() == mark or "На это у меня ответа нет" not in shown:
                bug("ассистент", "вне цифр ассистент не сказал честное «не знаю»", shown[:160])
            await dispatch(app, "message", stage.incoming(actor, "стоп", app.bot))
            inspect()
            if "Разговор закончен" not in last_text():
                bug("ассистент", "«стоп» не закончил разговор с ассистентом", last_text()[:120])

        # 3. Что должно быть именно так. Смотрим на всё, что человек видел: первое сообщение
        # бот мог потом убрать — например, цену подписки после «Я оплатил».
        joined = "\n".join(report.said)
        if not scenario.inside and scenario.paid and "9 000 ₽" not in joined:
            bug("доступ", "человеку без доступа не показана цена подписки")
        if scenario.inside and (
            "сделаю их сам" not in joined or "Готово: 5 кворков ждут решения" not in joined
        ):
            bug("кворки", "кворков на Kwork нет — а бот их сам не сделал")
        if scenario.actor == EXPIRED and "Подписка закончилась" not in joined:
            bug("доступ", "у подписчика с истёкшим сроком нет сообщения об этом")
        if not scenario.inside and not scenario.paid and "личный бот" not in joined:
            bug("доступ", "гость основного бота не узнал, как запросить доступ")
        if scenario.inside:
            # Режим у каждого свой. Автоматика — у всех, кроме владельца платного бота; сводка
            # приходит вечером сама и в обеих копиях доступна владельцу за кнопкой.
            allowed = not (scenario.paid and actor == OWNER)
            panel = next((m for m in stage.out if (m.text or "").startswith("🎛")), None)
            keys = callbacks_of(panel)
            if ("mode:auto" in keys) != allowed:
                bug("режим", "панель режима не такая, как в этой копии бота", str(keys))
            if allowed and "cfg:lightning" not in keys:
                bug("режим", "нет переключателей автоматики", str(keys))
            if actor != OWNER and app.config.mode != "manual":
                bug("чужое", "пользователь сменил режим всего бота", app.config.mode)
            home = next((m for m in stage.out if (m.text or "").startswith("🏠")), None)
            if ("home:summary" in callbacks_of(home)) != (actor == OWNER):
                bug("сводка", "кнопка сводки не там, где должна быть", str(callbacks_of(home)))
    finally:
        bot_module.ROOT = real_root
        bot_module.read_seller_kworks = real_reader
        for task in list(app._tasks):
            task.cancel()
        await db.close()
    report.messages = len(stage.out)
    return report


SCENARIOS = (
    Scenario("владелец — основной бот", OWNER),
    Scenario("владелец — платный бот", OWNER, paid=True),
    Scenario("пользователь — основной бот", MEMBER),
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
    """ruff и pytest; возвращается список найденных проблем (пустой — всё зелёное).

    Тур в наборе тестов пропускается (FLBOT_QA): сразу после этой стадии `probes.qa` гоняет
    его сам по всем ролям — второго прогона в тех же минутах не нужно.
    """
    problems = []
    environment = {**os.environ, "FLBOT_QA": "1"}
    for name, command, limit in (
        (
            "ruff",
            [sys.executable, "-m", "ruff", "check", "flbot", "tests", "probes", "--output-format", "concise"],  # noqa: E501
            120,
        ),
        ("pytest", [sys.executable, "-m", "pytest", "-q", "--no-header", "-p", "no:cacheprovider"], 1500),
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
                env=environment,
                timeout=limit,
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


def run_tours(folder: Path) -> list[Report]:
    """Клик-тур по всем сценариям, каждый — в своём событийном цикле и со своей папкой (иначе два
    сценария владельца делят одну базу: второй наследует черновики первого)."""
    reports: list[Report] = []
    for number, scenario in enumerate(SCENARIOS, start=1):
        own = folder / str(number)
        own.mkdir()
        try:
            report = asyncio.run(tour(scenario, own))
        except Exception:  # noqa: BLE001 — не прошедший тур сам по себе баг
            report = Report(scenario)
            report.bugs.append(
                Bug(scenario.name, "упало", "тур не дошёл до конца", traceback.format_exc(limit=4)[-600:])
            )
        reports.append(report)
    return reports


def main() -> int:
    parser = argparse.ArgumentParser(description="QA-прогон бота")
    parser.add_argument("--fast", action="store_true", help="без тестов: только клик-тур")
    parser.add_argument("--live", action="store_true", help="ещё и живая форма отклика Kwork")
    args = parser.parse_args()
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    print(f"QA flbot — {datetime.now():%d.%m.%Y %H:%M}")
    problems: list[str] = [] if args.fast else run_tests()
    problems += self_check()
    with tempfile.TemporaryDirectory(prefix="flbot-qa-") as folder:
        reports = run_tours(Path(folder))
    for report in reports:
        scenario = report.scenario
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
