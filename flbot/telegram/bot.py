"""Telegram-бот: панель управления, дайджест со страницами, доступы, авто-режим, работы."""

from __future__ import annotations

import asyncio
import heapq
import html
import json
import logging
import os
import random
import re
import shutil
import time
import uuid
import zipfile
from collections import deque
from dataclasses import dataclass
from dataclasses import field as list_field  # имя field занято переменными циклов
from datetime import UTC, date, datetime, timedelta, timezone
from pathlib import Path

from aiogram import Bot, Dispatcher, F
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramBadRequest, TelegramConflictError
from aiogram.filters import Command
from aiogram.types import (
    BufferedInputFile,
    CallbackQuery,
    ErrorEvent,
    FSInputFile,
    InlineKeyboardMarkup,
    Message,
    ReplyKeyboardMarkup,
)

from flbot import updates
from flbot.config import ROOT, AutoConfig, BotConfig, Env
from flbot.core import newbie, seller_profile
from flbot.core.assistant import (
    DAYS as NICHE_DAYS,
)
from flbot.core.assistant import (
    MIN_ORDERS,
    Facts,
    Niche,
    Step,
    answer_question,
    better_niche,
    facts_text,
    next_step,
    niche_line,
    niche_table,
    ranked,
    rate_niches,
)
from flbot.core.assistant import Verdict as NicheVerdict
from flbot.core.filters import FilterEngine, FilterRules, Verdict
from flbot.core.handover import HandoverFacts, handover_text
from flbot.core.persona import (
    QUESTIONS,
    Persona,
    adopt_legacy_persona,
    load_persona,
    save_persona,
    working,
    working_persona,
)
from flbot.core.persona_story import STORY_MIN, persona_from_story, story_missing
from flbot.core.pipeline import (
    OVERLOAD_NOTE,
    PLATFORM_TITLES,
    Pipeline,
    Processed,
    digest_page,
    order_card,
    rank,
    split_pages,
)
from flbot.core.stats import Stats
from flbot.core.tz import (
    EDIT_TTL_SEC,
    FILE_MAX_BYTES,
    TEXT_MAX,
    TzEdit,
    TzFull,
    TzStore,
    plural_files,
    safe_name,
)
from flbot.db import Database, order_from_row
from flbot.engine.base import EngineBusy, EngineError, humanize
from flbot.engine.chain import patience
from flbot.engine.proposal import (
    Assessment,
    assess_and_propose,
    price_problems,
    suggest_days,
    with_price,
)
from flbot.executor.documents import unreadable_kind
from flbot.executor.runner import JobRunner, brief_file
from flbot.market import art, covers
from flbot.market.drafts import (
    CATEGORY_NAME,
    DAYS_ASKED,
    FIELD_ASK,
    FIELD_LABELS,
    PRICE_MAX_ASKED,
    PRICES,
    TOOLS,
    KworkDraft,
    clean_field,
    draft_kwork,
    field_problems,
    kwork_ideas,
    kwork_twin,
    option_line,
    package_parts,
)
from flbot.market.portfolio import prepare_sample, save_sample
from flbot.market.publisher import (
    learn_kwork_success,
    prepare_kwork,
    publish_kwork,
    restore_kwork_success,
)
from flbot.market.samples import SampleWork, draft_sample
from flbot.market.seller import EXISTING_KV, as_story, read_seller_kworks, title_key
from flbot.models import PRICE_LEVELS, Order
from flbot.platforms import session_store
from flbot.platforms.browser import (
    AUTH_LOST,
    LOGIN_ON_MAC,
    LOGIN_ON_PC,
    MAC_COMMAND,
    ON_WINDOWS,
    PLATFORMS,
    SCREENSHOTS,
    SEND_NOTE,
    Connects,
    SendResult,
    SessionError,
    Sessions,
    learn_success,
    logged_in,
    login_platform,
    order_platform,
    prepare_offer,
    restore_success,
    submit_offer,
)
from flbot.platforms.kwork_cabinet import ORDERED, VIEWED, read_connects
from flbot.platforms.phone_login import (
    SCROLL_STEP,
    Control,
    PhoneLogin,
    Screen,
    in_auth_flow,
    on_login_page,
)
from flbot.telegram.access import (
    APPROVED,
    BLOCKED,
    MONTHS,
    OWNER_KEY,
    PENDING,
    RENEW,
    USERS_KEY,
    AccessGuard,
    access_info,
    approved_ids,
    days_left,
    decide_access,
    due_subscriptions,
    plural_days,
    request_access,
    subscribed,
    until_short,
    until_text,
)
from flbot.telegram.cabinet import CabinetMixin
from flbot.telegram.keyboards import (
    BTN_ASSISTANT,
    BTN_CANCEL,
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
    BTN_PAUSE,
    BTN_PERSONA,
    BTN_PERSONA_DONE,
    BTN_RESUME,
    BTN_SCAN,
    BTN_SESSIONS,
    BTN_SIDE,
    BTN_START,
    BTN_STATUS,
    BTN_SUBSCRIPTION,
    BTN_USERS,
    FILTER_EDIT_KEYS,
    NOTIFY_MODES,
    PAGE_SIZE,
    PRICE_TITLES,
    SHORT_MARK,
    access_decision_keyboard,
    access_panel_keyboard,
    assistant_chat_keyboard,
    assistant_keyboard,
    attach_keyboard,
    card_keyboard,
    case_keyboard,
    confirm_kwork_keyboard,
    confirm_sample_keyboard,
    confirm_send_keyboard,
    digest_keyboard,
    filters_keyboard,
    guide_keyboard,
    handover_keyboard,
    home_keyboard,
    job_keyboard,
    kwork_keyboard,
    login_ways_keyboard,
    logs_keyboard,
    main_menu,
    market_keyboard,
    mode_keyboard,
    money,
    niches_keyboard,
    notify_keyboard,
    order_key,
    others_keyboard,
    persona_keyboard,
    phone_keyboard,
    placed_answer_keyboard,
    profile_draft_keyboard,
    request_access_keyboard,
    rework_keyboard,
    sample_keyboard,
    seller_safety_keyboard,
    sent_answer_keyboard,
    sessions_keyboard,
    start_keyboard,
    story_keyboard,
    tz_keyboard,
)
from flbot.telegram.logtail import TAIL_LINES, TailHandler
from flbot.telegram.sections import SIDE, SIDE_FOOTER, SIDE_HANDOVER, SectionsMixin

log = logging.getLogger(__name__)
_sleep = asyncio.sleep  # паузы очереди работ; тесты подменяют

MODE_KV = "mode"  # сохранённый режим
AUTO_KV = "auto_config"  # сохранённые переключатели автоматики
SESSIONS_KV = "sessions"  # статусы входа на биржи
FILTERS_KV = "filters"  # настройки фильтров, изменённые в боте
USER_MODE_KV = "user_mode"  # персональный режим уведомлений
REPLIED_KV = "replied"  # заказы, на которые этот пользователь уже отправил отклик
JOBWAIT_KV = "jobwait"  # работы, ждущие перегруженную модель: для кого работать и сколько раз ждали
HELD_KV = "held_overload"  # заказы, которые из-за перегрузки модели ждут следующего круга (один раз)
USER_DRAFTS_KV = "user_drafts"  # чат → сколько черновиков скан написал ему за сегодня
NOTIFY_TITLES = {"all": "все заказы", "best": "только лучшие", "muted": "пауза"}
MUTED_AT_KV = "muted_at"  # чат → когда человек поставил уведомления на паузу
PAUSE_REMIND_KV = "pause_remind"  # чат → когда последний раз напоминали, что уведомления на паузе
PAUSE_REMIND_SEC = 24 * 3600  # на паузе — одно напоминание в сутки, с кнопкой возврата
# 25 декабря 2026 владелец написал «не доходят сообщения»: уведомления у него стояли на «🔕 Пауза»
# с шести утра, а бот об этом молчал — на нажатие был один короткий ответ, и тот исчезает.
PAUSE_ON = (
    "🔕 <b>Уведомления на паузе</b> — новые заказы сюда не приходят. Открытые — по кнопке "
    "«📚 Заказы»; в дайджест они вернутся, как снимешь паузу.\n"
    "Раз в сутки напомню одной строкой, что пауза включена. Снять — кнопкой ниже."
)
PAUSE_REMINDER = (
    "🔕 <b>Уведомления на паузе</b> — прошло отбор {count}, и ты их не видел. Открытые — по кнопке "
    "«📚 Заказы». Вернуть уведомления — кнопкой ниже."
)
LOG_FILE = ROOT / "workspace" / "bot.log"  # сюда пишет shell при запуске бота
LOG_LINES = 60  # строк журнала в сообщении Telegram
LOG_MAX_CHARS = 3500  # журнал режется по знакам, чтобы влезть в сообщение
SEND_PLATFORMS = {"kwork"}  # биржи, через которые бот умеет отправлять отклик
SETUP_FILE = ROOT / "SETUP-PC.bat"  # установщик программы входа для компьютеров пользователей
MAC_SETUP_FILE = ROOT / "SETUP-MAC.command"  # тот же установщик для Mac
HANDOUT_CAPTION = (
    "💻 <b>Установщик для входа с компьютера</b>\n\n"
    "1. Сохрани файл. Если ты с телефона — перешли его себе на компьютер (например, в "
    "«Избранное») и открой там.\n"
    "2. Запусти двойным кликом. Он сам скачает и поставит нужное (5–10 минут); если нет "
    "Python — поставит его с python.org.\n"
    "3. Когда всё готово, откроется окно браузера — войди на биржу как обычно.\n"
    "4. Откроется папка с файлом <code>.flbot</code> — перетащи его сюда, в чат.\n\n"
    "Windows может спросить «Запустить это приложение?» — подтверди: файл из репозитория "
    "бота. Пароль от биржи знает только биржа, бот его не видит.\n\n"
    "Это для Windows. Для Mac в «🌐 Биржи» есть своя кнопка — «💻 Установить — Mac»."
)
# Строка для Терминала — тем же текстом, что присылает бот: в HTML нужны свои «&» и «>».
MAC_HANDOUT_CAPTION = (
    "💻 <b>Установщик для входа с компьютера — macOS</b>\n\n"
    "1. Сохрани файл — он ляжет в «Загрузки». Если ты с телефона — перешли файл себе на Mac.\n"
    "2. Открой «Терминал» (⌘ и пробел → набери «Терминал» → Enter). Скопируй строку, вставь "
    "в Терминал (⌘V) и нажми Enter. Если Mac спросит про доступ к «Загрузкам» — разреши:\n\n"
    f"<code>{html.escape(MAC_COMMAND, quote=False)}</code>\n\n"
    "3. Он сам поставит нужное (5–10 минут; если нет Python — откроет установщик с python.org, "
    "после него запусти строку ещё раз) и откроет окно браузера — войди на биржу как обычно.\n"
    "4. Finder покажет файл <code>.flbot</code> — перетащи его сюда, в чат.\n\n"
    "Почему через Терминал: Mac не запускает двойным кликом файлы, скачанные из интернета. "
    "Пароль от биржи знает только биржа, бот его не видит."
)
MAX_DELIVERY_FAILS = 3  # неудач подряд, после которых заказы чату помечают отправленными
CLOSED_ANSWER = "Заказ уже закрыт на бирже — откликываться поздно"
SCAN_RUNNING = "🔍 Круг уже идёт: новое приедет само, ждать не нужно."
SCAN_PAUSED_RUNNING = "🔍 Круг уже идёт."
SCAN_NOTHING = "🔍 Готово: новых подходящих заказов нет."
FRESH_SEC = 600  # быстрый обход берёт только заказы, появившиеся не раньше этого срока
MSK = timezone(timedelta(hours=3))  # время сводок — московское
ONESHOT_KV = "oneshot"  # чат → отправка отклика одним касанием, без снимка и подтверждения
SEND_OK_KV = "send_ok"  # чат → настоящая отправка с этого аккаунта уже подтверждена
SEND_PROOF_KV = "send_proof"  # надпись, которой Kwork подтверждает отправку (бот учится на первой)
MAX_AUTO_FAILS = 3  # неудачных автоотправок подряд, после которых авто-отправка выключается сама
AUTO_GAP = 75  # секунд минимум между автоотправками: не очередью, а как человек
AUTO_JITTER = 45  # случайная добавка к паузе
AUTO_FRESH_SEC = 20 * 60  # «только что»: заказ замечен между двумя чтениями биржи не дальше этого
# Как человек, а не очередь (просьба владельца 2026-12-14: «умная задержка, чтобы не поймать бан»).
# По чему именно биржа отличает программу от живого исполнителя, ей виднее; но отклик через
# двадцать секунд после появления заказа, строго подряд и в четыре утра — так выглядит очередь,
# а не человек. Поэтому:
NIGHT = (23, 7)  # московские часы, когда живой человек чаще спит, чем откликается
NIGHT_SLOW = 3  # ночью выдержка перед откликом длиннее
AUTO_HOURLY = 4  # авто-откликов в час на человека и биржу: суточный лимит не уходит за один час
AUTO_NIGHT_HOURLY = 1  # ночью — один в час
# Отбор под коннекты (просьба владельца 2026-12-21: «оптимальный подбор заказов, чтобы отклики
# брали»). Аудит 29 откликов декабря: бот отвечал через 3 минуты после публикации, но заказы были
# из тех, где к вечеру по 76 откликов; открыли 10 писем, заказали ни одного. Без отзывов
# заказчик достаётся на свежих и немноголюдных заказах, а коннект — не на любой заказ.
# 23.12 владелец спросил, почему не отправляются отклики: при норме «1 в день» из 8–9 годных
# заказов дня уходил один, а единственный заказ утра 23.12 отсекла ставка найма 48% при пороге 50.
CONNECTS_PACES = (1, 2, 3)  # темп, который человек выбирает кнопкой: столько коннектов в день тратит бот
CONNECTS_CARRY = 1  # …а за один день — не больше темпа плюс столько (не потраченное не сгорает)
SCARCE_PER_DAY = 2  # темп не выше — авто-отклик берёт только безупречные заказы
SCARCE_MIN_FIT = 8  # …соответствие анкете не ниже
SCARCE_MAX_OFFERS = 5  # …у заказа ещё столько откликов или меньше
SCARCE_MIN_HIRED = 30  # …заказчик с опытом нанимает минимум в трети случаев; новичок биржи — не помеха
FAST_OFFERS = 5  # у заказа не больше откликов — авто-отклик не тянет, а уходит быстро, как «Молния»
# 25 декабря 2026 владелец заметил: «он берёт минимальную цену». До этого в отклике всегда шла
# нижняя граница бюджета, а минимум читается как демпинг. Уровень у каждого свой: кнопка в «🎛 Режим».
PRICE_LEVEL_NOTES = {
    "min": "нижняя граница — так отклик стоил до 25 декабря",
    "mid": "середина диапазона круглым числом — не минимум, который читается как демпинг, и не верх",
    "top": "верхняя граница — сумма, до которой заказчик готов платить",
}
# Неудача авто-отправки чаще всего временная — биржа не открылась с сервера с первого раза. 10 декабря
# 2026 года две такие подряд выключили авто-отклики владельца на три дня: он о выключении не
# вспомнил, а заказы шли (119 показов за день, ни одного отклика). Поэтому после неудачи
# авто-отправка этого человека на этой бирже ждёт — первой паузы хватает временному сбою, вторая
# даёт бирже отойти, и только третья подряд выключает: молотить вслепую нельзя.
PAUSES = ((30, 60), (180, 360))  # минуты паузы после первой и второй неудачи подряд
AUTO_STOPPED_KV = "auto_stopped"  # чат → бот сам выключил авто-отклики: напоминать, пока не включит
OWNER_REPLIES_KV = "owner_replies_on"  # бот уже один раз включил владельцу авто-отклики по его просьбе
OWNER_FULL_AUTO_KV = "owner_full_auto_on"  # …и один раз — полную автоматизацию: режим «Авто» и «Авто-сдачу»
OWNER_EVERYTHING_KV = "owner_everything_on"  # …и один раз — всё остальное: чат, кворки, примеры, уведомления
AUTOPUB_KV = "autopub"  # вид:чат → {at, tries, last}: когда повторить авто-постановку и о чём уже сказали
# чат → {kind, id, after, asked, reminded}: публикацию биржа не подтвердила, ждём ответа человека.
# Запись переживает перезапуск: 27.12.2026 каждый новый прогон про это забывал, снова открывал
# форму (в кабинете владельца прибавлялся черновик) и снова задавал тот же вопрос.
UNCONFIRMED_KV = "market_unconfirmed"
REPLY_UNCONFIRMED_KV = "reply_unconfirmed"
UNCLEAR_KV = "market_unclear"  # вид:чат → {id: когда}: биржа не подтвердила публикацию непонятно чем.
# Авто-очередь такой кворк (пример) пропускает, пока человек не ответит или не пройдут сутки, —
# остальные идут дальше: 27.12.2026 один непонятный кворк держал всю очередь владельца часами.
UNCONFIRMED_REMIND_SEC = 6 * 3600  # без ответа «получилось?» — напомнить через столько
UNCONFIRMED_AGAIN_SEC = 12 * 3600  # …и не чаще раза во столько
UNCONFIRMED_EXPIRE_SEC = 24 * 3600  # без ответа столько — «не получилось»: очередь пробует снова
# Подписи биржи, причину которых эта версия уже поправила: такой вопрос бот снимает сам, не дожидаясь
# человека. 27.12.2026 — «1 Telegram-бот» в поле объёма (правило 35% русских букв, см. drafts) и
# пакеты, которые рубрике не положены (publisher ставит таким кворк вторым заходом одним пакетом).
FIXED_CAPTIONS = ("не менее 35% текста", "пакеты недоступны")
PUBLISH_FIX_KV = "publish_fix"  # метка последней правки постановки: после неё повторы не ждут
PUBLISH_FIX = "2026-12-27 технологии сайта и очередь портфолио"


def _cause_fixed(result) -> bool:
    """Биржа не подтвердила публикацию, но её подпись — из тех, что эта версия уже поправила
    (FIXED_CAPTIONS): спрашивать человека не о чем, повтор по расписанию и поставит — кворка в
    кабинете нет, сверка шла до этого. 27.12.2026 такой вопрос держал очередь кворков до самого
    перезапуска, хотя причина была поправлена уже в работающей версии."""
    page = (getattr(result, "after_text", "") or "").lower()
    return any(caption in page for caption in FIXED_CAPTIONS)
# Коннекты Kwork — месячный запас откликов аккаунта: у новичка 30, каждое предложение заказчику
# стоит один, докупить их нельзя, норма возобновляется раз в 30 дней. В декабре 2026 запас ушёл
# за десять дней, и с 10-го по 22-е отклик с аккаунта не уходил ни сам, ни кнопкой — а бот писал
# «форма не заполнилась» и считал это сбоем. Счётчик читается с самой биржи.
CONNECTS_KV = "connects"  # чат → остаток, дата пополнения, сколько потрачено сегодня, сказали ли человеку
CONNECTS_CHECK_SEC = 6 * 3600  # остаток перечитывается не чаще; после даты пополнения — заново
CONNECTS_START_SEC = 25  # после запуска: остаток коннектов владельца читается первым делом
MONTH_STEMS = {  # первые буквы названия месяца в родительном падеже: «22 декабря»
    "янв": 1,
    "фев": 2,
    "мар": 3,
    "апр": 4,
    "май": 5,
    "мая": 5,
    "июн": 6,
    "июл": 7,
    "авг": 8,
    "сен": 9,
    "окт": 10,
    "ноя": 11,
    "дек": 12,
}
# Письма модели по бирже, куда владелец сам отправить не может (входа нет или отправка не
# подключена), — за сутки. 14.12.2026 один Freelancer.com получил 48 писем из семидесяти, хотя
# воспользоваться ими было нельзя, — а модели на Kwork не хватило.
READONLY_DRAFTS_PER_DAY = 10
READONLY_KV = "readonly_drafts"  # за сегодня: {день, count: {биржа: сколько писем}}
CONNECTS_WAIT = "на Kwork у тебя исчерпаны коннекты — письмо подождёт пополнения; кнопка «✍️» напишет и сейчас"
AUTO_OFF_HINT = (
    "📋 Авто-отклики и «Молния» выключены — в режиме «Авто» бот не отправит ни одного отклика сам "
    "(включить: «🎛 Режим»)"
)
AUTO_STOPPED_HINT = "⚠️ Авто-отклики и «Молния» выключены после неудач подряд — включи в «🎛 Режим»"
SUMMARY_KV = "summary_day"  # день, за который сводка уже ушла
WEEKDAYS = "понедельник вторник среда четверг пятница суббота воскресенье".split()
MAX_ARCHIVE_MB = 45  # лимит Telegram на документ — 50 МБ
KEEP_DIGESTS = 30  # сколько списков заказов помнят страницы для листания
KW_DRAFTS_KV = "kwork_drafts"  # чат → придуманные кворки, ждущие «✅ Готово»
PF_DRAFTS_KV = "pf_drafts"  # чат → придуманные примеры работ, ждущие «✅ Сохранить»
KW_SUCCESS_KV = "kwork_success"  # надпись, которой Kwork подтверждает создание кворка (учится на первой)
KW_IDEAS_KV = "kwork_ideas"  # чат → идеи услуг по анкете: какие ещё не использованы
KW_SEEN_KV = "kwork_seen"  # чат → названия всех кворков, что бот уже придумывал (чтобы не повторяться)
MARKET_LIMIT = 12  # сколько придуманных кворков и примеров хранится на человека
KWORK_BATCH = 5  # сколько кворков бот делает сам за раз, когда на бирже их нет или человек попросил
# Тексты ниже говорят «пять услуг» — столько в KWORK_BATCH.
KWORKS_ANNOUNCE = (
    "На Kwork у тебя пока нет кворков — сделаю их сам: придумаю пять услуг по твоей анкете, "
    "у каждой своя идея и своя обложка. Первые — небольшие и недорогие: пока нет отзывов, "
    "заказчики берут именно такие. Это несколько минут."
)
KWORKS_BY_BUTTON = (
    "Придумываю пять кворков по твоей анкете — у каждого своя идея и своя обложка. Это несколько минут."
)
SAMPLE_BATCH = 5  # сколько примеров работ бот рисует сам за раз — «🖼 Сразу 5 примеров»
SAMPLES_GOING = (
    "Рисую пять примеров работ по твоей анкете — у каждого своя работа и свои кадры. Это несколько минут."
)
# «✅ Поставить все на Kwork»: вся очередь ждущих кворков уходит по очереди после одного нажатия.
KWORKS_PUBLISHING = (
    "✅ Ставлю на Kwork по очереди: {count}. На каждый — пара минут, снимки и результат приходят сюда."
)
KWORKS_PUBLISHED = (
    "✅ <b>Готово: поставлено {placed} из {total}</b>. Теперь каждый проходит модерацию Kwork."
)
KWORKS_PUBLISH_LEFT = (
    "Остальные ({left}) ждут в «🛒 Кворки»: поставятся по одному или снова «✅ Поставить все»."
)
# Кворк-близнец — та же услуга, что уже на бирже, другими словами: в партии ему не место.
KWORK_TWIN = (
    "↷ {number} из {total}: «{title}» — <b>не ставлю</b>: это та же услуга, что «{twin}», только "
    "другими словами. Два одинаковых кворка в каталоге дерутся за одно место. Остаётся в "
    "«🛒 Кворки» — ставить ли, реши сам."
)
KWORKS_TWINS = "↷ Ещё {count} не ставил — те же услуги, что уже на бирже."
KWORKS_ONLY_TWINS = (
    "↷ <b>Ничего не ставил</b>: всё, что ждёт ({count}), — те же услуги, что уже на бирже. "
    "Оставил их в «🛒 Кворки» — ставить ли, реши сам."
)
# Авто-постановка: придуманное уходит на Kwork само, без кнопки человека. После сбоя — повтор по
# расписанию: сперва чаще, потом раз в несколько часов; о той же ошибке второй раз — одной строкой.
AUTOPUB_FIRST_SEC = 90  # после запуска первый круг — не сразу вместе со сканом и чтением кабинета
AUTOPUB_GAP_SEC = 120  # пауза между кругами: новое придуманное замечается через пару минут
AUTOPUB_DELAYS = (600, 1800, 3600)  # секунды до повтора после первой, второй и третьей неудачи
AUTOPUB_REPEAT_SEC = 3 * 3600  # дальше — раз в три часа, пока не выйдет или человек не выключит
PUBLISH_GAP = (20, 40)  # секунд между соседними кворками (примерами) очереди: не подряд же
KWORKS_AUTO_PUBLISHING = (
    "🤖 Ставлю на Kwork сам, по очереди: {count}. На каждый — пара минут, снимки и результат "
    "приходят сюда."
)
SAMPLES_AUTO_PUBLISHING = (
    "🤖 Сохраняю в портфолио Kwork сам, по очереди: {count}. Снимки и результат приходят сюда."
)
SAMPLES_AUTO_PUBLISHED = (
    "✅ <b>Готово: сохранено {placed} из {total}</b>. Kwork готовит примеры к показу несколько часов."
)
AUTOPUB_RETRY = (
    "Попробую ещё раз сам: сначала через 10 минут, потом реже. От тебя ничего не нужно."
)
AUTOPUB_QUIET = "↻ {what} опять не вышло — та же причина ({reason}). Попробую ещё раз сам."
# Вход на биржу с телефона: страница открыта на сервере, человек ведёт её по снимку.
PHONE_TTL_SEC = 600  # сколько страница входа ждёт человека
PHONE_LIMIT = 3  # столько страниц входа открыто сразу на всех: сервер не резиновый
LOGIN_WAYS = (
    "🔐 <b>Вход на {title}</b> — откуда?\n\n"
    "📱 <b>С телефона</b> — я открою страницу входа у себя на сервере и пришлю её снимок: "
    "кнопками под ним скажешь, что вписать и что нажать.\n"
    "💻 <b>С компьютера</b> — пришлю файл установки под твою систему (Windows или Mac): "
    "он откроет окно браузера, а ты перетащишь сюда файл сессии."
)
PHONE_OPENING = "📱 Открываю страницу входа на {title} у себя на сервере…"
PHONE_OPENED = (
    "📱 <b>Страница входа на {title}</b> — снимок с моего сервера.\n\n"
    "Кнопками под ним скажи, что вписать и что нажать. Логин и пароль пришли сообщением, когда "
    "я попрошу: я впишу их в поле и удалю сообщение из чата, в журналах их нет.\n\n"
    "⚠️ Вход идёт через сервер бота — по правилам бирж это на твой риск.\n\n"
    "⏳ На вход 10 минут."
)
PHONE_ASK = "✏️ Напиши «{label}» одним сообщением.{secret}"
PHONE_SECRET = " Я впишу это в поле и сразу удалю сообщение из чата."
PHONE_FILLED = "✅ Вписал: {label}."
PHONE_PRESSED = "Нажал: «{label}».\n\n"
PHONE_STILL_HERE = (
    "Нажал «{label}», а биржа осталась на странице входа{errors}. Проверь, что вписано, и "
    "попробуй ещё раз.\n\n"
)
PHONE_CAPTCHA = "\n⚠️ Биржа показывает капчу — с телефона её не пройти. Войди с компьютера: кнопка внизу."
PHONE_MORE = "Биржа просит ещё кое-что — например, код из письма. Впиши его кнопками и нажми дальше.\n\n"
PHONE_NOT_A_FORM = (
    "\n⚠️ Похоже, биржа показала не форму входа, а страницу-защиту или пустую страницу. Нажми "
    "«🔄 Снимок» через полминуты — или войди с компьютера: кнопка внизу."
)
PHONE_DONE = "✅ Вижу, что вход на {title} получен — запоминаю сессию и проверяю её отсюда…"
PHONE_NOT_SAVED = "❌ Вход получился, но сессию сохранить не вышло. Нажми «🔓 Войти» ещё раз."
PHONE_CLOSED = "❌ Страница входа закрыта."
PHONE_EXPIRED = "⌛ Десять минут на вход вышли — страница закрыта. Начни заново: «🌐 Биржи» → «🔓 Войти»."
PHONE_BUSY = "📱 Сейчас входят другие — подожди пару минут и нажми ещё раз."
PHONE_GONE = "Страница входа уже закрыта — начни с «🔓 Войти»."
PHONE_LOST = "❌ Страница входа пропала: {why}. Нажми «🔓 Войти» ещё раз."
PHONE_NOT_OPENED = "❌ Страница входа не открылась: {why}. Попробуй ещё раз или войди с компьютера."
PHONE_KEPT = "\n\n⚠️ Не получилось удалить твоё сообщение из чата — удали его сам."

# Личный ассистент: совет по цифрам и разбор ниш.
NICHE_TTL_SEC = 6 * 3600  # сколько держится разбор ниш: спрос меняется медленнее, чем считает модель
NICHE_RETRY_SEC = 5 * 60  # модель не оценила рубрики — спрос показан, а оценка повторится скорее
NICHE_KWORKS_GOING = (
    "Делаю пять кворков для рубрики «{rubric}» — по тому, что в ней заказывают на этой неделе. "
    "Это несколько минут."
)
# Строка в карточке первых кворков: почему цена низкая и как её поднять.
KWORK_STARTER_LINE = (
    "🚀 Для старта: пока нет отзывов, заказчики берут недорогое и быстрое. Цена и срок — кнопками "
    "под карточкой; поднимешь, когда появятся первые заказы."
)
# Говорит «до пяти минут» — столько в chain.PATIENT_WAIT_SEC: запрос по кнопке пережидает модель сам.
MODEL_WAITING = "Модель сейчас перегружена — не нажимай больше: подожду и сделаю сам, это до пяти минут."
KIND_TITLES = {
    "bot": "переписка с ботом",
    "landing": "сайт",
    "script": "код",
    "table": "таблица",
    "dashboard": "панель показателей",
    "doc": "документ",
}


@dataclass(frozen=True)
class MarketKind:
    """Что бот выставляет на Kwork: услугу (кворк) или пример работы в портфолио."""

    key: str  # "kwork" или "sample"
    kv: str  # где хранятся придуманные
    prefix: str  # с чего начинаются кнопки
    icon: str
    name: str  # «кворк» / «пример»
    field: str  # под каким ключом лежит само придуманное


KW = MarketKind("kwork", KW_DRAFTS_KV, "kw", "🛒", "кворк", "draft")
PF = MarketKind("sample", PF_DRAFTS_KV, "pf", "🖼", "пример", "work")
MARKET_KINDS = {kind.prefix: kind for kind in (KW, PF)}
# Что сказать, когда партия готова: сколько ждёт решения и какими кнопками уходит на биржу…
BATCH_DONE = {
    KW: lambda made: (
        f"✅ <b>Готово: {kworks_count(made)} решения</b> — все в «🛒 Кворки». На биржу можно все сразу — "
        "кнопка «✅ Поставить все на Kwork» в панели; или по одному: «📦 Заполнить форму» и "
        "«✅ Готово»; не нравится — «🔄 Другой вариант» под карточкой."
    ),
    PF: lambda made: (
        f"✅ <b>Готово: {samples_count(made)}</b> — все в «🛒 Кворки». На биржу каждый уходит после "
        "«📤 Заполнить форму на Kwork» и «✅ Сохранить»; не нравится — «🔄 Другой вариант» под карточкой."
    ),
}
# …а с включённой авто-постановкой на биржу придуманное уходит само — человек читает, что происходит
BATCH_DONE_AUTO = {
    KW: lambda made: (
        f"✅ <b>Готово: {kworks_count(made)} решения</b> — ставлю на Kwork сам, по очереди: снимки и "
        "результат придут сюда."
    ),
    PF: lambda made: (
        f"✅ <b>Готово: {samples_count(made)}</b> — сохраняю в портфолио Kwork сам, по очереди: "
        "снимки и результат придут сюда."
    ),
}
# …и когда человек жмёт кнопку второй раз, не дождавшись партии.
BATCH_BUSY = {
    KW: "Уже придумываю пять кворков — это несколько минут",
    PF: "Уже рисую пять примеров — это несколько минут",
}
MARKET_ACTIONS = frozenset(  # что умеют кнопки кворков и примеров
    ("new", "batch", "hint", "show", "price", "days", "more", "drop", "form", "go", "yes", "no", "edit")
)


def kworks_count(count: int) -> str:
    """«1 кворок ждёт», «3 кворка ждут», «5 кворков ждут» — для сообщений бота."""
    if count == 1:
        return f"{count} кворок ждёт"
    few = count % 10 in {2, 3, 4} and count % 100 not in {12, 13, 14}
    return f"{count} {'кворка' if few else 'кворков'} ждут"


def samples_count(count: int) -> str:
    """«1 пример ждёт решения», «3 примера ждут решения», «5 примеров ждут решения»."""
    few = count % 10 in {2, 3, 4} and count % 100 not in {12, 13, 14}
    word = "пример" if count == 1 else ("примера" if few else "примеров")
    return f"{count} {word} {'ждёт' if count == 1 else 'ждут'} решения"


def _strings(value: object) -> list[str]:
    """Из того, что лежало в базе, — только строки: базу могли править и раньше, и руками."""
    return [item for item in (value if isinstance(value, list) else []) if isinstance(item, str)]

MODE_TITLES = {"off": "пауза", "manual": "ручной", "auto": "автоматический"}
MODE_ICONS = {"manual": "✋", "auto": "🤖", "off": "⏸"}
NO_AUTOMATION = (
    "В платном боте автоматика — у подписчиков, каждый включает её себе сам. Твой кабинет на Kwork "
    "ведёт основной бот, поэтому здесь бот ничего не делает за тебя сам — отклик отправь кнопкой "
    "«📤», работу запусти «🛠»."
)
AUTO_SWITCHES = {
    "auto_replies": "Авто-отклики",
    "auto_jobs": "Авто-выполнение ТЗ",
    "auto_delivery": "Авто-сдача",
    "lightning": "Молния",
    "auto_chat": "Авто-ответы в чате",
    "auto_kworks": "Авто-кворки",
    "auto_samples": "Авто-примеры",
}  # переключатели автоматики: поле AutoConfig → название в боте
# Каким переключателем что ставится на Kwork без кнопки человека
PUBLISH_SWITCH = {KW: "auto_kworks", PF: "auto_samples"}
# Кто отправляет отклики сам: «Молния» — лучшие заказы в любом режиме, кроме паузы;
# «Авто-отклики» — все подходящие, но только в режиме «Авто»
AUTO_SENT = {
    "lightning": "⚡ <b>Молния</b> — отклик уже ушёл, заказчик увидит его одним из первых:\n\n",
    "auto_replies": "🤖 <b>Авто-отклик</b> — уже ушёл на биржу:\n\n",
}
AUTO_ON = {
    "auto_replies": (
        "📋 Авто-отклики включены: в режиме «Авто» бот сам отправляет отклики от твоего имени "
        "на подходящие заказы — до {limit} в сутки и не больше {hourly} в час, с выдержкой перед "
        "каждым: как человек, а не очередь."
    ),
    "auto_jobs": (
        "🛠 Авто-выполнение ТЗ включено: в режиме «Авто», как только заказчик оформит заказ из "
        "твоего отклика, бот берёт его в работу и выполняет. Результат приходит архивом на проверку."
    ),
    "auto_delivery": (
        "📦 Авто-сдача включена: в режиме «Авто» бот сам отправляет готовую работу заказчику "
        "в чат Kwork — по заказам, которые он взял сам. Заработает после первого сообщения "
        "в чат, отправленного кнопкой."
    ),
    "lightning": (
        "⚡ Молния включена: лучшие заказы бот отправляет сам за пару минут, до {limit} в сутки, "
        "о каждом пишет."
    ),
    "auto_chat": (
        "💬 Авто-ответы в чате включены: когда заказчик пишет тебе первым, бот сам отправляет ему "
        "готовый ответ в чат Kwork — в любом режиме, кроме паузы. Текст ответа приходит сюда до "
        "отправки. Со ссылкой, телефоном или переходом в другой мессенджер ответ не уйдёт — его "
        "пришлю тебе. После двух неудач подряд переключатель выключится сам."
    ),
    "auto_kworks": (
        "🛒 Авто-кворки включены: каждый придуманный кворк бот сам ставит на Kwork — заполняет "
        "форму и нажимает «Готово», снимки и результат приходят сюда. Если Kwork не отвечает, "
        "бот повторит сам. Работает в любом режиме, кроме паузы."
    ),
    "auto_samples": (
        "🖼 Авто-примеры включены: каждый придуманный пример работы бот сам сохраняет в портфолио "
        "Kwork — загружает картинки и нажимает «Сохранить», снимки и результат приходят сюда. Если "
        "Kwork не отвечает, бот повторит сам. Работает в любом режиме, кроме паузы."
    ),
}
# Что работает в любом режиме, кроме паузы: про режим «Авто» предупреждать не нужно
ANY_MODE = ("lightning", "auto_chat", "auto_kworks", "auto_samples")
JOB_ICONS = {
    "running": "⏳",
    "waiting": "⏸",
    "ready": "✅",
    "review": "⚠️",
    "failed": "❌",
    "done": "📦",
}
JOB_STATE = {
    "running": "в работе",
    "waiting": "ждёт модель, продолжит сама",
    "ready": "готова, ждёт проверки",
    "review": "с замечаниями проверяющего",
    "failed": "не удалась",
    "done": "сдана заказчику",
}
JOB_RETRY_STEPS = (120, 300, 600, 900, 900)  # паузы перед автоповторами работы, сек
JOB_RESUME_DELAY = 45  # после перезапуска бота ждущие работы продолжаются через столько секунд
REWORK_MAX_ITEMS = 15  # правок своими словами в одном списке — дальше человек жмёт «▶️ Доработать»
REWORK_NOTE_MAX = 2000  # знаков на одну правку: пересланное ТЗ целиком — это уже не правка
REWORK_MAX_CHARS = TEXT_MAX  # весь список правок: столько же, сколько исполнитель читает из описания
DOWNLOAD_TIMEOUT = 120  # секунд на скачивание одного файла из Telegram (до 20 МБ)
INPUT_DIR = "input"  # в папке работы: файлы заказчика, присланные в диалоге
MEDIA_NAMES = {"фото": "фото.jpg", "видео": "видео.mp4", "аудио": "аудио.mp3", "голосовое": "голосовое.ogg"}


def _minutes(seconds: float) -> str:
    left = max(1, round(seconds / 60))
    return f"{left} мин"


def _orders(count: int) -> str:
    """«1 заказ», «2 заказа», «5 заказов»."""
    if count % 10 == 1 and count % 100 != 11:
        word = "заказ"
    elif count % 10 in {2, 3, 4} and count % 100 not in {12, 13, 14}:
        word = "заказа"
    else:
        word = "заказов"
    return f"{count} {word}"


def _kworks(count: int) -> str:
    """«1 кворк», «2 кворка», «5 кворков»."""
    if count % 10 == 1 and count % 100 != 11:
        word = "кворк"
    elif count % 10 in {2, 3, 4} and count % 100 not in {12, 13, 14}:
        word = "кворка"
    else:
        word = "кворков"
    return f"{count} {word}"


def tz_note(edit: TzEdit) -> str:
    """Строка карточки о правке: что в задании от человека, а не с биржи."""
    if edit.empty:
        return ""
    parts = []
    if edit.text:
        parts.append(f"текст — твой, {len(edit.text)} знаков")
    if edit.files:
        parts.append(plural_files(len(edit.files)))
    return "✏️ ТЗ: " + " · ".join(parts) + " — поменять: «✏️ ТЗ и файлы»"


def media_file(message: Message) -> tuple[str, str, str] | None:
    """Что за файл человек прислал: (file_id, имя на диске, почему модель его не прочтёт).

    Документы проходят мимо — у них есть своё имя, их разбирает on_document.
    """
    photo = getattr(message, "photo", None)
    if photo:
        return photo[-1].file_id, MEDIA_NAMES["фото"], "изображение"  # последний — крупнее
    for attribute, fallback, unreadable in (
        ("video", MEDIA_NAMES["видео"], "аудио или видео"),
        ("audio", MEDIA_NAMES["аудио"], "аудио или видео"),
        ("voice", MEDIA_NAMES["голосовое"], "аудио или видео"),
        ("video_note", "кружок.mp4", "аудио или видео"),
        ("animation", "анимация.mp4", "аудио или видео"),
    ):
        item = getattr(message, attribute, None)
        if item is not None:
            return item.file_id, (getattr(item, "file_name", None) or "").strip() or fallback, unreadable
    return None


def job_wait_key(key: str) -> str:
    return f"{JOBWAIT_KV}:{key}"


@dataclass
class Rework:
    """Открытая панель правок: какую готовую работу человек правит своими словами."""

    platform: str
    external_id: str
    stamp: float
    notes: list[str] = list_field(default_factory=list)  # правки своими словами — по одному сообщению
    files: list[str] = list_field(default_factory=list)  # файлы, присланные с правками (лягут в input/)


def esc(text: object) -> str:
    return html.escape(str(text))


def setup_repo_url() -> str:
    """Адрес репозитория бота: на сервере известен из окружения, иначе — из ссылки в SETUP-PC.bat."""
    slug = os.environ.get("GITHUB_REPOSITORY")
    if not slug:
        try:
            found = re.search(r"githubusercontent\.com/([\w.-]+/[\w.-]+)/", SETUP_FILE.read_text("ascii"))
        except OSError:
            found = None
        slug = found.group(1) if found else "jheujfgbe/flbot-bot"
    return f"https://github.com/{slug}"


@dataclass
class ScanStats:
    new: int = 0
    passed: int = 0
    drafted: int = 0
    delivered: int = 0


@dataclass
class PublishOutcome:
    """Итог очереди на Kwork: сколько поставлено и сколько близнецов пропущено, остановилась ли
    очередь из-за сбоя, ждёт ли ответа человека («получилось?») и каков текст сбоя — по нему
    авто-постановка узнаёт ту же ошибку и повторяет коротко."""

    placed: int = 0
    twins: int = 0
    stopped: bool = False
    unconfirmed: bool = False
    failure: str = ""


def _sentence(text: str) -> str:
    """Первое предложение текста, недлинно — для журнала и короткого повтора о той же ошибке."""
    return re.split(r"(?<=[.!?])\s", text.strip(), maxsplit=1)[0][:140]


def _brief(text: str, limit: int = 480) -> str:
    """Текст одной строкой до limit знаков — в журнал целиком: 27 декабря 2026 первая неудачная
    постановка с сервера оставила в журнале только общее «не подтвердил создание», а подпись самой
    биржи («Подписи биржи: …») оказалась за обрезкой — по ней и надо было искать причину. Длинные
    числа — идентификаторы биржи — в публичный журнал не попадают."""
    return re.sub(r"\d{7,}", "<n>", re.sub(r"\s+", " ", text or "").strip())[:limit]


def make_archive(folder: Path) -> Path | None:
    """Архив папки заказа для отправки в Telegram. None — нечего слать или архив слишком велик."""
    skip = {"__pycache__", ".venv", "node_modules", ".git", "_archives"}
    files = [
        path
        for path in sorted(folder.rglob("*"))
        if path.is_file() and not any(part in skip for part in path.parts)
    ]
    if not files or sum(path.stat().st_size for path in files) > MAX_ARCHIVE_MB * 1024 * 1024:
        return None
    target = folder.parent / "_archives" / f"{folder.name}.zip"
    target.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as archive:
        for path in files:
            archive.write(path, path.relative_to(folder.parent))
    return target


def refill_date(text: str, today: date) -> date | None:
    """«22 декабря» — датой. Год берётся тот, где дата ещё не прошла: пополнение всегда впереди."""
    found = re.match(r"\s*(\d{1,2})\s+([а-яё]+)", (text or "").lower())
    month = MONTH_STEMS.get(found.group(2)[:3]) if found else None
    if month is None:
        return None
    try:
        candidate = date(today.year, month, int(found.group(1)))
    except ValueError:
        return None
    return candidate if candidate >= today else candidate.replace(year=today.year + 1)


def connects_since(state: dict, today: date) -> date:
    """С какого дня считается темп коннектов — день пополнения. В сохранённом остатке его нет
    (запись старая или счётчик прочитан впервые) — берём тот же день месяцем раньше даты пополнения:
    Kwork пополняет 22 декабря → 22 января. Даты нет — сегодня."""
    try:
        return date.fromisoformat(state.get("since") or "")
    except ValueError:
        pass
    try:
        refill = date.fromisoformat(state.get("date") or "")
    except ValueError:
        return today
    previous = refill.replace(day=1) - timedelta(days=1)  # последний день месяца до пополнения
    try:
        return previous.replace(day=refill.day)
    except ValueError:
        return previous


def connects_until(state: dict, now: datetime, pace: int) -> date | None:
    """До какой примерно даты хватит остатка при таком темпе; None — остаток неизвестен или пуст."""
    left = int(state.get("left", 0)) if state else 0
    return now.date() + timedelta(days=left // pace) if left > 0 and pace > 0 else None


def connects_left_today(state: dict | None, now: datetime, pace: int) -> int | None:
    """Сколько коннектов бот может потратить на авто-отклики этого человека сегодня; None — остаток
    неизвестен (счётчик ещё не читали), и ограничения нет.

    Темп — pace коннектов в день от дня пополнения, и не потраченное не сгорает: сколько дней
    прошло, столько дневных порций накопилось, минус потраченное ботом за это время. За один день
    уходит не больше темпа плюс CONNECTS_CARRY — иначе тихая неделя улетела бы за час.
    Отклики человека кнопкой в темпе не считаются: он потратил свой коннект, а не бот.
    """
    if not state:
        return None
    elapsed = max(0, (now.date() - connects_since(state, now.date())).days)
    spent = int(state.get("auto_spent", 0))
    return max(0, min(pace * (elapsed + 1) - spent, pace + CONNECTS_CARRY, int(state.get("left", 0))))


class BotApp(SectionsMixin, CabinetMixin):
    """Владелец + одобренные пользователи; цикл опроса бирж живёт внутри."""

    # Выдержка перед автоотправкой — (минимум, максимум) секунд после того, как письмо готово:
    # человек читает заказ и пишет, «Молния» просто читает быстрее. Проверкам логики ждать
    # некогда — они ставят нули.
    HOLDS = {"lightning": (45, 150), "auto_replies": (240, 900)}

    def __init__(
        self,
        env: Env,
        config: BotConfig,
        db: Database,
        pipeline: Pipeline,
        *,
        tail: deque[str] | TailHandler | None = None,
    ) -> None:
        self.env = env
        self.config = config
        self.db = db
        self.pipeline = pipeline
        self.bot = Bot(
            env.telegram_bot_token,
            default=DefaultBotProperties(parse_mode=ParseMode.HTML),
        )
        self.dp = Dispatcher()
        self.owner_id: int | None = None
        self.username = ""
        self.registry = None  # присваивается в run()
        self.wizard: dict[int, list] = {}  # chat_id -> [номер вопроса, анкета]
        self._personas: dict[int, bool] = {}  # chat_id -> анкета заполнена
        self._scan_lock = asyncio.Lock()
        self._pages: dict[str, dict] = {}  # digest_id -> {chat, pages}
        self._delivery_fails: dict[int, int] = {}
        self._replies = {"date": "", "count": {}}  # авто-отклики за сутки: биржа → {чат → сколько}
        self._tasks: set[asyncio.Task] = set()
        self._filter_edit: tuple[int, str] | None = None  # чат -> редактируемый фильтр
        # setup_logging отдаёт обработчик журнала, строки у него внутри; тесты могут дать сам буфер
        if isinstance(tail, TailHandler):
            tail = tail.buffer
        self._tail: deque[str] = tail if tail is not None else deque(maxlen=TAIL_LINES)
        self.sessions = Sessions(env.session_key)
        self.stats = Stats(db)
        self._outbox: asyncio.Queue = asyncio.Queue()  # (чат, заказ, кто отправляет) — ждёт автоотправки
        self._queued: set[tuple[int, str, str]] = set()  # (чат, биржа, id заказа) — что уже стоит в очереди
        self._auto_fails: dict[int, int] = {}  # чат → подряд неудачные автоотправки
        self._last_auto = 0.0  # когда уходил прошлый автоотклик (monotonic): пауза общая для всех
        self._auto_log: dict[tuple[int, str], list[float]] = {}  # (чат, биржа) → когда уходили за час
        self._cooldown: dict[tuple[int, str], float] = {}  # (чат, биржа) → до каких пор не отправляем
        self.owner_replies_note = ""  # что сказать владельцу при запуске: включил ему авто-отклики
        self._last_quick = 0.0  # когда последний раз перечитывали первые страницы (monotonic)
        # (чат, биржа, id): биржа не подтвердила автоотправку — ждём ответа человека
        self._auto_unconfirmed: set[tuple[int, str, str]] = set()
        self._pending_send: dict[int, dict] = {}  # чат -> отклик, форму по которому показали и ждут «✅»
        self._manual_sends: set[int] = set()  # чат: кнопка отклика уже обрабатывается
        self._cancelled_replies: set[tuple[int, str, str]] = set()
        # (чат, биржа, id) -> (одноразовый номер вопроса, ответ биржи)
        self._unconfirmed: dict[tuple[int, str, str], tuple[str, SendResult]] = {}
        self._alerted: dict[str, str] = {}  # биржа -> ошибка, о которой владельцу уже рассказали
        # чат → (биржа, id заказа, когда вошёл): чьё ТЗ человек правит, пока не нажал «Готово»
        self._tz_mode: dict[int, tuple[str, str, float]] = {}
        self._rework: dict[int, Rework] = {}  # чат → панель правок готовой работы, пока не нажал «▶️»
        self._last_order: dict[int, tuple[str, str]] = {}  # чат → заказ, чью карточку открыли последней
        self._story: dict[int, float] = {}  # чат → когда начал рассказ о себе одним сообщением
        self._story_draft: dict[int, Persona] = {}  # чат → анкета из рассказа, ждёт «✅ Всё верно»
        self._profile_edit: dict[int, tuple[int, dict[str, str], float]] = {}
        self._profile_preview: dict[int, tuple[str, seller_profile.ProfileDraft]] = {}
        self._market_hint: dict[int, tuple[str, float]] = {}  # чат → (вид, когда задал тему) текстом
        self._market_busy: set[int] = set()  # чаты, у которых сейчас заполняется форма на Kwork
        # чат → (вид, id, чем ответила биржа): публикацию биржа не подтвердила — ждём ответа человека
        self._market_unconfirmed: dict[int, tuple[str, str, str]] = {}
        self._reading_seller: set[int] = set()  # чаты, у которых сейчас читается кабинет продавца
        self._naming: dict[int, tuple[Persona, float]] = {}  # чат → (черновик анкеты, когда спросили имя)
        self._kworks_making: set[int] = set()  # чаты, у которых сейчас делается партия кворков
        self._samples_making: set[int] = set()  # …и партия примеров работ
        self._niche_ids: dict[str, str] = {}  # короткий номер → рубрика: название в кнопку не влезает
        # чат → (когда посчитано, рубрики по рангу, нынешняя рубрика кворков, сколько держится)
        self._niches: dict[int, tuple[float, list, Niche | None, int]] = {}
        self._niches_busy: set[int] = set()  # с кем разбор ниш сейчас считает фоновая задача
        self._market_rubric: dict[int, str] = {}  # чат → рубрика следующей партии кворков
        self._rubric_ideas: dict[tuple[int, str], list[str]] = {}  # (чат, рубрика) → идеи, что остались
        self._assistant_chat: set[int] = set()  # с кем ассистент говорит текстом
        # Вход с телефона: чат → страница входа на сервере, последний снимок, его номер и поле,
        # которого ждём текстом.
        self._phone: dict[int, PhoneLogin] = {}
        self._phone_screen: dict[int, Screen] = {}
        self._phone_wait: dict[int, Control] = {}
        self._phone_gen: dict[int, int] = {}
        self._market_edit: dict[int, tuple[str, str, str, float]] = {}  # чат → (вид, id, поле, когда)
        self._sendable: tuple[str, ...] = ()  # биржи, с которых владелец может отправить отклик
        self._connects_locks: dict[int, asyncio.Lock] = {}  # чат → счётчик коннектов читается по очереди
        self.init_cabinet()  # отклики, чаты с заказчиками и сдача работы на Kwork
        self.init_sections()  # заказы в работе, чаты со всеми заказчиками, сторонние ТЗ

    # --- базовые вещи ---

    @property
    def tz(self) -> TzStore:
        """Правки ТЗ и файлы заказов из диалога. Папка — data/tz, уходит в сохранение состояния;
        берётся на момент вызова, чтобы тесты с другой папкой проекта не трогали настоящую."""
        return TzStore(self.db, ROOT / "data" / "tz")

    @property
    def paused(self) -> bool:
        return self.config.mode == "off"

    def is_owner(self, chat_id: int | None) -> bool:
        return chat_id is not None and chat_id == self.owner_id

    @property
    def paid(self) -> bool:
        """Платная копия бота: доступ продаётся по подписке (задан PAYMENT_TEXT)."""
        return bool(self.env.payment_text.strip())

    async def automation_for(self, chat_id: int | None) -> bool:
        """Можно ли этому человеку включать автоматику: «Молнию», режим «Авто» и его переключатели.

        В обеих копиях бота автоматика личная и по умолчанию выключена — каждый включает её себе.
        Не она одна у владельца платного бота: его кабинет на Kwork ведёт основной бот, а с одного
        аккаунта два бота отправили бы заказчику по отклику и по работе.
        """
        return not (self.paid and self.is_owner(chat_id))

    async def served(self, chat_id: int | None) -> bool:
        """Пользуется ли этим ботом человек прямо сейчас: владелец либо подписчик в пределах срока.

        Подписка кончилась — автоматика за него останавливается тем же кругом, а не до перезапуска.
        """
        return chat_id is not None and chat_id in set(await self.audience())

    def menu(self, chat_id: int) -> ReplyKeyboardMarkup:
        return main_menu(
            is_owner=self.is_owner(chat_id),
            paused=self.paused,
            persona_filled=self._personas.get(chat_id, False),
            subscription=self.paid,
        )

    async def persona(self, chat_id: int) -> Persona:
        """Рабочая анкета — по ней бот пишет отклики, придумывает кворки и делает работы: ответы
        человека плюс то, что бот умеет сам. Заполнена у каждого, даже кто о себе не рассказывал.
        Менять и сохранять её нельзя — для этого own_persona."""
        return await working_persona(self.db, chat_id)

    async def own_persona(self, chat_id: int) -> Persona:
        """Только то, что человек сам сказал о себе: анкета по вопросам показывается и правится
        по ней, в базе лежит она же."""
        persona = await load_persona(self.db, chat_id)
        self._personas[chat_id] = persona.filled
        return persona

    async def say(self, chat_id: int, text: str, reply_markup=None) -> bool:
        """Сообщение, которое не должно ронять бота, если чат недоступен."""
        try:
            await self.bot.send_message(chat_id, text, reply_markup=reply_markup)
            return True
        except Exception:  # noqa: BLE001 — пользователь мог заблокировать бота
            log.warning("не отправилось сообщение чату %s", chat_id, exc_info=True)
            return False

    def waiting_for_model(self, chat_id: int):
        """Для запроса по кнопке человека: перегрузку модели пережидать, а не отсылать «нажми ещё
        раз»; о ожидании сказать один раз."""
        return patience(lambda: self.say(chat_id, MODEL_WAITING))

    async def audience(self) -> list[int]:
        """Владелец и все одобренные пользователи."""
        owner = [self.owner_id] if self.owner_id is not None else []
        return owner + await approved_ids(self.db)

    async def on_owner_set(self) -> None:
        await self.adopt_legacy_persona()

    async def adopt_legacy_persona(self) -> None:
        if self.owner_id is not None:
            await adopt_legacy_persona(self.db, self.owner_id)

    def spawn(self, coro) -> asyncio.Task:
        """Фоновая задача, которая переживёт завершение обработчика."""
        task = asyncio.create_task(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

    def register(self) -> None:
        self.dp.message.outer_middleware(AccessGuard(self))
        self.dp.callback_query.outer_middleware(AccessGuard(self))
        dp = self.dp
        for commands, handler in (
            (("start", "help"), self.cmd_start),
            (("status",), self.cmd_status),
            (("mode",), self.cmd_mode),
            (("pause",), self.cmd_pause),
            (("resume",), self.cmd_resume),
            (("persona",), self.cmd_persona),
            (("filters",), self.cmd_filters),
            (("users",), self.cmd_users),
            (("jobs",), self.cmd_jobs),
            (("assistant",), self.cmd_assistant),
            (("kworks",), self.cmd_kworks),
            (("sessions",), self.cmd_sessions),
            (("logs",), self.cmd_logs),
            (("help", "pomosh"), self.cmd_help),
        ):
            dp.message(Command(*commands))(handler)
        for text, handler in (
            (BTN_HOME, self.cmd_home),
            (BTN_SCAN, self.cmd_scan),
            (BTN_STATUS, self.cmd_status),
            (BTN_PERSONA_DONE, self.cmd_persona),
            (BTN_PERSONA, self.cmd_persona),
            (BTN_FILTERS, self.cmd_filters),
            (BTN_MODE, self.cmd_mode),
            (BTN_USERS, self.cmd_users),
            (BTN_JOBS, self.cmd_jobs),
            (BTN_KWORKS, self.cmd_kworks),
            (BTN_ASSISTANT, self.cmd_assistant),
            (BTN_START, self.cmd_newbie),
            (BTN_SESSIONS, self.cmd_sessions),
            (BTN_LOGS, self.cmd_logs),
            (BTN_HELP, self.cmd_help),
            (BTN_ORDERS, self.cmd_orders),
            (BTN_INWORK, self.cmd_inwork),
            (BTN_CHATS, self.cmd_chats),
            (BTN_SIDE, self.cmd_side),
            (BTN_NOTIFY, self.cmd_notify),
            (BTN_SUBSCRIPTION, self.cmd_subscription),
            (BTN_PAUSE, self.cmd_pause),
            (BTN_RESUME, self.cmd_resume),
        ):
            dp.message(F.text == text)(handler)
        dp.callback_query(F.data.startswith("mode:"))(self.cb_mode)
        dp.callback_query(F.data.startswith("cfg:"))(self.cb_auto)
        dp.callback_query(F.data.startswith(("draft:", "redo:")))(self.cb_draft)
        dp.callback_query(F.data.startswith("pers:"))(self.cb_persona)
        dp.callback_query(F.data.startswith("card:"))(self.cb_card)
        dp.callback_query(F.data.startswith(("text:", "hide:")))(self.cb_card_action)
        dp.callback_query(F.data.startswith("send:"))(self.cb_send)
        dp.callback_query(F.data.startswith("sendgo:"))(self.cb_send_go)
        dp.callback_query(F.data.startswith("sendcancel:"))(self.cb_send_cancel)
        dp.callback_query(F.data.startswith("run:"))(self.cb_run)
        dp.callback_query(F.data.startswith("tz:"))(self.cb_tz)
        dp.callback_query(F.data.startswith(("tzdone:", "tzreset:")))(self.cb_tz_done)
        dp.callback_query(F.data == "att")(self.cb_attach)
        dp.callback_query(F.data.startswith(("fix:", "done:", "zip:", "how:")))(self.cb_job)
        dp.callback_query(F.data.startswith(("fixgo:", "fixclear:", "fixcancel:")))(self.cb_rework)
        dp.callback_query(F.data.startswith("deliver:"))(self.cb_deliver)
        dp.callback_query(F.data.startswith("chat:"))(self.cb_chat)
        dp.callback_query(F.data.startswith("files:"))(self.cb_files)
        dp.callback_query(F.data.startswith("pg:"))(self.cb_page)
        dp.callback_query(F.data.startswith(("req:", "usr:")))(self.cb_access)
        dp.callback_query(F.data.startswith("home:"))(self.cb_home)
        dp.callback_query(F.data.startswith("sec:"))(self.cb_section)
        dp.callback_query(F.data.startswith(("sentok:", "sentno:")))(self.cb_sent_answer)
        dp.callback_query(F.data.startswith("ses:ph:"))(self.cb_phone)  # раньше общих «ses:»
        dp.callback_query(F.data.startswith("ses:"))(self.cb_session)
        dp.callback_query(F.data.startswith("flt:"))(self.cb_filter)
        dp.callback_query(F.data.startswith("ntf:"))(self.cb_notify)
        dp.callback_query(F.data.startswith("log:"))(self.cb_logs)
        dp.callback_query(F.data.startswith(("kw:", "pf:")))(self.cb_market)
        dp.callback_query(F.data.startswith("ast:"))(self.cb_assistant)
        dp.callback_query(F.data.startswith("nb:"))(self.cb_newbie)
        dp.callback_query(F.data == "noop")(self.noop_callback)
        # Кнопка с укороченным id заказа разворачивается до обработчиков — во всех, не только в меню.
        dp.callback_query.outer_middleware(self.expand_short_key)
        # Последние три — общий приём: любой файл, любое фото или видео, любой текст. Они должны
        # стоять в конце, иначе заберут сообщения себе раньше кнопок панели и команд.
        dp.message(F.document)(self.on_document)
        dp.message(F.photo | F.video | F.audio | F.voice | F.video_note | F.animation)(self.on_media)
        dp.message(F.text)(self.on_text)
        # Нажатие кнопки из старого сообщения Telegram отклоняет («query is too old») —
        # не считаем это ошибкой бота.
        self.dp.errors.register(self.on_callback_too_old)

    async def expand_short_key(self, handler, event: CallbackQuery, data: dict):
        """Внешняя прослойка кнопок: id заказа, укороченный ради предела Telegram (keyboards.fit_key),
        заменить полным — обработчики знают только полные ключи. Хвост совпал у двух заказов или
        заказа нет в базе — остаётся как есть: обработчик честно ответит «не найден»."""
        if event.data and SHORT_MARK in event.data:
            head, _, tail = event.data.partition(SHORT_MARK)
            full = await self.db.order_id_by_tail(head.rstrip(":").rsplit(":", 1)[-1], tail)
            if full:
                event.data = f"{head}{full}"
        return await handler(event, data)  # так aiogram передаёт данные дальше по цепочке

    async def on_callback_too_old(self, event: ErrorEvent) -> bool:
        """Обработчику ошибок aiogram отдаёт одно событие с исключением внутри. Чужую ошибку
        пробрасываем: ответ «не моё» aiogram принял бы за «обработано» и спрятал бы поломку."""
        if isinstance(event.exception, TelegramBadRequest) and "query is too old" in str(event.exception):
            log.info("нажата кнопка из старого сообщения — игнорирую")
            return True
        raise event.exception

    # --- меню ---

    async def cmd_start(self, message: Message) -> None:
        chat_id = message.chat.id
        own = await self.own_persona(chat_id)
        mode = "🎛 — режим и автоматика" if await self.automation_for(chat_id) else "🎛 — режим"
        if self.is_owner(chat_id):
            text = (
                "👋 <b>Панель владельца</b>\n\n"
                "🔍 — собрать заказы · 📊 — состояние · 📝 — анкета, по которой пишутся отклики\n"
                "🎓 — с чего начать на биржах · "
                "👥 — кому открыт доступ · "
                + mode
                + " · 🛠 — работы · ⏸ — пауза\n\n"
            )
        else:
            text = (
                "👋 <b>Добро пожаловать</b>\n\n"
                "🎓 — с чего начать на биржах: регистрация и как стать продавцом · "
                "🔍 — собрать заказы · 📊 — состояние · 📝 — своя анкета · 🛠 — работы · "
                + mode
                + "\nВ списке заказов: «✍️ отклик» — задание и готовый отклик, «🔗» — заказ на бирже.\n\n"
            )
        if self.paused:
            text += "⏸ Бот на паузе по решению владельца — заказы не собираются."
        elif not own.filled:
            text += (
                "📝 Отклики и кворки уже пишутся на умениях бота. Своё имя и работы расскажешь в "
                "«📝 Анкета» — отклики станут убедительнее."
            )
        text += await self.subscription_line(chat_id)
        await message.answer(text, reply_markup=self.menu(chat_id))
        if not self.paused:
            self.spawn(self.run_scan())

    async def subscription_line(self, chat_id: int) -> str:
        """«💳 Подписка: до 6 января включительно» — строка для состояния; иначе пусто."""
        if not self.paid or self.is_owner(chat_id):
            return ""
        until = (await access_info(self.db, chat_id)).get("until")
        return f"💳 Подписка: до {until_text(until)} включительно.\n" if until else ""

    async def cmd_status(self, message: Message) -> None:
        chat_id = message.chat.id
        own = await self.own_persona(chat_id)
        told = own.short if own.name or own.skills else "умения бота (о себе ещё не рассказывал)"
        chain = self.pipeline.chain
        engine = chain.engines[0] if chain.engines else None
        models = engine.status() if hasattr(engine, "status") else chain.status()
        mode = await self.person_mode(chat_id)
        switches = ""
        if await self.automation_for(chat_id) and mode == "auto":
            auto = await self.person_auto(chat_id)
            switches = (
                f" · 📋 авто-отклики: {'вкл' if auto.auto_replies else 'выкл'}"
                f" · 🛠 авто-ТЗ: {'вкл' if auto.auto_jobs else 'выкл'}"
                f" · 📦 авто-сдача: {'вкл' if auto.auto_delivery else 'выкл'}"
            )
        sending = await self.auto_line(chat_id)
        if await self.automation_for(chat_id):
            auto = await self.person_auto(chat_id)
            if auto.auto_chat:
                switches += " · 💬 авто-ответы в чате: вкл"
            if auto.auto_kworks:
                switches += " · 🛒 авто-кворки: вкл"
            if auto.auto_samples:
                switches += " · 🖼 авто-примеры: вкл"
        counts = {status: await self.db.count_orders(status) for status in ("passed", "skipped", "new")}
        jobs = {status: await self.db.job_count(status) for status in ("running", "ready", "review")}
        paused_by_owner = self.paused and not self.is_owner(chat_id)
        await message.answer(
            "📊 <b>Состояние</b>\n\n"
            f"{MODE_ICONS[mode]} Режим: <b>{MODE_TITLES[mode]}</b>{switches}\n"
            + (f"{sending}\n" if sending else "")
            + ("⏸ Бот на паузе по решению владельца.\n" if paused_by_owner else "")
            + f"👤 Анкета: {esc(told)}\n"
            f"🔔 Уведомления: {NOTIFY_TITLES[await self.user_notify_mode(chat_id)]}\n"
            f"{await self.subscription_line(chat_id)}"
            f"🧠 Модель: {esc(models)} · вызовов {chain.used} · лимит задаёт тариф Z.ai\n\n"
            f"📥 Вам показано заказов: {await self.db.count_delivered(chat_id)}\n"
            f"✅ Отобрано всего: {counts['passed']} · ⛔ отсеяно: {counts['skipped']} · "
            f"⏳ ждут оценки: {counts['new']}\n\n"
            f"🛠 Работы: ⏳ {jobs['running']} в работе · ✅ {jobs['ready']} готовы · "
            f"⚠️ {jobs['review']} с замечаниями\n\n"
            "🌐 <b>Биржи</b>\n"
            f"{esc(self.registry.report() if self.registry else 'ещё не опрашивались')}",
            reply_markup=self.menu(chat_id),
        )

    async def cmd_help(self, message: Message) -> None:
        is_owner = self.is_owner(message.chat.id)
        own_words = "Свои слова — «✏️ Своими словами»."
        if await self.automation_for(message.chat.id):
            own_words += (
                " Включи «💬 Авто-ответы в чате» в «🎛 Режим» — готовый ответ будет уходить заказчику сам."
            )
        text = (
            "❓ <b>Как пользоваться</b>\n\n"
            "🏠 <b>Главное</b> — что ждёт тебя сейчас: открытые заказы, что готово к отклику, "
            "твои отклики, работы.\n"
            "🔍 <b>Сканировать</b> — собрать заказы со всех бирж прямо сейчас; нового нет — покажет, "
            "что открыто сейчас. Дальше бот ходит "
            "по биржам сам: всё подряд каждые 4–5 минут, самое новое на Kwork — за 1–2 минуты.\n"
            "📚 <b>Заказы</b> — что открыто на биржах прямо сейчас: закрытые и старше суток "
            "бот убирает из списка сам.\n"
            "📤 <b>Отправить</b> — в списке рядом с заказом, если черновик готов: одно касание — "
            "и отклик ушёл. Самый первый отклик бот сначала показывает на снимке.\n"
            "📊 <b>Статус</b> — режим, модель, сколько заказов показано, живы ли биржи.\n"
            "🌐 <b>Биржи</b> — вход на биржи от твоего имени. Бот пришлёт установщик для "
            "компьютера: запусти его, войди в открывшемся окне браузера, полученный файл "
            "перетащи в чат. Без входа отклики на биржу не отправляются.\n"
            "🎉 <b>Заказы Kwork</b> — новый заказ, купленный через кворк или оформленный из отклика, "
            "приходит сюда сам: со ссылкой на заказ и тем, что нажать на Kwork.\n"
            "🎓 <b>Новичку</b> — с чего начать на каждой бирже: регистрация, как стать продавцом, "
            "что бесплатно и что платно, и что дальше делает бот.\n"
            "📝 <b>Анкета</b> — кто ты и что умеешь. Расскажи о себе одним сообщением своими "
            "словами — бот сам разложит рассказ по анкете. Отклики пишутся только по анкете, "
            "без выдуманного опыта.\n"
            "🛠 <b>Работы</b> — выполнение ТЗ: бот делает заказ и присылает архив. Что-то не так — "
            "«🔧 Доработать»: напиши правки своими словами, бот поправит готовое. Как отдать заказ "
            "заказчику и получить оплату — по шагам: «📦 Как сдать заказ» под работой и в "
            "«🎓 Новичку».\n"
            "💬 <b>Чаты Kwork</b> — заказчик написал в чате или оформил заказ из твоего отклика — "
            "сообщение приходит сюда с готовым ответом: «📤 Отправить ответ» уносит его в чат на "
            f"Kwork (самый первый — со снимком). {own_words}\n"
            "💬 <b>Чат с заказчиком</b> — раздел: все переписки в одном месте, кто ждёт ответа — "
            "сверху, с тем, как долго ждёт; написать можно и первым.\n"
            "🧑‍💻 <b>Заказы в работе</b> — раздел: заказы Kwork — оформленные из твоих откликов и "
            "купленные через кворки, — и твои сторонние задания: стадия работы и кнопки следующего "
            "шага у каждого. О новом заказе на Kwork бот пишет сам — на сайте узнавать не нужно.\n"
            "📄 <b>Стороннее ТЗ</b> — раздел: задание не с биржи. «➕ Новое задание», пришли текст "
            "(можно по частям) и файлы, «▶️ Выполнить» — бот сделает работу и пришлёт архив; "
            "заказчику файлы передаёшь сам.\n"
            "📎 <b>Файлы с заказа</b> — кнопка на карточке: заказчик приложил к заказу файлы на "
            "бирже — бот пришлёт их сюда документами. В работу исполнитель получает их сам.\n"
            "✏️ <b>ТЗ и файлы</b> — кнопка на карточке заказа: пришли задание своими словами и "
            "файлы заказчика (документы, таблицы, PDF, архивы), если текст с биржи неполный или "
            "ты хочешь сузить задачу. Отклик и работа пойдут по твоему тексту.\n"
            "⚙️ <b>Фильтры</b> — бюджет, слова, риск: что показывать, а что нет.\n"
            "🛒 <b>Кворки</b> — свои услуги на Kwork: бот придумает кворк по анкете (или на твою "
            "тему), нарисует обложку и заполнит форму на бирже твоим входом; там же — примеры "
            "работ для портфолио. На биржу уходит после твоего «✅»"
            + (
                " — или само, если включены «Авто-кворки» и «Авто-примеры» в «🎛 Режим»."
                if await self.automation_for(message.chat.id)
                else "."
            )
        )
        if not is_owner:
            text += (
                "\n🎛 <b>Режим</b> — твой личный: ✋ ручной, 🤖 авто и ⏸ пауза. Переключатели включают "
                "авто-отклики, авто-выполнение ТЗ (после того как заказчик оформит заказ), авто-сдачу, "
                "авто-ответы в чате, «Молнию», а также авто-кворки и авто-примеры (придуманное бот "
                "ставит на Kwork сам) — бот действует от твоего имени, с твоего входа на "
                "биржу, на твой риск: правила бирж запрещают программы-автоматизаторы.\n"
            )
        if self.paid and not is_owner:
            text += (
                "\n💳 <b>Подписка</b> — до какого числа работает бот, цена и как продлить "
                "(кнопка внизу)."
            )
        if is_owner:
            text += (
                "\n\n👑 <b>Только для тебя</b>\n"
                "👥 <b>Доступ</b> — кто может пользоваться ботом: заявки, одобрение, блок.\n"
                + (
                    "🎛 <b>Режим</b> — ✋ ручной / 🤖 авто / ⏸ пауза. Переключатели под ними — что бот "
                    "делает сам от твоего имени: 📋 авто-отклики, 🛠 авто-выполнение ТЗ (после того как "
                    "заказчик оформит заказ), 📦 авто-сдача, 💬 авто-ответы в чате, ⚡ Молния "
                    "(лучшие заказы — за пару минут, в любом режиме), 🛒 авто-кворки и 🖼 авто-примеры "
                    "(придуманное бот ставит на Kwork сам).\n"
                    if await self.automation_for(message.chat.id)
                    else "🎛 <b>Режим</b> — ✋ ручной / ⏸ пауза. Автоматика в платном боте — у "
                    "подписчиков, каждый включает её себе сам; твой кабинет на Kwork ведёт основной "
                    "бот, поэтому тебе здесь она не положена.\n"
                )
                + "\n📋 <b>Логи</b> — что бот делает прямо сейчас, ошибки, журналы работ."
            )
        else:
            text += (
                "\n\n💡 В списке заказов: «✍️ отклик» — задание и готовый текст, «🔗» — "
                "открыть на бирже. На карточке с откликом — «📤 Отправить» (если у тебя есть "
                "вход на биржу), «🛠 Выполнить ТЗ» и «✏️ ТЗ и файлы»."
            )
        text += "\n\n⏸ Пауза останавливает сканирование, ▶️ — снова запускает."
        await message.answer(text, reply_markup=self.menu(message.chat.id))

    # --- новичку: с чего начать на биржах ---

    async def newbie_facts(self, chat_id: int) -> newbie.StartFacts:
        """Что у человека уже готово — по состоянию бота: анкета, входы, отправка, кворки."""
        saved = await self.db.kv_get(f"{SESSIONS_KV}:{chat_id}", {})
        existing = _strings(await self.db.kv_get(f"{EXISTING_KV}:{chat_id}", []))
        return newbie.StartFacts(
            persona=bool((await self.own_persona(chat_id)).filled),
            logins=tuple(platform for platform, state in saved.items() if state),
            sendable=await self.can_send("kwork", chat_id),
            kworks=len(existing),
            waiting=len(await self.market_waiting(KW, chat_id)),
        )

    async def newbie_done(self, chat_id: int) -> dict:
        """Шаги биржи, которые человек отметил сам: ключ биржи → список шагов."""
        done = await self.db.kv_get(f"{newbie.GUIDE_KV}:{chat_id}", {})
        return dict(done) if isinstance(done, dict) else {}

    async def cmd_newbie(self, message: Message) -> None:
        chat_id = message.chat.id
        facts = await self.newbie_facts(chat_id)
        await message.answer(
            newbie.start_text(facts), reply_markup=start_keyboard(set(facts.logins))
        )

    async def show_guide(
        self, callback: CallbackQuery, key: str | None, *, others: bool = False, answered: bool = False
    ) -> None:
        """Карточка биржи (или «другие биржи») — в то же сообщение, где нажата кнопка.

        answered — на нажатие уже ответили (текстом «Отметил»), второго ответа не нужно."""
        chat_id = callback.from_user.id
        answer = self.answer_to(chat_id, callback.message)
        if others:
            text, markup = newbie.others_text(), others_keyboard()
        else:
            guide = next((item for item in newbie.MAIN_GUIDES if item.key == key), None)
            if guide is None:
                await callback.answer("Эта карточка устарела — открой «🎓 Новичку» ещё раз", show_alert=True)
                return
            facts = await self.newbie_facts(chat_id)
            done = (await self.newbie_done(chat_id)).get(key, [])
            text = newbie.guide_text(
                guide,
                logged=guide.key in facts.logins,
                sendable=facts.sendable,
                done=done,
            )
            markup = guide_keyboard(guide, done)
        if isinstance(callback.message, Message):
            try:
                await callback.message.edit_text(text, reply_markup=markup)
                if not answered:
                    await callback.answer()
                return
            except Exception:  # noqa: BLE001 — сообщение могло быть удалено
                log.warning("не обновилась карточка новичка", exc_info=True)
        if not answered:
            await callback.answer()
        await answer(text, reply_markup=markup)

    async def cb_newbie(self, callback: CallbackQuery) -> None:
        """Кнопки «🎓 Новичку»: карточки бирж, «✅ Сделал» на шагах, вход, анкета."""
        parts = (callback.data or "").split(":")
        action = parts[1] if len(parts) > 1 else ""
        key = parts[2] if len(parts) > 2 else ""
        chat_id = callback.from_user.id
        if action == "tick":
            step = parts[3] if len(parts) > 3 else ""
            done = await self.newbie_done(chat_id)
            steps = set(done.get(key, []))
            if step in steps:
                steps.discard(step)
            else:
                steps.add(step)
            done[key] = sorted(steps)
            await self.db.kv_set(f"{newbie.GUIDE_KV}:{chat_id}", done)
            await callback.answer("Отметил: сделал" if step in steps else "Снял отметку")
            await self.show_guide(callback, key, answered=True)
            return
        if action == "guide":
            await self.show_guide(callback, key)
            return
        if action == "others":
            await self.show_guide(callback, None, others=True)
            return
        if action == "hand":  # «📦 Как сдать заказ»: общий порядок от готовой работы до оплаты
            await self.show_handover_guide(callback)
            return
        if action == "login":  # панель бирж: войти на любую из них
            await callback.answer()
            await self.answer_to(chat_id, callback.message)(*await self.sessions_screen(chat_id))
            return
        if action == "persona":
            await callback.answer()
            await self.answer_to(chat_id, callback.message)(*await self.persona_screen(chat_id))
            return
        await callback.answer()
        facts = await self.newbie_facts(chat_id)
        text, markup = newbie.start_text(facts), start_keyboard(set(facts.logins))
        if isinstance(callback.message, Message):
            try:
                await callback.message.edit_text(text, reply_markup=markup)
                return
            except Exception:  # noqa: BLE001
                log.warning("не обновился экран новичка", exc_info=True)
        await self.answer_to(chat_id, callback.message)(text, reply_markup=markup)

    async def cmd_filters(self, message: Message) -> None:
        if not self.is_owner(message.chat.id):
            rules = self.config.filters
            await message.answer(
                "⚙️ <b>Фильтры</b> — отсеивают заказы ещё до оценки моделью.\n\n"
                f"💰 Бюджет: от {rules.min_budget or 'любого'} до {rules.max_budget or 'любой'}\n"
                f"🔎 Обязательные слова: {esc(', '.join(rules.include_any) or 'нет')}\n"
                f"🚫 Исключить слова: {esc(', '.join(rules.exclude) or 'нет')}\n"
                f"🆓 Только бесплатные отклики: {'да' if rules.only_free_reply else 'нет'}\n"
                f"⚠️ Максимальный риск: {rules.max_risk}\n\n"
                "Их настраивает владелец бота.",
                reply_markup=self.menu(message.chat.id),
            )
            return
        await message.answer(
            "⚙️ <b>Фильтры</b> — отсеивают заказы ещё до оценки моделью. Меняй кнопками ниже.\n\n"
            "💡 «Слова-фильтры»: заказ должен содержать хотя бы одно (через запятую). "
            "«Стоп-слова»: заказ с таким словом не показывается.",
            reply_markup=filters_keyboard(self.config.filters),
        )

    def _filters_overridden(self) -> bool:
        return self.config.filters.model_dump() != FilterRules().model_dump()

    async def save_filters(self) -> None:
        await self.db.kv_set(FILTERS_KV, self.config.filters.model_dump())

    async def restore_filters(self) -> None:
        saved = await self.db.kv_get(FILTERS_KV)
        if isinstance(saved, dict):
            self.config.filters = FilterRules.model_validate(
                {**FilterRules().model_dump(), "kwork_display_max": self.config.filters.kwork_display_max,
                 **saved}
            )
            self.pipeline.filters = FilterEngine(self.config.filters)

    async def cb_filter(self, callback: CallbackQuery) -> None:
        """Кнопки фильтров: переключение флагов и запрос нового значения."""
        if not self.is_owner(callback.from_user.id):
            await callback.answer("Фильтры меняет владелец", show_alert=True)
            return
        field = (callback.data or "").split(":", 1)[1]
        rules = self.config.filters
        if field == "free":
            rules.only_free_reply = not rules.only_free_reply
        elif field == "risk":
            rules.max_risk = {"low": "medium", "medium": "high", "high": "low"}[rules.max_risk]
        elif field in FILTER_EDIT_KEYS:
            self._filter_edit = (callback.from_user.id, field)
            await callback.answer(
                "Напиши новое значение сообщением: число для бюджета, слова через запятую "
                "для списков. «нет» — очистить.",
                show_alert=True,
            )
            return
        else:
            await callback.answer()
            return
        await self.save_filters()
        self.pipeline.filters = FilterEngine(rules)
        if isinstance(callback.message, Message):
            try:
                await callback.message.edit_reply_markup(
                    reply_markup=filters_keyboard(rules)
                )
            except Exception:  # noqa: BLE001
                log.warning("не обновилась панель фильтров", exc_info=True)
        await callback.answer("Сохранено ✅")

    async def finish_filter_edit(self, message: Message) -> bool:
        """Завершает правку фильтра текстом; False — если правка не ждали."""
        pending = getattr(self, "_filter_edit", None)
        if pending is None or pending[0] != message.chat.id:
            return False
        _, field = pending
        self._filter_edit = None
        rules = self.config.filters
        text = (message.text or "").strip()
        if field in ("min_budget", "max_budget"):
            try:
                setattr(rules, field, float(text) if text.lower() not in {"нет", "-"} else None)
            except ValueError:
                await message.answer("Нужно число, например 1000.")
                return True
        else:
            words = [] if text.lower() in {"нет", "-"} else [
                word.strip() for word in text.split(",") if word.strip()
            ]
            setattr(rules, field, words)
        await self.save_filters()
        self.pipeline.filters = FilterEngine(rules)
        await message.answer(
            "✅ Сохранил. Фильтры теперь:\n\n"
            f"💰 {rules.min_budget or 'любой'} – {rules.max_budget or 'любой'}\n"
            f"🔎 {esc(', '.join(rules.include_any) or 'нет')}\n"
            f"🚫 {esc(', '.join(rules.exclude) or 'нет')}",
            reply_markup=filters_keyboard(rules),
        )
        return True

    # --- режим и автоматика: у каждого свои ---

    async def person_mode(self, chat_id: int) -> str:
        """Режим этого человека: manual / auto / off.

        Пауза владельца останавливает бота целиком; пауза пользователя — личная, и она же «🔕 Пауза»
        в уведомлениях. Выбранный рабочий режим (ручной или авто) пауза не стирает.
        """
        if self.is_owner(chat_id):
            return self.config.mode
        if await self.user_notify_mode(chat_id) == "muted":
            return "off"
        return await self.db.kv_get(f"{MODE_KV}:{chat_id}", "manual")

    async def person_auto(self, chat_id: int) -> AutoConfig:
        """Переключатели автоматики и темп коннектов этого человека. Пороги и лимиты — общие."""
        if self.is_owner(chat_id):
            return self.config.auto
        saved = await self.db.kv_get(f"{AUTO_KV}:{chat_id}", {})
        saved = saved if isinstance(saved, dict) else {}
        personal = {name: bool(saved.get(name)) for name in AUTO_SWITCHES}
        if saved.get("connects_pace") in CONNECTS_PACES:
            personal["connects_pace"] = saved["connects_pace"]
        if saved.get("price_level") in PRICE_LEVELS:
            personal["price_level"] = saved["price_level"]
        return self.config.auto.model_validate({**self.config.auto.model_dump(), **personal})

    async def automation_on(self, chat_id: int) -> bool:
        """Включён ли у этого человека хоть один переключатель автоматики."""
        auto = await self.person_auto(chat_id)
        return any(getattr(auto, name) for name in AUTO_SWITCHES)

    async def save_person_auto(self, chat_id: int, auto: AutoConfig) -> None:
        if self.is_owner(chat_id):
            self.config.auto = auto
            await self.db.kv_set(AUTO_KV, auto.model_dump())
        else:
            switches = {name: getattr(auto, name) for name in AUTO_SWITCHES}
            switches["connects_pace"] = auto.connects_pace
            switches["price_level"] = auto.price_level
            await self.db.kv_set(f"{AUTO_KV}:{chat_id}", switches)

    async def connects_pace(self, chat_id: int) -> int:
        """Сколькими коннектами в день бот распоряжается сам за этого человека."""
        return (await self.person_auto(chat_id)).connects_pace

    async def price_level(self, chat_id: int) -> str:
        """Какую цену этот человек хочет видеть в отклике: низ, середину или верх бюджета."""
        return (await self.person_auto(chat_id)).price_level

    async def auto_sender_on(self, chat_id: int) -> bool:
        """Хочет ли этот человек, чтобы отклики за него отправлял бот («Молния» или «Авто-отклики»)."""
        if not await self.automation_for(chat_id):
            return False
        auto = await self.person_auto(chat_id)
        return auto.lightning or (auto.auto_replies and await self.person_mode(chat_id) == "auto")

    def pause_meaning(self, chat_id: int) -> str:
        """Чем оборачивается пауза: владельца — для всего бота, пользователя — только для него."""
        if self.is_owner(chat_id):
            return "биржи не сканируются — для всех, кто пользуется ботом"
        return "тебе ничего не присылается и за тебя ничего не делается"

    async def mode_text(self, chat_id: int) -> str:
        pause = self.pause_meaning(chat_id)
        if not await self.automation_for(chat_id):
            return (
                "🎛 <b>Режим</b>\n\n"
                "✋ <b>Ручной</b> — бот присылает заказы списком, отклик и работу запускаешь кнопками.\n"
                f"⏸ <b>Пауза</b> — {pause}.\n\n"
                "В платном боте автоматика — у подписчиков, каждый включает её себе сам. Тебе она здесь "
                "не положена: твой кабинет на Kwork ведёт основной бот, а с одного аккаунта два бота "
                "отправили бы заказчику и отклик, и работу."
            )
        auto = await self.person_auto(chat_id)
        text = (
            "🎛 <b>Режим и автоматика</b> — твой личный\n\n"
            "✋ <b>Ручной</b> — бот присылает заказы списком, отклик и работу запускаешь кнопками.\n"
            "🤖 <b>Авто</b> — бот сам делает то, что включено переключателями «📋», «🛠» и «📦».\n"
            f"⏸ <b>Пауза</b> — {pause}.\n\n"
            f"📋 <b>Авто-отклики</b> — в режиме «Авто» бот сам отправляет отклик на подходящие заказы "
            f"(⭐ от {auto.min_fit}/10, ясное ТЗ, без красных флагов, у заказа не больше {auto.max_offers} "
            f"откликов), до {auto.max_daily_replies} в сутки. На заказ почти без конкурентов отвечает "
            "быстро, как «Молния».\n"
            "🛠 <b>Авто-выполнение ТЗ</b> — в режиме «Авто», как только заказчик оформит заказ из твоего "
            "отклика, бот берёт его в работу и выполняет; результат приходит архивом на проверку. "
            f"Одновременно {auto.max_jobs}.\n"
            "📦 <b>Авто-сдача</b> — в режиме «Авто» бот сам отправляет готовую работу заказчику в чат "
            "Kwork — по заказам, которые взял сам. Заработает после первого сообщения в чат, "
            "отправленного кнопкой.\n"
            f"⚡ <b>Молния</b> — лучшие заказы (⭐ от {auto.lightning_min_fit}/10, ясное ТЗ, до "
            f"{auto.lightning_max_offers} откликов у заказа) бот отправляет сам за пару минут в любом "
            f"режиме, кроме паузы, до {auto.max_daily_replies} в сутки, о каждом пишет.\n"
            "💬 <b>Авто-ответы в чате</b> — заказчик написал тебе первым: бот сам отправляет ему "
            "готовый ответ в чат Kwork, текст ответа приходит сюда. Работает в любом режиме, кроме "
            "паузы; после двух неудач подряд выключается сам.\n"
            "🛒 <b>Авто-кворки</b> и 🖼 <b>Авто-примеры</b> — придуманный кворк и пример работы бот "
            "ставит на Kwork сам, без твоего «✅»: заполняет форму, нажимает «Готово» / «Сохранить» "
            "и присылает снимки. Kwork не отвечает — повторит сам. Работают в любом режиме, кроме "
            "паузы.\n\n"
            "Авто-отправка берёт только заказы, замеченные только что, и идёт с твоего входа на биржу. "
            "Правила бирж запрещают программы-автоматизаторы — риск блокировки аккаунта на тебе. "
            "Сообщения заказчиков приходят сюда с готовым ответом — ответ уходит кнопкой."
        )
        text += (
            f"\n\n💰 <b>Цена в отклике</b> — {PRICE_TITLES[auto.price_level]}: "
            f"{PRICE_LEVEL_NOTES[auto.price_level]}. Эту сумму бот называет в письме и ставит в форму "
            "на бирже — всегда в пределах бюджета заказа. Меняется кнопкой ниже."
        )
        connects = await self.connects_of(chat_id)
        if connects:
            refill = f", пополнение {connects['refill']}" if connects.get("refill") else ""
            until = connects_until(connects, datetime.now(MSK), auto.connects_pace)
            enough = (
                f" — при таком темпе хватит примерно до {until.day} {MONTHS[until.month - 1]}"
                if until
                else ""
            )
            text += (
                f"\n\n🔌 <b>Коннекты Kwork</b> — {self.connects_line(connects)}{refill}. Каждое "
                "предложение стоит один коннект, докупить их нельзя. Бот тратит их сам по "
                f"{self.pace_words(auto.connects_pace)} в день{enough}. Не потраченное за день не "
                "сгорает: назавтра можно на один больше. Темп меняется кнопкой ниже."
            )
        # «Мало» — только когда коннекты ещё есть; при пустом остатке выше уже сказано, что отклик не уйдёт
        if connects and int(connects.get("left", 0)) > 0 and await self.connects_tight(chat_id):
            text += (
                f"\n📉 <b>Отбор строгий</b> (темп не выше {SCARCE_PER_DAY} в день): сам уходит только "
                f"отклик на безупречный заказ — точное совпадение с анкетой (⭐ от {SCARCE_MIN_FIT}/10), "
                f"не больше {SCARCE_MAX_OFFERS} предложений у заказа, заказчик с опытом нанимает не "
                f"реже, чем в трети случаев. Остальные приходят карточками — реши сам кнопкой «📤»."
            )
        if await self.automation_on(chat_id) and not await self.can_send("kwork", chat_id):
            text += "\n\n🌐 Входа на Kwork нет — автоматике неоткуда отправлять: панель «🌐 Биржи»."
        return text

    @staticmethod
    def pace_words(pace: int) -> str:
        """«одному» / «два» / «три» — про коннекты в день."""
        return {1: "одному", 2: "два", 3: "три"}.get(pace, str(pace))

    async def pace_note(self, state: dict | None, chat_id: int) -> str:
        """Что смена темпа значит для запаса коннектов — одной строкой под кнопкой."""
        pace = await self.connects_pace(chat_id)
        if not state or int(state.get("left", 0)) <= 0:
            return ""
        until = connects_until(state, datetime.now(MSK), pace)
        if until is None:
            return ""
        days = (until - datetime.now(MSK).date()).days
        return (
            f" При темпе {self.pace_words(pace)} в день запаса хватит примерно до "
            f"{until.day} {MONTHS[until.month - 1]} ({days} дн.)."
        )

    async def cmd_mode(self, message: Message) -> None:
        chat_id = message.chat.id
        await message.answer(await self.mode_text(chat_id), reply_markup=await self.mode_panel(chat_id))

    async def mode_panel(self, chat_id: int) -> InlineKeyboardMarkup:
        """Панель режима этого человека; тому, кому автоматика не положена, — только ручной и пауза."""
        auto = await self.person_auto(chat_id) if await self.automation_for(chat_id) else None
        return mode_keyboard(await self.person_mode(chat_id), auto)

    async def _rerender_mode(self, callback: CallbackQuery) -> None:
        chat_id = callback.from_user.id
        if isinstance(callback.message, Message):
            try:
                await callback.message.edit_text(
                    await self.mode_text(chat_id), reply_markup=await self.mode_panel(chat_id)
                )
            except Exception:  # noqa: BLE001 — сообщение могло устареть
                log.warning("не перерисовалась панель режима", exc_info=True)

    async def cb_mode(self, callback: CallbackQuery) -> None:
        mode = (callback.data or "").split(":", 1)[1]
        if mode not in MODE_TITLES:
            await callback.answer()
            return
        chat_id = callback.from_user.id
        if mode == "auto" and not await self.automation_for(chat_id):
            # Кнопку могли нажать в старом сообщении, написанном основной копией бота.
            await callback.answer(NO_AUTOMATION, show_alert=True)
            return
        if self.is_owner(chat_id):
            self.config.mode = mode
            await self.db.kv_set(MODE_KV, mode)
        elif mode == "off":
            await self.db.kv_set(f"{USER_MODE_KV}:{chat_id}", "muted")
            await self.note_paused(chat_id)
        else:
            await self.db.kv_set(f"{MODE_KV}:{chat_id}", mode)
            if await self.user_notify_mode(chat_id) == "muted":  # снял с паузы — заказы снова приходят
                await self.db.kv_set(f"{USER_MODE_KV}:{chat_id}", "all")
                await self.note_unpaused(chat_id)
        await self._rerender_mode(callback)
        note = (
            "\nОткрытые заказы — кнопка «📚 Заказы»."
            if mode == "off" and not self.is_owner(chat_id)
            else ""
        )
        await self.bot.send_message(
            chat_id,
            f"{MODE_ICONS[mode]} Режим: <b>{MODE_TITLES[mode]}</b>.{note}",
            reply_markup=self.menu(chat_id),
        )
        await callback.answer(f"Режим: {MODE_TITLES[mode]}")
        if not self.paused:
            self.spawn(self.run_scan())

    async def cb_auto(self, callback: CallbackQuery) -> None:
        field = (callback.data or "").split(":", 1)[1]
        if field == "pace":
            await self.cb_pace(callback)
            return
        if field == "price":
            await self.cb_price(callback)
            return
        if field not in AUTO_SWITCHES:
            await callback.answer()
            return
        chat_id = callback.from_user.id
        if not await self.automation_for(chat_id):
            await callback.answer(NO_AUTOMATION, show_alert=True)
            return
        auto = await self.person_auto(chat_id)
        value = not getattr(auto, field)
        setattr(auto, field, value)
        if value:
            self._auto_fails[chat_id] = 0  # включил снова — счёт неудач начинается заново
            if field in self.HOLDS:
                # и пауза после неудачи кончилась: человек сказал, что разобрался
                self._cooldown = {
                    key: until for key, until in self._cooldown.items() if key[0] != chat_id
                }
                await self.db.kv_delete(f"{AUTO_STOPPED_KV}:{chat_id}")  # напоминание больше не нужно
        await self.save_person_auto(chat_id, auto)
        await self._rerender_mode(callback)
        if value:
            # Что именно теперь будет делать бот от имени этого человека — он должен прочесть.
            text = AUTO_ON[field].format(limit=auto.max_daily_replies, hourly=AUTO_HOURLY)
            if field in ("lightning", "auto_replies", "auto_chat", "auto_kworks", "auto_samples"):
                text += " Правила бирж запрещают программы-автоматизаторы — риск блокировки на тебе."
            if field not in ANY_MODE and await self.person_mode(chat_id) != "auto":
                text += " Переключатель заработает в режиме «Авто»."
            if not await self.can_send("kwork", chat_id):  # всё это идёт с его входа на Kwork
                text += " Сначала передай вход на Kwork — панель «🌐 Биржи»."
        else:
            text = f"{AUTO_SWITCHES[field]}: выключено"
        await callback.answer(text, show_alert=value)

    async def cb_pace(self, callback: CallbackQuery) -> None:
        """«🔌 Темп коннектов»: по кругу 1 → 2 → 3 → 1. Сказано, до какой даты хватит запаса и что
        при медленном темпе отбор строже."""
        chat_id = callback.from_user.id
        if not await self.automation_for(chat_id):
            await callback.answer(NO_AUTOMATION, show_alert=True)
            return
        auto = await self.person_auto(chat_id)
        steps = CONNECTS_PACES
        auto.connects_pace = steps[(steps.index(auto.connects_pace) + 1) % len(steps)]
        await self.save_person_auto(chat_id, auto)
        await self._rerender_mode(callback)
        pace = auto.connects_pace
        text = f"Темп коннектов: бот тратит по {self.pace_words(pace)} в день."
        text += await self.pace_note(await self.connects_of(chat_id), chat_id)
        if pace <= SCARCE_PER_DAY:
            text += " При таком темпе бот разбирает заказы строже — берёт только безупречный."
        await callback.answer(text, show_alert=True)

    async def cb_price(self, callback: CallbackQuery) -> None:
        """«💰 Цена в отклике»: по кругу минимум → середина → верх → минимум. Одна и та же сумма
        уйдёт и в письмо, и в форму; уже написанные черновики перед отправкой переклеятся."""
        chat_id = callback.from_user.id
        if not await self.automation_for(chat_id):
            await callback.answer(NO_AUTOMATION, show_alert=True)
            return
        auto = await self.person_auto(chat_id)
        step = (PRICE_LEVELS.index(auto.price_level) + 1) % len(PRICE_LEVELS)
        auto.price_level = PRICE_LEVELS[step]
        await self.save_person_auto(chat_id, auto)
        await self._rerender_mode(callback)
        await callback.answer(
            f"Цена в отклике: {PRICE_TITLES[auto.price_level]} — "
            f"{PRICE_LEVEL_NOTES[auto.price_level]}. Готовые черновики перед отправкой переклею "
            "на новую цену.",
            show_alert=True,
        )

    async def cmd_pause(self, message: Message) -> None:
        chat_id = message.chat.id
        if self.is_owner(chat_id):
            self.config.mode = "off"
            await self.db.kv_set(MODE_KV, "off")
            await message.answer("⏸ Пауза: биржи не сканируются.", reply_markup=self.menu(chat_id))
            return
        await self.db.kv_set(f"{USER_MODE_KV}:{chat_id}", "muted")
        await self.note_paused(chat_id)
        await message.answer(
            "⏸ Пауза: тебе ничего не присылаю и за тебя ничего не делаю. Открытые заказы — кнопка "
            "«📚 Заказы». Раз в сутки напомню, что пауза включена.",
            reply_markup=self.menu(chat_id),
        )

    async def cmd_resume(self, message: Message) -> None:
        chat_id = message.chat.id
        if self.is_owner(chat_id):
            self.config.mode = "manual"
            await self.db.kv_set(MODE_KV, "manual")
            await message.answer("▶️ Продолжаю в ручном режиме.", reply_markup=self.menu(chat_id))
        else:
            await self.db.kv_set(f"{USER_MODE_KV}:{chat_id}", "all")
            await self.note_unpaused(chat_id)
            mode = await self.person_mode(chat_id)
            await message.answer(
                f"▶️ Продолжаю. Режим: <b>{MODE_TITLES[mode]}</b>.", reply_markup=self.menu(chat_id)
            )
        self.spawn(self.run_scan())

    async def notify_all(self, text: str) -> None:
        for chat_id in await self.audience():
            await self.say(chat_id, text)

    # --- доступ ---

    def access_offer(self, chat_id: int) -> str:
        """Текст о подписке для этого человека: цена и реквизиты; '' — доступ бесплатный, по заявке.

        В тексте может быть {chat_id}: человек пишет этот номер в комментарии к переводу,
        и владельцу проще сверить заявку с поступлением.
        """
        text = self.env.payment_text.strip()
        if not text:
            return ""
        try:
            return text.format(chat_id=chat_id)
        except (KeyError, IndexError, ValueError):
            return text

    async def access_panel(self) -> tuple[str, InlineKeyboardMarkup]:
        users = await self.db.kv_get(USERS_KEY, {})
        waiting: list[str] = []
        active: list[str] = []
        expired: list[str] = []
        blocked: list[str] = []
        for info in users.values():
            info = info or {}
            name = esc(info.get("name") or "без имени")
            status = info.get("status")
            until = info.get("until")
            if status == PENDING:
                waiting.append(f"{name} — оплатил, ждёт подтверждения" if self.paid else name)
            elif status == BLOCKED:
                blocked.append(name)
            elif status == APPROVED and subscribed(info):
                if info.get(RENEW):
                    waiting.append(f"{name} — просит продление (сейчас до {until_short(until)})")
                active.append(f"{name} — до {until_short(until)}" if until else name)
            elif status == APPROVED:
                expired.append(f"{name} (кончилась {until_short(until)})")

        def block(title: str, names: list[str]) -> str:
            return f"{title} <b>{len(names)}</b>\n" + ("\n".join(f"• {name}" for name in names) or "—")

        link = f"https://t.me/{self.username}" if self.username else "(имя бота недоступно)"
        how = (
            "Человек оплачивает месяц и нажимает «Я оплатил» — заявка появляется здесь. Сверься "
            "с поступлением и нажми «✅»: подписка откроется или продлится на месяц. За три дня "
            "до конца бот напомнит ему сам."
            if self.paid
            else "Человек пишет боту и нажимает «Запросить доступ» — заявка появляется здесь."
        )
        text = (
            "👥 <b>Доступ к боту</b>\n\n"
            f"🔗 Пригласить: {link}\n"
            f"{how}\n\n"
            + block("🙋 Ждут решения:", waiting)
            + "\n\n"
            + (
                block("💳 Подписка действует:", active) + "\n\n" + block("⏳ Подписка кончилась:", expired)
                if self.paid
                else block("✅ Доступ открыт:", active)
            )
            + "\n\n"
            + block("🚫 Доступ закрыт:", blocked)
        )
        return text, access_panel_keyboard(users)

    async def cb_access(self, callback: CallbackQuery) -> None:
        data = callback.data or ""
        if data.startswith("req:"):
            await self._request_access(callback)
            return
        _, user_id, action = data.split(":", 2)
        if not self.is_owner(callback.from_user.id):
            await callback.answer("Кому открыть доступ, решает владелец", show_alert=True)
            return
        before = await access_info(self.db, user_id)
        info = await decide_access(self.db, user_id, action, paid=self.paid)
        if info is None:  # кнопка из старого сообщения, человека уже нет в списке
            await callback.answer("Этого человека уже нет в списке доступа", show_alert=True)
            return
        target = int(user_id)
        note = "Готово"
        if action == "approve" and info.get("status") == APPROVED:
            until = until_text(info["until"]) if info.get("until") else ""
            if not self.paid:
                text = (
                    "✅ Владелец открыл вам доступ.\n📝 Заполните анкету — кнопка внизу: без неё "
                    "отклики не пишутся."
                )
                note = "Доступ открыт"
            elif before.get("status") == APPROVED:  # продление: человек уже всё настроил
                text = f"✅ Подписка продлена до {until} включительно. Бот работает дальше."
                if await self.automation_on(chat_id=target):
                    text += " Автоматика снова работает — как была настроена."
                note = f"Подписка до {until}"
            else:
                text = (
                    f"✅ Подписка открыта до {until} включительно.\n\n"
                    "Что дальше:\n"
                    "1. 📝 Анкета — по ней бот пишет отклики.\n"
                    "2. 🌐 Биржи → «💻 Установить — Windows» или «💻 Установить — Mac» — вход на "
                    "биржу: он нужен, чтобы "
                    "отправлять отклики кнопкой «📤» от твоего имени.\n"
                    "3. «🎛 Режим» — ✋ ручной (всё кнопками) или 🤖 авто с переключателями: «Молния», "
                    "авто-отклики, авто-выполнение ТЗ и авто-сдача. Все выключены по умолчанию — "
                    "включай те, что нужны. Автоматика действует с твоего входа на биржу; правила "
                    "бирж запрещают программы-автоматизаторы — риск блокировки аккаунта на тебе. "
                    "Заказы бот собирает сам и присылает списком."
                )
                note = f"Подписка до {until}"
            await self.say(target, text, reply_markup=self.menu(target))
        elif info.get("status") == BLOCKED:
            await self.say(target, "🚫 Владелец закрыл вам доступ к боту.")
            note = "Доступ закрыт"
        elif before.get(RENEW):  # продление не подтверждено — оплаченное раньше остаётся
            still = (
                f" Подписка остаётся до {until_text(before['until'])} включительно."
                if subscribed(before)
                else ""
            )
            await self.say(target, "Продление не подтверждено владельцем." + still)
            note = "Продление не подтверждено"
        elif before.get("status") == PENDING:
            await self.say(target, "В доступе отказано.")
            note = "Отказано"
        if isinstance(callback.message, Message):
            text, keyboard = await self.access_panel()
            try:
                await callback.message.edit_text(text, reply_markup=keyboard)
            except Exception:  # noqa: BLE001 — панель могла быть открыта из уведомления о заявке
                await self.cmd_users_like(callback.from_user.id)
        await callback.answer(note)

    async def _request_access(self, callback: CallbackQuery) -> None:
        user = callback.from_user
        requested = int((callback.data or "").split(":", 1)[1])
        if user.id != requested:
            await callback.answer()
            return
        handle = getattr(user, "username", None)
        kind = await request_access(self.db, user.id, user.full_name, f"@{handle}" if handle else "")
        if isinstance(callback.message, Message):
            try:
                await callback.message.edit_text(
                    "✅ Заявка принята: владелец проверит оплату и продлит подписку — дождись "
                    "сообщения, ничего больше нажимать не нужно."
                    if self.paid
                    else "✅ Заявка отправлена — владелец увидит её в панели «👥 Доступ»."
                )
            except Exception:  # noqa: BLE001
                log.warning("не обновилось сообщение о заявке", exc_info=True)
        if kind and self.owner_id is not None:
            who = esc(f"@{handle}" if handle else f"id {user.id}")
            if kind == "renew":
                info = await access_info(self.db, user.id)
                state = ""
                if info.get("until"):
                    state = (
                        f"Сейчас действует до {until_short(info['until'])}."
                        if subscribed(info)
                        else f"Подписка кончилась {until_short(info['until'])}."
                    )
                text = (
                    f"💳 <b>{esc(user.full_name)}</b> ({who}) оплатил продление подписки. {state}\n"
                    "Проверь поступление и нажми «✅ Продлить на месяц»."
                )
            elif self.paid:
                text = (
                    f"💳 <b>{esc(user.full_name)}</b> ({who}) сообщает, что оплатил подписку.\n"
                    "Проверь поступление и нажми «✅ Пустить»."
                )
            else:
                text = f"🙋 <b>{esc(user.full_name)}</b> ({who}) просит доступ к боту."
            await self.say(
                self.owner_id,
                text,
                reply_markup=access_decision_keyboard(str(user.id), renew=kind == "renew"),
            )
        await callback.answer("Заявка отправлена" if kind else "Заявка уже на рассмотрении")

    async def cmd_subscription(self, message: Message) -> None:
        """«💳 Подписка»: до какого числа работает бот и как продлить."""
        chat_id = message.chat.id
        if self.is_owner(chat_id) or not self.paid:
            await message.answer(
                "💳 Для владельца бот работает без срока. Кто из пользователей платит — панель "
                "«👥 Доступ».",
                reply_markup=self.menu(chat_id),
            )
            return
        info = await access_info(self.db, chat_id)
        until = info.get("until")
        if info.get(RENEW):
            head = "⏳ Продление на проверке у владельца — дождись сообщения."
            markup = None
        else:
            head = (
                f"💳 <b>Подписка до {until_text(until)} включительно</b> — это последний день."
                if until
                else "💳 Подписка: без срока."
            )
            markup = request_access_keyboard(chat_id, paid=True)
        await message.answer(f"{head}\n\n{self.access_offer(chat_id)}", reply_markup=markup)

    async def check_subscriptions(self, now: float | None = None) -> int:
        """Кончается подписка — напомнить, как продлить; кончилась — сказать обеим сторонам."""
        if not self.paid:
            return 0
        due = await due_subscriptions(self.db, time.time() if now is None else now)
        for chat_id, kind, info in due:
            if kind == "expire":
                name, who = esc(info.get("name") or str(chat_id)), esc(info.get("handle") or f"id {chat_id}")
                stopped = ""
                if await self.automation_on(chat_id):  # за того, кто больше не платит, бот не действует
                    stopped = (
                        "\n\nАвтоматика остановлена: «Молния», авто-отклики, авто-выполнение ТЗ и "
                        "авто-сдача не действуют, пока подписка не продлена."
                    )
                if info.get(RENEW):  # продление уже на проверке — платить второй раз не нужно
                    await self.say(
                        chat_id,
                        "⏳ <b>Подписка закончилась</b>, но твоё продление уже у владельца на "
                        "проверке — дождись сообщения, ничего нажимать не нужно." + stopped,
                    )
                    tail = " От него уже есть заявка на продление — проверь поступление."
                else:
                    await self.say(
                        chat_id,
                        "⏳ <b>Подписка закончилась</b> — новые заказы и отклики приостановлены."
                        + stopped
                        + "\n\nЧтобы продолжить, продли её:\n\n"
                        + self.access_offer(chat_id),
                        reply_markup=request_access_keyboard(chat_id, paid=True),
                    )
                    tail = " Оплатит продление — заявка придёт сюда."
                if self.owner_id is not None and chat_id != self.owner_id:
                    await self.say(
                        self.owner_id,
                        f"⏳ У <b>{name}</b> ({who}) кончилась подписка — бот его больше не "
                        f"обслуживает.{tail}",
                    )
                continue
            left = days_left(info["until"], now)
            await self.say(
                chat_id,
                f"🔔 <b>Подписка заканчивается</b> — {until_text(info['until'])} включительно, "
                f"осталось {left} {plural_days(left)}.\n\n"
                "Можно продлить заранее: оплаченные дни не сгорят, месяц добавится к текущему "
                "сроку.\n\n" + self.access_offer(chat_id),
                reply_markup=request_access_keyboard(chat_id, paid=True),
            )
        return len(due)

    async def cmd_users_like(self, chat_id: int) -> None:
        text, keyboard = await self.access_panel()
        await self.say(chat_id, text, reply_markup=keyboard)

    async def cmd_users(self, message: Message) -> None:
        if not self.is_owner(message.chat.id):
            await message.answer("Панель доступа — только у владельца.")
            return
        await self.cmd_users_like(message.chat.id)

    # --- анкета ---

    async def cmd_persona(self, message: Message) -> None:
        text, markup = await self.persona_screen(message.chat.id)
        await message.answer(text, reply_markup=markup)

    async def persona_screen(self, chat_id: int) -> tuple[str, InlineKeyboardMarkup]:
        """Панель анкеты: командой «📝 Анкета» и кнопкой у экрана новичка."""
        persona = await self.own_persona(chat_id)
        self.wizard.pop(chat_id, None)
        self._profile_edit.pop(chat_id, None)
        self._tz_mode.pop(chat_id, None)  # дальше текст — рассказ о себе, а не правка ТЗ
        self._story[chat_id] = time.time()
        state = (
            f"Сейчас в анкете: {esc(persona.short)}"
            if persona.name or persona.skills
            else "О себе ты ещё ничего не рассказал."
        )
        missing = story_missing(persona)
        text = (
            "📝 <b>Анкета исполнителя</b> — по ней пишутся отклики.\n"
            f"{state}\n"
            "У бота уже есть своя база — скрипты и парсеры, сайты, данные, тексты, документы: на ней "
            "отклики, кворки и работы пишутся и без рассказа о тебе.\n\n"
            "Расскажи о себе одним сообщением, своими словами: как тебя звать, что умеешь и чем "
            "пользуешься, что уже делал, сколько хочешь получать и сколько часов в день есть на "
            "заказы. Бот сам разложит рассказ по анкете и покажет результат — сохранит только после "
            "твоей проверки.\n"
            + (f"\nНе хватает: {', '.join(missing)}.\n" if missing else "")
            + "\nУдобнее по одному вопросу — «✍️ Ответить по вопросам». «стоп» — выйти.\n"
            "Продаёшь на Kwork? «📥 Взять с Kwork» соберёт анкету из описаний твоих кворков — "
            "ты проверишь результат перед сохранением.\n\n"
            "«📝 Черновик профиля» подготовит личное описание для биржи только из твоих фактов, "
            "без базы умений бота. Тест продавца проходишь лично."
        )
        return text, persona_keyboard()

    def story_active(self, chat_id: int) -> bool:
        """Человек рассказывает о себе одним сообщением; режим гаснет, если он пропал на полчаса."""
        entered = self._story.get(chat_id)
        if entered is None:
            return False
        if time.time() - entered > EDIT_TTL_SEC:
            self._story.pop(chat_id, None)
            return False
        return True

    def story_result(self, drafted: Persona, origin: str = "рассказа") -> str:
        """Черновик анкеты из рассказа — как его показать человеку перед сохранением.
        origin — откуда черновик: рассказ («из рассказа») или описания кворков на Kwork."""
        lines = [f"📝 <b>Вот что получилось из {origin}</b> — проверь, прежде чем сохранить:"]
        if drafted.filled:
            lines += ["", esc(drafted.as_text())]
        else:
            lines += ["", "⚠️ Не разобрал, как тебя звать и что ты умеешь, — напиши это прямо."]
        missing = story_missing(drafted)
        if missing:
            lines += ["", f"Не хватает: {', '.join(missing)}. Расскажешь — отклики будут убедительнее."]
        lines += [
            "",
            "Здесь только то, что ты сказал сам: чего в рассказе не было, бот не добавляет."
            if origin == "рассказа"
            else "Здесь только то, что написано в твоих кворках: ничего от себя бот не добавляет.",
        ]
        return "\n".join(lines)

    async def take_story(self, message: Message) -> None:
        """Рассказ о себе → черновик анкеты. Сохраняет его только кнопка «✅ Всё верно»."""
        chat_id = message.chat.id
        text = (message.text or "").strip()
        self._story.pop(chat_id, None)
        if text == "/cancel" or text.lower() == BTN_CANCEL:
            await message.answer("Анкета не изменена.", reply_markup=self.menu(chat_id))
            return
        if len(text) < STORY_MIN:
            self._story[chat_id] = time.time()
            await message.answer(
                "Это слишком коротко, чтобы понять, что ты умеешь. Расскажи подробнее — хотя бы "
                "пару предложений."
            )
            return
        try:
            async with self.waiting_for_model(chat_id):
                drafted = await persona_from_story(
                    self.pipeline.chain, text, await self.own_persona(chat_id)
                )
        except EngineBusy:
            self._story[chat_id] = time.time()
            await message.answer(
                "Модель сейчас перегружена. Рассказ никуда не делся — пришли его ещё раз через пару "
                "минут."
            )
            return
        except EngineError as exc:
            await message.answer(
                f"Не получилось разобрать рассказ: {esc(humanize(exc))}. Нажми «📝 Анкета» и пришли "
                "его ещё раз — или ответь по вопросам.",
                reply_markup=self.menu(chat_id),
            )
            return
        if drafted is None:
            self._story[chat_id] = time.time()
            await message.answer("Модель ответила не по формату — пришли рассказ ещё раз.")
            return
        self._story_draft[chat_id] = drafted
        await message.answer(self.story_result(drafted), reply_markup=story_keyboard())

    async def persona_from_kwork(self, callback: CallbackQuery) -> None:
        """Анкета из того, что человек уже продаёт на Kwork: описания его кворков — его собственные
        слова. Получается черновик анкеты — сохранит его только кнопка «✅ Всё верно»."""
        chat_id = callback.from_user.id
        if not await self.can_send("kwork", chat_id):
            await callback.answer("Сначала передай вход на Kwork — панель «🌐 Биржи»", show_alert=True)
            return
        if chat_id in self._kworks_making:  # кворков на бирже нет — первая партия ещё делается
            await callback.answer("Кворки уже делаю — секунду", show_alert=True)
            return
        if chat_id in self._reading_seller:
            await callback.answer("Уже читаю твои кворки — секунду", show_alert=True)
            return
        await callback.answer("Читаю твои кворки на Kwork…")
        self._naming.pop(chat_id, None)
        self._reading_seller.add(chat_id)
        try:
            kworks = await asyncio.to_thread(read_seller_kworks, self.sessions, chat_id)
        finally:
            self._reading_seller.discard(chat_id)
        if isinstance(kworks, str):
            await self.say(chat_id, kworks)
            return
        if not kworks:  # черновики кабинета услугами не считаются
            # На бирже пусто — и брать нечего: тогда бот делает кворки сам, а не отсылает к анкете.
            # Прежний список услуг не стирается: пустым кабинет мог получиться и из-за медленной
            # страницы, а по этому списку новые кворки не повторяют то, что уже стоит на бирже.
            await self.kworks_from_nothing(chat_id)
            return
        # придумыватель кворков не должен повторять то, что уже стоит на бирже
        titles = list(dict.fromkeys(kwork.title for kwork in kworks))[-30:]
        await self.db.kv_set(f"{EXISTING_KV}:{chat_id}", titles)
        self.wizard.pop(chat_id, None)
        self._tz_mode.pop(chat_id, None)
        self._story.pop(chat_id, None)
        try:
            async with self.waiting_for_model(chat_id):
                drafted = await persona_from_story(
                    self.pipeline.chain, as_story(kworks), await self.own_persona(chat_id)
                )
        except EngineBusy:
            await self.say(
                chat_id, "Кворки прочитал, но модель сейчас перегружена — нажми «📥 Взять с Kwork» позже."
            )
            return
        except EngineError as exc:
            await self.say(chat_id, f"Кворки прочитал, но анкета не собралась: {esc(humanize(exc))}.")
            return
        if drafted is None:
            await self.say(chat_id, "Кворки прочитал, но модель ответила не по формату — нажми ещё раз.")
            return
        self._story_draft[chat_id] = drafted
        head = f"📥 <b>Прочитал твои кворки на Kwork</b> — их {len(kworks)}.\n\n"
        ask_name = ""
        if drafted.skills and not drafted.name:
            # в описаниях кворков имени не бывает — спросим одним сообщением, а не анкетой по вопросам
            self._naming[chat_id] = (drafted, time.time())
            ask_name = "\n\n✍️ Напиши одним сообщением, как тебя зовут — добавлю в анкету."
        await self.bot.send_message(
            chat_id,
            head + self.story_result(drafted, "описаний твоих кворков") + ask_name,
            reply_markup=story_keyboard(),
        )

    async def take_name(self, message: Message, drafted: Persona) -> None:
        """Имя текстом — в черновик анкеты; сохранить его по-прежнему может только кнопка."""
        chat_id = message.chat.id
        text = (message.text or "").strip()
        self._naming.pop(chat_id, None)
        if text == "/cancel" or text.lower() == BTN_CANCEL:
            await message.answer("Ладно, без имени.", reply_markup=self.menu(chat_id))
            return
        drafted = drafted.model_copy(update={"name": text[:40]})
        self._story_draft[chat_id] = drafted
        await message.answer(
            self.story_result(drafted, "описаний твоих кворков"), reply_markup=story_keyboard()
        )

    async def strip_buttons(self, callback: CallbackQuery) -> None:
        if isinstance(callback.message, Message):
            try:
                await callback.message.edit_reply_markup(reply_markup=None)
            except Exception:  # noqa: BLE001 — сообщение могли удалить
                log.warning("не убрались кнопки", exc_info=True)

    async def add_case(self, callback: CallbackQuery, key: str) -> None:
        """«➕ В анкету как работу»: сданная заказчику работа — её можно честно упомянуть в отклике."""
        platform, _, external_id = key.partition(":")
        chat_id = callback.from_user.id
        job = await self.db.job_get(platform, external_id)
        order = await self.db.get_order(platform, external_id)
        if job is None or order is None:
            await callback.answer("Работа не найдена", show_alert=True)
            return
        persona = await self.own_persona(chat_id)
        summary = re.sub(r"\s+", " ", (job.get("review") or {}).get("summary") or "").strip()
        item = (f"«{order.title}»: {summary}" if summary else f"«{order.title}»")[:200]
        if item.casefold() in [old.casefold() for old in persona.cases]:
            await callback.answer("Эта работа уже в анкете", show_alert=True)
            return
        persona.answer("cases", "\n".join([*persona.cases, item]))
        await save_persona(self.db, chat_id, persona)
        self._personas[chat_id] = persona.filled
        await self.strip_buttons(callback)
        await callback.answer("Добавил в анкету")
        if not persona.filled:
            await self.say(
                chat_id,
                "Работа записана в анкету. Имени в ней пока нет — скажи его в «📝 Анкета», и отклики "
                "уйдут с подписью.",
            )

    async def personal_profile(self, chat_id: int) -> seller_profile.ProfileDraft:
        """Берём только подтверждённую личную анкету этого пользователя."""
        prefs = await self.db.kv_get(seller_profile.details_key(chat_id), {})
        return seller_profile.make_draft(await self.own_persona(chat_id), prefs)

    def clear_profile_input(self, chat_id: int) -> None:
        self._profile_edit.pop(chat_id, None)
        self.wizard.pop(chat_id, None)
        self._story.pop(chat_id, None)
        self._naming.pop(chat_id, None)
        self._tz_mode.pop(chat_id, None)

    async def show_profile_draft(self, chat_id: int) -> None:
        self.clear_profile_input(chat_id)
        draft = await self.personal_profile(chat_id)
        self._profile_preview.pop(chat_id, None)
        if draft.missing:
            text = "📝 <b>Черновик профиля</b>\n\nНе хватает: " + esc(", ".join(draft.missing))
            text += ". Заполни личную анкету или добавь услуги. Бот не будет ничего выдумывать."
            await self.bot.send_message(chat_id, text, reply_markup=profile_draft_keyboard())
            return
        token = uuid.uuid4().hex
        self._profile_preview[chat_id] = (token, draft)
        text = (
            "📝 <b>Черновик профиля для биржи</b> — из твоих личных ответов.\n\n"
            f"<b>Заголовок</b>\n{esc(draft.headline)}\n\n"
            f"<b>О себе</b>\n{esc(draft.about)}\n\n"
            "Проверь факты и обещания. Добавь только реальные услуги, работы и условия. "
            "Ничего не опубликуется: после сохранения сможешь сам скопировать текст на биржу."
        )
        await self.bot.send_message(chat_id, text, reply_markup=profile_draft_keyboard(token))

    async def ask_profile_detail(self, chat_id: int) -> None:
        index, prefs, _ = self._profile_edit[chat_id]
        field, question = seller_profile.QUESTIONS[index]
        hint = f"\nСейчас: {esc(prefs[field])}" if prefs[field] else ""
        await self.bot.send_message(
            chat_id,
            f"{index + 1}/{len(seller_profile.QUESTIONS)}. {question}{hint}\n"
            "Точка — оставить, прочерк — очистить, «стоп» — отменить.",
        )

    def profile_edit_active(self, chat_id: int) -> bool:
        entry = self._profile_edit.get(chat_id)
        if entry is None:
            return False
        if time.time() - entry[2] > EDIT_TTL_SEC:
            self._profile_edit.pop(chat_id, None)
            return False
        return True

    async def take_profile_detail(self, message: Message) -> None:
        chat_id = message.chat.id
        text = (message.text or "").strip()
        if text.lower() in {BTN_CANCEL, "/cancel"}:
            self._profile_edit.pop(chat_id, None)
            await message.answer("Настройки профиля не изменены.")
            return
        if len(text) > seller_profile.FIELD_LIMIT:
            await message.answer(f"Ответ — до {seller_profile.FIELD_LIMIT} символов. Попробуй короче.")
            return
        index, prefs, _ = self._profile_edit[chat_id]
        field, _question = seller_profile.QUESTIONS[index]
        if text and text != ".":
            prefs[field] = "" if text in {"-", "—"} else text
        if index + 1 < len(seller_profile.QUESTIONS):
            self._profile_edit[chat_id] = (index + 1, prefs, time.time())
            await self.ask_profile_detail(chat_id)
            return
        self._profile_edit.pop(chat_id, None)
        await self.db.kv_set(seller_profile.details_key(chat_id), seller_profile.details(prefs))
        await self.show_profile_draft(chat_id)

    async def cb_profile(self, callback: CallbackQuery, kind: str, token: str) -> None:
        chat_id = callback.from_user.id
        if kind == "safety":
            self.clear_profile_input(chat_id)
            await callback.answer()
            await self.bot.send_message(
                chat_id, seller_profile.SAFETY_TEXT, reply_markup=seller_safety_keyboard()
            )
        elif kind == "profile":
            await callback.answer()
            await self.show_profile_draft(chat_id)
        elif kind == "profile_edit":
            self.clear_profile_input(chat_id)
            self._profile_preview.pop(chat_id, None)
            prefs = seller_profile.details(await self.db.kv_get(seller_profile.details_key(chat_id), {}))
            self._profile_edit[chat_id] = (0, prefs, time.time())
            await callback.answer()
            await self.ask_profile_detail(chat_id)
        elif kind == "profile_save":
            kept = self._profile_preview.get(chat_id)
            if kept is None or kept[0] != token:
                await callback.answer("Этот черновик устарел — открой профиль снова", show_alert=True)
                return
            current = await self.personal_profile(chat_id)
            if current != kept[1] or self._profile_preview.get(chat_id) is not kept:
                await callback.answer("Анкета изменилась — проверь новый черновик", show_alert=True)
                return
            self._profile_preview.pop(chat_id)
            await self.db.kv_set(seller_profile.draft_key(chat_id), current.as_record())
            await callback.answer("Черновик сохранён только в боте")
            await self.bot.send_message(
                chat_id,
                "✅ <b>Черновик сохранён</b>. На бирже ничего не изменилось.\n\n"
                f"{esc(current.headline)}\n\n{esc(current.about)}\n\n"
                "Скопируй текст в свой профиль после проверки.",
                reply_markup=profile_draft_keyboard(),
            )

    async def cb_persona(self, callback: CallbackQuery) -> None:
        """Кнопки анкеты: «по вопросам», «сохранить» черновик из рассказа, «в анкету как работу»."""
        chat_id = callback.from_user.id
        _, _, rest = (callback.data or "").partition(":")
        kind, _, key = rest.partition(":")
        if kind in {"profile", "profile_edit", "profile_save", "safety"}:
            await self.cb_profile(callback, kind, key)
            return
        self._profile_edit.pop(chat_id, None)
        if kind == "add":
            await self.add_case(callback, key)
            return
        if kind == "kwork":
            await self.persona_from_kwork(callback)
            return
        self._naming.pop(chat_id, None)
        draft = self._story_draft.pop(chat_id, None)
        if kind == "save":
            if draft is None or not draft.filled:
                await callback.answer(
                    "Черновик устарел или в нём нет имени и умений — нажми «📝 Анкета» и расскажи о себе",
                    show_alert=True,
                )
                return
            await save_persona(self.db, chat_id, draft)
            self._personas[chat_id] = True
            await self.strip_buttons(callback)
            await callback.answer("Анкета сохранена")
            await self.bot.send_message(
                chat_id,
                "✅ <b>Анкета сохранена</b> — так тебя видит бот:\n\n" + esc(working(draft).as_text()),
                reply_markup=self.menu(chat_id),
            )
            return
        # «по вопросам»: ответы из рассказа стоят как «Сейчас», точка оставляет их
        self._story.pop(chat_id, None)
        self._tz_mode.pop(chat_id, None)
        self.wizard[chat_id] = [0, draft or await self.own_persona(chat_id)]
        await callback.answer()
        await self.ask_question(chat_id)

    async def ask_question(self, chat_id: int) -> None:
        index, persona = self.wizard[chat_id]
        field, question = QUESTIONS[index]
        current = persona.current(field)
        shown = esc(current[:120]) + ("…" if len(current) > 120 else "")
        hint = f"\n\nСейчас: {shown}" if current else ""
        await self.bot.send_message(chat_id, f"{index + 1}/{len(QUESTIONS)}. {question}{hint}")

    async def on_text(self, message: Message) -> None:
        chat_id = message.chat.id
        if chat_id in self._phone_wait:  # ждём текст для поля страницы входа
            await self.take_phone_text(message)
            return
        if await self.finish_filter_edit(message):
            return
        if self.chat_own_active(chat_id) is not None:  # ждём ответ заказчику в чате Kwork
            await self.take_chat_own(message)
            return
        rework = self.rework_active(chat_id)
        if rework is not None:  # ждём правки к готовой работе своими словами
            await self.take_rework_text(message, rework)
            return
        entry = self.wizard.get(chat_id)
        if entry is None and self.tz_active(chat_id) is not None:
            await self.take_tz_text(message)
            return
        if entry is None and self.profile_edit_active(chat_id):
            await self.take_profile_detail(message)
            return
        if entry is None and self.story_active(chat_id):
            await self.take_story(message)
            return
        naming = self._naming.get(chat_id) if entry is None else None
        if naming is not None:
            if time.time() - naming[1] > EDIT_TTL_SEC:
                self._naming.pop(chat_id, None)
            else:
                await self.take_name(message, naming[0])
                return
        editing = self.market_editing(chat_id) if entry is None else None
        if editing is not None:
            await self.take_market_edit(message, *editing)
            return
        market = self.market_hint(chat_id) if entry is None else None
        if market is not None:
            await self.take_market_hint(message, market)
            return
        if entry is None and chat_id in self._assistant_chat:  # разговор с ассистентом текстом
            await self.take_assistant_question(message)
            return
        if entry is None and await self.side_live(chat_id) is not None:  # собирается стороннее ТЗ
            await self.take_side_text(message)
            return
        if entry is None:
            await message.answer("Не понял. Воспользуйся кнопками панели.", reply_markup=self.menu(chat_id))
            return
        text = message.text or ""
        if text == "/cancel" or text.strip().lower() == BTN_CANCEL:
            self.wizard.pop(chat_id, None)
            await message.answer("Анкета не изменена.", reply_markup=self.menu(chat_id))
            return
        index, persona = entry
        persona.answer(QUESTIONS[index][0], text)
        if index + 1 < len(QUESTIONS):
            self.wizard[chat_id] = [index + 1, persona]
            await self.ask_question(chat_id)
            return
        self.wizard.pop(chat_id, None)
        await save_persona(self.db, chat_id, persona)
        self._personas[chat_id] = persona.filled
        await message.answer(
            "✅ <b>Анкета сохранена</b> — так тебя видит бот:\n\n" + esc(working(persona).as_text()),
            reply_markup=self.menu(chat_id),
        )

    # --- сканирование ---

    async def cmd_scan(self, message: Message) -> None:
        chat_id = message.chat.id
        if self.paused:
            await message.answer("⏸ Бот на паузе по решению владельца.", reply_markup=self.menu(chat_id))
            return
        if self._scan_lock.locked():
            # Круг уже идёт, и он занимает минуты: модель пишет черновики. Ждать непонятно сколько
            # нельзя — показываем сразу то, что открыто сейчас; новое за этим кругом приедет само,
            # дайджестом — с черновиком под анкету этого человека. На паузе дайджест не придёт,
            # поэтому тому, кто на паузе, — всё открытое сразу.
            muted = await self.user_notify_mode(chat_id) == "muted"
            await message.answer(
                SCAN_PAUSED_RUNNING if muted else SCAN_RUNNING, reply_markup=self.menu(chat_id)
            )
            await self.show_live_orders(chat_id, message.answer, seen_only=not muted)
            return
        notice = await message.answer("🔍 Собираю заказы с бирж…", reply_markup=self.menu(chat_id))
        stats = await self.run_scan()
        if stats.passed:
            text = (
                f"🔍 Готово: новых на биржах {stats.new} · прошло отбор {stats.passed} · "
                f"с черновиком {stats.drafted}."
            )
        else:
            text = SCAN_NOTHING
        try:
            await notice.edit_text(text)
        except Exception:  # noqa: BLE001 — не редактируем, а шлём итог новым сообщением
            log.warning("не обновилось сообщение о сканировании — шлю итог отдельно")
            await message.answer(text, reply_markup=self.menu(chat_id))
        if not stats.passed or await self.user_notify_mode(chat_id) == "muted":
            # Нового нет (или уведомления на паузе и дайджест не придёт) — открытые заказы
            # показываем сразу списком: кнопка не оставляет человека с пустым ответом.
            await self.show_live_orders(chat_id, message.answer)

    async def run_scan(self, quick: bool = False) -> ScanStats:
        """Один круг: биржи → отбор → авто-режим → раздача списков пользователям.

        quick=True — быстрый обход: только что появившиеся заказы бирж, умеющих отдавать
        самое новое. Готовые заказы уходят людям не дожидаясь конца круга: модель пишет
        черновик около минуты, и десятый заказ не должен ждать девяти предыдущих.
        """
        stats = ScanStats()
        if self.paused or self.owner_id is None or self.registry is None:
            return stats
        async with self._scan_lock:
            self._sendable = await self.sendable_platforms()
            try:
                if quick:
                    pending = await self.fresh_orders()
                else:
                    pending = await self.pipeline.pending(self.registry, first=self._sendable)
                    if "kwork" in self.registry.fetched:
                        self._last_quick = time.monotonic()  # первые страницы только что прочитаны
            except Exception as exc:  # noqa: BLE001 — бот не должен падать из-за бирж
                log.warning("не получилось получить заказы: %r", exc)
                await self.say(self.owner_id, f"⚠ Не получилось получить заказы: {esc(str(exc)[:300])}")
                return stats
            await self.report_platform_problems()
            stats.new = len(pending)
            owner_persona = await self.persona(self.owner_id)
            recent = await self.db.recent_proposals(persona_key=str(self.owner_id))
            drafts_left = self.config.engine.max_drafts_per_scan
            tz_edits = await self.tz.all(self.owner_id)  # чем хозяин поправил ТЗ — по его версии
            flushed = time.monotonic()
            queue = deque(pending)
            queued = {(order.platform, order.external_id) for order in queue}
            # Заказ, на котором модель перегрузилась, один круг ждёт следующего: короткий сбой
            # не должен стоить черновика. Ждать дважды нельзя — при долгой перегрузке заказы
            # тогда вообще перестанут приходить, а карточка без черновика лучше тишины.
            held = {tuple(key) for key in await self.db.kv_get(HELD_KV, [])}
            while queue:
                if not quick and self.quick_overdue():
                    await self.jump_the_queue(queue, queued, stats)
                order = queue.popleft()
                key = (order.platform, order.external_id)
                edit = tz_edits.get(f"{order.platform}:{order.external_id}")
                if edit is not None and edit.text:
                    order = order.model_copy(update={"description": edit.text})
                try:
                    # Письмо не пишут, когда отправить его заведомо нельзя: на Kwork у владельца
                    # исчерпаны коннекты, или лимит писем за сутки по бирже без отправки выбран.
                    waiting = order.platform == "kwork" and await self.connects_gone(self.owner_id)
                    limited = await self.readonly_left(order.platform)
                    item = await self.pipeline.process_one(
                        order,
                        owner_persona,
                        recent,
                        allow_draft=drafts_left > 0 and not waiting and limited != 0,
                        price_level=self.config.auto.price_level,  # скан пишет под анкету владельца
                    )
                except Exception:  # noqa: BLE001 — баг не должен зациклить заказ
                    log.exception("не обработался заказ %s", order.key)
                    await self.db.save_decision(order.platform, order.external_id, passed=False)
                    if key in held:
                        await self.release_held(held, key)
                    continue
                if item.busy and key not in held:
                    held.add(key)
                    await self.db.kv_set(HELD_KV, sorted(held))
                    continue
                if key in held:
                    await self.release_held(held, key)
                if item.busy:
                    item.note = OVERLOAD_NOTE
                elif waiting and not item.has_draft:
                    item.note = CONNECTS_WAIT
                if not item.verdict.ok or item.declined:
                    await self.db.save_decision(order.platform, order.external_id, passed=False)
                    continue
                if item.has_draft:
                    await self.db.save_proposal(
                        order.platform,
                        order.external_id,
                        item.assessment.proposal,
                        persona_key=str(self.owner_id),
                        decision=item.assessment.to_dict(),
                    )
                    await self.tz.clear_stale(self.owner_id, order.platform, order.external_id)
                    recent.append(item.assessment.proposal)
                    drafts_left -= 1
                    stats.drafted += 1
                    if limited:  # биржа без отправки: письмо из её лимита за сутки
                        await self.count_readonly(order.platform)
                await self.db.save_decision(
                    order.platform, order.external_id, passed=True, decision=item.to_dict()
                )
                stats.passed += 1
                # «Молния» или авто-отклики: подходящий заказ уходит сам, не дожидаясь списка
                await self.auto_act(self.owner_id, item)
                if time.monotonic() - flushed >= self.config.digest_flush_sec:
                    stats.delivered += await self.deliver()  # готовое уходит сразу
                    flushed = time.monotonic()
            stats.delivered += await self.deliver()
        return stats

    async def sendable_platforms(self) -> tuple[str, ...]:
        """Биржи, с которых владелец может отправить отклик: их заказы встают в очередь первыми.

        В платном боте отправляют подписчики со своих входов, поэтому там считается любая биржа,
        где отправка подключена, — независимо от входа самого владельца.
        """
        if self.paid:
            return tuple(SEND_PLATFORMS)
        sendable = []
        for platform in SEND_PLATFORMS:
            if await self.can_send(platform, self.owner_id):
                sendable.append(platform)
        return tuple(sendable)

    async def readonly_left(self, platform: str) -> int | None:
        """Сколько ещё писем за сутки модель напишет по бирже, куда владелец отправить не может;
        None — лимита нет (биржа с отправкой)."""
        if platform in self._sendable:
            return None
        spent = await self.db.kv_get(READONLY_KV, {})
        today = datetime.now(MSK).strftime("%Y%m%d")
        if not isinstance(spent, dict) or spent.get("day") != today:
            return READONLY_DRAFTS_PER_DAY
        return READONLY_DRAFTS_PER_DAY - int((spent.get("count") or {}).get(platform, 0))

    async def count_readonly(self, platform: str) -> None:
        spent = await self.db.kv_get(READONLY_KV, {})
        today = datetime.now(MSK).strftime("%Y%m%d")
        same_day = isinstance(spent, dict) and spent.get("day") == today
        count = dict(spent.get("count") or {}) if same_day else {}
        count[platform] = count.get(platform, 0) + 1
        await self.db.kv_set(READONLY_KV, {"day": today, "count": count})

    async def fresh_orders(self) -> list[Order]:
        """Быстрый обход: заказы, замеченные только что на биржах, умеющих отдавать самое новое."""
        self._last_quick = time.monotonic()
        try:
            pending = await self.pipeline.pending(self.registry, quick=True, first=self._sendable)
        except Exception as exc:  # noqa: BLE001 — биржа не отвечает, обойдёмся тем, что есть
            log.warning("не получилось быстро перечитать биржи: %r", exc)
            return []
        return [
            order
            for order in pending
            if order.platform in self.registry.fetched
            and order.fetched_at is not None
            and time.time() - order.fetched_at.timestamp() < FRESH_SEC
        ]

    def quick_overdue(self) -> bool:
        return (
            self.config.quick_interval_sec > 0
            and time.monotonic() - self._last_quick >= self.config.quick_interval_sec
        )

    async def jump_the_queue(self, queue: deque, queued: set, stats: ScanStats) -> None:
        """Долгий обход не должен прятать самое новое: пока модель пишет черновики, на бирже могли
        появиться заказы — они заходят в обработку первыми, впереди накопившихся."""
        for order in reversed(await self.fresh_orders()):
            key = (order.platform, order.external_id)
            if key not in queued:
                queued.add(key)
                queue.appendleft(order)
                stats.new += 1

    async def release_held(self, held: set, key: tuple) -> None:
        """Заказ больше не ждёт модель — убрать из списка ждущих."""
        held.discard(key)
        await self.db.kv_set(HELD_KV, sorted(held))

    async def report_platform_problems(self) -> None:
        """Новая ошибка биржи — владельцу в чат, со снимком страницы, если адаптор его сделал.

        Биржа, которую не получилось разобрать, видна владельцу сразу, а не только в
        «📊 Статус»; повторно о той же ошибке не пишем. Отказ самой биржи (HTTP 403 и тому
        подобное) раз или два подряд — не тревога: бот перечитает сам, а человек не должен
        получать сырые коды за то, что проходит само.
        """
        if self.registry is None or self.owner_id is None:
            return
        for platform, status in self.registry.statuses.items():
            if status.error is None:
                self._alerted.pop(platform, None)
                continue
            if self._alerted.get(platform) == status.error:
                continue
            if status.refused and not status.long_refusal():
                continue  # биржа отказала раз или два — перечитаю сам, человека не тревожу
            self._alerted[platform] = status.error
            words = status.refusal_text(datetime.now(UTC)) if status.refused else status.error
            await self.say(self.owner_id, f"⚠️ <b>{esc(status.adapter.title)}</b>: {esc(words)}")
            shot = re.search(r"(\S+\.png)", status.error)
            path = SCREENSHOTS / shot.group(1) if shot else None
            if path is not None and path.exists():
                try:
                    await self.bot.send_photo(self.owner_id, FSInputFile(path))
                except Exception:  # noqa: BLE001 — снимок полезен, но не обязателен
                    log.warning("не отправился снимок страницы биржи", exc_info=True)

    # --- автоматический режим: бот делает за человека сам ---

    def auto_eligible(self, item: Processed, auto: AutoConfig) -> bool:
        """Заказ, который бот без показа человеку считает безопасным взять на себя."""
        if item.order.platform == "kwork" and self.pipeline.filters.budget_failure(item.order):
            return False
        assessment, offers = item.assessment, item.order.raw.get("offers")
        return (
            item.verdict.ok
            and item.declined is None
            and item.verdict.in_scope
            and item.has_draft
            and assessment is not None
            and assessment.can_execute
            and not assessment.flags
            and not assessment.problems
            and assessment.risk == "low"
            and assessment.fit >= auto.min_fit
            and assessment.clarity >= auto.min_clarity
            and (offers is None or offers <= auto.max_offers)  # многолюдный заказ коннекта не стоит
        )

    @staticmethod
    def uncrowded(item: Processed | None) -> bool:
        """У заказа ещё почти нет откликов — на нём важнее успеть, чем выдержать паузу.
        Сколько их — неизвестно: не считается."""
        offers = item.order.raw.get("offers") if item is not None else None
        return isinstance(offers, int) and offers <= FAST_OFFERS

    @staticmethod
    def scarce_ok(item: Processed) -> bool:
        """Безупречный заказ — тот, на который уйдёт коннект, когда их мало.

        Точное соответствие анкете, конкурентов почти нет, а заказчик с опытом действительно
        нанимает. У новичка биржи процента найма ещё нет — его это не касается.
        """
        assessment, raw = item.assessment, item.order.raw
        offers, hired, projects = raw.get("offers"), raw.get("client_hired_pct"), raw.get("client_projects")
        experienced = isinstance(hired, int) and isinstance(projects, int) and projects > 0
        return (
            assessment is not None
            and assessment.fit >= SCARCE_MIN_FIT
            and (offers is None or offers <= SCARCE_MAX_OFFERS)
            and (not experienced or hired >= SCARCE_MIN_HIRED)
        )

    def replies_left(self, chat_id: int, platform: str) -> int:
        """Сколько авто-откликов этому человеку на бирже ещё осталось сегодня.

        День — по Москве, как и сводка: на сервере часы другие, и сутки не должны начинаться
        в три ночи.
        """
        today = datetime.now(MSK).strftime("%Y%m%d")
        if self._replies["date"] != today:
            self._replies = {"date": today, "count": {}}
        per_person = self._replies["count"].setdefault(platform, {})
        return self.config.auto.max_daily_replies - per_person.get(chat_id, 0)

    def count_reply(self, chat_id: int, platform: str) -> None:
        self.replies_left(chat_id, platform)  # сменился день — счёт начинается заново
        per_person = self._replies["count"].setdefault(platform, {})
        per_person[chat_id] = per_person.get(chat_id, 0) + 1
        self._auto_log.setdefault((chat_id, platform), []).append(time.monotonic())

    # --- коннекты Kwork: месячный запас откликов аккаунта ---

    async def connects_of(self, chat_id: int) -> dict | None:
        """Остаток коннектов аккаунта этого человека, каким его последний раз прочитал бот;
        None — остаток неизвестен."""
        saved = await self.db.kv_get(f"{CONNECTS_KV}:{chat_id}")
        return dict(saved) if isinstance(saved, dict) else None

    @staticmethod
    def connects_stale(state: dict) -> bool:
        """Пора перечитать остаток: давно не читали — или прошло пополнение, а остаток с прошлого раза."""
        try:
            checked = datetime.fromisoformat(state.get("checked") or "")
        except ValueError:
            return True
        now = datetime.now(MSK)
        if (now - checked).total_seconds() >= CONNECTS_CHECK_SEC:
            return True
        try:
            refill = date.fromisoformat(state.get("date") or "")
        except ValueError:
            return False
        return refill <= now.date() and checked.date() < refill

    def connects_out(self, state: dict | None) -> bool:
        """Коннекты кончились и это точно: отклик с аккаунта не уйдёт ни кнопкой, ни сам.
        Устаревший остаток — не ответ: сначала бот перечитает счётчик."""
        return bool(state) and int(state.get("left", 1)) <= 0 and not self.connects_stale(state)

    async def connects_gone(self, chat_id: int) -> bool:
        return self.connects_out(await self.connects_of(chat_id))

    async def connects_allow(self, chat_id: int, now: datetime | None = None) -> bool:
        """Можно ли потратить один коннект этого человека на авто-отклик прямо сейчас.

        Неизвестный остаток не мешает: темп заработает, как только бот прочитает счётчик.
        """
        state = await self.connects_of(chat_id)
        left = connects_left_today(state, now or datetime.now(MSK), await self.connects_pace(chat_id))
        return left is None or left > 0

    async def connects_tight(self, chat_id: int, now: datetime | None = None) -> bool:
        """Коннекты в обрез: темп человека не выше SCARCE_PER_DAY, и остаток уже известен. Тогда
        авто-отклик уходит только на безупречный заказ (scarce_ok); так же в «Молнии»."""
        pace = await self.connects_pace(chat_id)
        return pace <= SCARCE_PER_DAY and (await self.connects_of(chat_id)) is not None

    async def save_connects(
        self, chat_id: int, info: Connects, *, told: bool = False, known: dict | None = None
    ) -> dict:
        """Остаток, прочитанный с биржи. known — что знали раньше: счёт потраченного ботом и день
        начала темпа переносятся, а если остаток вырос — это пополнение, и отсчёт с сегодня."""
        now = datetime.now(MSK)
        refill = refill_date(info.refill, now.date())
        state_refill = refill.isoformat() if refill else ""
        since, auto_spent = "", 0
        if known:
            # Запас вырос минимум на два — это пополнение; на один счётчик может отставать от только
            # что ушедшего отклика
            if info.left >= int(known.get("left", info.left)) + 2:
                since = now.date().isoformat()  # пополнение: новый цикл
            else:
                since, auto_spent = known.get("since") or "", int(known.get("auto_spent", 0))
        state = {
            "left": info.left,
            "total": info.total,
            "refill": info.refill,
            "date": refill.isoformat() if refill else "",
            "checked": now.isoformat(timespec="seconds"),
            "told": told,  # человек уже знает, что коннекты кончились
            # день начала темпа: пополнение, а если его не видели — та же дата месяцем раньше
            "since": since or connects_since({"date": state_refill}, now.date()).isoformat(),
            "auto_spent": auto_spent,  # сколько потратил бот с начала цикла
        }
        await self.db.kv_set(f"{CONNECTS_KV}:{chat_id}", state)
        return state

    async def refresh_connects(self, chat_id: int, *, force: bool = False) -> dict | None:
        """Остаток коннектов с самой биржи. Читает, только если пора: не чаще раза в
        CONNECTS_CHECK_SEC и заново после даты пополнения (force — в любом случае). О том, что
        коннекты кончились или вернулись, человек узнает здесь же. None — прочесть не вышло."""
        if not await self.can_send("kwork", chat_id):
            return None
        known = await self.connects_of(chat_id)
        if not force and known and not self.connects_stale(known):
            return known
        async with self._connects_locks.setdefault(chat_id, asyncio.Lock()):
            fresh = await self.connects_of(chat_id)  # пока ждали очереди, другой мог уже прочесть
            if fresh and fresh != known and not self.connects_stale(fresh):
                return fresh
            info = await read_connects(self.sessions, chat_id)
            if isinstance(info, str):
                log.warning("коннекты Kwork не прочитались (чат %s): %s", chat_id, info[:160])
                return known
            log.info(
                "коннекты Kwork (чат %s): %s из %s, пополнение %s",
                chat_id,
                info.left,
                info.total,
                info.refill or "—",
            )
            state = await self.save_connects(
                chat_id, info, told=bool(known and known.get("told")), known=known
            )
            await self.tell_connects(chat_id, known, state)
            return state

    async def connects_startup(self) -> None:
        """Сразу после запуска — остаток коннектов владельца: если они кончились, он узнаёт об этом
        первым сообщением, а не после неудачной отправки."""
        await asyncio.sleep(CONNECTS_START_SEC)
        if self.owner_id is None:
            return
        try:
            await self.refresh_connects(self.owner_id)
        except Exception:  # noqa: BLE001 — уведомление не должно уронить бот
            log.warning("коннекты владельца не прочитались при запуске", exc_info=True)

    @staticmethod
    def connects_line(state: dict) -> str:
        """«0 из 30» — запас коннектов кратко; норма неизвестна — просто остаток."""
        left, total = int(state.get("left", 0)), int(state.get("total", 0))
        return f"{left} из {total}" if total else str(left)

    async def tell_connects(self, chat_id: int, before: dict | None, after: dict) -> None:
        """О переменах с коннектами — по одному разу: кончились, вернулись."""
        empty = int(after.get("left", 1)) <= 0
        pace = await self.connects_pace(chat_id)
        if empty:
            if after.get("told"):
                return
            after["told"] = True
            await self.db.kv_set(f"{CONNECTS_KV}:{chat_id}", after)
            refill = f" {after['refill']}" if after.get("refill") else ""
            await self.say(
                chat_id,
                "🔌 <b>На Kwork кончились коннекты</b> — "
                f"{self.connects_line(after)}. Каждое предложение заказчику стоит один коннект, "
                f"твоя месячная норма — {int(after.get('total', 0))}, и докупить их нельзя. До пополнения "
                "отклик с твоего аккаунта не уйдёт ни сам, ни кнопкой — это не сбой, авто-отклики не "
                "выключаются."
                + (
                    f"\n\nПополнение —{refill}: с этого дня бот снова отправляет сам — по "
                    f"{self.pace_words(pace)} в день. Хочется быстрее или медленнее — «🎛 Режим», "
                    "кнопка темпа."
                    if refill
                    else ""
                ),
            )
        elif before is not None and int(before.get("left", 1)) <= 0:
            after["told"] = False
            await self.db.kv_set(f"{CONNECTS_KV}:{chat_id}", after)
            strict = (
                "\n\n📉 При таком темпе бот отвечает сам только на безупречные заказы — точное "
                "совпадение с анкетой, почти без конкурентов, заказчик действительно нанимает. Остальные "
                "приходят карточками."
                if pace <= SCARCE_PER_DAY
                else ""
            )
            enough = await self.pace_note(after, chat_id)
            following = f"\n\nСледующее пополнение — {after['refill']}." if after.get("refill") else ""
            await self.say(
                chat_id,
                "🔌 <b>Коннекты Kwork восстановились</b> — "
                f"{self.connects_line(after)}. Авто-отклики снова уходят сами: по "
                f"{self.pace_words(pace)} в день, не потраченное за день не сгорает.{enough}"
                + strict
                + following,
            )

    async def spend_connect(self, chat_id: int, *, auto: bool = False) -> None:
        """Отклик с аккаунта ушёл — один коннект потрачен. Авто-отклик к тому же расходует темп
        бота на этот цикл; отклик человека кнопкой — нет: он потратил свой коннект, а не бот."""
        state = await self.connects_of(chat_id)
        if not state:
            return
        state["left"] = max(0, int(state.get("left", 0)) - 1)
        if auto:
            state["auto_spent"] = int(state.get("auto_spent", 0)) + 1
        await self.db.kv_set(f"{CONNECTS_KV}:{chat_id}", state)

    async def connects_ran_out(self, chat_id: int, item: Processed, sender: str) -> None:
        """Автоотправка упёрлась в исчерпанные коннекты: это состояние аккаунта, а не сбой — счёт
        неудач не трогаем и ничего не выключаем. Счётчик перечитываем: в нём дата пополнения."""
        known = await self.connects_of(chat_id)
        state = await self.refresh_connects(chat_id, force=True)
        if state is None:
            # Счётчик не читается — верим странице заказа: коннекты кончились, дата пополнения неизвестна.
            state = {
                **(known or {}),
                "left": 0,
                "checked": datetime.now(MSK).isoformat(timespec="seconds"),
                "told": bool(known and known.get("told")),
            }
            await self.db.kv_set(f"{CONNECTS_KV}:{chat_id}", state)
            await self.tell_connects(chat_id, known, state)
        key = (item.order.platform, item.order.external_id)
        await self.db.mark_delivered(chat_id, [key])
        if known and known.get("told") and int(state.get("left", 0)) <= 0:
            # Человек уже знает о коннектах — короткая строка об этом заказе, с кнопками
            await self.auto_handed(
                chat_id,
                item,
                sender,
                f"на Kwork по-прежнему нет коннектов ({self.connects_line(state)})",
            )

    async def connects_note(self, chat_id: int) -> str:
        """Строка над списком заказов, когда авто-отклик с аккаунта Kwork сейчас не уйдёт."""
        state = await self.connects_of(chat_id)
        if not state:
            return ""
        refill = f", пополнение {state['refill']}" if state.get("refill") else ""
        if self.connects_out(state):
            return (
                f"🔌 Kwork: коннекты исчерпаны ({self.connects_line(state)}{refill}) — отклик с твоего "
                "аккаунта до пополнения не уйдёт."
            )
        left = connects_left_today(state, datetime.now(MSK), await self.connects_pace(chat_id))
        if left == 0:
            return (
                f"🔌 Kwork: коннекты {self.connects_line(state)} · норма на сегодня выбрана — следующий "
                f"авто-отклик завтра, чтобы запаса хватило{refill}."
            )
        return ""

    # --- паузы авто-отправки: как человек, а не очередь ---

    @staticmethod
    def quiet_hours(now: datetime | None = None) -> bool:
        """Ночь по Москве: живой человек в это время чаще спит, чем откликается."""
        hour = (now or datetime.now(MSK)).hour
        return hour >= NIGHT[0] or hour < NIGHT[1]

    def hold(self, sender: str, item: Processed | None = None) -> float:
        """Сколько выждать перед автоотправкой: случайная выдержка, ночью — втрое дольше.

        Обычный авто-отклик на заказ почти без конкурентов не тянет — выдержка «Молнии»: заказчик
        чаще всего нанимает среди первых откликнувшихся, и там важнее успеть.
        """
        quick = sender == "auto_replies" and self.uncrowded(item)
        low, high = self.HOLDS.get("lightning" if quick else sender, (0, 0))
        seconds = random.uniform(low, high)
        return seconds * NIGHT_SLOW if self.quiet_hours() else seconds

    def hourly_cap(self) -> int:
        return AUTO_NIGHT_HOURLY if self.quiet_hours() else AUTO_HOURLY

    def hourly_left(self, chat_id: int, platform: str) -> int:
        """Сколько авто-откликов этому человеку на бирже ещё можно за ближайший час (окно катётся)."""
        now = time.monotonic()
        sent = self._auto_log.setdefault((chat_id, platform), [])
        sent[:] = [stamp for stamp in sent if now - stamp < 3600]
        return self.hourly_cap() - len(sent)

    def cooling(self, chat_id: int, platform: str) -> float:
        """Сколько секунд ещё стоит авто-отправка этого человека на бирже; 0 — не стоит."""
        return max(0.0, self._cooldown.get((chat_id, platform), 0.0) - time.monotonic())

    def reply_reserved(self, chat_id: int, platform: str, external_id: str) -> bool:
        """Не отправлять автоматически, пока человек решает судьбу этого отклика."""
        key = (chat_id, platform, external_id)
        pending = self._pending_send.get(chat_id)
        return (
            chat_id in self._manual_sends
            or (pending is not None and pending["key"] == key[1:])
            or key in self._unconfirmed
            or key in self._cancelled_replies
        )

    async def auto_act(self, chat_id: int, item: Processed) -> str | None:
        """Решает, отправлять ли отклик за этого человека самому, и ставит заказ в очередь.

        Возвращает, кто отправляет — «Молния» или «Авто-отклики»; None — заказ остаётся человеку и
        придёт карточкой. Отбор идёт по оценке под анкету самого человека, отправка — с его входа.
        О поставленном в очередь человек узнает из отчёта отправки, а не списком.
        """
        order = item.order
        key = (chat_id, order.platform, order.external_id)
        if (
            not await self.automation_for(chat_id)
            or self.paused
            or not await self.served(chat_id)  # подписка кончилась — за него ничего не уходит
            or key in self._queued
            or self.reply_reserved(*key)
            or order.platform not in SEND_PLATFORMS
            or not await self.can_send(order.platform, chat_id)
        ):
            return None
        auto = await self.person_auto(chat_id)
        sender = None
        if auto.lightning and self.lightning_eligible(item, auto):
            sender = "lightning"
        elif (
            auto.auto_replies
            and await self.person_mode(chat_id) == "auto"
            and self.auto_eligible(item, auto)
        ):
            sender = "auto_replies"
        if sender is None:
            return None
        if (order.platform, order.external_id) in await self.replied_keys(chat_id):
            return None  # человек уже откликнулся сам
        if not await self.connects_allow(chat_id):
            return None  # коннекты исчерпаны или норма на сегодня выбрана: отклик придёт карточкой
        if await self.connects_tight(chat_id) and not self.scarce_ok(item):
            return None  # коннект один в день: уйдёт только на безупречный заказ, этот — карточкой
        if self.cooling(chat_id, order.platform):
            return None  # после неудачи авто-отправка на этой бирже подождёт — заказ придёт карточкой
        if self.replies_left(chat_id, order.platform) <= 0 or self.hourly_left(chat_id, order.platform) <= 0:
            return None  # лимит за сутки или за час выбран: придёт карточкой, отправит сам
        window = self.registry.fresh_window(order.platform) if self.registry else None
        if window is None or window > AUTO_FRESH_SEC:
            return None  # биржу давно не читали: заказ мог висеть часами
        if key in self._queued or self.reply_reserved(*key):
            return None  # пока проверяли, человек открыл форму
        self._queued.add(key)
        self._outbox.put_nowait((chat_id, item, sender))
        return sender

    # --- авто-отправка откликов: «Молния» и «Авто-отклики» ---

    def lightning_eligible(self, item: Processed, auto: AutoConfig) -> bool:
        """Заказ, на который «Молния» может ответить сама — без показа человеку.

        Строже авто-откликов: соответствие анкете от lightning_min_fit, мало конкурентов,
        бюджет не копеечный.
        """
        assessment, order = item.assessment, item.order
        if (
            assessment is None
            or order.platform not in SEND_PLATFORMS
            or not self.auto_eligible(item, auto)
        ):
            return False
        offers = order.raw.get("offers")
        budget = order.in_rub(order.budget_min)
        return (
            assessment.fit >= auto.lightning_min_fit
            and (offers is None or offers <= auto.lightning_max_offers)
            and budget is not None
            and budget >= auto.lightning_min_budget  # в рублях: порог один на все валюты
        )

    async def sender_loop(self) -> None:
        """Разбирает очередь автоотправок по одному заказу — не сразу.

        Каждый заказ сначала выдерживает свой срок (человек читает, думает, пишет), а между
        отправками — общая пауза. Раньше срока уходят те, у кого срок раньше: «Молния» не ждёт
        позади обычного отклика с длинной выдержкой.
        """
        waiting: list[tuple[float, int, tuple]] = []  # (когда пора, номер, (чат, заказ, кто шлёт))
        getter: asyncio.Task | None = None  # следующий заказ из очереди, если он уже ждёт там
        number = 0
        try:
            while True:
                if getter is None:
                    getter = asyncio.ensure_future(self._outbox.get())
                delay = max(0.0, waiting[0][0] - time.monotonic()) if waiting else None
                done, _ = await asyncio.wait({getter}, timeout=delay)
                if getter in done:
                    job = getter.result()
                    getter = None
                    number += 1
                    heapq.heappush(waiting, (time.monotonic() + self.hold(job[2], job[1]), number, job))
                    continue
                _, _, (chat_id, item, sender) = heapq.heappop(waiting)
                key = (chat_id, item.order.platform, item.order.external_id)
                try:
                    idle = time.monotonic() - self._last_auto
                    wait = AUTO_GAP + random.uniform(0, AUTO_JITTER) - idle
                    if self._last_auto and wait > 0:
                        await asyncio.sleep(wait)
                    await self.auto_send(chat_id, item, sender)
                except Exception:  # noqa: BLE001 — одна неудача не должна остановить очередь
                    log.exception("автоотправка не справилась с заказом %s", key[1:])
                    try:
                        await self.auto_failed(
                            chat_id, item, sender, "сбой внутри бота — подробности в /logs"
                        )
                    except Exception:  # noqa: BLE001 — рассказать о неудаче важнее, чем упасть
                        log.exception("не получилось рассказать о неудаче автоотправки")
                finally:
                    self._queued.discard(key)
        except asyncio.CancelledError:
            if getter is not None:
                getter.cancel()  # бот остановился: ждущий задачу больше никому не нужен
            raise

    async def auto_send(self, chat_id: int, item: Processed, sender: str) -> None:
        """Одна автоотправка. Удача — человеку карточка и отчёт; неудача — карточка и что не так."""
        platform, external_id = item.order.platform, item.order.external_id
        title = PLATFORM_TITLES.get(platform, platform)
        key = (platform, external_id)
        if self.reply_reserved(chat_id, *key):
            return
        order = await self.db.get_order(platform, external_id)
        if order is None or self.pipeline.gone(order) or key in await self.replied_keys(chat_id):
            return  # закрылся, пока ждал, или человек уже отправил сам
        if platform == "kwork" and not await self.can_send(platform, chat_id):
            return  # пока ждал, Kwork запросил новый вход
        if platform == "kwork" and self.pipeline.filters.budget_failure(order):
            return
        if self.replies_left(chat_id, platform) <= 0 or self.hourly_left(chat_id, platform) <= 0:
            return  # лимит за сутки или за час выбран: это не неудача, карточка придёт списком
        if self.cooling(chat_id, platform):
            # пока ждал, другая автоотправка на этой бирже не удалась — дёргать её сейчас не время
            reason = f"авто-отправка на {title} на паузе до {self.pause_until(chat_id, platform)}"
            await self.auto_handed(chat_id, item, sender, reason)
            return
        if not await self.connects_allow(chat_id):
            # пока ждал, коннекты кончились или ушла сегодняшняя норма — беречь месячный запас
            connects = await self.connects_of(chat_id) or {}
            reason = (
                "на Kwork кончились коннекты"
                if int(connects.get("left", 1)) <= 0
                else "норма коннектов на сегодня выбрана — беречь месячный запас, следующий сам уйдёт завтра"
            )
            await self.auto_handed(chat_id, item, sender, reason)
            return
        auto = await self.person_auto(chat_id)
        mode = await self.person_mode(chat_id)
        allowed = auto.lightning if sender == "lightning" else auto.auto_replies and mode == "auto"
        if not allowed or self.paused or mode == "off" or not await self.served(chat_id):
            return  # пока ждал в очереди — человек выключил или подписка кончилась
        stored, problem = await self.draft_for_send(order, chat_id)
        if stored is None:
            # До биржи дело не дошло. Перегрузка модели не должна отключать автоотклики.
            await self.auto_handed(
                chat_id, item, sender, esc(problem or "не получилось подготовить текст отклика")
            )
            return
        if self.reply_reserved(chat_id, *key) or key in await self.replied_keys(chat_id):
            return
        self._last_auto = time.monotonic()
        result = await self.send_offer(chat_id, order, stored["text"])
        if result.sent:
            self._auto_fails[chat_id] = 0
            self.count_reply(chat_id, platform)
            await self.mark_replied(chat_id, platform, external_id, auto=True)
            await self.db.mark_delivered(chat_id, [key])
            await self.say(
                chat_id,
                AUTO_SENT[sender] + order_card(item, markup=True),
                reply_markup=await self.card_buttons(item, chat_id),
            )
            await self.send_shot(chat_id, result)  # снимок формы: что реально ушло на биржу
            return
        if result.unconfirmed:
            # Кнопку нажали, а чем Kwork подтверждает отправку, бот не понял — решает человек.
            self._auto_unconfirmed.add((chat_id, platform, external_id))
            await self.report_send(chat_id, order, result)
            return
        if result.no_connects:
            await self.connects_ran_out(chat_id, item, sender)  # состояние аккаунта, а не сбой
            return
        await self.send_shot(chat_id, result)
        if result.closed:
            await self.auto_closed(chat_id, item, sender)  # заказ закрылся — отправка тут ни при чём
            return
        await self.auto_failed(chat_id, item, sender, result.text)

    async def auto_closed(self, chat_id: int, item: Processed, sender: str) -> None:
        """Заказ закрылся, пока ждал своей очереди: рассказать — и не считать неудачей."""
        title = PLATFORM_TITLES.get(item.order.platform, item.order.platform)
        log.info(
            "заказ закрылся, пока ждал автоотправки: %s", (item.order.platform, item.order.external_id)
        )
        await self.say(
            chat_id,
            f"ℹ️ <b>{AUTO_SWITCHES[sender]} не {'отправила' if sender == 'lightning' else 'отправили'} "
            f"отклик</b> — «{esc(item.order.title[:70])}»: заказ на {title} уже закрыт, отклики не "
            "принимаются. Это не сбой — авто-отправка работает дальше.",
        )

    async def auto_handed(self, chat_id: int, item: Processed, sender: str, reason: str) -> None:
        """Пока заказ ждал очереди, отправить его самому стало нельзя — он остаётся человеку с кнопками.

        Это не неудача: ничего не считаем и ничего не выключаем. Заказ уже показан здесь, поэтому
        список заказов его больше не повторит.
        """
        await self.db.mark_delivered(chat_id, [(item.order.platform, item.order.external_id)])
        await self.say(
            chat_id,
            f"⏸ <b>{AUTO_SWITCHES[sender]} не {'стала' if sender == 'lightning' else 'стали'} "
            f"отправлять отклик</b> — «{esc(item.order.title[:70])}»:\n{reason}. Откликни сам кнопкой "
            "📤 или подожди.",
            reply_markup=await self.card_buttons(item, chat_id),
        )

    def pause_until(self, chat_id: int, platform: str) -> str:
        """До которого часа стоит авто-отправка — строкой «14:30»; пусто, если не стоит."""
        pause = self.cooling(chat_id, platform)
        return f"{datetime.now(MSK) + timedelta(seconds=pause):%H:%M}" if pause else ""

    async def auto_failed(self, chat_id: int, item: Processed, sender: str, reason: str) -> None:
        """Автоотправка не удалась: заказ остаётся человеку с кнопками — отправит сам или разберётся.

        Лестница (PAUSES): первая неудача — пауза на полчаса-час, вторая подряд — на три-шесть часов,
        и авто-отправка возвращается сама; удачная отправка счёт обнуляет. Третья подряд выключает
        её: молотить вслепую нельзя, — и «🏠 Главное» напоминает об этом, пока человек не включит.
        """
        if item.order.platform == "kwork" and await self.kwork_login_lost(chat_id, reason):
            await self.say(
                chat_id,
                "🔐 Kwork просит войти заново. Отклик не отправлен. "
                "Открой «🌐 Биржи» → Kwork → «🔓 Войти». После проверки входа "
                "автоотклики продолжатся для новых заказов.",
                reply_markup=await self.card_buttons(item, chat_id),
            )
            return
        fails = self._auto_fails.get(chat_id, 0) + 1
        self._auto_fails[chat_id] = fails
        platform = item.order.platform
        title = PLATFORM_TITLES.get(platform, platform)
        log.warning("авто-отправка не удалась (%s, %s-я подряд): %s", platform, fails, reason)
        text = (
            f"⚠️ <b>{AUTO_SWITCHES[sender]} не "
            f"{'смогла' if sender == 'lightning' else 'смогли'} отправить отклик</b> — "
            f"«{esc(item.order.title[:70])}»:\n{esc(reason[:300])}"
        )
        if fails >= MAX_AUTO_FAILS:
            auto = await self.person_auto(chat_id)
            auto.lightning = auto.auto_replies = False
            await self.save_person_auto(chat_id, auto)
            await self.db.kv_set(f"{AUTO_STOPPED_KV}:{chat_id}", True)
            text += (
                f"\n\nЭто {fails}-я неудача подряд — выключил авто-отправку («Молнию» и "
                "«Авто-отклики»). Посмотри, что не так, и включи обратно в «🎛 Режим»."
            )
        else:
            minutes = PAUSES[min(fails, len(PAUSES)) - 1]
            rest = random.uniform(*minutes) * 60
            self._cooldown[(chat_id, platform)] = time.monotonic() + rest
            until = datetime.now(MSK) + timedelta(seconds=rest)
            lead = "Авто-отправка" if fails == 1 else f"Это уже {fails}-я подряд, и авто-отправка"
            text += (
                f"\n\n{lead} на {title} подождёт до {until:%H:%M} и вернётся сама: если биржа "
                "придирчива, лишний отклик следом только навредит. Откликни сам кнопкой 📤."
            )
        await self.say(chat_id, text, reply_markup=await self.card_buttons(item, chat_id))

    async def auto_line(self, chat_id: int) -> str | None:
        """Состояние авто-отправки этого человека одной строкой — для «🏠 Главное» и «📊 Состояние».

        Режим «Авто» с выключенными авто-откликами — это тоже состояние: человек должен видеть, почему
        бот молчит, а не думать, что тот отправляет. В ручном режиме выключенные переключатели —
        не новость, и строки нет.
        """
        if not await self.automation_for(chat_id):
            return None
        auto = await self.person_auto(chat_id)
        if not auto.lightning and not auto.auto_replies:
            if await self.db.kv_get(f"{AUTO_STOPPED_KV}:{chat_id}", False):
                return AUTO_STOPPED_HINT
            if await self.person_mode(chat_id) == "auto":
                return AUTO_OFF_HINT
        switched = {
            "lightning": auto.lightning,
            "auto_replies": auto.auto_replies and await self.person_mode(chat_id) == "auto",
        }
        names = [
            title
            for name, title in (("lightning", "Молния"), ("auto_replies", "Авто-отклики"))
            if switched[name]
        ]
        if not names:
            return None
        limit = self.config.auto.max_daily_replies
        joined = " и ".join(names)
        if not await self.can_send("kwork", chat_id):
            waiting = "ждёт" if len(names) == 1 else "ждут"
            return f"⚡ {joined}: {waiting} входа на Kwork — панель «🌐 Биржи»"
        sent = limit - self.replies_left(chat_id, "kwork")
        pause = self.pause_until(chat_id, "kwork")
        if self.paused or await self.person_mode(chat_id) == "off":
            state = "стоит на паузе"
        elif pause:
            state = f"отдыхает до {pause} после неудачи"
        else:
            state = "работает" if len(names) == 1 else "работают"
        connects = await self.connects_of(chat_id)
        line = f"⚡ {joined}: {state} · сегодня отправлено {sent} из {limit}"
        if connects:
            # На Kwork каждый авто-отклик стоит коннект — месячный запас важнее суточного лимита.
            stock = f"коннекты {self.connects_line(connects)}"
            if self.connects_out(connects):
                refill = f", пополнение {connects['refill']}" if connects.get("refill") else ""
                line = f"⚡ {joined}: ждут коннекты Kwork ({self.connects_line(connects)}{refill})"
            else:
                left = connects_left_today(connects, datetime.now(MSK), await self.connects_pace(chat_id))
                norm = f"сегодня ещё {left}" if left else "норма на сегодня выбрана"
                line += f" · {stock}, {norm}"
        return line

    # --- раздача списков ---

    async def user_notify_mode(self, chat_id: int) -> str:
        """Персональный режим уведомлений: all / best / muted."""
        return await self.db.kv_get(f"{USER_MODE_KV}:{chat_id}", "all")

    async def note_paused(self, chat_id: int) -> None:
        """Человек поставил уведомления на паузу — запомнить когда: отсюда считаются напоминания."""
        await self.db.kv_set(f"{MUTED_AT_KV}:{chat_id}", time.time())
        await self.db.kv_delete(f"{PAUSE_REMIND_KV}:{chat_id}")

    async def note_unpaused(self, chat_id: int) -> None:
        """Пауза снята — напоминать больше не о чем."""
        await self.db.kv_delete(f"{MUTED_AT_KV}:{chat_id}")
        await self.db.kv_delete(f"{PAUSE_REMIND_KV}:{chat_id}")

    async def remind_paused(self, chat_id: int, waiting: int) -> None:
        """Человек на «🔕 Пауза» и может о ней забыть: раз в сутки — одно сообщение с кнопкой возврата.

        Паузу поставили до этой правки, без отметки времени: когда она началась, подсказывает
        последняя разосланная карточка — до паузы человек их получал. Такого не было вовсе —
        считаем от сих пор.
        """
        now = time.time()
        last = await self.db.kv_get(f"{PAUSE_REMIND_KV}:{chat_id}")
        if isinstance(last, int | float) and now - last < PAUSE_REMIND_SEC:
            return
        since = await self.db.kv_get(f"{MUTED_AT_KV}:{chat_id}")
        if not isinstance(since, int | float):
            latest = await self.db.last_delivered(chat_id)
            try:
                since = datetime.fromisoformat(latest).timestamp() if latest else now
            except ValueError:
                since = now
            await self.db.kv_set(f"{MUTED_AT_KV}:{chat_id}", since)
        if now - since < PAUSE_REMIND_SEC:
            return  # о паузе уже написали при включении — сутки не напоминаем
        await self.db.kv_set(f"{PAUSE_REMIND_KV}:{chat_id}", now)
        count = f"не меньше {waiting} заказов" if waiting >= 40 else _orders(waiting)
        await self.say(
            chat_id, PAUSE_REMINDER.format(count=count), reply_markup=notify_keyboard("muted")
        )

    async def show_notify(self, chat_id: int, answer) -> None:
        mode = await self.user_notify_mode(chat_id)
        await answer(
            "🔔 <b>Твой режим уведомлений</b> — что присылать лично тебе:\n\n"
            "📥 <b>Все заказы</b> — дайджест по каждому кругу скана.\n"
            "⭐ <b>Только лучшие</b> — заказы, к которым уже есть отклик (⭐ от 6, "
            "ясное ТЗ).\n"
            "🔕 <b>Пауза</b> — ничего не присылать. Открытые заказы — по кнопке «📚 Заказы»; "
            "в дайджест они вернутся, когда включишь «Все» или «Лучшие». Раз в сутки напомню "
            "одной строкой, что пауза включена.",
            reply_markup=notify_keyboard(mode),
        )

    async def cmd_notify(self, message: Message) -> None:
        await self.show_notify(message.chat.id, message.answer)

    # --- «🏠 Главное» ---

    async def home_text(self, chat_id: int) -> tuple[str, bool]:
        """Экран «🏠 Главное»: что ждёт человека прямо сейчас. (Текст, уведомления на паузе?)"""
        live = await self.live_orders(chat_id)
        ready = len(await self.sendable_keys(chat_id, live))
        muted = await self.user_notify_mode(chat_id) == "muted"
        lines = [
            f"🏠 <b>Главное</b> — {datetime.now(MSK):%d.%m %H:%M}",
            f"🔔 Уведомления: {NOTIFY_TITLES[await self.user_notify_mode(chat_id)]}",
            f"📚 Открытых заказов: {len(live)}",
        ]
        lines.append(
            f"✍️ Готовы к отклику: {ready}"
            if ready
            else "✍️ Готовых к отправке нет — нажми «✍️ отклик» у заказа, черновик пишется минуту."
        )
        lines.append(f"📤 Твои отклики: {len(await self.replied_keys(chat_id))}")
        # Придуманные кворки ждут его кнопки: без строки на «Главном» одиннадцать кворков стояли
        # с 12 декабря и человек о них не вспоминал.
        kworks = len(await self.market_waiting(KW, chat_id))
        if kworks:
            step = " — поставь всех кнопкой ниже" if await self.can_send("kwork", chat_id) else ""
            where = "" if step else " — открой «🛒 Кворки»"
            lines.append(f"🛒 Кворки: {_kworks(kworks)} ждут решения{where}{step}")
        waiting = len(await self.waiting_of(chat_id))
        if waiting:
            lines.append(f"💬 Ждут ответа заказчики: {_orders(waiting)} — открой «💬 Чат с заказчиком»")
        inwork = await self.inwork_items(chat_id)
        if inwork:
            lines.append(f"🧑‍💻 Заказы в работе: {_orders(len(inwork))}")
        auto = await self.auto_line(chat_id)
        if auto:
            lines.append(auto)
        jobs = {status: await self.db.job_count(status) for status in ("running", "ready", "review")}
        lines.append(
            f"🛠 Работы: {jobs['running']} в работе · {jobs['ready']} готовы · "
            f"{jobs['review']} с замечаниями"
        )
        # Что советует ассистент — строкой на экране: видно, чем заняться сейчас.
        lines.append(f"🧭 Ассистент: {esc((await self.assistant_step(chat_id)).title)}")
        return "\n".join(lines), muted

    async def cmd_home(self, message: Message) -> None:
        text, muted = await self.home_text(message.chat.id)
        # Сводка приходит вечером сама, но владельцу доступна и в любой момент — за кнопкой.
        # На кнопках разделов — сколько там сейчас ждёт человека; ждущие кворки ставятся отсюда же.
        items = await self.inwork_items(message.chat.id)
        kworks = len(await self.market_waiting(KW, message.chat.id))
        await message.answer(
            text,
            reply_markup=home_keyboard(
                muted,
                summary=self.is_owner(message.chat.id),
                waiting=len(await self.waiting_of(message.chat.id)),
                inwork=len(items),
                side=sum(item.platform == SIDE for item in items),
                publish=kworks if await self.can_send("kwork", message.chat.id) else 0,
            ),
        )

    async def cb_home(self, callback: CallbackQuery) -> None:
        """Кнопки экрана «🏠 Главное»: тот же экран командой, но в ответ на нажатие."""
        action = (callback.data or "").split(":", 1)[1]
        chat_id = callback.from_user.id
        await callback.answer()
        answer = self.answer_to(chat_id, callback.message)
        if action == "orders":
            await self.show_orders(chat_id, answer)
        elif action == "reply":
            await self.show_orders(chat_id, answer, ready_only=True)
        elif action == "jobs":
            await self.show_jobs(chat_id, answer)
        elif action == "notify":
            await self.show_notify(chat_id, answer)
        elif action == "inwork":
            await self.show_inwork(chat_id, answer)
        elif action in ("chats", "waiting"):  # «Ждут ответа» — прежняя кнопка, ведёт в те же чаты
            await self.show_chats(chat_id, answer)
        elif action == "side":
            await self.show_side(chat_id, answer)
        elif action == "publish":  # «✅ Поставить все на Kwork» — прямо с «Главного»
            await self.publish_all(chat_id, answer=answer)
        elif action == "summary":
            if self.is_owner(chat_id):
                await answer(await self.summary_text())

    async def cmd_inwork(self, message: Message) -> None:
        await self.show_inwork(message.chat.id, message.answer)

    async def cmd_chats(self, message: Message) -> None:
        await self.show_chats(message.chat.id, message.answer)

    async def cmd_side(self, message: Message) -> None:
        await self.show_side(message.chat.id, message.answer)

    def answer_to(self, chat_id: int, message: Message | None):
        """Куда отвечать обработчику кнопки: в то же сообщение, а его нет — новым сообщением."""

        async def send(text: str, reply_markup=None) -> None:
            await self.bot.send_message(chat_id, text, reply_markup=reply_markup)

        return message.answer if isinstance(message, Message) else send

    async def cb_notify(self, callback: CallbackQuery) -> None:
        mode = (callback.data or "").split(":", 1)[1]
        if mode not in NOTIFY_MODES:
            await callback.answer()
            return
        chat_id = callback.from_user.id
        await self.db.kv_set(f"{USER_MODE_KV}:{chat_id}", mode)
        if mode == "muted":
            await self.note_paused(chat_id)
        else:
            await self.note_unpaused(chat_id)
        if isinstance(callback.message, Message):
            try:
                await callback.message.edit_text(
                    "🔔 <b>Твой режим уведомлений</b>",
                    reply_markup=notify_keyboard(mode),
                )
            except Exception:  # noqa: BLE001
                log.warning("не обновилась панель уведомлений", exc_info=True)
        await callback.answer("Готово: " + NOTIFY_TITLES[mode])
        if mode == "muted":
            # Ответ на нажатие исчезает через секунды, и человек забывает, что молчит сам.
            await self.bot.send_message(chat_id, PAUSE_ON, reply_markup=notify_keyboard("muted"))

    async def deliver(self) -> int:
        """Отобранные заказы — каждому, кому их ещё не показывали."""
        delivered = 0
        for chat_id in await self.audience():
            if await self.user_notify_mode(chat_id) == "muted":
                # личная пауза: заказы остаются копиться; кто о паузе мог забыть — тем напоминание
                waiting = await self.db.undelivered(chat_id, self.config.deliver_hours)
                if waiting:
                    await self.remind_paused(chat_id, len(waiting))
                continue
            rows = await self.db.undelivered(chat_id, self.config.deliver_hours)
            if not rows:
                continue
            if self._queued:
                # Стоит в очереди автоотправки: о нём человек узнает из отчёта отправки, а не списком.
                rows = [
                    row
                    for row in rows
                    if (chat_id, row["platform"], row["external_id"]) not in self._queued
                ]
                if not rows:
                    continue
            # За время паузы или перегрузки модели заказ мог закрыться, а пользователь мог его
            # скрыть: мёртвые ссылки не шлём, а помечаем как показанные — иначе они будут ждать
            # в очереди до конца окна выдачи.
            hidden = {tuple(key) for key in await self.db.kv_get(f"hidden:{chat_id}", [])}
            alive, skipped = [], []
            for row in rows:
                order = order_from_row(row)
                key = (order.platform, order.external_id)
                stale = key in hidden or self.pipeline.gone(order) or self.pipeline.outdated(order)
                (skipped if stale else alive).append(row)
            if skipped:
                await self.db.mark_delivered(
                    chat_id, [(row["platform"], row["external_id"]) for row in skipped]
                )
            rows = alive
            if not rows:
                continue
            keys = [(row["platform"], row["external_id"]) for row in rows]
            items = [await self.own_view(chat_id, Processed.from_row(row)) for row in rows]
            best = await self.user_notify_mode(chat_id) == "best"
            if best:
                items = [
                    item for item in items
                    if item.has_draft and item.assessment is not None and item.assessment.fit >= 6
                ]
            if chat_id != self.owner_id:
                # Скан пишет черновики под анкету владельца. Пользователю — под его собственную:
                # список уходит сразу, готовые отклики приезжают за ним карточками.
                listed = not best and len(items) > 1
                if listed and not await self.send_list(chat_id, items):
                    continue  # Telegram не принял список, оставляем его на следующий круг
                if listed:
                    await self.db.mark_delivered(chat_id, keys)
                ready = await self.draft_for_user(chat_id, rows, best=best)
                if not listed:
                    if not best and not ready and not await self.send_list(chat_id, items):
                        continue
                    await self.db.mark_delivered(chat_id, keys)
                delivered += len(rows)
                await self.stats.bump("shown", len(rows) if not best else ready)
                continue
            if not items:
                continue
            try:
                await self.send_digest(chat_id, items)
                self._delivery_fails[chat_id] = 0
            except Exception:  # noqa: BLE001 — чат недоступен или сообщение не ушло
                log.exception("не отправился список заказов чату %s", chat_id)
                fails = self._delivery_fails.get(chat_id, 0) + 1
                self._delivery_fails[chat_id] = fails
                if fails < MAX_DELIVERY_FAILS:
                    continue  # попробуем снова в следующем круге
            await self.db.mark_delivered(chat_id, keys)
            delivered += len(rows)
            await self.stats.bump("shown", len(rows))
        return delivered

    async def send_list(self, chat_id: int, items: list[Processed]) -> bool:
        """Список заказов (или одна карточка); False — сообщение не ушло, чат недоступен."""
        try:
            await self.send_digest(chat_id, items)
            self._delivery_fails[chat_id] = 0
            return True
        except Exception:  # noqa: BLE001 — чат недоступен или сообщение не ушло
            log.exception("не отправился список заказов чату %s", chat_id)
            self._delivery_fails[chat_id] = self._delivery_fails.get(chat_id, 0) + 1
            return False

    async def user_drafts_left(self, chat_id: int) -> int:
        """Сколько черновиков этому пользователю ещё напишет скан за сегодня (лимит бесплатной модели)."""
        spent = await self.db.kv_get(f"{USER_DRAFTS_KV}:{chat_id}", {})
        today = datetime.now().strftime("%Y%m%d")
        if not isinstance(spent, dict) or spent.get("date") != today:
            return self.config.engine.user_drafts_per_day
        return max(0, self.config.engine.user_drafts_per_day - int(spent.get("count", 0)))

    async def count_user_draft(self, chat_id: int) -> None:
        spent = await self.db.kv_get(f"{USER_DRAFTS_KV}:{chat_id}", {})
        today = datetime.now().strftime("%Y%m%d")
        fresh = not isinstance(spent, dict) or spent.get("date") != today
        count = 1 if fresh else int(spent.get("count", 0)) + 1
        await self.db.kv_set(f"{USER_DRAFTS_KV}:{chat_id}", {"date": today, "count": count})

    async def has_own_draft(self, chat_id: int, order: Order) -> bool:
        """У этого человека уже есть действующий черновик по заказу (ТЗ после него не меняли)."""
        stored = await self.db.get_proposal(order.platform, order.external_id, str(chat_id))
        if not self.own_draft(chat_id, stored) or not stored["text"]:
            return False
        return not (await self.tz.get(chat_id, order.platform, order.external_id)).stale

    async def draft_for_user(self, chat_id: int, rows: list[dict], *, best: bool) -> int:
        """Черновики под анкету пользователя — по очереди, свежими вперёд, в пределах лимитов.
        Возвращает, сколько заказов уже объяснены карточкой с откликом или встали в очередь
        автоотправки (о тех человек узнает из отчёта).

        Список заказов ему уже ушёл, поэтому перегруженная модель не молчит в ответ, а просто
        оставляет карточку без черновика: его напишет кнопка «✍️». В режиме «только лучшие» список
        не шлётся — карточка приходит лишь при оценке не ниже 6. У кого включена авто-отправка,
        подходящий заказ уходит сам — с его входа, под его анкету.
        """
        if not self.pipeline.chain.ready:
            return 0
        persona = await self.persona(chat_id)
        budget = min(self.config.engine.user_drafts_per_scan, await self.user_drafts_left(chat_id))
        sending = await self.auto_sender_on(chat_id)  # включена ли для него авто-отправка
        shown = queued = 0
        # Быстрые заказы — первыми: оценку заказа хранит решение скана, она одна на всех.
        for row in sorted(rows, key=lambda row: rank(Processed.from_row(row))):
            if self.paused:
                break
            order = order_from_row(row)
            if self.pipeline.gone(order):
                continue
            if order.platform == "kwork" and await self.connects_gone(chat_id):
                continue  # коннекты исчерпаны: письмо подождёт пополнения
            ready = await self.has_own_draft(chat_id, order)
            if ready and not sending:
                continue
            if not ready:
                if budget <= 0:
                    continue  # лимит черновиков на этот круг выбран
                budget -= 1
                await self.count_user_draft(chat_id)
            done = await self.draft_for(order, chat_id, persona, redo=False)
            if isinstance(done, str):
                log.info("пользователю %s черновик не написался: %s", chat_id, done[:90])
                continue
            if await self.auto_act(chat_id, done):
                queued += 1
                continue  # отправляю сам — о нём он узнает из отчёта отправки
            if best and (done.assessment is None or done.assessment.fit < 6 or done.declined):
                continue
            edit = await self.tz.get(chat_id, order.platform, order.external_id)
            try:
                await self.bot.send_message(
                    chat_id,
                    order_card(done, markup=True, tz_note=tz_note(edit)),
                    reply_markup=await self.card_buttons(done, chat_id),
                )
            except Exception:  # noqa: BLE001 — чат недоступен; черновик сохранён, кнопка «✍️» его найдёт
                log.warning("не ушла карточка с черновиком чату %s", chat_id, exc_info=True)
                continue
            shown += 1
        return shown + queued

    async def ready_keys(self, chat_id: int, items: list[Processed]) -> set[str]:
        """Заказы, чей черновик уже написан под анкету этого пользователя.

        Устаревшие — написанные до того, как человек поправил ТЗ, — не считаются готовыми.
        """
        stale = await self.stale_drafts(chat_id)
        keys = set()
        if chat_id == self.owner_id:
            keys |= {
                order_key(item)
                for item in items
                if item.has_draft and (item.order.platform, item.order.external_id) not in stale
            }
        for platform, external_id in await self.db.drafts_of(chat_id):
            if (platform, external_id) not in stale:
                keys.add(f"{platform}:{external_id}")
        return keys

    async def send_digest(
        self, chat_id: int, items: list[Processed], title: str = "", note: str = ""
    ) -> None:
        """Один заказ — полной карточкой, несколько — списком со страницами.

        В списке первыми стоят быстрые заказы — работы на пару часов.

        title и note — свой заголовок и строка под ним (у «📚 Заказы» — «открыты сейчас» и
        напоминание про паузу уведомлений); по умолчанию — «📡 Заказы — время». Без своей строки
        под заголовком встаёт состояние коннектов Kwork, если отклик с аккаунта сейчас не уйдёт.
        """
        items = sorted(items, key=rank)
        if len(items) == 1:
            item = items[0]
            note_text = note or await self.connects_note(chat_id)
            await self.bot.send_message(
                chat_id,
                (f"{note_text}\n\n" if note_text else "") + order_card(item, markup=True),
                reply_markup=await self.card_buttons(item, chat_id, items=items),
            )
            return
        digest_id = uuid.uuid4().hex[:8]
        self._pages[digest_id] = {
            "chat": chat_id,
            "pages": split_pages(items, PAGE_SIZE),
            "title": title,
            "note": note or await self.connects_note(chat_id),
        }
        while len(self._pages) > KEEP_DIGESTS:
            self._pages.pop(next(iter(self._pages)))
        await self._send_page(digest_id, 0)

    async def render_page(self, digest_id: str, page: int) -> tuple[str, InlineKeyboardMarkup] | None:
        digest = self._pages.get(digest_id)
        if digest is None or not 0 <= page < len(digest["pages"]):
            return None
        pages: list[list[Processed]] = digest["pages"]
        items = pages[page]
        start = sum(len(chunk) for chunk in pages[:page])
        return (
            digest_page(
                items,
                page,
                len(pages),
                start,
                title=digest.get("title", ""),
                note=digest.get("note", ""),
            ),
            digest_keyboard(
                digest_id,
                page,
                len(pages),
                items,
                start,
                await self.ready_keys(digest["chat"], items),
                await self.sendable_keys(digest["chat"], items),
            ),
        )

    async def sendable_keys(self, chat_id: int, items: list[Processed]) -> set[str]:
        """Заказы, которые можно отправить на биржу прямо из списка кнопкой 📤.

        Черновик готов и без замечаний контроля, этот человек ещё не откликался, а вход на
        биржу у него подтверждён. С замечаниями — только через карточку: текст надо прочитать.
        """
        allowed = {item.order.platform for item in items}
        for platform in list(allowed):
            if not await self.can_send(platform, chat_id):
                allowed.discard(platform)
        if "kwork" in allowed and await self.connects_gone(chat_id):
            allowed.discard("kwork")  # коннекты исчерпаны: кнопка 📤 в списке не нужна
        if not allowed:
            return set()
        replied = await self.replied_keys(chat_id)
        stale = await self.stale_drafts(chat_id)
        return {
            order_key(item)
            for item in items
            if item.order.platform in allowed
            and item.has_draft
            and (item.order.platform, item.order.external_id) not in stale
            and item.declined is None
            and not item.assessment.problems
            and (item.order.platform, item.order.external_id) not in replied
            and (chat_id, item.order.platform, item.order.external_id) not in self._queued  # шлёт сам
        }

    async def _send_page(self, digest_id: str, page: int) -> None:
        rendered = await self.render_page(digest_id, page)
        chat_id = self._pages.get(digest_id, {}).get("chat")
        if rendered and chat_id is not None:
            text, keyboard = rendered
            await self.bot.send_message(chat_id, text, reply_markup=keyboard)

    async def cb_page(self, callback: CallbackQuery) -> None:
        """Листание списка: страница заменяется в том же сообщении."""
        parts = (callback.data or "").split(":")
        if len(parts) != 3:
            await callback.answer()
            return
        digest = self._pages.get(parts[1])
        if parts[2] == "stay" or digest is None:
            await callback.answer("Список устарел — открой «📚 Заказы»" if digest is None else "")
            return
        rendered = await self.render_page(parts[1], int(parts[2]))
        if (
            rendered is not None
            and isinstance(callback.message, Message)
            and callback.message.chat.id == digest["chat"]
        ):
            try:
                await callback.message.edit_text(rendered[0], reply_markup=rendered[1])
            except Exception:  # noqa: BLE001 — сообщение могли удалить
                log.warning("не перелистнулась страница списка", exc_info=True)
        await callback.answer()

    # --- отклик ---

    async def draft_for(self, order, chat_id: int, persona: Persona, *, redo: bool) -> Processed | str:
        """Карточка с откликом под анкету пользователя; строка — если не получилось."""
        order, edit = await self.order_tz(chat_id, order)  # отклик — по ТЗ, как его видит этот человек
        stored = await self.db.get_proposal(order.platform, order.external_id, str(chat_id))
        if (
            not redo
            and stored
            and stored["persona_key"] == str(chat_id)
            and stored["text"]
            and not edit.stale
        ):
            # Черновик под эту анкету уже писали — берём готовый, без нового вызова модели.
            row = await self.db.get_order_full(order.platform, order.external_id)
            item = Processed.from_row(row) if row else Processed(order, Verdict(True, "", "medium", (), True))
            item.declined, item.note = None, None
            if stored.get("decision"):
                item.assessment = Assessment.from_dict(stored["decision"])
            else:
                item.assessment = item.assessment or Assessment()
                item.assessment.proposal = stored["text"]
            item.assessment.can_execute = True
            return item
        previous = await self.db.recent_proposals(persona_key=str(chat_id))
        if redo and stored and stored["text"]:
            previous = previous + [stored["text"]]
        try:
            assessment = await assess_and_propose(
                self.pipeline.chain,
                order,
                persona.as_text(),
                previous,
                insist=True,
                with_cases=bool(persona.cases),
                price_level=await self.price_level(chat_id),
            )
        except EngineBusy:
            return (
                "Модель сейчас перегружена — отклик написать не получилось. Нажми «✍️» ещё раз "
                "через пару минут."
            )
        except EngineError as exc:
            return f"Не получилось написать отклик: {esc(humanize(exc))}."
        if assessment is None:
            return "Модель ответила не по формату. Нажми ещё раз."
        if assessment.declined:
            return f"Этот заказ бот не берёт: {esc(assessment.declined)}."
        await self.db.save_proposal(
            order.platform,
            order.external_id,
            assessment.proposal,
            persona_key=str(chat_id),
            decision=assessment.to_dict(),
        )
        await self.tz.clear_stale(chat_id, order.platform, order.external_id)
        return Processed(order, Verdict(True, "", assessment.risk, (), True), assessment)

    def own_draft(self, chat_id: int, stored: dict | None) -> bool:
        """Черновик написан под анкету этого человека. Старые без пометки — владельца: их писал
        он сам, когда черновик на заказ был один."""
        allowed = {str(chat_id)} | ({""} if self.is_owner(chat_id) else set())
        return bool(stored) and stored.get("persona_key", "") in allowed

    async def own_view(self, chat_id: int, item: Processed) -> Processed:
        """Карточка глазами этого человека: его собственный черновик (оценку сохранили вместе
        с текстом), а нет его — решение по заказу показываем только владельцу: скан принимал
        его под анкету владельца, остальным чужое письмо не показываем."""
        stored = await self.db.get_proposal(item.order.platform, item.order.external_id, str(chat_id))
        if self.own_draft(chat_id, stored) and stored["text"]:
            if stored.get("decision"):
                item.assessment = Assessment.from_dict(stored["decision"])
            elif chat_id != self.owner_id:
                item.assessment = item.assessment or Assessment()
                item.assessment.proposal = stored["text"]
                item.assessment.can_execute = True
            return item
        if chat_id != self.owner_id:
            item.assessment, item.declined, item.note = None, None, None
        return item

    async def cb_card(self, callback: CallbackQuery) -> None:
        """«📖 карточка» — полный заказ из базы: без вызова модели, мгновенно."""
        chat_id = callback.from_user.id
        _, platform, external_id = (callback.data or "").split(":", 2)
        if not await self.send_card(chat_id, platform, external_id):
            await callback.answer("Заказ уже не найден", show_alert=True)
            return
        await callback.answer()

    async def cb_card_action(self, callback: CallbackQuery) -> None:
        """«📋 текст» — черновик отдельным сообщением; «❌ скрыть» — убрать заказ."""
        action, platform, external_id = (callback.data or "").split(":", 2)
        chat_id = callback.from_user.id
        key = (platform, external_id)
        if action == "hide":
            hidden = await self.db.kv_get(f"hidden:{chat_id}", [])
            if key not in hidden:
                hidden.append(list(key))
                await self.db.kv_set(f"hidden:{chat_id}", hidden)
            await self.db.mark_delivered(chat_id, [key])
            if isinstance(callback.message, Message):
                try:
                    await callback.message.edit_reply_markup(reply_markup=None)
                except Exception:  # noqa: BLE001
                    log.warning("не убрались кнопки у скрытой карточки", exc_info=True)
            await callback.answer("Скрыл — больше не покажу ✅")
            return
        # text: черновик отдельным сообщением — удобно копировать на телефоне
        stored = await self.db.get_proposal(platform, external_id, str(chat_id))
        if not self.own_draft(chat_id, stored) or not stored["text"]:
            await callback.answer("Черновика ещё нет — нажми «✍️ Написать отклик»", show_alert=True)
            return
        await callback.answer()
        await self.bot.send_message(chat_id, stored["text"])

    async def live_orders(
        self, chat_id: int, limit: int = 60, *, seen_only: bool = False
    ) -> list[Processed]:
        """Отобранные заказы, которые биржи показывают прямо сейчас, — свежие вперёд.

        Мёртвые — закрытые или с найденным исполнителем — и старше суток с даты публикации
        в список не попадают: иначе половина ссылок ведёт в никуда. Скрытые тоже не попадают.
        seen_only — только то, что этому человеку уже показывали.
        """
        hidden = {tuple(key) for key in await self.db.kv_get(f"hidden:{chat_id}", [])}
        items: list[Processed] = []
        for row in await self.db.current_orders(chat_id, limit=limit * 4):
            if seen_only and not row.get("delivered"):
                continue  # ещё не показывали: человек узнает о заказе из дайджеста, с черновиком
            order = order_from_row(row)
            key = (order.platform, order.external_id)
            if key in hidden or self.pipeline.gone(order) or self.pipeline.outdated(order):
                continue
            item = await self.own_view(chat_id, Processed.from_row(row, order=order))
            item.declined, item.note = None, None
            items.append(item)
            if len(items) >= limit:
                break
        return items

    async def show_orders(
        self, chat_id: int, answer, *, ready_only: bool = False, seen_only: bool = False
    ) -> None:
        """Прислать список открытых сейчас заказов — все, только готовые к отправке или только
        уже показанные этому человеку (остальное он узнает из дайджеста)."""
        items = await self.live_orders(chat_id, seen_only=seen_only)
        if ready_only:
            sendable = await self.sendable_keys(chat_id, items)
            items = [item for item in items if order_key(item) in sendable]
        if not items:
            await answer(
                "📚 Заказов, готовых к отправке, сейчас нет. Черновик пишется по кнопке «✍️ отклик»."
                if ready_only
                else "📚 Открытых заказов сейчас нет. Бот смотрит биржи каждые 1–2 минуты — "
                "новое приедет само."
            )
            return
        muted = await self.user_notify_mode(chat_id) == "muted"
        await self.send_digest(
            chat_id,
            items,
            title="✍️ <b>Готовы к отклику — открыты сейчас</b>"
            if ready_only
            else "📚 <b>Заказы — открыты сейчас</b>",
            note=(
                "🔕 Уведомления на паузе: заказы приходят только сюда, по кнопке. "
                "Вернуть — 🔔 Уведомления."
                if muted
                else ""
            ),
        )
        # Список послали — заказы показаны: те же самые не должны приехать ещё и дайджестом.
        unseen = {
            (row["platform"], row["external_id"])
            for row in await self.db.undelivered(chat_id, self.config.deliver_hours)
        }
        await self.db.mark_delivered(
            chat_id, [(item.order.platform, item.order.external_id) for item in items]
        )
        await self.stats.bump(  # в сводку — только то, что человек до этого не видел
            "shown",
            sum((item.order.platform, item.order.external_id) in unseen for item in items),
        )

    async def show_live_orders(self, chat_id: int, answer, *, seen_only: bool = False) -> None:
        """Прислать список открытых сейчас заказов; если таких нет — сказать об этом коротко."""
        await self.show_orders(chat_id, answer, seen_only=seen_only)

    async def cmd_orders(self, message: Message) -> None:
        """📚 Заказы: что открыто на биржах прямо сейчас — списком со страницами."""
        await self.show_live_orders(message.chat.id, message.answer)

    async def cb_draft(self, callback: CallbackQuery) -> None:
        """Кнопка «отклик»: задание, готовый текст и кнопки «выполнить» и «открыть»."""
        action, platform, external_id = (callback.data or "").split(":", 2)
        chat_id = callback.from_user.id
        order = await self.db.get_order(platform, external_id)
        if order is None:
            await callback.answer("Заказ уже не найден", show_alert=True)
            return
        if self.pipeline.gone(order):
            await callback.answer(CLOSED_ANSWER, show_alert=True)
            return
        await callback.answer("Готовлю отклик…")
        async with self.waiting_for_model(chat_id):
            result = await self.draft_for(
                order, chat_id, await self.persona(chat_id), redo=action == "redo"
            )
        if isinstance(result, str):
            await self.say(chat_id, result)
            return
        self._last_order[chat_id] = (result.order.platform, result.order.external_id)
        edit = await self.tz.get(chat_id, result.order.platform, result.order.external_id)
        await self.bot.send_message(
            chat_id,
            order_card(result, markup=True, tz_note=tz_note(edit)),
            reply_markup=await self.card_buttons(result, chat_id),
        )

    async def replied_keys(self, chat_id: int) -> set[tuple[str, str]]:
        """Заказы, на которые этот пользователь уже отправил отклик со своего аккаунта."""
        return {tuple(key) for key in await self.db.kv_get(f"{REPLIED_KV}:{chat_id}", [])}

    async def card_buttons(self, item: Processed, chat_id: int, items: list[Processed] | None = None):
        """Кнопки полной карточки: отправка на биржу — тому, у кого подтверждён вход."""
        key = (item.order.platform, item.order.external_id)
        edit = await self.tz.get(chat_id, *key)
        # Свой черновик в руках (только что написан) годится, только если ТЗ после него не меняли.
        drafted = (item.has_draft and not edit.stale) or (
            order_key(item) in await self.ready_keys(chat_id, items or [item])
        )
        already_sent = key in await self.replied_keys(chat_id)
        can_send = await self.can_send(item.order.platform, chat_id)
        if can_send and item.order.platform == "kwork" and await self.connects_gone(chat_id):
            can_send = False  # коннекты исчерпаны: кнопка отправки только разочарует
        return card_keyboard(
            item,
            drafted=drafted,
            can_send=can_send,
            already_sent=already_sent,
            gone=self.pipeline.gone(item.order),
            edited=not edit.empty,
            files=len(item.order.files) if can_send else 0,  # файлы с биржи отдаёт только вход
        )

    # --- ТЗ и файлы: правка задания своими словами ---

    def tz_active(self, chat_id: int) -> tuple[str, str] | None:
        """Заказ, чьё ТЗ этот человек правит сейчас; None — режима нет или он погас от бездействия."""
        entry = self._tz_mode.get(chat_id)
        if entry is None:
            return None
        if time.time() - entry[2] > EDIT_TTL_SEC:
            self._tz_mode.pop(chat_id, None)
            return None
        return entry[0], entry[1]

    async def order_tz(self, chat_id: int, order: Order) -> tuple[Order, TzEdit]:
        """Заказ глазами этого человека: с его правкой текста (правка у каждого своя)."""
        edit = await self.tz.get(chat_id, order.platform, order.external_id)
        if edit.text:
            order = order.model_copy(update={"description": edit.text})
        return order, edit

    async def stale_drafts(self, chat_id: int) -> set[tuple[str, str]]:
        """Заказы, чей черновик устарел: человек поправил ТЗ после того, как текст был написан."""
        return {
            tuple(key.split(":", 1))
            for key, edit in (await self.tz.all(chat_id)).items()
            if edit.stale
        }

    async def load_card(self, chat_id: int, platform: str, external_id: str) -> Processed | None:
        """Полная карточка заказа для этого человека: его ТЗ и без устаревшего черновика."""
        row = await self.db.get_order_full(platform, external_id)
        if row is None:
            return None
        order, edit = await self.order_tz(chat_id, order_from_row(row))
        item = Processed.from_row(row, order=order)
        item = await self.own_view(chat_id, item)
        item.declined, item.note = None, None
        if edit.stale:
            item.assessment = None  # черновик писался по другому ТЗ — вместо него «✍️ Написать отклик»
        self._last_order[chat_id] = (platform, external_id)
        return item

    async def send_card(
        self, chat_id: int, platform: str, external_id: str, *, note: str = ""
    ) -> bool:
        """Показать карточку заказа с кнопками; note — строка над ней («что только что сделали»."""
        item = await self.load_card(chat_id, platform, external_id)
        if item is None:
            return False
        edit = await self.tz.get(chat_id, platform, external_id)
        text = order_card(
            item, markup=True, gone=self.pipeline.gone(item.order), tz_note=tz_note(edit)
        )
        await self.bot.send_message(
            chat_id,
            f"{note}\n\n{text}" if note else text,
            reply_markup=await self.card_buttons(item, chat_id),
        )
        return True

    async def tz_buttons(self, order: Order, chat_id: int) -> InlineKeyboardMarkup:
        edit = await self.tz.get(chat_id, order.platform, order.external_id)
        return tz_keyboard(f"{order.platform}:{order.external_id}", edited=not edit.empty)

    async def tz_panel(
        self,
        order: Order,
        chat_id: int,
        *,
        added: list[str] | None = None,
        failed: list[str] | None = None,
        clipped: bool = False,
    ) -> str:
        """Что сейчас записано за этим заказом и как прислать ещё."""
        edit = await self.tz.get(chat_id, order.platform, order.external_id)
        lines = [f"✏️ <b>ТЗ и файлы</b> — «{esc(order.title[:80])}»\n"]
        if added:
            lines.append("📎 Добавил: " + esc(", ".join(added[:8])) + ("…" if len(added) > 8 else ""))
        lines += [f"❌ {esc(failure)}" for failure in failed or []]
        if clipped:
            lines.append(f"⚠️ ТЗ длиннее {TEXT_MAX} знаков — взял начало, остальное отрезал.")
        lines += [
            (
                f"📄 Текст ТЗ — твой, {len(edit.text)} знаков. Исходный с биржи вернёт «↩️»."
                if edit.text
                else "📄 Текст ТЗ — как на бирже."
            ),
            (
                "📎 " + plural_files(len(edit.files)) + ": "
                + esc(", ".join(name[:40] for name in edit.files[:10]))
                + ("…" if len(edit.files) > 10 else "")
                if edit.files
                else "📎 Файлов нет."
            ),
            *(
                [
                    "📎 С самого заказа на бирже ("
                    + str(len(order.files))
                    + "): "
                    + esc(", ".join(str(item.get("name") or "файл")[:40] for item in order.files[:10]))
                    + " — исполнитель получит и их, присылать не нужно."
                ]
                if order.files
                else []
            ),
            "",
            "Пришли задание сообщением — оно заменит текст ТЗ, когда бот пишет отклик и делает "
            "работу. Файлы заказчика — сюда же: документы, таблицы, PDF, архивы, фото. Они уйдут "
            "исполнителю. Фото, аудио и видео модель не читает — только хранит и передаёт.",
            "Когда всё — «✅ Готово». Слово «стоп» тоже закрывает правку.",
        ]
        if edit.stale:
            lines.append(
                "\nℹ️ Черновик отклика писался по прежнему ТЗ — новый напишет кнопка «✍️ Написать "
                "отклик» на карточке."
            )
        return "\n".join(lines)

    async def cb_tz(self, callback: CallbackQuery) -> None:
        """«✏️ ТЗ и файлы»: задание своими словами и файлы заказчика — для отклика и для работы."""
        _, platform, external_id = (callback.data or "").split(":", 2)
        chat_id = callback.from_user.id
        order = await self.db.get_order(platform, external_id)
        if order is None:
            await callback.answer("Заказ уже не найден", show_alert=True)
            return
        self.wizard.pop(chat_id, None)  # текст дальше идёт в ТЗ, а не в анкету
        self._rework.pop(chat_id, None)  # …и не в правки готовой работы
        if self._filter_edit and self._filter_edit[0] == chat_id:
            self._filter_edit = None  # …и не в фильтры: вопрос о фильтре отменается без сохранения
        self._tz_mode[chat_id] = (platform, external_id, time.time())
        self._last_order[chat_id] = (platform, external_id)
        added, failed = await self.attach_held(chat_id, order)
        await callback.answer()
        await self.bot.send_message(
            chat_id,
            await self.tz_panel(order, chat_id, added=added, failed=failed),
            reply_markup=await self.tz_buttons(order, chat_id),
        )

    async def cb_tz_done(self, callback: CallbackQuery) -> None:
        """«✅ Готово» — закрыть правку и показать карточку; «↩️» — вернуть исходное задание."""
        action, platform, external_id = (callback.data or "").split(":", 2)
        chat_id = callback.from_user.id
        self._tz_mode.pop(chat_id, None)
        if action == "tzreset":
            await self.tz.reset(chat_id, platform, external_id)
            await callback.answer("Вернул исходное ТЗ")
            await self.send_card(chat_id, platform, external_id, note="↩️ Вернул задание с биржи.")
            return
        await callback.answer()
        await self.send_card(chat_id, platform, external_id)

    async def take_tz_text(self, message: Message) -> None:
        """Сообщение в режиме правки — новое ТЗ заказа: последнее сообщение и есть задание."""
        chat_id = message.chat.id
        platform, external_id = self.tz_active(chat_id) or ("", "")
        text = (message.text or "").strip()
        order = await self.db.get_order(platform, external_id)
        if text == "/cancel" or text.lower() == BTN_CANCEL or order is None:
            self._tz_mode.pop(chat_id, None)
            await message.answer(
                "Правку закрыл — записанное осталось при заказе."
                if order is not None
                else "Заказ уже не найден.",
                reply_markup=self.menu(chat_id),
            )
            return
        await self.tz.set_text(chat_id, platform, external_id, text)
        self._tz_mode[chat_id] = (platform, external_id, time.time())
        await message.answer(
            await self.tz_panel(order, chat_id, clipped=len(text) > TEXT_MAX),
            reply_markup=await self.tz_buttons(order, chat_id),
        )

    async def fetch_file(self, file_id: str) -> bytes | None:
        """Файл из Telegram целиком; None — скачать не вышло (сеть или файл устарел)."""
        try:
            file = await self.bot.get_file(file_id)
            if not file.file_path:
                return None
            data = await self.bot.download_file(file.file_path, timeout=DOWNLOAD_TIMEOUT)
            return data.getvalue() if hasattr(data, "getvalue") else data.read()
        except Exception:  # noqa: BLE001
            log.warning("не скачался файл %s", file_id, exc_info=True)
            return None

    async def attach_held(
        self, chat_id: int, order: Order
    ) -> tuple[list[str], list[str]]:
        """Файлы, присланные без заказа, — к этому заказу. Не подошедшие возвращаются с причиной."""
        added: list[str] = []
        failed: list[str] = []
        for path, name in self.tz.held(chat_id):
            key = (order.platform, order.external_id)
            try:
                added.append(
                    await self.tz.add_file(chat_id, *key, name, path.read_bytes())
                )
            except TzFull as exc:  # слишком велик или нет места: ждать дальше смысла нет
                failed.append(f"«{name}» — {exc}")
            self.tz.drop_held(path)
        return added, failed

    async def cb_attach(self, callback: CallbackQuery) -> None:
        """«📎 К заказу»: файлы, присланные без заказа, — к последнему открытому заказу."""
        chat_id = callback.from_user.id
        last = self._last_order.get(chat_id)
        order = await self.db.get_order(*last) if last else None
        if order is None or not self.tz.held(chat_id):
            await callback.answer("Ждущих файлов нет — пришли файл ещё раз", show_alert=True)
            return
        added, failed = await self.attach_held(chat_id, order)
        await callback.answer()
        await self.bot.send_message(
            chat_id,
            await self.tz_panel(order, chat_id, added=added, failed=failed),
            reply_markup=await self.tz_buttons(order, chat_id),
        )

    async def on_media(self, message: Message) -> None:
        """Фото, видео, аудио, голосовое, кружок или гифка — файл к заказу, как и документ."""
        found = media_file(message)
        if found is None:
            await message.answer("Не понял, что это за файл. Пришли его документом.")
            return
        file_id, name, unreadable = found
        await self.on_attachment(message, file_id, name, unreadable=unreadable)

    async def on_attachment(
        self, message: Message, file_id: str, name: str, *, size: int | None = None, unreadable: str = ""
    ) -> None:
        """Файл заказчика: в режиме правки — сразу к заказу, иначе — в ожидание, пока выберут заказ.

        unreadable — почему модель этот файл не прочтёт («фото», «аудио или видео»); пусто — прочтёт.
        """
        chat_id = message.from_user.id
        name = safe_name(name)  # без путей и служебных знаков — так же, как файл ляжет на диск
        if size and size > FILE_MAX_BYTES:
            await message.answer(
                f"❌ «{esc(name)}» больше 20 МБ — Telegram не отдаёт ботам такие файлы. "
                "Пришли архивом поменьше."
            )
            return
        data = await self.fetch_file(file_id)
        if data is None:
            await message.answer("❌ Не получилось скачать файл — пришли его ещё раз.")
            return
        unreadable = unreadable or unreadable_kind(name)
        warning = (
            f"\n⚠️ Модель это не прочтёт ({unreadable}): файл уйдёт исполнителю как есть."
            if unreadable
            else ""
        )
        rework = self.rework_active(chat_id)
        if rework is not None and await self.keep_rework_file(message, rework, name, data, warning):
            return  # файл прислан в панели правок: он уйдёт исполнителю вместе с правками
        active = self.tz_active(chat_id)
        if active is not None:
            platform, external_id = active
            order = await self.db.get_order(platform, external_id)
            if order is not None:
                try:
                    saved = await self.tz.add_file(chat_id, platform, external_id, name, data)
                except TzFull as exc:
                    await message.answer(f"❌ {esc(exc)}")
                    return
                self._tz_mode[chat_id] = (platform, external_id, time.time())
                await message.answer(
                    (await self.tz_panel(order, chat_id, added=[saved])) + warning,
                    reply_markup=await self.tz_buttons(order, chat_id),
                )
                return
            self._tz_mode.pop(chat_id, None)
        if await self.side_add_file(message, name, data, warning):
            return  # файл прислан в панели стороннего ТЗ: уйдёт исполнителю с заданием
        try:
            self.tz.hold(chat_id, name, data)
        except TzFull as exc:
            await message.answer(f"❌ {esc(exc)}")
            return
        waiting = len(self.tz.held(chat_id))
        last = self._last_order.get(chat_id)
        order = await self.db.get_order(*last) if last else None
        text = f"📄 «{esc(name)}» получил и убрал в ожидание"
        text += f" — ждут {plural_files(waiting)}" if waiting > 1 else ""
        text += "."
        if order is not None:
            text += "\n\nК какому заказу его приложить?"
        else:
            text += (
                "\n\nОткрой заказ («📚 Заказы» → «📖 карточка») и нажми «✏️ ТЗ и файлы» — "
                "добавлю к нему сам."
            )
        await message.answer(
            text + warning,
            reply_markup=attach_keyboard(order.title) if order is not None else None,
        )

    # --- работы (выполнение ТЗ) ---

    async def show_jobs(self, chat_id: int, answer) -> None:
        jobs = [job for job in await self.db.jobs_recent(8) if await self.job_listed(job, chat_id)]
        if not jobs:
            await answer(
                "🛠 Работ пока нет. Открой заказ кнопкой «✍️ отклик» в списке и нажми «🛠 Выполнить ТЗ» "
                "— или принеси своё задание в «📄 Стороннее ТЗ»."
            )
            return
        for job in jobs:
            key = f"{job['platform']}:{job['external_id']}"
            summary = (job.get("review") or {}).get("summary") or ""
            text = (
                f"{JOB_ICONS.get(job['status'], '•')} <b>"
                f"{esc((job.get('title') or job['external_id'])[:70])}</b>\n"
                f"{JOB_STATE.get(job['status'], job['status'])} · кругов {job['rounds']}"
            )
            if summary:
                text += f"\n📋 {esc(summary[:300])}"
            if job["status"] == "waiting":
                record = await self.db.kv_get(job_wait_key(key), {})
                left = record.get("at", 0) - time.time()
                if left > 0:
                    text += f" · примерно через {_minutes(left)}"
            await answer(
                text,
                reply_markup=job_keyboard(
                    key,
                    finished=job["status"] == "done",
                    deliver=await self.deliverable(chat_id, key),
                ),
            )

    async def cmd_jobs(self, message: Message) -> None:
        await self.show_jobs(message.chat.id, message.answer)

    async def cb_run(self, callback: CallbackQuery) -> None:
        _, platform, external_id = (callback.data or "").split(":", 2)
        chat_id = callback.from_user.id
        order = await self.db.get_order(platform, external_id)
        if order is None:
            await callback.answer("Заказ уже не найден", show_alert=True)
            return
        busy = await self.db.job_count("running")
        current = await self.db.job_get(platform, external_id)
        if current and current["status"] == "running":
            await callback.answer("Этот заказ уже в работе", show_alert=True)
            return
        if busy >= self.config.auto.max_jobs:
            await callback.answer(
                f"Заняты все слоты работ ({self.config.auto.max_jobs}) — дождитесь окончания",
                show_alert=True,
            )
            return
        await callback.answer("Беру заказ в работу…")
        await self.start_job(order, requester=chat_id)

    async def start_job(self, order, *, requester: int, auto: bool = False, issues=None) -> None:
        folder = ROOT / "workspace" / "jobs" / f"{order.platform}-{order.external_id}"
        folder.mkdir(parents=True, exist_ok=True)
        order, _names = await self.prepare_job(order, folder, requester)
        await self.db.job_upsert(order.platform, order.external_id, status="running", folder=str(folder))
        key = (order.platform, order.external_id)
        # Для кого работа и была ли она авто: переживает перезапуск — прерванную продолжат тому же.
        await self.db.kv_set(
            job_wait_key(f"{order.platform}:{order.external_id}"),
            {"requester": requester, "auto": auto, "issues": issues or [], "tries": 0, "at": time.time()},
        )
        if not auto:
            # Запущенное кнопкой: заказ снимается со списков — его взяли. Авто-работа личная:
            # заказ остаётся открытым для остальных, они отвечают со своих аккаунтов.
            await self.db.set_order_status(order.platform, order.external_id, "taken", taken=True)
            for chat_id in await self.audience():
                await self.db.mark_delivered(chat_id, [key])
        targets = await self.job_audience(requester, auto)
        for chat_id in targets:
            await self.say(
                chat_id,
                f"{'🤖 Авто-режим взял' if auto else '🛠 Взял'} заказ в работу: «{esc(order.title[:80])}»\n"
                "⏳ Обычно занимает несколько минут — результат придёт архивом.",
            )
        self.spawn(self._run_job(order, folder, requester, issues or [], auto))

    async def job_audience(self, requester: int | None, auto: bool) -> list[int]:
        """Кому сообщать о работе. Авто-работу бот заказал себе тот, чей отклик по ней ушёл, —
        только ему; запущенную кнопкой — владельцу и заказчику работы."""
        if auto:
            return [requester] if requester is not None else []
        return sorted({self.owner_id, requester} - {None})

    async def prepare_job(
        self, order: Order, folder: Path, chat_id: int | None
    ) -> tuple[Order, list[str]]:
        """Работа — по ТЗ, как его видит этот человек: его текст задания и его файлы в input/.

        Возвращаются заказ с правкой и имена файлов заказчика. brief.md пишется заново —
        правку могли добавить и после первого круга, через «🔧 Доработать». Файлы, приложенные
        к заказу на самой бирже, тоже лежат в input/: исполнитель читает их вместе с ТЗ.
        """
        names = sorted(path.name for path in (folder / INPUT_DIR).glob("*") if path.is_file())
        folder.mkdir(parents=True, exist_ok=True)
        missing: list[str] = []
        if chat_id is not None:
            order, edit = await self.order_tz(chat_id, order)
            if edit.files:
                key = (chat_id, order.platform, order.external_id)
                names = self.tz.copy_into(*key, edit, folder / INPUT_DIR)
            if order.files and await self.can_send("kwork", chat_id):
                added, missing = await self.site_files_into(chat_id, order, folder / INPUT_DIR)
                names = sorted(set(names) | set(added))
        brief = brief_file(order, names)
        if missing:
            brief += (
                "\n\n## Файлы с биржи, которые не получилось скачать\n"
                + "\n".join(f"- {name}" for name in missing)
                + "\nОни у заказчика были, но исполнителю недоступны — скажи об этом в отчёте."
            )
        (folder / "brief.md").write_text(brief, encoding="utf-8")
        return order, names

    # --- биржи: вход и отправка откликов ---

    async def sessions_text(self, chat_id: int) -> str:
        """Панель «🌐 Биржи»: где есть вход у этого пользователя и как его передать боту."""
        saved = await self.db.kv_get(f"{SESSIONS_KV}:{chat_id}", {})
        lines = []
        for platform, info in PLATFORMS.items():
            state = saved.get(platform)
            mark = "✅ вход есть" if state else ("❌ нет входа" if state is False else "⚪ не проверен")
            ability = "отклики по кнопке 📤" if order_platform(platform) in SEND_PLATFORMS else info["note"]
            lines.append(f"{mark} · <b>{esc(info['title'])}</b> — {ability}")
        if ON_WINDOWS:
            how = (
                "Этот бот запущен на компьютере: жми «🔓 Войти», войди в открывшемся окне, "
                "потом «✅» — я проверю вход и запомню сессию."
            )
        else:
            how = (
                "Бот работает на сервере, окно браузера здесь не открыть. Войди с телефона: жми "
                "«🔓 Войти» → «📱 С телефона» и веди страницу входа по снимку. Или со своего "
                "компьютера: жми «💻 Установить — Windows» или «💻 Установить — Mac» — пришлю "
                "файл под твою систему. Он сам всё поставит и откроет окно входа, а полученный "
                "файл (.flbot) перетащи в этот чат."
            )
        return (
            "🌐 <b>Биржи и вход</b>\n\n"
            "Вход нужен, чтобы работать с биржей от твоего имени: читать то, что видно только "
            "вошедшим, и откликаться там, где это подключено. Пароли я не храню: ты "
            "входишь сам — по снимку с телефона или в окне браузера у себя, — а мне остаётся "
            "зашифрованный файл сессии — "
            "открыть его могу только я. У каждого пользователя свои входы.\n\n"
            + "\n".join(lines)
            + "\n\n💻 "
            + how
            + "\n\n"
            + SEND_NOTE
            + "\n\n⚠️ Правила Kwork запрещают программы-автоматизаторы и передачу доступа к аккаунту "
            "третьим лицам: за отклики и формы, которые заполняет бот, биржа может заблокировать "
            "аккаунт. Отправляй только то, что прочёл сам, и решай сам, пользоваться ли этим."
            + f"\n\n🆔 Твой ID: <code>{chat_id}</code> — его спросит программа входа на биржу."
        )

    async def cmd_sessions(self, message: Message) -> None:
        text, markup = await self.sessions_screen(message.chat.id)
        await message.answer(text, reply_markup=markup)

    async def sessions_screen(self, chat_id: int) -> tuple[str, InlineKeyboardMarkup]:
        """Панель «🌐 Биржи»: командой и кнопкой у экрана новичка."""
        return (
            await self.sessions_text(chat_id),
            sessions_keyboard(
                PLATFORMS, self.open_windows(chat_id), oneshot=await self.oneshot_setting(chat_id)
            ),
        )

    def open_windows(self, chat_id: int) -> set[str]:
        return {platform for platform in PLATFORMS if self.sessions.is_open(platform, chat_id)}

    async def send_setup_file(self, chat_id: int, *, mac: bool = False) -> None:
        """Файл установки для компьютера (Windows или Mac): пользователь сам ставит программу входа."""
        path, caption = (MAC_SETUP_FILE, MAC_HANDOUT_CAPTION) if mac else (SETUP_FILE, HANDOUT_CAPTION)
        try:
            await self.bot.send_document(chat_id, FSInputFile(path), caption=caption)
        except Exception:  # noqa: BLE001 — файл не критичен, есть ссылка
            log.warning("не отправился файл установки", exc_info=True)
            await self.say(
                chat_id, caption + f"\n\n📎 Скачать файл: {setup_repo_url()}/raw/refs/heads/main/{path.name}"
            )

    async def cb_session(self, callback: CallbackQuery) -> None:
        """Кнопки панели бирж: установить на компьютер, открыть окно входа, проверить вход."""
        user_id = callback.from_user.id
        parts = (callback.data or "").split(":")
        action = parts[1] if len(parts) > 1 else ""
        platform = parts[2] if len(parts) > 2 else ""
        if action == "setup":
            await callback.answer()
            await self.send_setup_file(user_id)
            return
        if action == "macsetup":
            await callback.answer()
            await self.send_setup_file(user_id, mac=True)
            return
        if action == "oneshot":
            # Отправка одним касанием: удобнее, но текст отклика перед отправкой не видно.
            value = not await self.oneshot_setting(user_id)
            await self.db.kv_set(f"{ONESHOT_KV}:{user_id}", value)
            if isinstance(callback.message, Message):
                try:
                    await callback.message.edit_reply_markup(
                        reply_markup=sessions_keyboard(
                            PLATFORMS, self.open_windows(user_id), oneshot=value
                        )
                    )
                except Exception:  # noqa: BLE001
                    log.warning("не обновился переключатель отправки", exc_info=True)
            text = (
                "Отправка одним касанием включена"
                if value
                else "Перед отправкой снова показываю снимок формы"
            )
            if value and not await self.db.kv_get(f"{SEND_OK_KV}:{user_id}", False):
                text += " — заработает после первого отклика, который ты подтвердишь сам"
            await callback.answer(text)
            return
        if action == "login":
            if not ON_WINDOWS:
                # Окно браузера на сервере не открыть: страницу входа откроет сам бот и пришлёт
                # снимок — с телефона; или человек войдёт у себя на компьютере программой входа.
                await callback.answer()
                await self.say(
                    user_id,
                    LOGIN_WAYS.format(title=esc(PLATFORMS[platform]["title"])),
                    reply_markup=login_ways_keyboard(platform),
                )
                return
            try:
                text = await asyncio.to_thread(self.sessions.open_login, platform, user_id)
            except SessionError as exc:
                text = str(exc)
            await self.say(user_id, text)
            await callback.answer()
            return
        if action in {"phone", "pc", "mac"}:
            await callback.answer()
            if action == "phone":
                await self.start_phone_login(user_id, platform)
            else:
                # Windows — файл запускают двойным кликом; Mac — строкой в Терминале.
                mac = action == "mac"
                await self.say(user_id, LOGIN_ON_MAC if mac else LOGIN_ON_PC)
                await self.send_setup_file(user_id, mac=mac)
            return
        targets = list(PLATFORMS) if platform == "all" else [platform]
        await callback.answer("Проверяю вход…")
        await self.send_sessions_panel(user_id, targets, callback.message)

    async def send_sessions_panel(
        self, user_id: int, targets: list[str], message: Message | None
    ) -> None:
        """Проверяет перечисленные биржи и показывает панель бирж с результатом."""
        results = [await self.check_session(target, user_id) for target in targets]
        panel = "\n".join(results) + "\n\n" + await self.sessions_text(user_id)
        keyboard = sessions_keyboard(
            PLATFORMS, self.open_windows(user_id), oneshot=await self.oneshot_setting(user_id)
        )
        if isinstance(message, Message):
            try:
                await message.edit_text(panel, reply_markup=keyboard)
                return
            except Exception:  # noqa: BLE001 — панель могла быть удалена
                log.warning("не обновилась панель бирж", exc_info=True)
        await self.say(user_id, panel, reply_markup=keyboard)

    async def on_document(self, message: Message) -> None:
        """Файл сессии от программы входа: принять, проверить вход отсюда и запомнить."""
        chat_id = message.from_user.id
        document = message.document
        name = (document.file_name or "") if document else ""
        if not name.lower().endswith(session_store.SUFFIX):
            # Любой другой документ — файл заказчика: ТЗ, таблица, исходники, макет.
            await self.on_attachment(message, document.file_id, name or "файл", size=document.file_size)
            return
        await message.answer("🔑 Файл сессии получил. Проверяю вход отсюда…")
        try:
            if document.file_size and document.file_size > session_store.MAX_BYTES:
                raise ValueError("слишком большой")
            file = await message.bot.get_file(document.file_id)
            data = await message.bot.download_file(file.file_path)
            blob = data.getvalue() if hasattr(data, "getvalue") else data.read()
        except Exception:  # noqa: BLE001 — сеть или размер файла
            log.warning("не скачался файл сессии", exc_info=True)
            await self.say(chat_id, "❌ Не получилось скачать файл — пришли его ещё раз.")
            return
        session = session_store.parse(blob, self.env.session_key)
        if session is None or session["platform"] not in PLATFORMS:
            await self.say(
                chat_id,
                "❌ Файл не читается: повреждён или сделан другим ботом. Запусти программу "
                "входа ещё раз и пришли новый файл.",
            )
            return
        if session["chat_id"] != chat_id:
            await self.say(
                chat_id,
                f"❌ Файл сделан для Telegram ID {session['chat_id']}, а твой — {chat_id}. "
                "Запусти программу входа ещё раз и укажи свой ID (он написан в панели «🌐 Биржи»).",
            )
            return
        session_store.write_raw(blob, session["platform"], chat_id)
        await self.send_sessions_panel(chat_id, [session["platform"]], None)

    async def kwork_login_lost(self, chat_id: int, reason: str) -> bool:
        """Только явный отказ во входе, до отправки. Сам файл входа не удаляем."""
        if not reason.startswith(AUTH_LOST):
            return False
        key = f"{SESSIONS_KV}:{chat_id}"
        saved = await self.db.kv_get(key, {})
        if saved.get("kwork"):
            saved["kwork"] = False
            await self.db.kv_set(key, saved)
            log.warning("Kwork запросил повторный вход, отправка приостановлена до проверки")
        return True

    async def check_session(self, platform: str, chat_id: int) -> str:
        """Проверяет вход пользователя на биржу и запоминает результат."""
        try:
            ok, text = await self.sessions.check(platform, chat_id)
        except SessionError as exc:
            ok, text = False, str(exc)
        saved = await self.db.kv_get(f"{SESSIONS_KV}:{chat_id}", {})
        saved[platform] = ok
        await self.db.kv_set(f"{SESSIONS_KV}:{chat_id}", saved)
        if platform == "kwork" and ok:
            for kind in (KW, PF):
                key = f"{AUTOPUB_KV}:{kind.key}:{chat_id}"
                note = await self.db.kv_get(key)
                if isinstance(note, dict) and str(note.get("last") or "").startswith(AUTH_LOST):
                    await self.db.kv_delete(key)
        return ("✅ " if ok else "❌ ") + text

    async def can_send(self, platform: str, chat_id: int) -> bool:
        """Отправка доступна: вход этого пользователя подтверждён и для биржи она подключена."""
        if platform not in SEND_PLATFORMS:
            return False
        saved = await self.db.kv_get(f"{SESSIONS_KV}:{chat_id}", {})
        return bool(saved.get(login_platform(platform)))  # вход лежит под ключом входа, не заказов

    async def draft_for_send(self, order, chat_id: int) -> tuple[dict | None, str | None]:
        """Черновик отклика под анкету этого пользователя: (черновик, текст проблемы).

        Под одним заказом хранится один черновик: если его писали под чужую анкету —
        пишем заново, чтобы с аккаунта пользователя не ушёл чужой текст.
        """
        stored = await self.db.get_proposal(order.platform, order.external_id, str(chat_id))
        allowed = [str(chat_id)] + ([""] if self.is_owner(chat_id) else [])
        if stored and stored["text"] and stored.get("persona_key") in allowed:
            price = order.offer_price(await self.price_level(chat_id))
            if price is not None and price_problems(
                stored["text"], order.budget_min, order.budget_max, price
            ):
                # Черновик писался, когда цена для отклика считалась иначе: в письме должна стоять
                # ровно та, что уйдёт в форму, — заказчик не должен видеть две разные суммы.
                await self.db.save_proposal(
                    order.platform,
                    order.external_id,
                    with_price(stored["text"], price),
                    persona_key=stored.get("persona_key") or "",
                    decision=stored.get("decision"),
                )
                stored = await self.db.get_proposal(order.platform, order.external_id, str(chat_id))
            return stored, None
        done = await self.draft_for(order, chat_id, await self.persona(chat_id), redo=False)
        if isinstance(done, str):
            return None, done
        stored = await self.db.get_proposal(order.platform, order.external_id, str(chat_id))
        if stored is None or not stored["text"]:
            return None, "Не получилось написать отклик — попробуй ещё раз."
        return stored, None

    async def send_shot(self, chat_id: int, result) -> None:
        """Снимок формы в чат; не принял фото — уходит файлом."""
        if result.screenshot is None:
            return
        try:
            await self.bot.send_photo(chat_id, FSInputFile(result.screenshot))
        except Exception:  # noqa: BLE001 — снимок не критичен, но полезен
            log.warning("снимок формы не ушёл фото, шлю файлом", exc_info=True)
            try:
                await self.bot.send_document(chat_id, FSInputFile(result.screenshot))
            except Exception:  # noqa: BLE001
                log.warning("снимок формы не ушёл в чат", exc_info=True)

    # --- вход на биржу с телефона ---

    async def start_phone_login(self, chat_id: int, platform: str) -> None:
        """Страница входа открывается на сервере; дальше человек ведёт её снимками и кнопками."""
        info = PLATFORMS.get(platform)
        if info is None:
            await self.say(chat_id, "Не знаю такой биржи.")
            return
        await self.close_phone_login(chat_id)  # вторая страница одному человеку не нужна
        if len(self._phone) >= PHONE_LIMIT:
            await self.say(chat_id, PHONE_BUSY)
            return
        await self.say(chat_id, PHONE_OPENING.format(title=esc(info["title"])))
        try:
            login = await asyncio.to_thread(PhoneLogin, platform)
        except SessionError as exc:
            reason = str(exc).removeprefix("страница входа не открылась: ")
            await self.say(
                chat_id,
                PHONE_NOT_OPENED.format(why=esc(reason)),
                reply_markup=login_ways_keyboard(platform),
            )
            return
        self._phone[chat_id] = login
        await self.show_phone_screen(chat_id, PHONE_OPENED.format(title=esc(info["title"])))

    async def phone_call(self, chat_id: int, *args) -> object | None:
        """Команда странице входа этого человека; страница пропала — человек узнает, ответ None."""
        login = self._phone.get(chat_id)
        if login is None:
            await self.say(chat_id, PHONE_GONE)
            return None
        try:
            return await asyncio.to_thread(login.call, *args)
        except SessionError as exc:
            await self.close_phone_login(chat_id)
            await self.say(chat_id, PHONE_LOST.format(why=esc(str(exc))), reply_markup=self.menu(chat_id))
            return None

    async def show_phone_screen(self, chat_id: int, note: str = "", *, pressed: str = "") -> None:
        """Снимок страницы с кнопками: что вписать, что нажать. Вход виден — сохранить сессию."""
        screen = await self.phone_call(chat_id, "screen")
        if not isinstance(screen, Screen):
            return
        self._phone_gen[chat_id] = self._phone_gen.get(chat_id, 0) + 1
        self._phone_screen[chat_id] = screen
        self._phone_wait.pop(chat_id, None)
        login = self._phone[chat_id]
        state = logged_in(login.platform, screen.url)
        if state is True:
            await self.finish_phone_login(chat_id)
            return
        text = note
        if pressed and state is False:
            if on_login_page(login.platform, screen.url) or screen.errors:
                errors = ": " + "; ".join(esc(error) for error in screen.errors) if screen.errors else ""
                text += PHONE_STILL_HERE.format(label=esc(pressed), errors=errors)
            elif in_auth_flow(screen.url):
                text += PHONE_MORE
        # Ни полей, ни кнопок: это не форма входа, а страница-защита или пустая — с сервера так бывает.
        stuck = not screen.fields and not screen.presses
        if screen.captcha:
            text += PHONE_CAPTCHA
        elif stuck:
            text += PHONE_NOT_A_FORM
        markup = phone_keyboard(screen, self._phone_gen[chat_id], computer=screen.captcha or stuck)
        if screen.shot is None:
            log.warning("снимок страницы входа не получился: %s", login.platform)
            await self.say(chat_id, text[:4096], reply_markup=markup)
            return
        try:
            await self.bot.send_photo(
                chat_id,
                BufferedInputFile(screen.shot, filename="login.jpg"),
                caption=text[:1024],
                reply_markup=markup,
            )
        except Exception:  # noqa: BLE001 — снимок не критичен: страница открыта, кнопки работают
            log.warning("снимок страницы входа не ушёл в чат", exc_info=True)
            await self.say(chat_id, text[:4096], reply_markup=markup)

    def phone_control(self, chat_id: int, kind: str, number: int) -> Control | None:
        screen = self._phone_screen.get(chat_id)
        if screen is None:
            return None
        return next((item for item in getattr(screen, kind) if item.number == number), None)

    async def cb_phone(self, callback: CallbackQuery) -> None:
        """Кнопки под снимком страницы входа: вписать, нажать, сдвинуть, отменить."""
        chat_id = callback.from_user.id
        _ses, _ph, action, generation, number = ((callback.data or "") + "::").split(":")[:5]
        login = self._phone.get(chat_id)
        if login is None:
            await callback.answer("Страница входа уже закрыта — начни с «🔓 Войти»", show_alert=True)
            return
        if generation != str(self._phone_gen.get(chat_id, -1)):
            # кнопка со старого снимка: на странице за это время могло появиться другое
            await callback.answer("Страница изменилась — смотри последний снимок", show_alert=True)
            return
        await callback.answer()
        if action == "no":
            await self.close_phone_login(chat_id, PHONE_CLOSED)
        elif action in {"down", "up"}:
            step = SCROLL_STEP if action == "down" else -SCROLL_STEP
            if await self.phone_call(chat_id, "scroll", step) is not None:
                await self.show_phone_screen(chat_id)
        elif action == "shot":
            await self.show_phone_screen(chat_id)
        elif action == "f":
            control = self.phone_control(chat_id, "fields", int(number))
            if control is not None:
                self._phone_wait[chat_id] = control
                secret = PHONE_SECRET if control.secret else ""
                await self.say(chat_id, PHONE_ASK.format(label=esc(control.label), secret=secret))
        elif action == "p":
            control = self.phone_control(chat_id, "presses", int(number))
            if control is None or await self.phone_call(chat_id, "press", control.number) is None:
                return
            # Биржа могла повести не на закрытую страницу, а на главную: непонятно, вошёл ли —
            # закрытая страница ответит точно. Уходить с неё нельзя только из середины входа
            # (код из письма): там адрес сам говорит, что вход ещё идёт.
            url = await self.phone_call(chat_id, "url")
            if url is None:
                return
            platform = self._phone[chat_id].platform
            if logged_in(platform, str(url)) is None and not in_auth_flow(str(url)):
                if await self.phone_call(chat_id, "verify") is None:
                    return
            note = PHONE_PRESSED.format(label=esc(control.label))
            await self.show_phone_screen(chat_id, note, pressed=control.label)

    async def take_phone_text(self, message: Message) -> None:
        """Текст для поля страницы входа: вписать и убрать сообщение из чата."""
        chat_id = message.chat.id
        control = self._phone_wait.pop(chat_id, None)
        text = (message.text or "").strip()
        if not text:
            return
        if control is None or text.lower() == BTN_CANCEL:
            await self.close_phone_login(chat_id, PHONE_CLOSED)
            return
        filled = await self.phone_call(chat_id, "fill", control.number, text)
        kept = not await self.erase(message)
        if filled is None:
            return
        note = PHONE_FILLED.format(label=esc(control.label))
        if kept:
            note += PHONE_KEPT
        await self.show_phone_screen(chat_id, note)

    async def finish_phone_login(self, chat_id: int) -> None:
        """Человек вошёл: сессия — в зашифрованный файл, как от программы входа, и проверка входа
        тем же путём, что и для файла с компьютера."""
        login = self._phone.pop(chat_id, None)
        self._phone_wait.pop(chat_id, None)
        self._phone_screen.pop(chat_id, None)
        if login is None:
            return
        title = esc(PLATFORMS[login.platform]["title"])
        await self.say(chat_id, PHONE_DONE.format(title=title))
        try:
            saved = await asyncio.to_thread(self._save_phone_session, login, chat_id)
        finally:
            await asyncio.to_thread(login.close)
        if not saved:
            await self.say(chat_id, PHONE_NOT_SAVED.format(title=title), reply_markup=self.menu(chat_id))
            return
        await self.send_sessions_panel(chat_id, [login.platform], None)

    def _save_phone_session(self, login: PhoneLogin, chat_id: int) -> bool:
        try:
            state, agent = login.call("session")
            session_store.save(login.platform, chat_id, state, agent)
            # Файл должен читаться тем же путём, каким его читает проверка входа, — иначе человек
            # узнал бы о неудаче без объяснения.
            return session_store.read(login.platform, chat_id, self.sessions.token) is not None
        except Exception:  # noqa: BLE001 — файл не сохранился: человек узнает и попробует снова
            log.warning("сессия с телефона не сохранилась: %s", login.platform, exc_info=True)
            return False

    async def close_phone_login(self, chat_id: int, note: str = "") -> None:
        login = self._phone.pop(chat_id, None)
        for store in (self._phone_wait, self._phone_screen, self._phone_gen):
            store.pop(chat_id, None)
        if login is None:
            return
        await asyncio.to_thread(login.close)
        if note:
            await self.say(chat_id, note, reply_markup=self.menu(chat_id))

    async def sweep_phone_logins(self) -> None:
        """Страница входа не ждёт вечно: через десять минут закрывается, и человек об этом узнаёт."""
        for chat_id, login in list(self._phone.items()):
            if time.monotonic() - login.started > PHONE_TTL_SEC:
                await self.close_phone_login(chat_id, PHONE_EXPIRED)

    async def erase(self, message: Message) -> bool:
        """Убрать сообщение человека из чата; True — получилось."""
        try:
            await message.bot.delete_message(message.chat.id, message.message_id)
            return True
        except Exception:  # noqa: BLE001 — предупредить: в поле текст уже вписан
            return False

    async def oneshot_setting(self, chat_id: int) -> bool:
        """Настройка «отправлять одним касанием»: у владельца включена по умолчанию."""
        return bool(await self.db.kv_get(f"{ONESHOT_KV}:{chat_id}", self.is_owner(chat_id)))

    async def oneshot(self, chat_id: int) -> bool:
        """Отправка одним касанием — без снимка и подтверждения — действительно работает.

        Только после первой подтверждённой отправки: самый первый отклик человек видит на снимке.
        """
        checked = bool(await self.db.kv_get(f"{SEND_OK_KV}:{chat_id}", False))
        return checked and await self.oneshot_setting(chat_id)

    async def offer_days(self, order, chat_id: int) -> int | None:
        """Срок для формы отклика: из черновика этого человека (в его письме назван свой срок),
        а своего нет — из решения по заказу. Нет и его — по оценке часов."""
        stored = await self.db.get_proposal(order.platform, order.external_id, str(chat_id))
        saved = stored.get("decision") if self.own_draft(chat_id, stored) else None
        if saved:
            assessment = Assessment.from_dict(saved)
            return assessment.days or suggest_days(assessment.hours)
        row = await self.db.get_order_full(order.platform, order.external_id)
        if row is None:
            return None
        data = json.loads(row["decision"] or "{}")
        assessment = Assessment.from_dict(data["assessment"]) if data.get("assessment") else None
        if assessment is None:
            return None
        return assessment.days or suggest_days(assessment.hours)

    async def send_offer(self, chat_id: int, order, text: str) -> SendResult:
        """Настоящая отправка: заполнить форму на бирже и нажать «Предложить»."""
        return await submit_offer(
            self.sessions,
            order.platform,
            chat_id,
            order.external_id,
            text,
            order.offer_price(await self.price_level(chat_id)),
            await self.offer_days(order, chat_id),
            order.title,
        )

    async def mark_replied(
        self, chat_id: int, platform: str, external_id: str, *, auto: bool = False
    ) -> None:
        """Заказ больше не предлагают откликнуть этому человеку и остальным — с его аккаунта ушли.

        auto — отправила «Молния»: в цифрах дня это её заслуга, а не человека.
        """
        keys = await self.db.kv_get(f"{REPLIED_KV}:{chat_id}", [])
        if [platform, external_id] not in keys:
            keys.append([platform, external_id])
            await self.db.kv_set(f"{REPLIED_KV}:{chat_id}", keys)
        await self.db.mark_replied(platform, external_id)
        await self.db.kv_set(f"{SEND_OK_KV}:{chat_id}", True)  # настоящая отправка с этого аккаунта проверена
        await self.stats.bump("auto" if auto else "sent")
        if platform == "kwork":
            await self.spend_connect(chat_id, auto=auto)  # каждое предложение с аккаунта стоило коннект

    async def report_send(self, chat_id: int, order, result: SendResult) -> None:
        """Итог отправки в чат. Биржа не подтвердила — спрашивает человека: у него виднее."""
        if order.platform == "kwork" and not result.sent and not result.unconfirmed:
            await self.kwork_login_lost(chat_id, result.text)
        label = f" — «{esc(order.title[:70])}»"
        if result.sent:
            first = not await self.db.kv_get(f"{SEND_OK_KV}:{chat_id}")
            await self.mark_replied(chat_id, order.platform, order.external_id)
            text = f"✅ Отклик отправлен на {PLATFORM_TITLES.get(order.platform, order.platform)}" + label
            if first and not self.paid:
                text += "\n\n🎉 Отправка проверена." + (
                    " Следующие отклики уходят одним касанием."
                    if await self.oneshot_setting(chat_id)
                    else ""
                )
            await self.say(chat_id, text)
            return
        text = esc(result.text) + label
        if result.no_connects:
            await self.refresh_connects(chat_id, force=True)  # заодно и дата пополнения
            state = await self.connects_of(chat_id)
            if state and state.get("refill"):
                text += f" Пополнение — {state['refill']}: тогда отклик снова уйдёт."
        if result.unconfirmed:
            key = (chat_id, order.platform, order.external_id)
            kept = self._unconfirmed.get(key)
            token = kept[0] if kept is not None and kept[1] is result else uuid.uuid4().hex
            self._unconfirmed[key] = (token, result)
            # Сервер перезапускается: отсутствие ответа человека не разрешает повторную отправку.
            await self.db.kv_set(
                f"{REPLY_UNCONFIRMED_KV}:{chat_id}:{order.platform}:{order.external_id}",
                {"token": token, "text": result.text, "after": result.after_text,
                 "auto": key in self._auto_unconfirmed},
            )
            try:
                await self.bot.send_message(
                    chat_id, text, reply_markup=sent_answer_keyboard(token)
                )
                return
            except Exception:  # noqa: BLE001 — кнопки не критичны, текст важнее
                log.warning("не ушёл вопрос о подтверждении отправки", exc_info=True)
        await self.say(chat_id, text)

    async def restore_reply_questions(self) -> None:
        """Неподтверждённые отклики не повторяем после перезапуска."""
        for saved_key, saved in (await self.db.kv_items(f"{REPLY_UNCONFIRMED_KV}:")).items():
            parts = saved_key.split(":", 3)
            if len(parts) != 4 or not parts[1].isdigit() or not isinstance(saved, dict):
                continue
            if not saved.get("token"):
                continue
            key = (int(parts[1]), parts[2], parts[3])
            self._unconfirmed[key] = (
                str(saved["token"]),
                SendResult(False, str(saved.get("text") or "Биржа не подтвердила отправку"),
                           unconfirmed=True, after_text=str(saved.get("after") or "")),
            )
            if saved.get("auto"):
                self._auto_unconfirmed.add(key)

    async def _guard_reply_action(self, callback: CallbackQuery, handler) -> None:
        """Два нажатия одной кнопки не должны дважды отправить отклик или посчитать коннект."""
        chat_id = callback.from_user.id
        if chat_id in self._manual_sends:
            await callback.answer("Уже обрабатываю отклик, дождись результата", show_alert=True)
            return
        self._manual_sends.add(chat_id)
        try:
            await handler(callback)
        finally:
            self._manual_sends.discard(chat_id)

    async def cb_sent_answer(self, callback: CallbackQuery) -> None:
        """«Ушёл ли отклик?» — биржа не подтвердила, решает тот, кто видит свой кабинет."""
        await self._guard_reply_action(callback, self._cb_sent_answer)

    async def _cb_sent_answer(self, callback: CallbackQuery) -> None:
        action, token = (callback.data or "").split(":", 1)
        chat_id = callback.from_user.id
        key = next(
            (key for key, kept in self._unconfirmed.items() if key[0] == chat_id and kept[0] == token),
            None,
        )
        if key is None:
            await callback.answer("Этот вопрос уже закрыт или устарел", show_alert=True)
            return
        _, platform, external_id = key
        kept = self._unconfirmed[key]
        auto = key in self._auto_unconfirmed
        if action == "sentok":
            phrase = learn_success(kept[1].after_text)
            if phrase:
                await self.db.kv_set(SEND_PROOF_KV, phrase)
            await self.mark_replied(chat_id, platform, external_id, auto=auto)
            text = (
                "⚡ <b>Молния</b> — отклик отмечен отправленным."
                if auto
                else "✅ Отклик отмечен отправленным."
            )
            if auto:
                self.count_reply(chat_id, platform)
                await self.db.mark_delivered(chat_id, [(platform, external_id)])
            if phrase:
                text += f" Теперь подтверждение Kwork узнаю по надписи «{esc(phrase)}»."
            else:
                text += " Как Kwork подтверждает отправку, я не понял — в следующий раз снова спрошу."
            answer = "Отмечено как отправленный"
        else:
            text = "Понял: отклик не ушёл. Нажми «📤» ещё раз, когда захочешь отправить."
            self._cancelled_replies.add(key)
            answer = "Понял, не отправлено"
        await self.db.kv_delete(f"{REPLY_UNCONFIRMED_KV}:{chat_id}:{platform}:{external_id}")
        self._unconfirmed.pop(key, None)
        self._auto_unconfirmed.discard(key)
        await callback.answer(answer)
        if isinstance(callback.message, Message):
            try:
                await callback.message.edit_text(text)
                return
            except Exception:  # noqa: BLE001
                log.warning("не обновилось сообщение о подтверждении", exc_info=True)
        await self.say(chat_id, text)

    async def cb_send(self, callback: CallbackQuery) -> None:
        """«📤»: отправить отклик — одним касанием или через снимок формы и подтверждение."""
        await self._guard_reply_action(callback, self._cb_send)

    async def _cb_send(self, callback: CallbackQuery) -> None:
        chat_id = callback.from_user.id
        _, platform, external_id = (callback.data or "").split(":", 2)
        if not await self.can_send(platform, chat_id):
            await callback.answer("Сначала передай вход на биржу — панель «🌐 Биржи»", show_alert=True)
            return
        if platform == "kwork" and await self.connects_gone(chat_id):
            state = await self.connects_of(chat_id) or {}
            refill = f", пополнение {state['refill']}" if state.get("refill") else ""
            await callback.answer(
                f"На Kwork исчерпаны коннекты ({self.connects_line(state)}{refill}) — отклик не уйдёт",
                show_alert=True,
            )
            return
        order = await self.db.get_order(platform, external_id)
        if order is None:
            await callback.answer("Заказ уже не найден", show_alert=True)
            return
        if self.pipeline.gone(order):
            await callback.answer(CLOSED_ANSWER, show_alert=True)
            return
        if (platform, external_id) in await self.replied_keys(chat_id):
            await callback.answer("Отклик по этому заказу уже отправлен", show_alert=True)
            return
        key = (chat_id, platform, external_id)
        if key in self._unconfirmed:
            await callback.answer("Сначала ответь, ушёл ли предыдущий отклик", show_alert=True)
            await self.report_send(chat_id, order, self._unconfirmed[key][1])
            return
        if key in self._queued:
            await callback.answer(
                "Уже отправляю сам — перед откликом выдерживаю паузу, отчёт придёт через несколько минут",
                show_alert=True,
            )
            return
        self._cancelled_replies.discard(key)  # человек снова явно нажал отправку
        await callback.answer("Готовлю текст отклика…")
        async with self.waiting_for_model(chat_id):
            stored, problem = await self.draft_for_send(order, chat_id)
        if stored is None:
            await self.say(chat_id, problem or "Нет черновика — нажми «✍️ Написать отклик»")
            return
        current = await self.db.get_order(platform, external_id)
        if current is None or self.pipeline.gone(current):
            await self.say(chat_id, CLOSED_ANSWER)
            return
        if (platform, external_id) in await self.replied_keys(chat_id):
            await self.say(chat_id, "Отклик по этому заказу уже отправлен")
            return
        order = current
        if await self.oneshot(chat_id):
            self._pending_send.pop(chat_id, None)
            await callback.answer("Отправляю…")
            result = await self.send_offer(chat_id, order, stored["text"])
            await self.send_shot(chat_id, result)
            await self.report_send(chat_id, order, result)
            return
        await callback.answer("Заполняю форму на бирже…")
        price = order.offer_price(await self.price_level(chat_id))
        days = await self.offer_days(order, chat_id)
        result = await prepare_offer(
            self.sessions, platform, chat_id, external_id, stored["text"], price, days, order.title
        )
        if platform == "kwork" and not result.needs_confirm:
            await self.kwork_login_lost(chat_id, result.text)
        label = f" — «{esc(order.title[:70])}»"
        await self.send_shot(chat_id, result)
        if result.needs_confirm:
            token = uuid.uuid4().hex
            self._pending_send[chat_id] = {
                "key": (platform, external_id), "text": stored["text"], "token": token,
                "price": price, "days": days, "title": order.title,
            }
            await self.bot.send_message(
                chat_id, esc(result.text) + label, reply_markup=confirm_send_keyboard(token)
            )
        else:
            await self.say(chat_id, esc(result.text) + label)

    async def cb_send_go(self, callback: CallbackQuery) -> None:
        """«✅ Подтвердить»: шаг 2 — повторить заполнение тем же текстом и нажать отправку."""
        await self._guard_reply_action(callback, self._cb_send_go)

    async def cb_send_cancel(self, callback: CallbackQuery) -> None:
        await self._guard_reply_action(callback, self._cb_send_cancel)

    async def _cb_send_cancel(self, callback: CallbackQuery) -> None:
        chat_id = callback.from_user.id
        token = (callback.data or "").split(":", 1)[1]
        pending = self._pending_send.get(chat_id)
        if pending is None or pending["token"] != token:
            await callback.answer("Подтверждение уже устарело", show_alert=True)
            return
        self._pending_send.pop(chat_id)
        self._cancelled_replies.add((chat_id, *pending["key"]))
        await callback.answer("Отправка отменена")

    async def _cb_send_go(self, callback: CallbackQuery) -> None:
        chat_id = callback.from_user.id
        token = (callback.data or "").split(":", 1)[1]
        pending = self._pending_send.get(chat_id)
        if pending is None or pending["token"] != token:
            await callback.answer("Подтверждение устарело — нажми «📤» ещё раз", show_alert=True)
            return
        platform, external_id = pending["key"]
        key = (chat_id, platform, external_id)
        order = await self.db.get_order(platform, external_id)
        if order is None or self.pipeline.gone(order):
            self._pending_send.pop(chat_id)
            await callback.answer(CLOSED_ANSWER, show_alert=True)
            return
        if (platform, external_id) in await self.replied_keys(chat_id):
            self._pending_send.pop(chat_id)
            await callback.answer("Отклик по этому заказу уже отправлен", show_alert=True)
            return
        if key in self._unconfirmed or key in self._queued:
            await callback.answer("Сначала дождись результата предыдущей отправки", show_alert=True)
            return
        if not await self.can_send(platform, chat_id) or (
            platform == "kwork" and await self.connects_gone(chat_id)
        ):
            self._pending_send.pop(chat_id)
            await callback.answer("Проверь вход на биржу и остаток коннектов", show_alert=True)
            return
        stored = await self.db.get_proposal(platform, external_id, str(chat_id))
        if (
            stored is None or stored["text"] != pending["text"]
            or order.offer_price(await self.price_level(chat_id)) != pending["price"]
            or await self.offer_days(order, chat_id) != pending["days"]
            or order.title != pending["title"]
        ):
            self._pending_send.pop(chat_id)
            await callback.answer(
                "Отклик изменился — нажми «📤», чтобы увидеть новый снимок", show_alert=True
            )
            return
        # Одно подтверждение — одна попытка; после кнопки форму нельзя отправить повторно.
        self._pending_send.pop(chat_id)
        await callback.answer("Отправляю…")
        result = await submit_offer(
            self.sessions, platform, chat_id, external_id, pending["text"],
            pending["price"], pending["days"], pending["title"]
        )
        await self.send_shot(chat_id, result)
        if isinstance(callback.message, Message):
            try:
                await callback.message.edit_reply_markup(reply_markup=None)
            except Exception:  # noqa: BLE001
                log.warning("не обновились кнопки подтверждения", exc_info=True)
        await self.report_send(chat_id, order, result)

    # --- личный ассистент ---

    async def assistant_facts(self, chat_id: int) -> Facts:
        """Цифры человека для ассистента — всё, что бот и так хранит: анкета, входы, кворки, примеры,
        отклики и что с ними стало по кабинету Kwork."""
        persona = await self.own_persona(chat_id)
        sessions = await self.db.kv_get(f"{SESSIONS_KV}:{chat_id}", {})
        kworks, samples = await self.market_items(KW, chat_id), await self.market_items(PF, chat_id)
        published = {
            self.market_object(KW, item).title for item in kworks.values() if item.get("sent")
        }
        listed = _strings(await self.db.kv_get(f"{EXISTING_KV}:{chat_id}", []))
        published |= set(listed)
        offers = await self.offer_records(chat_id)
        states = [
            record.get("state") for record in offers.values() if isinstance(record, dict)
        ]
        week = (await self.stats.snapshot())["week"]
        made = {
            str(item["draft"].get("category") or CATEGORY_NAME)
            for item in kworks.values()
            if isinstance(item, dict) and isinstance(item.get("draft"), dict)
        }
        return Facts(
            persona=persona.filled,
            logins=tuple(sorted(order_platform(name) for name, saved in sessions.items() if saved))
            if isinstance(sessions, dict)
            else (),
            kwork_login=bool(sessions.get("kwork")) if isinstance(sessions, dict) else False,
            kworks_on_exchange=len(published),
            kworks_listed=bool(listed),
            kworks_waiting=len(await self.market_waiting(KW, chat_id)),
            samples_waiting=len(await self.market_waiting(PF, chat_id)),
            samples_saved=sum(1 for item in samples.values() if item.get("sent")),
            shown_week=week["shown"],
            sent_total=len(await self.replied_keys(chat_id)),
            viewed=states.count(VIEWED),
            orders=states.count(ORDERED),
            auto=await self.person_mode(chat_id) == "auto",
            automation=await self.automation_for(chat_id),
            rubrics=frozenset(made),
        )

    async def niche_picture_quietly(self, chat_id: int) -> None:
        """Разбор ниш без кнопки человека: для совета в «Главном» и в сводке. Не вышло — совет
        обойдётся без ниши, человек об этом не узнаёт."""
        self._niches_busy.add(chat_id)
        try:
            await self.niche_picture(chat_id, patient=False)
        except Exception:  # noqa: BLE001
            log.info("разбор ниш в стороне не получился чату %s", chat_id, exc_info=True)
        finally:
            self._niches_busy.discard(chat_id)

    def niches_fresh(self, chat_id: int) -> bool:
        cached = self._niches.get(chat_id)
        return cached is not None and time.time() - cached[0] < cached[3]

    async def refresh_owner_niches(self) -> None:
        """Раз в срок держит разбор ниш владельца свежим — иначе совет в вечерней сводке не знает
        про спокойную рубрику, пока владелец сам не откроет «🔍 Ниша под нас»."""
        if self.owner_id is not None and not self.niches_fresh(self.owner_id):
            if self.owner_id not in self._niches_busy:
                self.spawn(self.niche_picture_quietly(self.owner_id))

    async def assistant_step(self, chat_id: int, facts: Facts | None = None) -> Step:
        """Совет ассистента по цифрам человека; рубрики уже разобраны — с учётом ниши. Разбор
        устарел — его пересчитает фоновая задача, а пока совет стоит на остальном."""
        facts = facts or await self.assistant_facts(chat_id)
        if self.niches_fresh(chat_id):
            _when, rows, current, _ttl = self._niches[chat_id]
            best = better_niche(rows, current)
            facts.current = current
            # кворки для этой рубрики уже придуманы — повторно звать туда незачем
            facts.niche = best if best is not None and best[0].category not in facts.rubrics else None
        elif chat_id not in self._niches_busy:
            self.spawn(self.niche_picture_quietly(chat_id))
        return next_step(facts)

    def niche_callback(self, category: str) -> str:
        """Кнопка кворков для рубрики: короткий номер вместо названия — в callback_data всего 64 байта."""
        known = [key for key, name in self._niche_ids.items() if name == category]
        if known:
            return known[0]
        number = uuid.uuid4().hex[:8]
        self._niche_ids[number] = category
        return number

    async def niche_picture(
        self, chat_id: int, *, fresh: bool = False, patient: bool = True
    ) -> tuple[float, list, Niche | None, int]:
        """Рубрики со свежими заказами и оценка бота по каждой: (когда посчитано, рубрики по рангу,
        нынешняя рубрика кворков, сколько держится). Считается минуту и держится шесть часов.
        Модель не ответила — спрос показан без оценки, и через пять минут её можно спросить снова.
        patient — запрос по кнопке человека: перегрузку пережидает, предупредив; фоновому
        пересчёту (patient=False) предупреждать некого и ждать незачем."""
        cached = self._niches.get(chat_id)
        if cached and not fresh and time.time() - cached[0] < cached[3]:
            return cached
        since = (datetime.now(UTC) - timedelta(days=NICHE_DAYS)).isoformat(timespec="seconds")
        niches = niche_table(await self.db.niche_orders("kwork", since))
        # Редких рубрик модель не оценивает: по двум заказам судить не о чем.
        frequent = []
        for niche in niches:
            if niche.total >= MIN_ORDERS:
                frequent.append((niche, await self.db.recent_titles("kwork", niche.category)))
        verdicts: dict[str, NicheVerdict] = {}

        async def rate() -> dict[str, NicheVerdict]:
            persona = (await self.persona(chat_id)).as_text() or "(анкета не заполнена)"
            return await rate_niches(self.pipeline.chain, persona, frequent)

        try:
            if patient:
                async with self.waiting_for_model(chat_id):
                    verdicts = await rate()
            else:
                verdicts = await rate()
        except EngineError as exc:  # включая перегрузку: покажем один спрос, без оценки бота
            log.info("ниши не оценились чату %s: %r", chat_id, exc)
        picture = (
            time.time(),
            ranked(niches, verdicts),
            next((niche for niche in niches if niche.category == CATEGORY_NAME), None),
            NICHE_TTL_SEC if verdicts or not frequent else NICHE_RETRY_SEC,
        )
        self._niches[chat_id] = picture
        return picture

    def step_callback(self, step: Step, facts: Facts) -> str:
        """Кнопка совета; для рубрики — её короткий номер: название в кнопку не влезает."""
        if step.callback == "ast:niche" and facts.niche is not None:
            return f"ast:niche:{self.niche_callback(facts.niche[0].category)}"
        return step.callback

    async def assistant_screen(self, chat_id: int) -> tuple[str, InlineKeyboardMarkup]:
        """Экран ассистента: цифры, главный совет и кнопки."""
        facts = await self.assistant_facts(chat_id)
        step = await self.assistant_step(chat_id, facts)
        callback = self.step_callback(step, facts)
        text = (
            "🧭 <b>Ассистент</b>\n\n"
            + esc(facts_text(facts))
            + f"\n\n👉 <b>{esc(step.title)}</b>\n"
            + esc(step.text)
        )
        return text, assistant_keyboard(step, callback=callback)

    async def cmd_assistant(self, message: Message) -> None:
        self._assistant_chat.discard(message.chat.id)
        text, markup = await self.assistant_screen(message.chat.id)
        await message.answer(text, reply_markup=markup)

    async def cb_assistant(self, callback: CallbackQuery) -> None:
        """Кнопки ассистента: совет, разбор ниш, кворки в рубрику, разговор текстом."""
        chat_id = callback.from_user.id
        action, _, rest = (callback.data or "").partition(":")[2].partition(":")
        answer = self.answer_to(chat_id, callback.message)
        if action == "niche":
            category = self._niche_ids.get(rest)
            if category is None:
                await callback.answer("Сначала открой «🔍 Ниша под нас» — рубрика устарела", show_alert=True)
                return
            await callback.answer(f"Делаю 5 кворков: «{category[:24]}»")
            self._market_rubric[chat_id] = category
            try:
                await self.make_batch(KW, chat_id, announce=NICHE_KWORKS_GOING.format(rubric=category))
            finally:
                self._market_rubric.pop(chat_id, None)
            return
        await callback.answer()
        if action == "chat":
            self._assistant_chat.add(chat_id)
            await answer(
                "💬 Задай вопрос своими словами — например, «почему меня не берут?» или «куда "
                "лучше поставить кворки?». Отвечу по твоим цифрам.\n\n"
                "«стоп» — закончить разговор.",
                reply_markup=assistant_chat_keyboard(),
            )
            return
        if action == "stop":
            self._assistant_chat.discard(chat_id)
            text, markup = await self.assistant_screen(chat_id)
            await answer(text, reply_markup=markup)
            return
        if action == "market":
            text, markup = await self.market_panel(chat_id)
            await answer(text, reply_markup=markup)
            return
        if action == "login":  # вход на любую биржу: панель бирж, без приоритета Kwork
            if isinstance(callback.message, Message):
                await self.cmd_sessions(callback.message)
            return
        if action == "niches":
            _when, rows, current, _ttl = await self.niche_picture(chat_id, fresh=rest == "fresh")
            lines = [f"🔍 <b>Ниша под нас</b> — по заказам, что бот читал на Kwork за {NICHE_DAYS} дней", ""]
            lines += [esc(niche_line(niche, verdict)) for niche, verdict in rows[:6]]
            if current is not None:
                lines += ["", "Сейчас твои кворки встают в рубрику: " + esc(niche_line(current, None))]
            buttons = [
                (f"✨ 5 кворков: {niche.category[:26]}", f"ast:niche:{self.niche_callback(niche.category)}")
                for niche, verdict in rows[:3]
                if verdict is not None and (current is None or niche.category != current.category)
            ]
            if not rows:
                lines += [
                    "",
                    "Рубрик, где за неделю хватает заказов для вывода, пока нет — загляни через день-два.",
                ]
            await answer("\n".join(lines), reply_markup=niches_keyboard(buttons))
            return
        text, markup = await self.assistant_screen(chat_id)
        await answer(text, reply_markup=markup)

    async def take_assistant_question(self, message: Message) -> None:
        """Вопрос ассистенту текстом — ответ по цифрам этого же человека: посчитанный совет, его цифры
        или честное «не знаю». Словами модели ответ не пишется (см. answer_question), так что ждать
        перегруженную модель из-за вопроса нечего."""
        chat_id = message.chat.id
        question = (message.text or "").strip()
        if question.lower() == BTN_CANCEL or question.startswith("/"):
            self._assistant_chat.discard(chat_id)
            text, markup = await self.assistant_screen(chat_id)
            await message.answer("Разговор закончен.\n\n" + text, reply_markup=markup)
            return
        facts = await self.assistant_facts(chat_id)
        step = await self.assistant_step(chat_id, facts)
        reply = await answer_question(
            self.pipeline.chain, facts, question[:1500], advice=f"{step.title}. {step.text}"
        )
        await message.answer(
            esc(reply), reply_markup=assistant_chat_keyboard(step.button, self.step_callback(step, facts))
        )

    # --- кворки и примеры работ ---

    @property
    def market_folder(self) -> Path:
        """Обложки и кадры для показа в чате: рисуются, отправляются и сразу убираются."""
        return ROOT / "workspace" / "market"

    def known_tools(self, chat_id: int) -> frozenset:
        """Чем исполнитель умеет пользоваться и без анкеты. Исполнитель здесь — сам бот: заказы он
        делает на этом стеке у каждого человека, а не только у владельца."""
        return TOOLS

    async def market_items(self, kind: MarketKind, chat_id: int) -> dict[str, dict]:
        """Придуманные кворки или примеры этого человека: id → что придумано и поставлено ли уже."""
        stored = await self.db.kv_get(f"{kind.kv}:{chat_id}", {})
        return dict(stored) if isinstance(stored, dict) else {}

    async def market_save(self, kind: MarketKind, chat_id: int, items: dict[str, dict]) -> None:
        await self.db.kv_set(f"{kind.kv}:{chat_id}", items)

    @staticmethod
    def market_object(kind: MarketKind, item: dict) -> KworkDraft | SampleWork:
        if kind is KW:
            return KworkDraft.from_dict(item.get(kind.field) or {})
        return SampleWork.from_dict(item.get(kind.field) or {})

    async def market_waiting(self, kind: MarketKind, chat_id: int) -> list[tuple[str, dict]]:
        """Что ещё ждёт решения человека — в порядке придумывания."""
        items = await self.market_items(kind, chat_id)
        fresh = [(key, item) for key, item in items.items() if not item.get("sent")]
        return sorted(fresh, key=lambda pair: pair[1].get("created", 0))

    async def market_panel(self, chat_id: int) -> tuple[str, InlineKeyboardMarkup]:
        """Панель «🛒 Кворки»: что ждёт решения и кнопки придумать новое."""
        kworks, samples = await self.market_waiting(KW, chat_id), await self.market_waiting(PF, chat_id)
        how = "На биржу всё уходит только после твоей кнопки «✅»."
        if await self.automation_for(chat_id):
            auto = await self.person_auto(chat_id)
            if auto.auto_kworks and auto.auto_samples:
                how = "На биржу придуманное уходит само: у тебя включены «Авто-кворки» и «Авто-примеры»."
            else:
                how = (
                    "На биржу всё уходит после твоей кнопки «✅» — или само, с «Авто-кворками» и "
                    "«Авто-примерами» в «🎛 Режим»."
                )
        text = [
            "🛒 <b>Кворки и примеры работ</b>",
            "",
            "Бот придумает услугу по твоей анкете, нарисует обложку или картинки и заполнит форму "
            f"на Kwork твоим входом. {how}",
            "",
            f"🛒 Кворков ждут решения: {len(kworks)}",
        ]
        text += [
            f"· «{esc(self.market_object(KW, item).title[:50])}» — "
            f"{money(self.market_object(KW, item).price)}"
            for _, item in kworks[:6]
        ]
        text.append(f"🖼 Примеров ждут решения: {len(samples)}")
        text += [f"· «{esc(self.market_object(PF, item).title[:50])}»" for _, item in samples[:6]]
        text += [
            "",
            "Кворки по умолчанию встают в рубрику «Скрипты, боты и mini apps», примеры — "
            "в рубрики, которые бот умеет рисовать кодом; где сейчас спокойнее — подскажет "
            "«🧭 Ассистент» → «🔍 Ниша под нас». Кворков на бирже ещё нет? Бот сделает "
            "пять сам — «✨ Сразу 5 кворков»: первые — небольшие и недорогие. Примеры работ — так же "
            "по пять: «🖼 Сразу 5 примеров».",
        ]
        rows = [
            (
                f"{'🛒' if kind is KW else '🖼'} «{self.market_object(kind, item).title[:30]}»",
                f"{kind.prefix}:show:{key}",
            )
            for kind, waiting in ((KW, kworks), (PF, samples))
            for key, item in waiting[:6]
        ]
        # Ждущие кворки можно поставить все сразу — кнопка появляется, когда есть вход на Kwork.
        can_form = await self.can_send("kwork", chat_id)
        publish_all = f"✅ Поставить все на Kwork ({len(kworks)})" if kworks and can_form else ""
        return "\n".join(text), market_keyboard(rows, publish_all=publish_all)

    async def cmd_kworks(self, message: Message) -> None:
        text, markup = await self.market_panel(message.chat.id)
        await message.answer(text, reply_markup=markup)

    async def make_market(
        self, kind: MarketKind, chat_id: int, *, replace: str = "", hint: str = ""
    ) -> bool:
        """Придумать кворк или пример по анкете и показать карточку; ошибка — сообщением в чат.
        Возвращает, показана ли карточка."""
        persona = await self.persona(chat_id)
        items = await self.market_items(kind, chat_id)
        # новый должен заметно отличаться от уже придуманных — в том числе от того, кого он заменяет
        titles = [self.market_object(kind, item).title for item in items.values()]
        if kind is KW:  # …и от придуманных раньше, и от услуг, которые уже стоят на бирже
            titles += await self.kwork_known_titles(chat_id)
        maker = draft_kwork if kind is KW else draft_sample
        known = self.known_tools(chat_id)
        # На бирже ещё нет ни одной услуги — эти кворки первые: без отзывов заказывают недорогое.
        starter = kind is KW and not await self.kworks_on_exchange(chat_id)
        # Рубрика партии — та, что выбрал ассистент; другой вариант остаётся в рубрике заменяемого.
        rubric = self._market_rubric.get(chat_id, "") if kind is KW and not replace else ""
        if kind is KW and replace:
            old = items.get(replace)
            rubric = self.market_object(KW, old).category if old else ""
        rubric = "" if rubric == CATEGORY_NAME else rubric
        demand = await self.db.recent_titles("kwork", rubric) if rubric else []
        extra = {"rubric": rubric, "demand": demand} if rubric else {}
        try:
            async with self.waiting_for_model(chat_id):
                if kind is KW and not hint:  # без своей темы — следующая идея по анкете
                    hint = await self.next_idea(
                        chat_id, persona, titles, starter=starter, rubric=rubric, demand=demand
                    )
                made, problems = await maker(
                    self.pipeline.chain,
                    persona.as_text(),
                    titles,
                    hint,
                    known,
                    **({"starter": starter} if kind is KW else {}),
                    **(extra if kind is KW else {}),
                )
        except EngineBusy:
            await self.say(
                chat_id,
                f"Модель сейчас перегружена — {kind.name} придумать не получилось. Нажми ещё раз "
                "через пару минут.",
            )
            return False
        except EngineError as exc:
            await self.say(chat_id, f"Не получилось придумать {kind.name}: {esc(humanize(exc))}.")
            return False
        if made is None:
            await self.say(chat_id, "Модель ответила не по формату — нажми ещё раз.")
            return False
        if kind is KW:
            await self.remember_title(chat_id, made.title)
        # перечитать: пока ждали модель, человек мог убрать или поправить другую карточку
        items = await self.market_items(kind, chat_id)
        items.pop(replace, None)
        if len(items) >= MARKET_LIMIT:  # самое старое уступает место новому
            for key, item in sorted(items.items(), key=lambda pair: pair[1].get("created", 0)):
                if not item.get("sent"):
                    items.pop(key)
                    break
        item_id = uuid.uuid4().hex[:8]
        items[item_id] = {kind.field: made.to_dict(), "hint": hint, "created": time.time()}
        await self.market_save(kind, chat_id, items)
        await self.show_market(kind, chat_id, item_id, made, problems, starter=starter)
        return True

    async def kworks_on_exchange(self, chat_id: int) -> bool:
        """Стоят ли у этого человека услуги на бирже — бот узнаёт кнопкой «📥 Взять с Kwork»."""
        return bool(_strings(await self.db.kv_get(f"{EXISTING_KV}:{chat_id}", [])))

    async def make_batch(
        self, kind: MarketKind, chat_id: int, *, announce: str = ""
    ) -> int:
        """Несколько кворков или примеров подряд — по анкете, каждый со своей идеей и картинкой.

        announce — что сказать перед началом. Возвращает, сколько карточек показано; на первой
        неудаче останавливается — объяснение человек уже получил. Партия делается пару минут, и
        вторая у того же человека не начинается, пока эта не кончилась: вернётся 0 — кнопки
        объясняют сами.
        """
        busy = self._kworks_making if kind is KW else self._samples_making
        if chat_id in busy:
            return 0
        busy.add(chat_id)
        try:
            if announce:
                await self.say(chat_id, announce)
            made = 0
            for _ in range(KWORK_BATCH if kind is KW else SAMPLE_BATCH):
                if not await self.make_market(kind, chat_id):
                    break
                made += 1
            if made:
                # с авто-постановкой придуманное уйдёт на биржу само — следующим кругом, через пару минут
                auto = getattr(await self.person_auto(chat_id), PUBLISH_SWITCH[kind]) and (
                    await self.automation_for(chat_id)
                )
                done = (BATCH_DONE_AUTO if auto else BATCH_DONE)[kind]
                await self.say(chat_id, done(made), reply_markup=self.menu(chat_id))
            return made
        finally:
            busy.discard(chat_id)

    async def make_kworks(self, chat_id: int, *, announce: str = "") -> int:
        """Партия кворков — когда на бирже их нет или человек попросил кнопкой."""
        return await self.make_batch(KW, chat_id, announce=announce)

    async def kworks_from_nothing(self, chat_id: int) -> None:
        """Кворков на бирже нет — бот сделает их сам: по рабочей анкете, где кроме рассказа человека
        стоят и умения самого бота, поэтому партия получается и у того, кто о себе не говорил."""
        await self.make_kworks(chat_id, announce=KWORKS_ANNOUNCE)

    async def kwork_known_titles(self, chat_id: int) -> list[str]:
        """Названия услуг, которые новый кворк не должен повторять: уже на бирже и придуманные раньше."""
        known: list[str] = []
        for key in (EXISTING_KV, KW_SEEN_KV):
            known += _strings(await self.db.kv_get(f"{key}:{chat_id}", []))
        return known[-40:]

    async def remember_title(self, chat_id: int, title: str) -> None:
        seen = _strings(await self.db.kv_get(f"{KW_SEEN_KV}:{chat_id}", []))
        if title and title not in seen:
            await self.db.kv_set(f"{KW_SEEN_KV}:{chat_id}", [*seen, title][-40:])

    async def next_idea(
        self,
        chat_id: int,
        persona: Persona,
        avoid: list[str],
        *,
        starter: bool = False,
        rubric: str = "",
        demand: list[str] | None = None,
    ) -> str:
        """Следующая идея услуги по анкете.

        Без темы модель пишет общие слова («бот под вашу задачу») и повторяется от запуска к запуску.
        Идеи придумываются парой по двенадцать и тратятся по одной; кончились или анкета изменилась —
        придумываются новые, не похожие на прошлые. Не вышло — пусто: кворк придумается без темы.
        starter — идеи для первых кворков: небольшие и недорогие. rubric с demand — идеи под другую
        рубрику: своя партия по свежим заказам в ней.
        """
        if rubric:  # под конкретную рубрику — своя партия идей, общие здесь не годятся
            key = (chat_id, rubric)
            left = self._rubric_ideas.get(key) or []
            if not left:
                try:
                    left = await kwork_ideas(
                        self.pipeline.chain,
                        persona.as_text(),
                        avoid[-6:],
                        self.known_tools(chat_id),
                        starter=starter,
                        rubric=rubric,
                        demand=demand,
                    )
                except EngineError as exc:  # включая перегрузку: кворк без темы лучше, чем никакого
                    log.info("идеи для рубрики не придумались чату %s: %r", chat_id, exc)
            self._rubric_ideas[key] = left[1:]
            return left[0] if left else ""
        stored = await self.db.kv_get(f"{KW_IDEAS_KV}:{chat_id}", {})
        stored = stored if isinstance(stored, dict) else {}
        same = stored.get("persona") == persona.as_text()  # анкета та же, для которой придумывали
        left = _strings(stored.get("left")) if same else []
        used = _strings(stored.get("used"))[-12:] if same else []
        if not left:
            try:
                ideas = await kwork_ideas(
                    self.pipeline.chain,
                    persona.as_text(),
                    [*avoid[-6:], *used],
                    self.known_tools(chat_id),
                    starter=starter,
                )
            except EngineError as exc:  # включая перегрузку: кворк без темы лучше, чем никакого
                log.info("идеи услуг не придумались чату %s: %r", chat_id, exc)
                return ""
            if not ideas:
                return ""
            left, used = ideas, [*used, *ideas][-24:]
        idea = left.pop(0)
        await self.db.kv_set(
            f"{KW_IDEAS_KV}:{chat_id}",
            {"persona": persona.as_text(), "left": left, "used": used},
        )
        return idea

    def market_caption(self, kind: MarketKind, made, *, starter: bool = False) -> str:
        if kind is PF:
            return (
                "🖼 <b>Пример работы</b>\n"
                f"«{esc(made.title)}»\n\n"
                + f"Рубрика портфолио: {esc(made.category)} → {esc(made.section)} → "
                f"{esc(made.attribute)}\n"
                f"Кадров: {len(made.screens)}"
            )
        return (
            "🛒 <b>Кворк</b>\n"
            f"«{esc(made.title)}»\n\n"
            + (f"Рубрика: {esc(made.category)}\n" if made.category != CATEGORY_NAME else "")
            + f"Тип: {esc(made.type)} · {esc(made.kind)}\n"
            f"Объём: {esc(made.volume or '—')} · срок: {made.days} {plural_days(made.days)}\n"
            f"💰 Заказчику {money(made.price)} → тебе {money(made.seller_price)}\n"
            "📦 " + " · ".join(
                f"{package.title} {money(package.price)} / {package.days} дн." for package in made.packages
            )
            + (f"\n\n{KWORK_STARTER_LINE}" if starter else "")
        )

    def market_details(self, kind: MarketKind, made, problems=()) -> str:
        """Полный текст придуманного — под карточкой."""
        if kind is PF:
            lines = ["🎬 <b>Кадры примера</b>"]
            for index, screen in enumerate(made.screens, start=1):
                lines.append(f"{index}. {KIND_TITLES.get(screen.kind, 'кадр')}: {esc(screen.heading)}")
                if screen.subheading:
                    lines.append(f"    {esc(screen.subheading)}")
        else:
            lines = [
                "📝 <b>Описание</b>",
                esc(made.description),
                "",
                "📋 <b>Что нужно от заказчика</b>",
                esc(made.instruction),
                "",
                "📦 <b>Пакеты на Kwork</b>",
            ]
            for package in made.packages:
                lines.append(
                    f"{esc(package.title)} — {money(package.price)} · {package.days} "
                    f"{plural_days(package.days)}: {esc(package.text)}"
                )
            lines.append("Опции пакетов:")
            lines += [f"· {esc(option_line(option))}" for option in made.options]
        if problems:
            lines += [
                "",
                "⚠️ Модель не исправила с трёх раз — проверь глазами: "
                + "; ".join(esc(problem) for problem in problems[:4]),
            ]
        return "\n".join(lines)

    async def upgrade_packages(self, chat_id: int, item_id: str, made: KworkDraft) -> None:
        """Кворок придуман до того, как появились пакеты: пусть модель допишет, что входит в «Эконом»,
        «Стандарт» и «Бизнес» и с какими опциями. Не успела за минуту или сбой — останутся обычные."""
        try:
            texts, options = await asyncio.wait_for(package_parts(self.pipeline.chain, made), timeout=60)
        except Exception:  # noqa: BLE001 — пакеты не стоят того, чтобы из-за них не показалась карточка
            return
        if not (texts and options):
            return
        made.package_texts, made.options = texts, options
        items = await self.market_items(KW, chat_id)
        if item_id in items:
            items[item_id][KW.field] = made.to_dict()
            await self.market_save(KW, chat_id, items)

    async def show_market(
        self, kind: MarketKind, chat_id: int, item_id: str, made, problems=(), *, starter: bool = False
    ) -> None:
        """Карточка придуманного: картинка с кнопками, под ней — полный текст."""
        if kind is KW and (not made.package_texts or not made.options):
            await self.upgrade_packages(chat_id, item_id, made)
        caption = self.market_caption(kind, made, starter=starter)
        can_form = await self.can_send("kwork", chat_id)
        markup = (
            kwork_keyboard(item_id, can_form=can_form, price=made.price, days=made.days)
            if kind is KW
            else sample_keyboard(item_id, can_form=can_form)
        )
        folder = self.market_folder / f"{chat_id}-{item_id}"
        try:
            if kind is KW:
                path = await asyncio.to_thread(covers.render_cover_sync, made, folder / "cover.png")
                await self.bot.send_photo(chat_id, FSInputFile(path), caption=caption, reply_markup=markup)
            else:
                paths = await asyncio.to_thread(art.render_work_sync, made, folder)
                if not paths:
                    raise RuntimeError("кадров не вышло")
                for index, path in enumerate(paths):
                    await self.bot.send_photo(
                        chat_id,
                        FSInputFile(path),
                        caption=caption if index == 0 else None,
                        reply_markup=markup if index == 0 else None,
                    )
        except Exception:  # noqa: BLE001 — без картинки кворк тоже видно
            log.warning("картинка не отправилась, показываю текстом", exc_info=True)
            await self.bot.send_message(chat_id, caption, reply_markup=markup)
        finally:
            shutil.rmtree(folder, ignore_errors=True)
        await self.bot.send_message(chat_id, self.market_details(kind, made, problems))

    async def send_shots(self, chat_id: int, result) -> None:
        """Снимки заполненной формы по очереди; не принял фото — уходит файлом."""
        for shot in (result.screenshot, *getattr(result, "extra_shots", ())):
            if shot is None:
                continue
            try:
                await self.bot.send_photo(chat_id, FSInputFile(shot))
            except Exception:  # noqa: BLE001 — снимок не критичен, но полезен
                log.warning("снимок формы не ушёл фото, шлю файлом", exc_info=True)
                try:
                    await self.bot.send_document(chat_id, FSInputFile(shot))
                except Exception:  # noqa: BLE001
                    log.warning("снимок формы не ушёл в чат", exc_info=True)

    async def cb_market(self, callback: CallbackQuery) -> None:
        """Кнопки кворков и примеров: придумать, поправить, заполнить форму, поставить на биржу."""
        chat_id = callback.from_user.id
        parts = (callback.data or "").split(":")
        kind = MARKET_KINDS.get(parts[0])
        if kind is None:
            await callback.answer()
            return
        action = parts[1] if len(parts) > 1 else ""
        item_id = parts[2] if len(parts) > 2 else ""
        if action not in MARKET_ACTIONS:
            await callback.answer()
            return
        if action in {"new", "hint", "batch"}:
            busy = self._kworks_making if kind is KW else self._samples_making
            if action == "batch" and chat_id in busy:
                await callback.answer(BATCH_BUSY[kind], show_alert=True)
                return
            await callback.answer()
            if action == "hint":
                self._market_hint[chat_id] = (kind.key, time.time())
                await self.bot.send_message(
                    chat_id,
                    f"Напиши одним сообщением, о чём {kind.name}: тема, для кого, что входит — "
                    "хватит пары слов. «стоп» — передумал.",
                )
                return
            if action == "batch":
                await self.make_batch(
                    kind, chat_id, announce=KWORKS_BY_BUTTON if kind is KW else SAMPLES_GOING
                )
                return
            await self.make_market(kind, chat_id)
            return
        if kind is KW and action == "go" and item_id == "all":  # «✅ Поставить все на Kwork»
            await self.publish_all(chat_id, callback=callback)
            return
        items = await self.market_items(kind, chat_id)
        item = items.get(item_id)
        if item is None:
            await callback.answer("Это уже убрали или поставили — панель «🛒 Кворки»", show_alert=True)
            return
        made = self.market_object(kind, item)
        if action in {"price", "days"}:
            await self.market_adjust(callback, kind, item_id, made, action)
        elif action == "drop":
            editing = self._market_edit.get(chat_id)
            if editing and editing[:2] == (kind.key, item_id):
                self._market_edit.pop(chat_id, None)
            items.pop(item_id)
            await self.market_save(kind, chat_id, items)
            await callback.answer("Убрал")
            await self.edit_or_say(
                callback, f"{kind.icon} Убрал «{esc(made.title[:60])}» — в «🛒 Кворки» придумаю новый."
            )
        elif action == "show":
            await callback.answer()
            await self.show_market(kind, chat_id, item_id, made)
        elif action == "more":
            await callback.answer("Придумываю другой вариант…")
            await self.make_market(kind, chat_id, replace=item_id, hint=item.get("hint", ""))
        elif action in {"form", "go"}:
            await self.market_form(callback, kind, item_id, made, submit=action == "go")
        elif action in {"yes", "no"}:
            await self.market_answer(callback, kind, item_id, action)
        elif action == "edit":
            field = parts[3] if len(parts) > 3 else ""
            if kind is KW and field in FIELD_LABELS:
                await self.market_ask_edit(callback, item_id, made, field)
            else:
                await callback.answer()
        else:
            await callback.answer()

    async def market_ask_edit(
        self, callback: CallbackQuery, item_id: str, made: KworkDraft, field: str
    ) -> None:
        """«✏️»: следующим сообщением человек присылает новый текст одного поля кворка."""
        chat_id = callback.from_user.id
        self._market_edit[chat_id] = (KW.key, item_id, field, time.time())
        self._market_hint.pop(chat_id, None)
        await callback.answer()
        await self.bot.send_message(
            chat_id,
            f"✏️ Пришли одним сообщением {FIELD_ASK[field]} — для кворка «{esc(made.title[:50])}».\n"
            "«стоп» — передумал.",
        )

    def market_editing(self, chat_id: int) -> tuple[str, str, str] | None:
        """Какое поле какого кворка этот человек правит текстом; None — не правит или погас от бездействия."""
        entry = self._market_edit.get(chat_id)
        if entry is None:
            return None
        if time.time() - entry[3] > EDIT_TTL_SEC:
            self._market_edit.pop(chat_id, None)
            return None
        return entry[0], entry[1], entry[2]

    async def take_market_edit(self, message: Message, kind_key: str, item_id: str, field: str) -> None:
        """Новый текст поля кворка из сообщения — после тех же проверок, что и для текста модели."""
        chat_id = message.chat.id
        kind = MARKET_KINDS.get(kind_key) or KW
        text = (message.text or "").strip()
        if text == "/cancel" or text.lower() == BTN_CANCEL:
            self._market_edit.pop(chat_id, None)
            await message.answer("Ладно, без правки.", reply_markup=self.menu(chat_id))
            return
        items = await self.market_items(kind, chat_id)
        item = items.get(item_id)
        if item is None:
            self._market_edit.pop(chat_id, None)
            await message.answer("Этот кворк уже убрали или поставили — панель «🛒 Кворки».")
            return
        made = self.market_object(kind, item)
        persona = await self.persona(chat_id)
        problems = field_problems(made, field, text, persona.as_text(), self.known_tools(chat_id))
        if problems:
            self._market_edit[chat_id] = (kind.key, item_id, field, time.time())  # ждём другой текст
            await message.answer(
                "Так не годится: " + "; ".join(esc(problem) for problem in problems[:4])
                + "\n\nПришли другим сообщением ещё раз. «стоп» — передумал."
            )
            return
        setattr(made, field, clean_field(text))
        if field == "title":
            await self.remember_title(chat_id, made.title)
        items[item_id][kind.field] = made.to_dict()
        await self.market_save(kind, chat_id, items)
        self._market_edit.pop(chat_id, None)
        await self.show_market(kind, chat_id, item_id, made)

    async def edit_or_say(self, callback: CallbackQuery, text: str) -> None:
        """Заменить текст сообщения под кнопкой; не вышло (или кнопка без сообщения) — новым сообщением."""
        if isinstance(callback.message, Message):
            try:
                if callback.message.photo:  # карточка с картинкой: меняется подпись, кнопки снимаются
                    await callback.message.edit_caption(caption=text)
                else:
                    await callback.message.edit_text(text)
                return
            except Exception:  # noqa: BLE001
                log.warning("не обновилось сообщение под кнопкой", exc_info=True)
        await self.say(callback.from_user.id, text)

    async def market_adjust(
        self, callback: CallbackQuery, kind: MarketKind, item_id: str, made: KworkDraft, action: str
    ) -> None:
        """«💰 →» и «📅 →»: следующая цена из списка биржи, следующий срок от 1 до 7 дней."""
        chat_id = callback.from_user.id
        if action == "price":
            asked = [price for price in PRICES if price <= PRICE_MAX_ASKED]
            made.price = next((price for price in asked if price > made.price), asked[0])
        else:
            made.days = made.days % DAYS_ASKED + 1
        items = await self.market_items(kind, chat_id)
        items[item_id][kind.field] = made.to_dict()
        await self.market_save(kind, chat_id, items)
        shown = money(made.price) if action == "price" else f"{made.days} {plural_days(made.days)}"
        await callback.answer(f"{'Цена' if action == 'price' else 'Срок'}: теперь {shown}")
        markup = kwork_keyboard(
            item_id,
            can_form=await self.can_send("kwork", chat_id),
            price=made.price,
            days=made.days,
        )
        if isinstance(callback.message, Message):
            try:
                await callback.message.edit_caption(
                    caption=self.market_caption(kind, made), reply_markup=markup
                )
                return
            except Exception:  # noqa: BLE001
                log.warning("не обновилась карточка кворка", exc_info=True)
        await self.show_market(kind, chat_id, item_id, made)

    async def market_form(
        self, callback: CallbackQuery, kind: MarketKind, item_id: str, made, *, submit: bool
    ) -> None:
        """Шаг 1 — заполнить форму на Kwork и прислать снимки; шаг 2 (submit) — поставить на биржу."""
        chat_id = callback.from_user.id
        if not await self.can_send("kwork", chat_id):
            await callback.answer("Сначала передай вход на Kwork — панель «🌐 Биржи»", show_alert=True)
            return
        if chat_id in self._market_busy:
            await callback.answer("Форма уже заполняется — подожди, сейчас пришлю снимки", show_alert=True)
            return
        if submit:
            items = await self.market_items(kind, chat_id)
            if items.get(item_id, {}).get("sent"):
                await callback.answer("Это уже поставлено на Kwork", show_alert=True)
                return
        self._market_busy.add(chat_id)
        try:
            await callback.answer("Ставлю на Kwork…" if submit else "Заполняю форму на Kwork…")
            if kind is KW:
                result = await (publish_kwork if submit else prepare_kwork)(self.sessions, chat_id, made)
            else:
                result = await (save_sample if submit else prepare_sample)(self.sessions, chat_id, made)
        finally:
            self._market_busy.discard(chat_id)
        if not result.ok and not result.unconfirmed:
            await self.kwork_login_lost(chat_id, result.text)
        await self.send_shots(chat_id, result)
        label = f"\n\n{kind.icon} «{esc(made.title[:60])}»"
        if result.needs_confirm:
            confirm = confirm_kwork_keyboard(item_id) if kind is KW else confirm_sample_keyboard(item_id)
            await self.bot.send_message(chat_id, esc(result.text) + label, reply_markup=confirm)
            return
        if isinstance(callback.message, Message) and submit:
            try:
                await callback.message.edit_reply_markup(reply_markup=None)
            except Exception:  # noqa: BLE001
                log.warning("не обновились кнопки подтверждения", exc_info=True)
        if result.ok:
            items = await self.market_items(kind, chat_id)
            items[item_id]["sent"] = time.time()
            await self.market_save(kind, chat_id, items)
            await self.say(chat_id, esc(result.text) + label)
            return
        if result.unconfirmed:
            await self._keep_unconfirmed(chat_id, kind, item_id, result)
            try:
                await self.bot.send_message(
                    chat_id,
                    esc(result.text) + label + "\n\nЗагляни в кабинет на Kwork: получилось?",
                    reply_markup=placed_answer_keyboard(kind.prefix, item_id),
                )
                return
            except Exception:  # noqa: BLE001 — кнопки не критичны, текст важнее
                log.warning("не ушёл вопрос о подтверждении публикации", exc_info=True)
        await self.say(chat_id, esc(result.text) + label)

    async def publish_all(
        self, chat_id: int, *, callback: CallbackQuery | None = None, answer=None
    ) -> None:
        """«✅ Поставить все на Kwork» — одна очередь с двух мест: панель «🛒 Кворки» и «🏠 Главное».
        callback — нажатие кнопки (ответ всплывашкой); answer — шлёт сообщением: кнопка была на
        «Главном», и её экран перерисовывать не нужно."""
        if not await self.can_send("kwork", chat_id):
            problem = "Сначала передай вход на Kwork — панель «🌐 Биржи»"
        elif chat_id in self._market_busy:
            problem = "Форма уже заполняется — подожди, сейчас пришлю снимки"
        elif not await self.market_waiting(KW, chat_id):
            problem = "Ждущих кворков нет"
        else:
            if callback is not None:
                await callback.answer("Ставлю на Kwork по очереди…")
            await self.publish_waiting(chat_id)
            return
        if callback is not None:
            await callback.answer(problem, show_alert=True)
        elif answer is not None:
            await answer(problem)

    async def publish_waiting(
        self, chat_id: int, *, auto: bool = False, previous: str = ""
    ) -> PublishOutcome:
        """Кворки, ждущие решения, — на Kwork по очереди.

        Каждый ставится как по кнопкам «📦 Заполнить форму» и «✅ Готово», только без паузы между
        ними: снимки и результат приходят в чат после каждого. Кворк, который повторяет уже стоящий
        на бирже, не ставится и остаётся ждать решения человека; кворк, который уже стоит на бирже
        под своим названием, отмечается поставленным. На первой неясности — Kwork не подтвердил
        создание, форма изменилась, вход пропал — останавливается: решает человек, остальные ждут.

        auto — то же самое без кнопки человека, с включёнными «Авто-кворками»: в конце сказано, что
        неудачу бот повторит сам, а очередь на одном кворке не стоит: у которого своя причина —
        пробуются следующие (та же причина и у следующего — неполадка общая, стоп), которого биржа
        не подтвердила непонятно чем — ждёт ответа человека («получилось?»). previous — текст
        прошлой ошибки: та же причина снова — коротко, без вступления, снимков и повторных
        рассказов о близнецах.
        """
        placed, stopped, twins, held, failure = 0, False, 0, 0, ""
        first_failure = ""  # первая причина сбоя в этом кругу: повторилась у следующего — стоп
        questions: list[tuple[str, str, str]] = []  # (id, текст, подпись): вопросы — в конце круга
        quiet = bool(previous)
        self._market_busy.add(chat_id)
        try:
            await self._mark_on_exchange(chat_id)  # уже на бирже — не ставить второй раз
            waiting = await self.market_waiting(KW, chat_id)
            total = len(waiting)
            unclear = await self._unclear_ids(KW, chat_id) if auto else {}
            unclear_ids = self._held_ids(KW, chat_id, unclear) if auto else set()
            if not quiet:
                await self.say(
                    chat_id, (KWORKS_AUTO_PUBLISHING if auto else KWORKS_PUBLISHING).format(count=total)
                )
            on_exchange = [  # что уже на бирже: поставленное раньше и прочитанное из кабинета
                self.market_object(KW, item)
                for item in (await self.market_items(KW, chat_id)).values()
                if isinstance(item, dict) and item.get("sent")
            ]
            on_exchange += [
                KworkDraft(title=title)
                for title in _strings(await self.db.kv_get(f"{EXISTING_KV}:{chat_id}", []))
            ]
            for number, (item_id, _item) in enumerate(waiting, 1):
                items = await self.market_items(KW, chat_id)  # перечитать: могли поправить или убрать
                item = items.get(item_id)
                if item is None or item.get("sent"):
                    continue
                if item_id in unclear_ids:
                    held += 1  # ждёт ответа человека — очередь идёт дальше
                    continue
                made = self.market_object(KW, item)
                twin = kwork_twin(made, on_exchange)
                if twin is not None:
                    twins += 1
                    if not quiet:
                        await self.say(
                            chat_id,
                            KWORK_TWIN.format(
                                number=number,
                                total=total,
                                title=esc(made.title[:60]),
                                twin=esc(twin.title[:60]),
                            ),
                        )
                    continue
                if not made.package_texts or not made.options:  # придуман до пакетов
                    await self.upgrade_packages(chat_id, item_id, made)
                if not quiet:
                    await self.say(
                        chat_id, f"📦 {number} из {total}: «{esc(made.title[:60])}» — заполняю форму…"
                    )
                result = await publish_kwork(self.sessions, chat_id, made)
                self._log_published("Кворк", result, chat_id, auto)
                if not quiet:
                    await self.send_shots(chat_id, result)
                label = f"\n\n🛒 «{esc(made.title[:60])}»"
                if not result.ok:
                    failure = result.text
                    if result.unconfirmed and not _cause_fixed(result):
                        await self._keep_unconfirmed(chat_id, KW, item_id, result)
                        if auto:
                            await self._hold_unclear(KW, chat_id, item_id)
                            questions.append((item_id, result.text, label))
                            continue  # этот ждёт ответа человека — остальные ставятся дальше
                        stopped = True
                        await self.bot.send_message(
                            chat_id,
                            esc(result.text) + label + "\n\nЗагляни в кабинет на Kwork: получилось?",
                            reply_markup=placed_answer_keyboard(KW.prefix, item_id),
                        )
                    else:
                        stopped = True
                        await self.say(chat_id, self._failure_words(result.text, previous, "Ставить") + label)
                        if await self.kwork_login_lost(chat_id, result.text) or not auto:
                            break
                        if "примеров работ" in result.text.casefold():
                            continue  # Требование портфолио относится к конкретной рубрике.
                        if first_failure == result.text:
                            break  # та же причина и у следующего: неполадка общая, дальше не идём
                        first_failure = first_failure or result.text
                        continue  # у этого кворка своя причина — остальные тоже пробуем
                    break
                items = await self.market_items(KW, chat_id)
                if item_id in items:
                    items[item_id]["sent"] = time.time()
                    await self.market_save(KW, chat_id, items)
                placed += 1
                on_exchange.append(made)
                await self.say(chat_id, esc(result.text) + label)
                await asyncio.sleep(random.uniform(*PUBLISH_GAP))  # перед следующим — как человек
            unconfirmed = (self._market_unconfirmed.get(chat_id) or ("",))[0] == KW.key
            # Не поставленные — и тот, на котором остановился, — остаются ждать; близнецы не в счёт:
            # они не поставятся и в следующий раз. Ждущие ответа человека — тоже не в счёте.
            waiting_human = held + len(questions)
            left = total - placed - twins - waiting_human
            retry = auto and stopped  # сбой: бот повторит сам — вопросы «получилось?» очередь не держат
            short = stopped and previous == failure  # о сбое уже сказали одной строкой
            outcome = PublishOutcome(placed, twins, stopped, unconfirmed, failure)
            text = ""
            if stopped and failure.startswith(AUTH_LOST):
                text = "Очередь сохранена. Войди снова через «🌐 Биржи» → Kwork."
            elif stopped and left < 2:
                if retry and not short:
                    text = AUTOPUB_RETRY
            elif stopped:
                text = (
                    f"Остальные ({left}) тоже ставлю сам — когда Kwork снова ответит."
                    if retry
                    else KWORKS_PUBLISH_LEFT.format(left=left)
                ) + (f"\n\n{AUTOPUB_RETRY}" if retry else "")
                if twins:
                    text += "\n\n" + KWORKS_TWINS.format(count=twins)
            elif not placed and (twins or questions):
                text = KWORKS_ONLY_TWINS.format(count=twins) if twins else ""
            else:
                text = KWORKS_PUBLISHED.format(placed=placed, total=total - twins - waiting_human)
                if twins:
                    text += "\n\n" + KWORKS_TWINS.format(count=twins)
            # Итог — когда не молчаливый повтор; сбой с новой причиной — с итогом, даже если повтор
            if text and ((stopped and not short) or (not stopped and not quiet)):
                await self.say(chat_id, text, reply_markup=self.menu(chat_id))
            for asked_id, words, label in questions:  # вопрос «получилось?» — нижним сообщением
                await self.bot.send_message(
                    chat_id,
                    esc(words) + label + "\n\nЗагляни в кабинет на Kwork: получилось?",
                    reply_markup=placed_answer_keyboard(KW.prefix, asked_id),
                )
        finally:
            self._market_busy.discard(chat_id)
        return outcome

    async def publish_samples(self, chat_id: int, *, previous: str = "") -> PublishOutcome:
        """Примеры работ, ждущие решения, — в портфолио Kwork по очереди, без кнопки человека.

        Каждый загружается и сохраняется как по кнопкам «📤 Заполнить форму» и «✅ Сохранить», только
        без паузы между ними. На первой неясности останавливается: форма изменилась или не отвечает —
        бот повторит сам позже. Пример, который Kwork не подтвердил непонятно чем, очередь не держит:
        он ждёт ответа человека («получилось?»), остальные сохраняются дальше.
        previous — текст прошлой ошибки: та же причина снова — коротко и без снимков.
        """
        waiting = await self.market_waiting(PF, chat_id)
        total, placed, stopped, held, failure = len(waiting), 0, False, 0, ""
        first_failure = ""  # первая причина сбоя в этом кругу: повторилась у следующего — стоп
        questions: list[tuple[str, str, str]] = []  # (id, текст, подпись): вопросы — в конце круга
        quiet = bool(previous)
        unclear_ids = self._held_ids(PF, chat_id, await self._unclear_ids(PF, chat_id))
        self._market_busy.add(chat_id)
        try:
            if not quiet:
                await self.say(chat_id, SAMPLES_AUTO_PUBLISHING.format(count=total))
            for number, (item_id, _item) in enumerate(waiting, 1):
                items = await self.market_items(PF, chat_id)  # перечитать: могли поправить или убрать
                item = items.get(item_id)
                if item is None or item.get("sent"):
                    continue
                if item_id in unclear_ids:
                    held += 1  # ждёт ответа человека — очередь идёт дальше
                    continue
                made = self.market_object(PF, item)
                label = f"\n\n🖼 «{esc(made.title[:60])}»"
                if not quiet:
                    await self.say(
                        chat_id, f"🖼 {number} из {total}: «{esc(made.title[:60])}» — загружаю в портфолио…"
                    )
                result = await save_sample(self.sessions, chat_id, made)
                self._log_published("Пример", result, chat_id)
                if not quiet:
                    await self.send_shots(chat_id, result)
                if not result.ok:
                    failure = result.text
                    if result.unconfirmed and not _cause_fixed(result):
                        await self._keep_unconfirmed(chat_id, PF, item_id, result)
                        await self._hold_unclear(PF, chat_id, item_id)
                        questions.append((item_id, result.text, label))
                        continue  # этот ждёт ответа человека — остальные сохраняются дальше
                    stopped = True
                    words = self._failure_words(result.text, previous, "Сохранить")
                    await self.say(chat_id, words + label)
                    if await self.kwork_login_lost(chat_id, result.text) or first_failure == result.text:
                        break
                    first_failure = first_failure or result.text
                    continue  # у этого примера своя причина — остальные тоже пробуем
                items = await self.market_items(PF, chat_id)
                if item_id in items:
                    items[item_id]["sent"] = time.time()
                    await self.market_save(PF, chat_id, items)
                placed += 1
                await self.say(chat_id, esc(result.text) + label)
                await asyncio.sleep(random.uniform(*PUBLISH_GAP))  # перед следующим — как человек
            unconfirmed = (self._market_unconfirmed.get(chat_id) or ("",))[0] == PF.key
            short = stopped and previous == failure  # о сбое уже сказали одной строкой
            if stopped and failure.startswith(AUTH_LOST):
                text = "Очередь сохранена. Войди снова через «🌐 Биржи» → Kwork."
            elif stopped:
                text = f"Остальные ({total - placed - held - len(questions)}) ждут своей очереди."
                text += f"\n\n{AUTOPUB_RETRY}"
            else:
                left = total - held - len(questions)
                text = SAMPLES_AUTO_PUBLISHED.format(placed=placed, total=left) if placed else ""
            # Итог — когда не молчаливый повтор; сбой с новой причиной — с итогом, даже если повтор
            if text and not (short or (quiet and not stopped)):
                await self.say(chat_id, text, reply_markup=self.menu(chat_id))
            for asked_id, words, label in questions:  # вопрос «получилось?» — нижним сообщением
                try:
                    await self.bot.send_message(
                        chat_id,
                        esc(words) + label + "\n\nЗагляни в портфолио на Kwork: получилось?",
                        reply_markup=placed_answer_keyboard(PF.prefix, asked_id),
                    )
                except Exception:  # noqa: BLE001 — кнопки не критичны, текст важнее
                    log.warning("не ушёл вопрос о подтверждении примера", exc_info=True)
        finally:
            self._market_busy.discard(chat_id)
        return PublishOutcome(placed, 0, stopped, unconfirmed, failure)

    @staticmethod
    def _failure_words(text: str, previous: str, what: str) -> str:
        """Сбой авто-постановки: впервые — целиком (снимок прилагается), та же причина снова — одной
        строкой, чтобы каждые несколько часов не присылать одно и то же."""
        if previous and previous == text:
            return AUTOPUB_QUIET.format(what=what, reason=_sentence(text))
        return esc(text)

    @staticmethod
    def _log_published(what: str, result, chat_id: int, auto: bool = False) -> None:
        """Каждая попытка — строкой в журнал: 26.12.2026 неудачная постановка кворка не оставила
        следа, и по журналу было не понять, что именно увидел человек. Только слова бота и подписи
        самой биржи — без названий кворков: журнал публичный."""
        said = "поставлен" if result.ok else "не поставлен: " + _brief(result.text or "неизвестно")
        if not result.ok and getattr(result, "note", ""):
            said += f" [{_brief(result.note, 300)}]"
        log.info("%s %s (чат %s%s)", what.lower(), said, chat_id, ", сам" if auto else "")

    async def _keep_unconfirmed(self, chat_id: int, kind: MarketKind, item_id: str, result) -> None:
        """Биржа не подтвердила публикацию: запомнить, о чём спрашиваем человека, — в памяти и в базе.
        Перезапуск бота не должен ни забыть вопрос, ни открыть форму снова."""
        self._market_unconfirmed[chat_id] = (kind.key, item_id, result.after_text)
        await self.db.kv_set(
            f"{UNCONFIRMED_KV}:{chat_id}",
            {
                "kind": kind.key,
                "id": item_id,
                "after": result.after_text[:2000],
                "asked": time.time(),
            },
        )

    async def _unclear_ids(self, kind: MarketKind, chat_id: int) -> dict[str, float]:
        """Что авто-очередь пропускает: биржа не подтвердила публикацию непонятно чем, ответ — за
        человеком. Сутки прошло — пробуем снова."""
        key = f"{UNCLEAR_KV}:{kind.key}:{chat_id}"
        saved = await self.db.kv_get(key, {})
        saved = saved if isinstance(saved, dict) else {}
        fresh: dict[str, float] = {}
        for item_id, when in saved.items():
            try:
                stamp = float(when or 0)
            except (TypeError, ValueError):
                stamp = 0.0
            if 0 < time.time() - stamp < UNCONFIRMED_EXPIRE_SEC:
                fresh[str(item_id)] = stamp
        if fresh != saved:
            await self.db.kv_set(key, fresh)
        return fresh

    async def _hold_unclear(self, kind: MarketKind, chat_id: int, item_id: str) -> None:
        held = await self._unclear_ids(kind, chat_id)
        held[item_id] = time.time()
        await self.db.kv_set(f"{UNCLEAR_KV}:{kind.key}:{chat_id}", held)

    async def _release_unclear(self, kind: MarketKind, chat_id: int, item_id: str) -> None:
        held = await self._unclear_ids(kind, chat_id)
        if item_id in held:
            del held[item_id]
            await self.db.kv_set(f"{UNCLEAR_KV}:{kind.key}:{chat_id}", held)

    def _held_ids(self, kind: MarketKind, chat_id: int, unclear: dict) -> set[str]:
        """Кого авто-очередь не трогает: непонятные ей и тот, о чём сейчас спрошено человека."""
        pending = self._market_unconfirmed.get(chat_id)
        asked = {pending[1]} if pending is not None and pending[0] == kind.key else set()
        return set(unclear) | asked

    async def restore_market_questions(self) -> None:
        """Вопросы «получилось?», на которые человек не успел ответить до перезапуска, — снова
        в памяти: очередь этого вида ждёт его ответа, а не начинает ставить заново."""
        for key, saved in (await self.db.kv_items(f"{UNCONFIRMED_KV}:")).items():
            tail = key.rsplit(":", 1)[-1]
            if not isinstance(saved, dict) or not tail.isdigit():
                continue
            page = str(saved.get("after") or "").lower()
            if any(caption in page for caption in FIXED_CAPTIONS):
                # Причину этой подписи бот только что поправил, а кворка в кабинете не было (сверка
                # шла до вопроса) — спрашивать не о чем, очередь пробует снова.
                await self.db.kv_delete(key)
                log.info("вопрос «получилось?» снял сам: причина подписи биржи поправлена в этой версии")
                continue
            self._market_unconfirmed[int(tail)] = (
                str(saved.get("kind") or ""),
                str(saved.get("id") or ""),
                str(saved.get("after") or ""),
            )

    async def _question_expired(self, chat_id: int, kind: MarketKind) -> bool:
        """Вопрос «получилось?» простоял без ответа сутки: считаем, что не получилось, и снимаем —
        очередь попробует снова, а сверка с кабинетом перед постановкой не даст поставить кворк дважды."""
        saved = await self.db.kv_get(f"{UNCONFIRMED_KV}:{chat_id}", {})
        asked = float(saved.get("asked") or 0) if isinstance(saved, dict) else 0
        if time.time() - asked < UNCONFIRMED_EXPIRE_SEC:
            return False
        self._market_unconfirmed.pop(chat_id, None)
        await self.db.kv_delete(f"{UNCONFIRMED_KV}:{chat_id}")
        log.info("вопрос «получилось?» простоял без ответа сутки — снят, %s пробую снова", kind.name.lower())
        return True

    async def _remind_unconfirmed(self, chat_id: int, kind: MarketKind, pending: tuple) -> None:
        """Вопрос «получилось?» без ответа: через несколько часов напомнить — кнопки под прежним
        сообщением уехали вверх. Одно напоминание, пока человек не ответит (или через полсутка)."""
        key = f"{UNCONFIRMED_KV}:{chat_id}"
        saved = await self.db.kv_get(key, {})
        now = time.time()
        if not isinstance(saved, dict):
            return
        if now - float(saved.get("asked") or now) < UNCONFIRMED_REMIND_SEC:
            return
        if now - float(saved.get("reminded") or 0) < UNCONFIRMED_AGAIN_SEC:
            return
        await self.db.kv_set(key, {**saved, "reminded": now})
        what = "поставить кворк на Kwork" if kind is KW else "сохранить пример в портфолио Kwork"
        try:
            await self.bot.send_message(
                chat_id,
                f"⏳ Жду ответа: получилось ли {what}? Если нет — повторю сам.",
                reply_markup=placed_answer_keyboard(kind.prefix, pending[1]),
            )
        except Exception:  # noqa: BLE001 — напоминание не критично, очередь ждёт и без него
            log.warning("не ушло напоминание о вопросе «получилось?»", exc_info=True)

    async def exchange_titles(self, chat_id: int) -> set[str] | None:
        """Названия услуг, которые уже стоят на бирже, — из кабинета продавца. None — не прочитался."""
        kworks = await asyncio.to_thread(read_seller_kworks, self.sessions, chat_id)
        if isinstance(kworks, str):
            log.info("кабинет продавца перед постановкой не прочитался: %s", _sentence(kworks))
            return None
        return {title_key(kwork.title) for kwork in kworks}

    async def _mark_on_exchange(self, chat_id: int) -> None:
        """Ждущие кворки, которые уже стоят на бирже, — отметить поставленными, не открывая форму.

        Сверка с кабинетом перед каждой постановкой: кворк мог уйти на биржу руками из черновика
        или в прошлом прогоне, который перезапуск прервал, — второй такой же кворк бирже не нужен."""
        items = await self.market_items(KW, chat_id)
        waiting = {
            item_id: self.market_object(KW, item)
            for item_id, item in items.items()
            if isinstance(item, dict) and not item.get("sent")
        }
        if not waiting:
            return
        titles = await self.exchange_titles(chat_id)
        if not titles:
            return
        from flbot.market.drafts import localized_title

        placed = [
            item_id for item_id, made in waiting.items()
            if title_key(made.title) in titles or title_key(localized_title(made.title)) in titles
        ]
        for item_id in placed:
            items[item_id]["sent"] = time.time()
            log.info("кворк уже стоит на бирже (сверка с кабинетом продавца) — отмечен поставленным")
        if placed:
            await self.market_save(KW, chat_id, items)

    # --- авто-постановка: придуманное уходит на Kwork без кнопки человека ---

    async def autopublishers(self) -> list[int]:
        """Кому включена авто-постановка: владелец основного бота и люди с личными переключателями."""
        people: list[int] = []
        if self.owner_id is not None and not self.paid:
            people.append(self.owner_id)
        allowed = set(await self.audience())
        for key, saved in (await self.db.kv_items(f"{AUTO_KV}:")).items():
            tail = key.rsplit(":", 1)[-1]
            if not tail.isdigit():
                continue
            person = int(tail)
            if person in people or person == self.owner_id or person not in allowed:
                continue  # владелец уже в списке, а чужие и заблокированные автоматикой не пользуются
            if isinstance(saved, dict):
                people.append(person)
        return people

    async def autopublish_round(self) -> None:
        """Один круг: у кого включены «Авто-кворки» / «Авто-примеры» и что-то ждёт — поставить.

        Не мешает кнопкам (занятый формой чат пропускается). Непонятный результат («получилось?»)
        ждёт ответа человека, но очередь не держит: ставится всё остальное. Повтор после сбоя — в
        назначенное время; одни близнецы в очереди — не повод спрашивать форму каждые две минуты.
        """
        if self.paused or self.owner_id is None:
            return
        for chat_id in await self.autopublishers():
            if await self.person_mode(chat_id) == "off" or not await self.can_send("kwork", chat_id):
                continue
            auto = await self.person_auto(chat_id)
            for kind in (KW, PF):
                if not await self.can_send("kwork", chat_id):
                    break  # предыдущая публикация потребовала повторного входа
                if not getattr(auto, PUBLISH_SWITCH[kind]) or chat_id in self._market_busy:
                    continue
                waiting = await self.market_waiting(kind, chat_id)
                key = f"{AUTOPUB_KV}:{kind.key}:{chat_id}"
                note = await self.db.kv_get(key, {})
                note = note if isinstance(note, dict) else {}
                if not waiting:
                    if note:
                        await self.db.kv_delete(key)
                    continue
                if float(note.get("at") or 0) > time.time():
                    continue  # повтор назначен на потом
                ids = sorted(item_id for item_id, _item in waiting)
                if note.get("ids") == ids and not note.get("retry"):
                    continue  # остались одни близнецы: о них уже сказано
                pending = self._market_unconfirmed.get(chat_id)
                if pending is not None and pending[0] == kind.key:
                    unclear = await self._unclear_ids(kind, chat_id)
                    if all(item_id in unclear or item_id == pending[1] for item_id, _item in waiting):
                        if not await self._question_expired(chat_id, kind):
                            await self._remind_unconfirmed(chat_id, kind, pending)
                            continue  # ждём ответа «получилось?» — ставить больше нечего
                log.info(
                    "авто-постановка: %s, ждёт %d — ставлю%s",
                    kind.name,
                    len(waiting),
                    " (повтор)" if note.get("retry") else "",
                )
                await self.autopublish(chat_id, kind, note)

    async def autopublish(self, chat_id: int, kind: MarketKind, note: dict | None = None) -> None:
        """Всё ждущее этого вида — на Kwork; после сбоя — повтор по расписанию.

        Впервые неудача рассказана целиком, дальше о той же причине — одной строкой. Сперва повтор
        скоро (Kwork обычно отвечает медленно недолго), потом всё реже — до трёх часов, и так до
        тех пор, пока не выйдет или человек не выключит переключатель.
        """
        note = note if isinstance(note, dict) else {}
        key = f"{AUTOPUB_KV}:{kind.key}:{chat_id}"
        previous = str(note.get("last") or "")
        if kind is KW:
            outcome = await self.publish_waiting(chat_id, auto=True, previous=previous)
        else:
            outcome = await self.publish_samples(chat_id, previous=previous)
        waiting = await self.market_waiting(kind, chat_id)
        if not waiting or (outcome.unconfirmed and not outcome.stopped):
            await self.db.kv_delete(key)  # всё поставлено — или ждём ответа человека
            return
        tries = int(note.get("tries") or 0) + 1
        delay = AUTOPUB_DELAYS[tries - 1] if tries <= len(AUTOPUB_DELAYS) else AUTOPUB_REPEAT_SEC
        await self.db.kv_set(
            key,
            {
                "at": time.time() + (delay if outcome.stopped else 0),
                "tries": tries,
                "last": outcome.failure if outcome.stopped else "",
                "ids": sorted(item_id for item_id, _item in waiting),
                "retry": outcome.stopped,
            },
        )

    async def autopublish_loop(self) -> None:
        """Своим ходом, отдельно от скана и чтения кабинета: заполнение форм — минуты за раз."""
        await asyncio.sleep(AUTOPUB_FIRST_SEC)
        while True:
            await self._safe(self.autopublish_round, "autopublish_round")
            await asyncio.sleep(AUTOPUB_GAP_SEC)

    async def market_answer(self, callback: CallbackQuery, kind: MarketKind, item_id: str, action: str):
        """«Всё получилось?» после нажатия: да — запомним и отметим, нет — остаётся в черновиках."""
        chat_id = callback.from_user.id
        kept = self._market_unconfirmed.pop(chat_id, None)
        await self.db.kv_delete(f"{UNCONFIRMED_KV}:{chat_id}")  # вопрос снят — и после перезапуска
        # ответ получен — кворк снова в очереди, если он и правда не поставлен
        await self._release_unclear(kind, chat_id, item_id)
        if action == "yes":
            if kind is KW and kept is not None and kept[1] == item_id and kept[2]:
                phrase = learn_kwork_success(kept[2])
                if phrase:
                    await self.db.kv_set(KW_SUCCESS_KV, phrase)
            items = await self.market_items(kind, chat_id)
            if item_id in items:
                items[item_id]["sent"] = time.time()
                await self.market_save(kind, chat_id, items)
            text = f"✅ Отметил: {kind.name} стоит на Kwork."
        elif getattr(await self.person_auto(chat_id), PUBLISH_SWITCH[kind]):
            text = f"Понял: {kind.name} не поставлен — попробую ещё раз сам."
        else:
            text = (
                f"Понял: {kind.name} не поставлен. Кнопка «{'📦' if kind is KW else '📤'} Заполнить "
                "форму» на карточке — и попробуем ещё раз."
            )
        await callback.answer("Отметил" if action == "yes" else "Понял")
        await self.edit_or_say(callback, text)

    def market_hint(self, chat_id: int) -> MarketKind | None:
        """Тему какого вида ждём от этого человека текстом; None — не ждём или погас от бездействия."""
        entry = self._market_hint.get(chat_id)
        if entry is None:
            return None
        if time.time() - entry[1] > EDIT_TTL_SEC:
            self._market_hint.pop(chat_id, None)
            return None
        return KW if entry[0] == KW.key else PF

    async def take_market_hint(self, message: Message, kind: MarketKind) -> None:
        """Тема текстом → кворк или пример на эту тему."""
        chat_id = message.chat.id
        text = (message.text or "").strip()
        self._market_hint.pop(chat_id, None)
        if text == "/cancel" or text.lower() == BTN_CANCEL:
            await message.answer("Ладно, без своей темы.", reply_markup=self.menu(chat_id))
            return
        notice = await message.answer(f"✨ Придумываю {kind.name} на тему «{esc(text[:60])}»…")
        await self.make_market(kind, chat_id, hint=text[:300])
        try:
            await notice.delete()
        except Exception:  # noqa: BLE001
            pass

    # --- логи ---

    def tail_lines(self, only_errors: bool = False) -> list[str]:
        lines = list(self._tail)
        if only_errors:
            lines = [line for line in lines if " ERROR " in line or " WARNING " in line]
            if not lines:
                return ["(ошибок и предупреждений в журнале нет)"]
        return lines[-LOG_LINES:]

    async def cmd_logs(self, message: Message) -> None:
        if not self.is_owner(message.chat.id):
            await message.answer("Журнал — только у владельца.")
            return
        await message.answer(
            "📋 <b>Логи</b>\n\n"
            "Что происходит в боте: сканирования бирж, вызовы модели, работы, ошибки.\n"
            "Полный журнал — на компьютере: workspace/bot.log",
            reply_markup=logs_keyboard(),
        )

    async def cb_logs(self, callback: CallbackQuery) -> None:
        if not self.is_owner(callback.from_user.id):
            await callback.answer("Журнал — только у владельца", show_alert=True)
            return
        kind = (callback.data or "").split(":", 1)[1]
        chat_id = callback.from_user.id
        await callback.answer()
        if kind == "file":
            if not LOG_FILE.exists():
                await self.say(chat_id, "Файл журнала ещё не создан.")
                return
            try:
                await self.bot.send_document(chat_id, FSInputFile(LOG_FILE), caption="📋 Журнал бота")
            except Exception:  # noqa: BLE001 — файл мог быть слишком велик
                await self.say(chat_id, "Файл журнала не отправился — он на компьютере: workspace/bot.log")
            return
        if kind == "jobs":
            await self.send_job_logs(chat_id)
            return
        text = "\n".join(self.tail_lines(only_errors=kind == "errors"))
        text = self._clip(text)
        await self.say(chat_id, f"📋 <b>{self._log_title(kind)}</b>\n<pre><code>{esc(text)}</code></pre>")

    @staticmethod
    def _log_title(kind: str) -> str:
        return {"tail": "Последние события", "errors": "Ошибки и предупреждения"}.get(kind, "Журнал")

    async def send_job_logs(self, chat_id: int) -> None:
        """Журналы действий агента по последним работам — что именно он делал на компьютере."""
        jobs = await self.db.jobs_recent(10)
        if not jobs:
            await self.say(chat_id, "🛠 Работ пока не было — журналов действий нет.")
            return
        for job in jobs:
            folder = Path(job["folder"]) if job["folder"] else None
            path = folder / "actions.log" if folder else None
            if path is None or not path.exists():
                continue
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
            title = (job.get("title") or job["external_id"])[:50]
            await self.say(
                chat_id,
                f"🛠 <b>{esc(title)}</b> · {len(lines)} действий\n"
                f"<pre><code>{esc(chr(10).join(lines[-LOG_LINES:]))}</code></pre>",
            )

    @staticmethod
    def _clip(text: str) -> str:
        return text if len(text) <= LOG_MAX_CHARS else "…\n" + text[-LOG_MAX_CHARS:]

    @staticmethod
    def _short_list(items: list[str], *, per: int, total: int) -> tuple[list[str], int]:
        """Список строк для одного сообщения Telegram: каждая обрезана до per знаков, все вместе
        не длиннее total — иначе сообщение не уйдёт, и человек не узнает о готовой работе.
        Первая строка показывается всегда, пусть и обрезанной. Возвращает показанные строки
        и сколько осталось за кадром."""
        shown: list[str] = []
        spent = 0
        for item in items:
            line = item[:per] + ("…" if len(item) > per else "")
            line = line[:total] + ("…" if len(line) > total else "")
            if shown and spent + len(line) > total:
                break
            shown.append(line)
            spent += len(line)
        return shown, len(items) - len(shown)

    async def noop_callback(self, callback: CallbackQuery) -> None:
        await callback.answer("Уже отправлено ✅")

    async def _run_job(
        self,
        order,
        folder: Path,
        requester: int,
        issues: list[str],
        auto: bool,
        notes: list[str] | None = None,
    ) -> None:
        """notes — правки своими словами: готовую работу вернул человек («🔧 Доработать»); None —
        работа по этому заказу идёт впервые."""
        key = f"{order.platform}:{order.external_id}"
        persona = await self.persona(requester)
        started = time.monotonic()
        try:
            # работа — по ТЗ, как его видит этот человек: его правка и его файлы
            order, names = await self.prepare_job(order, folder, requester)
            notify = self._job_wait_notifier(order, requester, auto)
            runner = JobRunner(self.pipeline.chain, order, folder, persona.as_text(), notify, files=names)
            report, review = await runner.execute(issues, notes=notes)
        except EngineBusy as exc:
            await self.job_waits_for_model(order, requester, issues, auto, exc, notes=notes)
            return
        except EngineError as exc:
            await self.db.job_upsert(order.platform, order.external_id, status="failed")
            await self.announce_job(
                key,
                auto,
                "❌ <b>Работа не удалась</b> — «"
                + esc(order.title[:70])
                + f"»\nМодель: {esc(humanize(exc))}.\nВернись к ней позже кнопкой «🔧 Доработать» "
                "в «🛠 Работы».",
            )
            return
        except Exception:  # noqa: BLE001 — агент не должен ронять бота
            log.exception("работа над заказом %s упала", key)
            await self.db.job_upsert(order.platform, order.external_id, status="failed")
            await self.announce_job(
                key,
                auto,
                "❌ <b>Работа сорвалась</b> — «"
                + esc(order.title[:70])
                + "»\nОшибка внутри исполнителя — подробности в журнале бота.",
            )
            return
        await self.db.kv_delete(job_wait_key(key))
        accepted = review["ok"]
        await self.db.job_upsert(
            order.platform,
            order.external_id,
            status="ready" if accepted else "review",
            report=report,
            review=review,
            rounds=runner.rounds,
        )
        spent = f"{(time.monotonic() - started) / 60:.0f} мин"
        # «Готова» — проверяющий принял; «с замечаниями» — вернул с конкретными пунктами; без тех и
        # других — работа сделана, а проверки не было (модель ответила не по формату): смотрит человек.
        unchecked = not accepted and not review["issues"]
        if accepted:
            verdict = "готова"
        elif unchecked:
            verdict = "сделана без проверки"
        else:
            verdict = "с замечаниями проверяющего"
        head = f"Работа {verdict}" if notes is None else f"Доработал — работа {verdict}"
        text = (
            f"{'✅' if accepted else '⚠️'} <b>{head}</b> — «{esc(order.title[:70])}»\n"
            f"⏱ {spent} · кругов {runner.rounds} · действий {runner.steps}\n"
            + (f"🔧 Правок в списке: {len(notes)}\n" if notes else "")
            + f"📋 {esc(review['summary'] or report[:300])}\n\n"
            f"🗣 <b>Отчёт исполнителя</b>\n<blockquote>{esc(report[:1200])}</blockquote>"
        )
        if review["issues"]:
            # бюджет — по строке после экранирования: сообщение длиннее предела Telegram не уйдёт
            shown, hidden = self._short_list(
                [esc(str(issue)) for issue in review["issues"]], per=1200, total=900
            )
            text += "\n⚠️ <b>Замечания</b>\n" + "\n".join(f"— {issue}" for issue in shown)
            if hidden:
                text += f"\n… и ещё {hidden}."
        # «Авто-сдача»: работу, взятую самой после оформленного заказа, бот может отдать и сама.
        delivered = (
            accepted
            and auto
            and await self.maybe_deliver_auto(
                requester, order, {"status": "ready", "report": report}, folder
            )
        )
        await self.announce_job(
            key,
            auto,
            text,
            folder=folder,
            requester=requester,
            title=order.title,
            closing=True,
            delivered=delivered,
        )
        await self.start_queued_jobs()  # слот освободился: оформленные заказы, ждавшие его, — в работу

    def _job_wait_notifier(self, order, requester: int, auto: bool):
        """Работа начала ждать перегруженную модель — сказать тем, кто её ждёт, а не молчать."""

        async def notify() -> None:
            for chat_id in await self.job_audience(requester, auto):
                await self.say(
                    chat_id,
                    "⏳ <b>Модель перегружена</b> — работа над «"
                    + esc(order.title[:70])
                    + "» ждёт её и продолжится сама (до 10 минут).",
                )

        return notify

    async def job_waits_for_model(
        self,
        order,
        requester: int,
        issues: list[str],
        auto: bool,
        exc,
        notes: list[str] | None = None,
    ) -> None:
        """Модель молчит дольше, чем работа ждала: работа встаёт в очередь и продолжится сама.

        Запись в kv переживает перезапуск бота: после него ждущие работы поднимаются снова —
        вместе с правками человека (notes), если это была доработка.
        """
        key = f"{order.platform}:{order.external_id}"
        record = await self.db.kv_get(job_wait_key(key), {})
        tries = int(record.get("tries", 0))
        title = esc(order.title[:70])
        reason = esc(humanize(exc))
        if tries >= len(JOB_RETRY_STEPS):
            await self.db.job_upsert(order.platform, order.external_id, status="failed")
            await self.db.kv_delete(job_wait_key(key))
            await self.announce_job(
                key,
                auto,
                "❌ <b>Работа не удалась</b> — «"
                + title
                + f"»\nМодель больше часа была недоступна ({reason}). Нажми «🔧 Доработать» "
                "в «🛠 Работы», когда она оживёт.",
                requester=requester,
            )
            return
        delay = JOB_RETRY_STEPS[tries]
        await self.db.kv_set(
            job_wait_key(key),
            {
                "requester": requester,
                "auto": auto,
                "issues": issues,
                "notes": notes,
                "tries": tries + 1,
                "at": time.time() + delay,
            },
        )
        await self.db.job_upsert(order.platform, order.external_id, status="waiting")
        for chat_id in await self.job_audience(requester, auto):
            await self.say(
                chat_id,
                "⏳ <b>Модель перегружена</b> — работу над «"
                + title
                + "» не бросаю.\n"
                f"Модель сейчас не успевает отвечать ({reason}) — это на её стороне, работа не "
                f"пострадала. Продолжу сам примерно через {_minutes(delay)}, нажимать ничего не "
                f"нужно (попытка {tries + 2} из {len(JOB_RETRY_STEPS) + 1}).",
            )
        self.spawn(self._retry_job_later(key, delay))

    async def _retry_job_later(self, key: str, delay: float) -> None:
        await _sleep(delay)
        await self.resume_waiting_job(key, announce=True)

    async def resume_waiting_job(self, key: str, *, announce: bool) -> None:
        """Продолжить работу, ждавшую модель. Запущенную кнопкой или сданную — не трогать."""
        platform, external_id = key.split(":", 1)
        job = await self.db.job_get(platform, external_id)
        order = await self.db.get_order(platform, external_id)
        while job is not None and order is not None and job["status"] == "waiting" and job["folder"]:
            if await self.db.job_count("running") < self.config.auto.max_jobs:
                break
            await _sleep(30)  # слоты заняты другими работами: подождать освобождения
            job = await self.db.job_get(platform, external_id)
        if job is None or order is None or job["status"] != "waiting" or not job["folder"]:
            return
        record = await self.db.kv_get(job_wait_key(key), {})
        requester = record.get("requester", self.owner_id)
        if requester is None:
            return
        auto = bool(record.get("auto", False))
        issues = record.get("issues", job["review"].get("issues") or [])
        notes = record.get("notes")  # доработка с правками человека переживает и ожидание, и перезапуск
        await self.db.job_upsert(platform, external_id, status="running")
        if announce:
            for chat_id in await self.job_audience(requester, auto):
                await self.say(chat_id, "▶️ Продолжаю работу: «" + esc(order.title[:70]) + "»")
        self.spawn(self._run_job(order, Path(job["folder"]), requester, issues, auto, notes=notes))

    async def resume_waiting_jobs(self) -> None:
        """После перезапуска вернуть в очередь работы, которые ждали модель, — и работы, прерванные
        перезапуском: в новом процессе их никто не делает, а слот они держат и висят «в работе»."""
        queued = [(job, "ждала модель до перезапуска") for job in await self.db.jobs_with_status("waiting")]
        for job in await self.db.jobs_with_status("running"):  # бот только что поднялся: исполнителей нет
            key = f"{job['platform']}:{job['external_id']}"
            if job["folder"]:
                await self.db.job_upsert(job["platform"], job["external_id"], status="waiting")
                if not isinstance(await self.db.kv_get(job_wait_key(key)), dict):
                    # старая запись без «для кого»: продолжаем для владельца
                    await self.db.kv_set(
                        job_wait_key(key),
                        {
                            "requester": self.owner_id,
                            "auto": False,
                            "issues": [],
                            "tries": 0,
                            "at": time.time(),
                        },
                    )
                queued.append((job, "прервана перезапуском — начинаю заново"))
            else:
                await self.db.job_upsert(job["platform"], job["external_id"], status="failed")
        for job, why in queued:
            key = f"{job['platform']}:{job['external_id']}"
            log.info("работа %s %s", key, why)
            self.spawn(self._retry_job_later(key, JOB_RESUME_DELAY))

    async def job_footer(self, chat_id: int, key: str, *, delivered: bool) -> str:
        """Чем заканчивается сообщение о готовой работе: что делать с файлами и куда идти дальше.

        Коротко — здесь, по шагам — «📦 Как сдать заказ» кнопкой под этим же сообщением.
        """
        fix = "Что-то не так — «🔧 Доработать»: напишешь правки своими словами."
        if key.startswith(f"{SIDE}:"):
            return SIDE_FOOTER  # стороннее ТЗ: на бирже его нет, сдавать там нечего
        if delivered:
            return (
                "\n\n📦 Работа уже ушла заказчику в чат Kwork. Чтобы заказ считался сданным, нажми "
                f"«Сдать работу» в самом заказе на Kwork. {fix}"
            )
        if await self.deliverable(chat_id, key):
            return (
                "\n\n📁 Файлы — в архиве ниже. Проверь их и отправь заказчику кнопкой «📤 Отправить "
                "заказчику в чат Kwork» — или сдай через заказ на Kwork и нажми «✅ Сдано заказчику». "
                f"{fix}"
            )
        return (
            "\n\n📁 Файлы — в архиве ниже. Проверь их, затем отправь заказчику на бирже и нажми "
            f"«✅ Сдано заказчику». {fix}"
        )

    async def announce_job(
        self,
        key: str,
        auto: bool,
        text: str,
        *,
        folder: Path | None = None,
        requester: int | None = None,
        title: str = "",
        closing: bool = False,
        delivered: bool = False,
    ) -> None:
        """Итог работы: текст, архив с файлами и кнопки. Кому — см. job_audience.

        closing — готовая работа: текст заканчивается тем, что делать с файлами, — оно своё
        для каждого, кому пишем (кому-то доступна отправка заказчику в чат).
        """
        for chat_id in await self.job_audience(requester, auto):
            shown = text
            if closing:
                shown += await self.job_footer(chat_id, key, delivered=delivered)
            await self.say(chat_id, shown)
            if folder is not None:
                await self.send_archive(chat_id, folder, title or key)
            if shown.startswith(("✅", "⚠️", "❌")):
                await self.say(
                    chat_id,
                    "Действия по работе:",
                    reply_markup=job_keyboard(
                        key, finished=False, deliver=await self.deliverable(chat_id, key)
                    ),
                )

    async def send_archive(self, chat_id: int, folder: Path, title: str) -> None:
        archive = await asyncio.to_thread(make_archive, folder)
        if archive is None:
            await self.say(
                chat_id,
                f"📁 Архив не создан (папка пуста или велика) — файлы лежат здесь:\n{esc(str(folder))}",
            )
            return
        try:
            await self.bot.send_document(
                chat_id, FSInputFile(archive), caption=f"📁 Файлы работы: {title[:60]}"
            )
        except Exception:  # noqa: BLE001 — файл мог не отправиться
            log.warning("не отправился архив чату %s", chat_id, exc_info=True)
            await self.say(chat_id, f"📁 Архив не ушёл в чат — файлы здесь:\n{esc(str(folder))}")

    async def cb_job(self, callback: CallbackQuery) -> None:
        action, platform, external_id = (callback.data or "").split(":", 2)
        chat_id = callback.from_user.id
        job = await self.db.job_get(platform, external_id)
        order = await self.db.get_order(platform, external_id)
        if job is None or order is None:
            await callback.answer("Работа не найдена", show_alert=True)
            return
        folder = Path(job["folder"]) if job["folder"] else None
        if action == "zip":
            await callback.answer("Собираю архив…")
            if folder is not None:
                await self.send_archive(chat_id, folder, order.title)
            else:
                await callback.answer("Папка работы не найдена", show_alert=True)
            return
        if action == "done":
            await self.db.job_upsert(platform, external_id, status="done")
            await self.db.kv_delete(job_wait_key(f"{platform}:{external_id}"))
            await self.db.set_order_status(platform, external_id, "done", taken=True)
            if isinstance(callback.message, Message):
                try:
                    await callback.message.edit_text(
                        "✅ Работа отмечена сданной: «" + esc(order.title[:70]) + "»",
                        reply_markup=case_keyboard(f"{platform}:{external_id}"),
                    )
                except Exception:  # noqa: BLE001
                    log.warning("не обновилось сообщение о сдаче", exc_info=True)
            await callback.answer("Отмечено сданным")
            return
        if action == "how":
            await callback.answer()
            await self.show_handover(chat_id, f"{platform}:{external_id}")
            return
        # fix: панель правок своими словами — работа запустится кнопкой «▶️ Доработать»
        if job["status"] == "running":
            await callback.answer("Этот заказ уже в работе", show_alert=True)
            return
        if job["status"] == "waiting":
            await callback.answer(
                "Эта работа ещё делается — дождись результата, потом доработаю", show_alert=True
            )
            return
        if folder is None:
            await callback.answer("Папка работы не найдена", show_alert=True)
            return
        await self.open_rework(callback, job, order)

    # --- доработка готовой работы: правки своими словами ---

    def rework_active(self, chat_id: int) -> Rework | None:
        """Работа, чью панель правок человек держит открытой; None — панели нет или она погасла."""
        entry = self._rework.get(chat_id)
        if entry is None:
            return None
        if time.time() - entry.stamp > EDIT_TTL_SEC:
            self._rework.pop(chat_id, None)
            return None
        return entry

    async def open_rework(self, callback: CallbackQuery, job: dict, order) -> None:
        """«🔧 Доработать»: панель правок — что изменить, своими словами и файлами. Работа не
        запускается, пока человек не нажмёт «▶️ Доработать»; до этого модель не тратится."""
        chat_id = callback.from_user.id
        key = (order.platform, order.external_id)
        self.wizard.pop(chat_id, None)  # текст дальше идёт в правки, а не в анкету
        self._tz_mode.pop(chat_id, None)  # …и не в ТЗ
        self._chat_own.pop(chat_id, None)  # …и не заказчику в чат
        self._naming.pop(chat_id, None)
        if self._filter_edit and self._filter_edit[0] == chat_id:
            self._filter_edit = None  # …и не в фильтры: вопрос о фильтре отменяется без сохранения
        entry = Rework(*key, time.time())
        self._rework[chat_id] = entry
        self._last_order[chat_id] = key
        added, failed = await self.attach_held(chat_id, order)
        entry.files.extend(added)  # файлы, присланные заранее, — уйдут исполнителю с правками
        extra = ""
        if added:
            extra += "\n\n📎 Файлы из ожидания добавил к правкам: " + esc(", ".join(added[:8]))
        if failed:
            extra += "\n" + "\n".join(f"❌ {esc(failure)}" for failure in failed)
        await callback.answer()
        await self.answer_to(chat_id, callback.message)(
            await self.rework_panel(entry, chat_id) + extra,
            reply_markup=rework_keyboard(f"{order.platform}:{order.external_id}", noted=False),
        )

    async def rework_panel(self, entry: Rework, chat_id: int) -> str:
        """Панель правок: состояние работы, замечания проверяющего и что человек уже прислал."""
        job = await self.db.job_get(entry.platform, entry.external_id)
        order = await self.db.get_order(entry.platform, entry.external_id)
        title = order.title if order else entry.external_id
        # бюджеты — по строкам после экранирования: панель должна остаться в пределах одного сообщения
        issues, hidden_issues = self._short_list(
            [
                esc(str(issue)[:240]) + ("…" if len(str(issue)) > 240 else "")
                for issue in ((job or {}).get("review") or {}).get("issues") or []
            ],
            per=1500,
            total=700,
        )
        shown, hidden = self._short_list(
            [esc(note[:300]) + ("…" if len(note) > 300 else "") for note in entry.notes],
            per=1801,
            total=2000,
        )
        lines = [f"🔧 <b>Доработка</b> — «{esc(title[:70])}»"]
        if job:
            lines.append(f"Работа: {JOB_STATE.get(job['status'], job['status'])}.")
        if issues:
            lines += [
                "",
                "⚠️ <b>Замечания проверяющего</b> — исправлю вместе с твоими правками:",
                *[f"— {issue}" for issue in issues],
                *(["… и ещё замечания дальше — все уйдут исполнителю."] if hidden_issues else []),
            ]
        lines += [
            "",
            (
                f"📝 <b>Твои правки</b> — {len(entry.notes)}:"
                if entry.notes
                else "📝 <b>Твои правки</b> — пока пусто."
            ),
            *[f"{number}. {note}" for number, note in enumerate(shown, start=1)],
            *(
                [f"… и ещё {hidden}: все уйдут исполнителю целиком — «▶️ Доработать»."]
                if hidden
                else []
            ),
        ]
        if entry.files:
            lines.append("📎 Файлы с правками: " + esc(", ".join(name[:40] for name in entry.files)))
        lines += [
            "",
            "Напиши, что изменить, — своими словами. Можно несколькими сообщениями: каждое добавится "
            "в список. Правки заказчика — перешли его сообщение сюда. Файлы (исходники, макет, новый "
            "текст) — тоже сюда.",
            "Когда всё собрал — «▶️ Доработать». Бот поправит готовую работу в той же папке, не начиная "
            "с нуля; прежняя версия останется у тебя в чате архивом.",
        ]
        if not entry.notes:
            lines.append(
                "Можно ничего не писать — тогда исправлю только замечания проверяющего."
                if issues
                else "Можно ничего не писать — тогда пройдусь по ТЗ ещё раз и усилю слабые места."
            )
        return "\n".join(lines)

    async def keep_rework_file(
        self, message: Message, entry: Rework, name: str, data: bytes, warning: str
    ) -> bool:
        """Файл, присланный в панели правок: к заказу этого человека, исполнителю уйдёт в input/.

        False — заказ уже не найден (панель закрыта): файл пойдёт в ожидание, как любой другой.
        """
        chat_id = message.from_user.id
        if await self.db.get_order(entry.platform, entry.external_id) is None:
            self._rework.pop(chat_id, None)
            return False
        try:
            saved = await self.tz.add_file(chat_id, entry.platform, entry.external_id, name, data)
        except TzFull as exc:
            await message.answer(f"❌ {esc(exc)}")
            return True
        entry.files.append(saved)
        entry.stamp = time.time()
        await message.answer(
            await self.rework_panel(entry, chat_id) + warning,
            reply_markup=rework_keyboard(f"{entry.platform}:{entry.external_id}", noted=bool(entry.notes)),
        )
        return True

    async def take_rework_text(self, message: Message, entry: Rework) -> None:
        """Сообщение в панели правок — ещё одна правка к готовой работе."""
        chat_id = message.chat.id
        text = (message.text or "").strip()
        if text == "/cancel" or text.lower() == BTN_CANCEL:
            self._rework.pop(chat_id, None)
            await message.answer(
                "Панель правок закрыл — ничего не запускал.", reply_markup=self.menu(chat_id)
            )
            return
        text = text[:REWORK_NOTE_MAX]
        if not text:
            await message.answer("Правка пустая — напиши, что изменить, или нажми «▶️ Доработать».")
            return
        if (
            len(entry.notes) >= REWORK_MAX_ITEMS
            or sum(len(note) for note in entry.notes) + len(text) > REWORK_MAX_CHARS
        ):
            await message.answer(
                "Правок уже много — нажми «▶️ Доработать», остальное пришлёшь следующим кругом.\n"
                "Начать список заново — «🗑 Очистить правки»."
            )
            return
        entry.notes.append(text)
        entry.stamp = time.time()
        await message.answer(
            await self.rework_panel(entry, chat_id),
            reply_markup=rework_keyboard(f"{entry.platform}:{entry.external_id}", noted=True),
        )

    async def cb_rework(self, callback: CallbackQuery) -> None:
        """Кнопки панели правок: «▶️ Доработать» — запустить, «🗑» — очистить список, «❌» — закрыть."""
        action, platform, external_id = (callback.data or "").split(":", 2)
        chat_id = callback.from_user.id
        entry = self._rework.get(chat_id)
        if entry is None or (entry.platform, entry.external_id) != (platform, external_id):
            await callback.answer(
                "Панель правок уже закрыта — нажми «🔧 Доработать» ещё раз", show_alert=True
            )
            return
        entry.stamp = time.time()
        answer = self.answer_to(chat_id, callback.message)
        if action == "fixcancel":
            self._rework.pop(chat_id, None)
            await callback.answer("Закрыл — ничего не запускал")
            await answer("Закрыл панель правок — работа не запускалась.", reply_markup=self.menu(chat_id))
            return
        job = await self.db.job_get(platform, external_id)
        order = await self.db.get_order(platform, external_id)
        if job is None or order is None:
            self._rework.pop(chat_id, None)
            await callback.answer("Работа не найдена", show_alert=True)
            return
        key = f"{platform}:{external_id}"
        if action == "fixclear":
            entry.notes.clear()
            await callback.answer("Список правок очистил")
            await answer(
                await self.rework_panel(entry, chat_id),
                reply_markup=rework_keyboard(key, noted=False),
            )
            return
        if job["status"] in {"running", "waiting"}:
            await callback.answer("Этот заказ уже в работе", show_alert=True)
            return
        if await self.db.job_count("running") >= self.config.auto.max_jobs:
            await callback.answer("Слоты работ заняты — подожди", show_alert=True)
            return
        if not job["folder"]:
            await callback.answer("Папка работы не найдена", show_alert=True)
            return
        notes = list(entry.notes)
        if entry.files:
            notes.append(
                "Вместе с правками прислали файлы — они лежат в input/, используй их: "
                + ", ".join(entry.files)
            )
        issues = [str(issue) for issue in job["review"].get("issues") or []]
        self._rework.pop(chat_id, None)
        for whom in await self.job_audience(chat_id, False):
            await self.undeliver(whom, key)  # правленую версию можно снова отправить заказчику
        await self.db.job_upsert(platform, external_id, status="running")
        await callback.answer("Дорабатываю…")
        await answer(
            f"🔧 Доработываю: «{esc(order.title[:70])}» · правок: {len(entry.notes)}"
            + (" · и замечания проверяющего" if issues else "")
            + "\n⏳ Обычно несколько минут — правленая версия придёт архивом. Прежняя останется у тебя "
            "в чате выше."
        )
        self.spawn(
            self._run_job(order, Path(job["folder"]), chat_id, issues, auto=False, notes=notes)
        )

    # --- как сдать заказ: пояснение по шагам ---

    async def handover_facts(self, chat_id: int, key: str) -> HandoverFacts:
        """Где стоит эта работа и что этому человеку доступно — для пояснения по шагам."""
        job = await self.db.job_get(*key.split(":", 1))
        login = await self.can_send("kwork", chat_id)
        return HandoverFacts(
            status=job["status"] if job else "",
            login=login,
            # кнопка отправки зовёт на панель входа, если входа нет: в пояснении — сразу честно
            can_deliver=login and await self.deliverable(chat_id, key),
            delivered=key in await self.delivered_keys(chat_id),
            automation=await self.automation_for(chat_id),
        )

    async def show_handover(self, chat_id: int, key: str) -> None:
        """«📦 Как сдать заказ» к конкретной работе: шаги по её состоянию. Новым сообщением — отчёт
        о работе, под которым нажата кнопка, остаётся на месте."""
        job = await self.db.job_get(*key.split(":", 1))
        order = await self.db.get_order(*key.split(":", 1))
        if key.startswith(f"{SIDE}:"):  # стороннее ТЗ: шаги биржи тут ни при чём
            state = JOB_STATE.get(job["status"], job["status"]) if job else ""
            await self.say(
                chat_id,
                SIDE_HANDOVER.format(title=esc((order.title if order else "")[:70]), state=esc(state)),
                reply_markup=job_keyboard(key, finished=bool(job and job["status"] == "done")),
            )
            return
        facts = await self.handover_facts(chat_id, key)
        await self.say(
            chat_id,
            handover_text(
                facts,
                title=order.title if order else "",
                state=JOB_STATE.get(job["status"], job["status"]) if job else "",
            ),
            reply_markup=job_keyboard(key, finished=facts.status == "done", deliver=facts.can_deliver),
        )

    async def show_handover_guide(self, callback: CallbackQuery) -> None:
        """«📦 Как сдать заказ» без конкретной работы (у новичка): общий порядок — в то же сообщение."""
        chat_id = callback.from_user.id
        facts = await self.newbie_facts(chat_id)
        text = handover_text(
            HandoverFacts(login=facts.sendable, automation=await self.automation_for(chat_id))
        )
        markup = handover_keyboard(logged=facts.sendable)
        if isinstance(callback.message, Message):
            try:
                await callback.message.edit_text(text, reply_markup=markup)
                await callback.answer()
                return
            except Exception:  # noqa: BLE001 — сообщение могло быть удалено
                log.warning("не обновился экран «Как сдать заказ»", exc_info=True)
        await callback.answer()
        await self.answer_to(chat_id, callback.message)(text, reply_markup=markup)

    # --- запуск ---

    async def restore_state(self) -> None:
        await self.restore_filters()
        mode = await self.db.kv_get(MODE_KV)
        if mode in MODE_TITLES:
            self.config.mode = mode
        saved = await self.db.kv_get(AUTO_KV)
        if isinstance(saved, dict):
            self.config.auto = self.config.auto.model_validate({**self.config.auto.model_dump(), **saved})
        if self.paid:
            # Владельцу платного бота автоматика не положена: сохранившиеся режим «авто» и
            # переключатели не действуют — его кабинет на Kwork ведёт основной бот.
            self.config.mode = "manual" if self.config.mode == "auto" else self.config.mode
            for field in AUTO_SWITCHES:
                setattr(self.config.auto, field, False)
        notes = [
            await self.switch_owner_replies_on(),
            await self.switch_owner_full_auto(),
            await self.switch_owner_everything_on(),
        ]
        self.owner_replies_note = "\n\n".join(note for note in notes if note)
        await self.reset_publish_retries()

    async def reset_publish_retries(self) -> None:
        """После правки постановки назначенные повторы не ждут своего часа — пробуем сразу: иначе
        исправленная ошибка сидела бы в очереди до трёх часов. Метка правки — в базе.

        Вместе с повторами снимаются вопросы «получилось?», заданные до правки: их причиной могло
        быть то самое, что поправлено (27.12.2026 — «Пакеты недоступны для выбранной рубрики»:
        страница об ошибке молчала, к подписи вопрос не привяжешь). Кворк, который всё же встал,
        сверка с кабинетом перед постановкой заметит — двойного не будет."""
        if await self.db.kv_get(PUBLISH_FIX_KV, "") == PUBLISH_FIX:
            return
        for key in await self.db.kv_items(f"{AUTOPUB_KV}:"):
            await self.db.kv_delete(key)
        lifted = 0
        for key in await self.db.kv_items(f"{UNCONFIRMED_KV}:"):
            await self.db.kv_delete(key)
            lifted += 1
        for key in await self.db.kv_items(f"{UNCLEAR_KV}:"):
            await self.db.kv_delete(key)
        self._market_unconfirmed.clear()
        await self.db.kv_set(PUBLISH_FIX_KV, PUBLISH_FIX)
        log.info(
            "после правки постановки повторы назначены заново, вопросов «получилось?» снято: %d", lifted
        )

    async def switch_owner_everything_on(self) -> str:
        """Один раз — по просьбе владельца (2026-12-27: «настрой всю автоматизацию — ничего не
        работает: не отправляет сообщения, не кидает кворки на биржу и примеры тоже») — включить ему
        то, что до сих пор оставалось за его кнопками: ответы заказчикам в чате, постановку кворков
        и примеров на Kwork; и снять паузу уведомлений, из-за которой карточки заказов к нему не
        приходили. До 27 декабря публикация была «его словом» — теперь он сказал его сам. После
        этого решения бот в его настройки больше не вмешивается: выключил сам — значит, выключено.

        Возвращает текст для него; пусто — включать было нечего (не основной бот или уже сделано).
        """
        if self.paid or self.owner_id is None:
            return ""
        if await self.db.kv_get(OWNER_EVERYTHING_KV, False):
            return ""
        await self.db.kv_set(OWNER_EVERYTHING_KV, True)
        if not isinstance(await self.db.kv_get(AUTO_KV), dict):
            return ""  # свежая установка: автоматика по-прежнему выключена, пока сам не включит
        auto = self.config.auto
        turned = []
        for field, title in (
            ("auto_chat", "💬 авто-ответы в чате"),
            ("auto_kworks", "🛒 авто-кворки"),
            ("auto_samples", "🖼 авто-примеры"),
        ):
            if not getattr(auto, field):
                setattr(auto, field, True)
                turned.append(title)
        await self.db.kv_set(AUTO_KV, auto.model_dump())
        muted = await self.user_notify_mode(self.owner_id) == "muted"
        if muted:
            await self.db.kv_set(f"{USER_MODE_KV}:{self.owner_id}", "all")
            await self.note_unpaused(self.owner_id)
        if not turned and not muted:
            return ""
        log.warning("включил владельцу всю автоматику по его просьбе: %s", ", ".join(turned))
        what = (
            ", ".join(turned) if turned else "всё уже было включено"
        ) + ("; уведомления сняты с паузы — заказы снова приходят карточками" if muted else "")
        return (
            "🤖 <b>Вся автоматика — включил сам</b>, по твоей просьбе: "
            + what
            + ".\n\n"
            "Теперь бот делает всё сам: отвечает заказчикам в чате Kwork и ставит придуманные кворки "
            "и примеры работ на биржу — без твоих кнопок, снимки и результат приходят сюда. Kwork не "
            "отвечает — бот повторит сам. Ждущие кворки и примеры уходят на биржу в ближайшие минуты.\n\n"
            "Передумал — «🎛 Режим» и «🔔 Уведомления».\n\n"
            "⚠️ Правила Kwork запрещают программы-автоматизаторы — риск блокировки на тебе."
        )

    async def switch_owner_full_auto(self) -> str:
        """Один раз — по просьбе владельца (2026-12-16: «нужна полная автоматизация всего») — режим
        «Авто» и «Авто-сдача»: бот стоял на паузе, а готовую работу он не отдавал заказчику сам.
        Публикация кворков и первое сообщение в чат тогда остались за его кнопкой — до 27 декабря
        2026, когда он попросил включить и их (switch_owner_everything_on). После этого решения
        бот в его настройки больше не вмешивается.

        Возвращает текст для него; пусто — включать было нечего (не основной бот или уже сделано).
        """
        if self.paid or self.owner_id is None:
            return ""
        if await self.db.kv_get(OWNER_FULL_AUTO_KV, False):
            return ""
        await self.db.kv_set(OWNER_FULL_AUTO_KV, True)
        if not isinstance(await self.db.kv_get(AUTO_KV), dict):
            return ""  # свежая установка: автоматика по-прежнему выключена, пока сам не включит
        auto = self.config.auto
        turned = []
        if self.config.mode != "auto":
            self.config.mode = "auto"
            await self.db.kv_set(MODE_KV, "auto")
            turned.append("режим «Авто»")
        for field, title in (
            ("lightning", "«Молнию»"),
            ("auto_replies", "«Авто-отклики»"),
            ("auto_jobs", "«Авто-выполнение ТЗ»"),
            ("auto_delivery", "«Авто-сдачу»"),
        ):
            if not getattr(auto, field):
                setattr(auto, field, True)
                turned.append(title)
        if not turned:
            return ""
        await self.db.kv_set(AUTO_KV, auto.model_dump())
        log.warning("включил владельцу полную автоматизацию по его просьбе: %s", ", ".join(turned))
        return (
            "🤖 <b>Полная автоматизация — включил сам</b>, по твоей просьбе: "
            + ", ".join(turned)
            + ".\n\n"
            "Теперь бот делает всё сам: находит заказы, пишет отклики и отправляет их на Kwork, "
            "берёт в работу оформленные заказы и сдаёт готовую работу заказчику в чат. Твоими "
            "кнопками остаются публикация кворков и первое сообщение заказчику — это твоё слово. "
            "Передумал — «🎛 Режим».\n\n"
            "⚠️ Правила Kwork запрещают программы-автоматизаторы — риск блокировки на тебе."
        )

    async def switch_owner_replies_on(self) -> str:
        """Один раз — по просьбе владельца (2026-12-14: «сделай все биржи авто сам») — включить ему
        «Молнию» и «Авто-отклики»: правило «две неудачи подряд» выключило их 10 декабря, и они так
        и стояли. Остальные переключатели не трогаем, а после этого решения бота в его настройки
        больше не вмешиваются — только его кнопками.

        Возвращает текст для него; пусто — включать было нечего (не основной бот или уже сделано).
        """
        if self.paid or self.owner_id is None:
            return ""
        if await self.db.kv_get(OWNER_REPLIES_KV, False):
            return ""
        await self.db.kv_set(OWNER_REPLIES_KV, True)
        if not isinstance(await self.db.kv_get(AUTO_KV), dict):
            return ""  # свежая установка: автоматика по-прежнему выключена, пока сам не включит
        auto = self.config.auto
        if auto.lightning and auto.auto_replies:
            return ""
        auto.lightning = auto.auto_replies = True
        await self.db.kv_set(AUTO_KV, auto.model_dump())
        log.warning("включил владельцу «Молнию» и «Авто-отклики» по его просьбе")
        return (
            "⚡ <b>Включил тебе «Молнию» и «Авто-отклики»</b> — по твоей просьбе, без твоих кнопок.\n\n"
            "Теперь бот сам отправляет отклики на Kwork: лучшие — за пару минут, остальные подходящие "
            "— с выдержкой, как человек, не больше 4 в час. После неудачи авто-отправка не выключается "
            "насовсем: пауза — и снова в дело. Если захочешь выключить — «🎛 Режим».\n\n"
            "⚠️ Правила Kwork запрещают программы-автоматизаторы — риск блокировки на тебе."
        )

    async def run(self, registry, poll_interval_sec: int, poll_jitter_sec: int) -> None:
        self.registry = registry
        self.owner_id = await self.db.kv_get(OWNER_KEY)
        # Только личная копия и только явно настроенная папка владельца.
        examples = os.environ.get("FLBOT_SITE_EXAMPLES", "").strip()
        if examples and self.owner_id and not self.paid:
            self.sessions.site_examples_owner = self.owner_id
            self.sessions.site_examples = Path(examples)
        self.registry.set_owner(self.owner_id)  # чей вход годится для общих лент бирж
        await self.restore_state()
        await self.adopt_legacy_persona()
        me = await self.bot.get_me()
        self.username = me.username or ""
        self.register()
        if self.owner_id is not None:
            await self.own_persona(self.owner_id)
            await self.say(
                self.owner_id,
                "🚀 <b>Бот запущен</b> — панель всегда под полем ввода."
                + (" ⏸ Пауза." if self.paused else ""),
                reply_markup=self.menu(self.owner_id),
            )
            if self.owner_replies_note:
                await self.say(self.owner_id, self.owner_replies_note)
                self.owner_replies_note = ""
        restore_success(await self.db.kv_get(SEND_PROOF_KV, ""))  # чем Kwork подтверждает отправку
        restore_kwork_success(await self.db.kv_get(KW_SUCCESS_KV, ""))  # …и создание кворка
        await self.restore_reply_questions()
        await self.restore_market_questions()  # «получилось?» без ответа — очередь этого вида ждёт
        self.spawn(self.sender_loop())  # «Молния» и авто-отклики — в обеих копиях бота, у каждого свои
        self.spawn(self.connects_startup())  # коннекты владельца: если кончились — сказать сразу
        self.spawn(self.cabinet_loop())  # отклики и чаты Kwork: своим ходом, скан не тормозит
        self.spawn(self.autopublish_loop())  # кворки и примеры с авто-постановкой — на Kwork сами
        poll_task = asyncio.create_task(self._poll(poll_interval_sec, poll_jitter_sec))
        self.spawn(self._watch_updates(poll_interval_sec))
        await self.resume_waiting_jobs()
        try:
            await self.dp.start_polling(self.bot)
        except TelegramConflictError:
            log.error("бот уже запущен в другом месте: Telegram отдаёт сообщения только одной копии")
            raise
        finally:
            poll_task.cancel()

    async def scheduled_reports(self, now: datetime | None = None) -> None:
        """В summary_hour по Москве — цифры дня; в понедельник к ним — цифры недели. Владельцу —
        в обеих копиях бота: в платном это цифры его сервиса."""
        if self.owner_id is None or not 0 <= self.config.summary_hour <= 23:
            return
        now = now or datetime.now(MSK)
        if now.hour != self.config.summary_hour:
            return
        stamp = now.strftime("%Y%m%d")
        if await self.db.kv_get(SUMMARY_KV) == stamp:
            return  # за этот день сводка уже ушла
        await self.db.kv_set(SUMMARY_KV, stamp)
        await self.say(self.owner_id, await self.summary_text(now))

    async def summary_text(self, now: datetime | None = None) -> str:
        """Цифры за сутки по Москве; в понедельник — ещё и за прошедшую неделю."""
        now = now or datetime.now(MSK)
        numbers = await self.stats.snapshot()
        today = numbers["today"]
        midnight = now.replace(hour=0, minute=0, second=0, microsecond=0).astimezone(UTC)
        found = await self.db.count_new_orders(midnight.isoformat(timespec="seconds"))
        lines = [
            f"📊 <b>Сводка за {WEEKDAYS[now.weekday()]}, {now.day} {MONTHS[now.month - 1]}</b>\n",
            f"📚 Новых заказов замечено: {found}",
            f"👁 Показано в списках: {today['shown']}",
            f"📤 Откликов отправлено: {today['sent']}"
            + (f" — из них «Молнией» {today['auto']}" if today["auto"] else ""),
            f"🛠 Работ выполнено: {today['jobs']}",
        ]
        if self.owner_id is not None:  # совет ассистента — одна строка: что делать завтра первым делом
            try:
                advice = await self.assistant_step(self.owner_id)
                lines.append(f"🧭 Ассистент: {esc(advice.title)}")
            except Exception:  # noqa: BLE001
                log.warning("совет ассистента для сводки не посчитался", exc_info=True)
        if self.paid:  # владельцу сервиса — ещё и кто платит
            users = (await self.db.kv_get(USERS_KEY, {})) or {}
            active = sum(1 for info in users.values() if info and subscribed(info, now.timestamp()))
            waiting = sum(1 for info in users.values() if info and info.get("status") == PENDING)
            lines.append(f"👥 Подписчиков: {active}" + (f" · ждут решения: {waiting}" if waiting else ""))
        if now.weekday() == 0:
            week = numbers["week"]
            since = midnight - timedelta(days=7)
            found_week = await self.db.count_new_orders(since.isoformat(timespec="seconds"))
            lines += [
                "",
                f"📅 <b>Прошедшая неделя</b>: заказов замечено {found_week} · показано {week['shown']} · "
                f"откликов {week['sent']} · работ {week['jobs']}",
            ]
        return "\n".join(lines)

    async def _poll(self, interval: int, jitter: int) -> None:
        """Круги работы: между полными обходами бирж — быстрые проверки самого нового.

        Полный обход идёт раз в interval (каталог целиком, все биржи). Пока он не подошёл,
        каждые quick_interval_sec — быстрый обход: первые страницы Kwork, чтобы новый заказ
        заметить через минуту-две, а не через пять. Долгий полный обход сам впускает новое
        вне очереди (jump_the_queue), поэтому быстрые проверки его не прерывают.
        """
        await asyncio.sleep(3)
        quick_gap = self.config.quick_interval_sec
        next_full = 0.0
        while True:
            full = time.monotonic() >= next_full
            if full:
                next_full = time.monotonic() + interval + random.uniform(0, jitter)
            for step in (
                self.check_subscriptions,
                self.sweep_phone_logins,
                self.refresh_owner_niches,
                self.scheduled_reports,
                self.run_scan if full else self.quick_scan,
            ):
                await self._safe(step, step.__name__)
            await asyncio.sleep(quick_gap if quick_gap > 0 else interval + random.uniform(0, jitter))

    async def _safe(self, step, name: str) -> None:
        try:
            await step()
        except Exception:  # noqa: BLE001 — цикл не должен останавливаться
            log.exception("ошибка в цикле: %s", name)

    async def quick_scan(self) -> ScanStats:
        return await self.run_scan(quick=True)

    async def _watch_updates(self, interval: int) -> None:
        """На сервере: следит за репозиторием и за лимитом времени задачи; пора — завершает
        бота, чтобы задача GitHub Actions сохранила состояние и подняла его заново."""
        if not updates.enabled():
            return
        deadline = time.monotonic() + updates.max_uptime_sec()
        while True:
            await asyncio.sleep(interval)
            reason = None
            if await asyncio.to_thread(updates.pending):
                reason = "в репозитории новая версия"
            elif time.monotonic() > deadline:
                reason = "пора сменить запуск: лимит времени задачи"
            if reason:
                await self.stop_for_restart(reason, interval)
                return

    async def stop_for_restart(self, reason: str, interval: int) -> None:
        """Дождаться окончания работ и остановиться; текущие работы не обрывать."""
        log.info("%s — завершаю работу до перезапуска", reason)
        waited = 0
        while await self.db.job_count("running") and waited < 60 * 60:
            await asyncio.sleep(interval)
            waited += interval
        if self.owner_id is not None:
            await self.say(self.owner_id, f"🔄 {reason.capitalize()} — перезапускаюсь. Секунду.")
        try:
            await self.dp.stop_polling()
        except RuntimeError:  # noqa: BLE001 — опрос ещё не начался
            log.warning("опрос ещё не запущен, перезапуск отложен")
