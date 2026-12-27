"""Клавиатуры бота: постоянная панель и кнопки под сообщениями."""

from __future__ import annotations

from aiogram.types import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    ReplyKeyboardMarkup,
)

from flbot.config import AutoConfig
from flbot.core.newbie import BOT_STEP_BUTTONS, MAIN_GUIDES, ExchangeGuide, others_buttons
from flbot.core.pipeline import Processed
from flbot.core.seller_profile import FAQ_URL, LESSONS_URL, SAFETY_INFO_URL
from flbot.telegram.access import RENEW, plural_days, subscribed

BTN_HOME = "🏠 Главное"
BTN_SCAN = "🔍 Сканировать"
BTN_STATUS = "📊 Статус"
BTN_PERSONA = "📝 Анкета"
BTN_PERSONA_DONE = "📝 Анкета ✓"
BTN_FILTERS = "⚙️ Фильтры"
BTN_MODE = "🎛 Режим"
BTN_USERS = "👥 Доступ"
BTN_JOBS = "🛠 Работы"
BTN_KWORKS = "🛒 Кворки"
BTN_ASSISTANT = "🧭 Ассистент"
BTN_SESSIONS = "🌐 Биржи"
BTN_LOGS = "📋 Логи"
BTN_HELP = "❓ Помощь"
BTN_START = "🎓 Новичку"
BTN_ORDERS = "📚 Заказы"
BTN_NOTIFY = "🔔 Уведомления"
BTN_SUBSCRIPTION = "💳 Подписка"
# Три раздела работы с заказами (26 декабря 2026: «сделай разделы: заказы в работе, чат с
# заказчиком, стороннее тз») — и на постоянной панели, и на «🏠 Главное».
BTN_INWORK = "🧑‍💻 Заказы в работе"
BTN_CHATS = "💬 Чат с заказчиком"
BTN_SIDE = "📄 Стороннее ТЗ"
FILTER_EDIT_KEYS = ("min_budget", "max_budget", "include_any", "exclude")
FILTER_LABELS = {
    "min_budget": "💰 Бюджет от",
    "max_budget": "💰 Бюджет до",
    "include_any": "🔎 Обязательные слова",
    "exclude": "🚫 Исключить слова",
}
BTN_PAUSE = "⏸ Пауза"
BTN_RESUME = "▶️ Продолжить"
BTN_CANCEL = "стоп"  # слово-выход из анкеты; кнопкой не показывается

PAGE_SIZE = 8  # заказов на странице дайджеста


def main_menu(
    *, is_owner: bool, paused: bool, persona_filled: bool, subscription: bool = False
) -> ReplyKeyboardMarkup:
    """Постоянная панель под полем ввода. Владельцу — управление, остальным — работа и свой режим.

    subscription — в платной копии бота у пользователя есть кнопка «💳 Подписка».
    """
    persona = KeyboardButton(text=BTN_PERSONA_DONE if persona_filled else BTN_PERSONA)
    last = [KeyboardButton(text=BTN_NOTIFY), KeyboardButton(text=BTN_MODE)]  # режим — у каждого свой
    if subscription and not is_owner:
        last.append(KeyboardButton(text=BTN_SUBSCRIPTION))
    rows = [
        [KeyboardButton(text=BTN_HOME), KeyboardButton(text=BTN_SCAN), KeyboardButton(text=BTN_STATUS)],
        [KeyboardButton(text=BTN_ASSISTANT), KeyboardButton(text=BTN_KWORKS), KeyboardButton(text=BTN_START)],
        [KeyboardButton(text=BTN_HELP), KeyboardButton(text=BTN_ORDERS), KeyboardButton(text=BTN_JOBS)],
        [KeyboardButton(text=BTN_INWORK), KeyboardButton(text=BTN_CHATS), KeyboardButton(text=BTN_SIDE)],
        [
            KeyboardButton(text=BTN_SESSIONS),
            persona,
            KeyboardButton(text=BTN_FILTERS),
        ],
        last,
    ]
    if is_owner:
        rows.append(
            [
                KeyboardButton(text=BTN_USERS),
                KeyboardButton(text=BTN_MODE),
                KeyboardButton(text=BTN_LOGS),
            ]
        )
        rows.append([KeyboardButton(text=BTN_RESUME if paused else BTN_PAUSE)])
    return ReplyKeyboardMarkup(
        keyboard=rows,
        resize_keyboard=True,
        is_persistent=True,
        input_field_placeholder="Ниже — панель управления ⬇️",
    )


def order_key(item: Processed) -> str:
    return f"{item.order.platform}:{item.order.external_id}"


# Telegram принимает в callback_data не больше 64 байт — длинную кнопку отвергает вместе со всем
# сообщением (BUTTON_DATA_INVALID). Freelancer.com даёт заказам id-«слаги» по 50–60 знаков: список
# заказов с такой кнопкой не уходил в чат, а после трёх неудач заказы помечались показанными.
CALLBACK_BYTES = 64
SHORT_MARK = "~"  # укороченный id в кнопке: платформа, «~» и последние знаки полного id
SHORT_TAIL = 24


def fit_key(prefix: str, key: str) -> str:
    """Ключ заказа для кнопки с этим prefix: целиком, если влезает в предел, иначе укороченный.
    Укороченный обратно разворачивает бот до обработчиков (BotApp.expand_short_key)."""
    if len((prefix + key).encode()) <= CALLBACK_BYTES:
        return key
    platform, _, external_id = key.partition(":")
    return f"{platform}:{SHORT_MARK}{external_id[-SHORT_TAIL:]}"


def fitted(rows: list[list[InlineKeyboardButton]]) -> InlineKeyboardMarkup:
    """Клавиатура без кнопок, которых Telegram не примет: одна длинная не должна ронять сообщение."""
    kept = [
        [
            button
            for button in row
            if getattr(button, "callback_data", None) is None
            or len(button.callback_data.encode()) <= CALLBACK_BYTES
        ]
        for row in rows
    ]
    return InlineKeyboardMarkup(inline_keyboard=[row for row in kept if row])


def _on_off(value: bool) -> str:
    return "вкл ✅" if value else "выкл"


def mode_keyboard(mode: str, auto: AutoConfig | None) -> InlineKeyboardMarkup:
    """Панель режима — личная для каждого. auto=None — этому человеку автоматика не положена
    (владельцу платного бота: его кабинет на Kwork ведёт основной бот, а с одного аккаунта
    два бота отправили бы заказчику по отклику)."""
    row = [
        InlineKeyboardButton(
            text=f"{'● ' if mode == 'manual' else '▪ '}✋ Ручной", callback_data="mode:manual"
        )
    ]
    if auto is not None:
        row.append(
            InlineKeyboardButton(
                text=f"{'● ' if mode == 'auto' else '▪ '}🤖 Авто", callback_data="mode:auto"
            )
        )
    row.append(
        InlineKeyboardButton(text=f"{'● ' if mode == 'off' else '▪ '}⏸ Пауза", callback_data="mode:off")
    )
    rows = [row]
    if auto is not None:
        rows += [
            [
                InlineKeyboardButton(
                    text=f"📋 Авто-отклики: {_on_off(auto.auto_replies)}",
                    callback_data="cfg:auto_replies",
                )
            ],
            [
                InlineKeyboardButton(
                    text=f"🛠 Авто-выполнение ТЗ: {_on_off(auto.auto_jobs)}",
                    callback_data="cfg:auto_jobs",
                )
            ],
            [
                InlineKeyboardButton(
                    text=f"📦 Авто-сдача: {_on_off(auto.auto_delivery)}",
                    callback_data="cfg:auto_delivery",
                )
            ],
            [
                InlineKeyboardButton(
                    text=f"⚡ Молния: {_on_off(auto.lightning)}", callback_data="cfg:lightning"
                )
            ],
            [
                InlineKeyboardButton(
                    text=f"💬 Авто-ответы в чате: {_on_off(auto.auto_chat)}",
                    callback_data="cfg:auto_chat",
                )
            ],
            [
                InlineKeyboardButton(
                    text=f"🛒 Авто-кворки: {_on_off(auto.auto_kworks)}",
                    callback_data="cfg:auto_kworks",
                )
            ],
            [
                InlineKeyboardButton(
                    text=f"🖼 Авто-примеры: {_on_off(auto.auto_samples)}",
                    callback_data="cfg:auto_samples",
                )
            ],
            [
                InlineKeyboardButton(
                    text=f"🔌 Коннекты Kwork: по {_pace(auto.connects_pace)} в день",
                    callback_data="cfg:pace",
                )
            ],
            [
                InlineKeyboardButton(
                    text=f"💰 Цена в отклике: {PRICE_TITLES[auto.price_level]}",
                    callback_data="cfg:price",
                )
            ],
        ]
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _pace(pace: int) -> str:
    """«одному» / «два» / «три» — сколько коннектов в день тратит бот."""
    return {1: "одному", 2: "два", 3: "три"}.get(pace, str(pace))


PRICE_TITLES = {
    "min": "минимум бюджета",
    "mid": "середина бюджета",
    "top": "верх бюджета",
}


def digest_keyboard(
    digest_id: str,
    page: int,
    pages: int,
    items: list[Processed],
    start: int,
    ready_keys: set[str] = frozenset(),
    sendable_keys: set[str] = frozenset(),
) -> InlineKeyboardMarkup:
    """Кнопки страницы: листание и по строке на заказ — отклик, ссылка и отправка.

    ready_keys — заказы, чей черновик уже написан для этого пользователя (📝 вместо ✍️).
    sendable_keys — заказы, которые можно отправить на биржу прямо отсюда (кнопка 📤).
    """
    rows = []
    if pages > 1:
        nav = []
        if page > 0:
            nav.append(InlineKeyboardButton(text="◀️", callback_data=f"pg:{digest_id}:{page - 1}"))
        nav.append(InlineKeyboardButton(text=f"{page + 1}/{pages}", callback_data="pg:stay"))
        if page < pages - 1:
            nav.append(InlineKeyboardButton(text="▶️", callback_data=f"pg:{digest_id}:{page + 1}"))
        rows.append(nav)
    for offset, item in enumerate(items):
        key = order_key(item)
        button = fit_key("card:", key)  # проверки — по полному ключу, в кнопку — какой влезет
        row = [
            InlineKeyboardButton(
                text="📝 отклик" if key in ready_keys else "📖 карточка",
                callback_data=f"card:{button}",
            )
        ]
        if item.order.url:
            number = start + offset
            width = 22 if key in sendable_keys else 30  # рядом кнопка 📤 — названию места меньше
            title = item.order.title[:width] + ("…" if len(item.order.title) > width else "")
            row.append(InlineKeyboardButton(text=f"{number}. 🔗 {title}", url=item.order.url))
        if key in sendable_keys:
            row.append(InlineKeyboardButton(text="📤", callback_data=f"send:{button}"))
        rows.append(row)
    return fitted(rows)


def card_keyboard(
    item: Processed,
    *,
    drafted: bool,
    can_send: bool = False,
    already_sent: bool = False,
    gone: bool = False,
    edited: bool = False,
    files: int = 0,
) -> InlineKeyboardMarkup:
    """Кнопки полной карточки заказа. gone — биржа заказ больше не показывает: новый отклик поздно,
    а «Выполнить ТЗ» остаётся: заказ закрывается и тогда, когда заказчик выбрал этого исполнителя.
    edited — этот человек уже поправил ТЗ или приложил файлы (у каждого свои).
    files — сколько файлов заказчик приложил к заказу на самой бирже: их можно получить сюда."""
    key = fit_key("tzreset:", order_key(item))  # самый длинный prefix этой клавиатуры
    rows = []
    if gone:
        rows.append([InlineKeyboardButton(text="⛔ Отклик уже поздно — заказ закрыт", callback_data="noop")])
    elif already_sent:
        rows.append([InlineKeyboardButton(text="✅ Отклик уже отправлен", callback_data="noop")])
    else:
        if not drafted:
            rows.append([InlineKeyboardButton(text="✍️ Написать отклик", callback_data=f"draft:{key}")])
        elif can_send:
            rows.append(
                [InlineKeyboardButton(text="📤 Отправить отклик на биржу", callback_data=f"send:{key}")]
            )
        else:
            rows.append(
                [
                    InlineKeyboardButton(
                        text="📋 Текст отклика отдельно", callback_data=f"text:{key}"
                    ),
                    InlineKeyboardButton(text="🔄 Переписать", callback_data=f"redo:{key}"),
                ]
            )
    if files:
        rows.append(
            [
                InlineKeyboardButton(
                    text=f"📎 Файлы с заказа ({files})", callback_data=f"files:{key}"
                )
            ]
        )
    work = [
        InlineKeyboardButton(
            text="✏️ ТЗ и файлы ✓" if edited else "✏️ ТЗ и файлы", callback_data=f"tz:{key}"
        )
    ]
    if item.declined is None:
        work.append(InlineKeyboardButton(text="🛠 Выполнить ТЗ", callback_data=f"run:{key}"))
    rows.append(work)
    tail = []
    if item.order.url:
        tail.append(InlineKeyboardButton(text="🔗 Открыть заказ", url=item.order.url))
    tail.append(InlineKeyboardButton(text="❌ Скрыть", callback_data=f"hide:{key}"))
    rows.append(tail)
    return fitted(rows)


def tz_keyboard(key: str, *, edited: bool) -> InlineKeyboardMarkup:
    """Панель правки ТЗ: «Готово» — вернуться к карточке; «↩️» — убрать и текст, и файлы."""
    key = fit_key("tzreset:", key)
    rows = [[InlineKeyboardButton(text="✅ Готово", callback_data=f"tzdone:{key}")]]
    if edited:
        rows[0].append(
            InlineKeyboardButton(text="↩️ Вернуть исходное ТЗ", callback_data=f"tzreset:{key}")
        )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def attach_keyboard(title: str) -> InlineKeyboardMarkup:
    """Файл пришёл без заказа: приложить его к последнему заказу, который человек открывал."""
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=f"📎 К заказу «{title[:30]}»", callback_data="att")]
        ]
    )


def persona_keyboard() -> InlineKeyboardMarkup:
    """Вход в анкету: рассказ своими словами — текстом; по одному вопросу — кнопкой; из того, что
    человек уже продаёт на Kwork, — тоже кнопкой."""
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="✍️ Ответить по вопросам", callback_data="pers:ask")],
            [InlineKeyboardButton(text="📥 Взять с Kwork", callback_data="pers:kwork")],
            [InlineKeyboardButton(text="📝 Черновик профиля", callback_data="pers:profile")],
            [InlineKeyboardButton(text="🎓 Тест продавца Kwork", callback_data="pers:safety")],
        ]
    )


def profile_draft_keyboard(token: str = "") -> InlineKeyboardMarkup:
    rows = []
    if token:
        rows.append([
            InlineKeyboardButton(text="✅ Сохранить черновик", callback_data=f"pers:profile_save:{token}")
        ])
    rows.extend([
        [InlineKeyboardButton(text="✍️ Услуги, языки и условия", callback_data="pers:profile_edit")],
        [InlineKeyboardButton(text="✍️ Личная анкета", callback_data="pers:ask")],
        [InlineKeyboardButton(text="📝 Сформировать черновик", callback_data="pers:profile")],
    ])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def seller_safety_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="📚 Официальные уроки", url=LESSONS_URL)],
        [InlineKeyboardButton(text="🔗 Справка Kwork", url=FAQ_URL)],
        [InlineKeyboardButton(text="🔗 Об обучении и мини-тесте", url=SAFETY_INFO_URL)],
        [InlineKeyboardButton(text="📝 Черновик профиля", callback_data="pers:profile")],
    ])


def story_keyboard() -> InlineKeyboardMarkup:
    """Черновик анкеты из рассказа: сохранить или пройти по вопросам с этими ответами."""
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="✅ Всё верно, сохранить", callback_data="pers:save")],
            [InlineKeyboardButton(text="✍️ Исправить по вопросам", callback_data="pers:ask")],
        ]
    )


def case_keyboard(key: str) -> InlineKeyboardMarkup:
    """Работа сдана заказчику: записать её в анкету как реальную работу; заказчик попросил
    правки — доработать; объяснение сдачи — под тем же сообщением."""
    work = fit_key("deliver:", key)
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="➕ В анкету как работу", callback_data=f"pers:add:{fit_key('pers:add:', key)}"
                )
            ],
            [
                InlineKeyboardButton(text="🔧 Доработать", callback_data=f"fix:{work}"),
                InlineKeyboardButton(text="📦 Как сдать заказ", callback_data=f"how:{work}"),
            ],
        ]
    )


def sessions_keyboard(
    platforms: dict[str, dict], open_windows: set[str], *, oneshot: bool = False
) -> InlineKeyboardMarkup:
    """Панель биржевых сессий: по строке на биржу — войти и проверить; внизу — отправка без подтверждения."""
    rows = []
    for platform, info in platforms.items():
        window = " 🖥открыто" if platform in open_windows else ""
        rows.append(
            [
                InlineKeyboardButton(
                    text=f"🔓 Войти — {info['title']}", callback_data=f"ses:login:{platform}"
                ),
                InlineKeyboardButton(
                    text=f"✅ {info['title']}{window}", callback_data=f"ses:check:{platform}"
                ),
            ]
        )
    rows.append(
        [
            InlineKeyboardButton(text="💻 Установить — Windows", callback_data="ses:setup"),
            InlineKeyboardButton(text="💻 Установить — Mac", callback_data="ses:macsetup"),
        ]
    )
    rows.append([InlineKeyboardButton(text="🔄 Проверить все", callback_data="ses:check:all")])
    rows.append(
        [
            InlineKeyboardButton(
                text=f"📤 Отправка без подтверждения: {'вкл ✅' if oneshot else 'выкл'}",
                callback_data="ses:oneshot",
            )
        ]
    )
    rows.append([InlineKeyboardButton(text="🎓 С чего начать — по каждой бирже", callback_data="nb:start")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def login_ways_keyboard(platform: str) -> InlineKeyboardMarkup:
    """Откуда войти: с телефона страницу ведёт сам бот по снимку, с компьютера — программа
    входа (своя у Windows и у Mac)."""
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="📱 С телефона", callback_data=f"ses:phone:{platform}")],
            [
                InlineKeyboardButton(text="🪟 С компьютера — Windows", callback_data=f"ses:pc:{platform}"),
                InlineKeyboardButton(text="🍎 С компьютера — Mac", callback_data=f"ses:mac:{platform}"),
            ],
        ]
    )


# --- новичку: с чего начать на биржах ---


def start_keyboard(logged: set[str] = frozenset()) -> InlineKeyboardMarkup:
    """Экран «🎓 Новичку»: карточка каждой подключённой биржи (✅ — вход в боте уже есть)."""
    rows = []
    line = []
    for guide in MAIN_GUIDES:
        line.append(
            InlineKeyboardButton(
                text=("✅ " if guide.key in logged else "") + f"🎓 {guide.title}",
                callback_data=f"nb:guide:{guide.key}",
            )
        )
        if len(line) == 2:
            rows.append(line)
            line = []
    if line:
        rows.append(line)
    rows.append([InlineKeyboardButton(text="🎓 Другие биржи — куда ещё идти", callback_data="nb:others")])
    rows.append([InlineKeyboardButton(text="📦 Как сдать заказ — по шагам", callback_data="nb:hand")])
    rows.append(
        [
            InlineKeyboardButton(text="🌐 Вход в боте", callback_data="nb:login"),
            InlineKeyboardButton(text="📝 Анкета", callback_data="nb:persona"),
            InlineKeyboardButton(text="🛒 Кворки", callback_data="ast:market"),
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def guide_keyboard(guide: ExchangeGuide, done: list[str] | tuple[str, ...] = ()) -> InlineKeyboardMarkup:
    """Карточка биржи: шаги с галочками («✅ Сделал» — переключает), кнопки шагов бота, регистрация."""
    checked = set(done or ())
    rows = []
    for step in guide.steps:
        row = [
            InlineKeyboardButton(
                text=("✅ " if step.key in checked else "⬜ ") + step.title[:60],
                callback_data=f"nb:tick:{guide.key}:{step.key}",
            )
        ]
        if step.bot and step.key in BOT_STEP_BUTTONS:
            text, data = BOT_STEP_BUTTONS[step.key]
            row.append(InlineKeyboardButton(text=text, callback_data=data))
        rows.append(row)
    links = [
        InlineKeyboardButton(text="🔗 Регистрация", url=guide.register_url),
        InlineKeyboardButton(text="🔗 Справка биржи", url=guide.help_url) if guide.help_url else None,
    ]
    rows.append([button for button in links if button is not None])
    if guide.key == "kwork":
        rows.append([InlineKeyboardButton(text="🎓 Тест продавца Kwork", callback_data="pers:safety")])
        rows.append([InlineKeyboardButton(text="📝 Черновик профиля", callback_data="pers:profile")])
    if guide.bot:
        rows.append([InlineKeyboardButton(text="🔐 Войти в боте", callback_data=f"ses:login:{guide.key}")])
    rows.append([InlineKeyboardButton(text="◀️ К новичку", callback_data="nb:start")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def others_keyboard() -> InlineKeyboardMarkup:
    """Остальные биржи: по строке ссылки на каждую."""
    rows = []
    line = []
    for title, url in others_buttons():
        line.append(InlineKeyboardButton(text=title[:42], url=url))
        if len(line) == 2:
            rows.append(line)
            line = []
    if line:
        rows.append(line)
    rows.append([InlineKeyboardButton(text="◀️ К новичку", callback_data="nb:start")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def phone_keyboard(screen, generation: int, *, computer: bool = False) -> InlineKeyboardMarkup:
    """Снимок страницы входа: вписать в поле, нажать, сдвинуть. generation — номер снимка: кнопка
    со старого снимка не должна нажимать то, что появилось на месте. computer — капча: предложить
    вход с компьютера."""

    def button(text: str, data: str) -> InlineKeyboardButton:
        return InlineKeyboardButton(text=text[:60], callback_data=data)

    rows = [
        [button(f"✏️ {field.label}", f"ses:ph:f:{generation}:{field.number}")] for field in screen.fields
    ]
    rows += [
        [button(f"👉 {press.label}", f"ses:ph:p:{generation}:{press.number}")] for press in screen.presses
    ]
    rows.append(
        [
            button("⬇️ Ниже", f"ses:ph:down:{generation}"),
            button("⬆️ Выше", f"ses:ph:up:{generation}"),
            button("🔄 Снимок", f"ses:ph:shot:{generation}"),
        ]
    )
    if computer:
        rows.append(
            [
                button("🪟 Войти с компьютера — Windows", f"ses:pc:{screen.platform}"),
                button("🍎 Войти с компьютера — Mac", f"ses:mac:{screen.platform}"),
            ]
        )
    rows.append([button("❌ Отмена", f"ses:ph:no:{generation}")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def assistant_keyboard(step, *, callback: str = "") -> InlineKeyboardMarkup:
    """Экран «🧭 Ассистент»: главное — кнопка того шага, что советует ассистент; ниже — разбор ниш,
    разговор и обновление."""
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=step.button[:60], callback_data=callback or step.callback)],
            [
                InlineKeyboardButton(text="🔍 Ниша под нас", callback_data="ast:niches"),
                InlineKeyboardButton(text="💬 Спросить", callback_data="ast:chat"),
            ],
            [InlineKeyboardButton(text="🔄 Обновить совет", callback_data="ast:step")],
        ]
    )


def niches_keyboard(rows: list[tuple[str, str]]) -> InlineKeyboardMarkup:
    """Экран ниш: под каждую подходящую рубрику — кнопка «кворки сюда»; rows — (текст кнопки, callback)."""
    return InlineKeyboardMarkup(
        inline_keyboard=[
            *[[InlineKeyboardButton(text=text, callback_data=data)] for text, data in rows],
            [InlineKeyboardButton(text="🔄 Пересчитать", callback_data="ast:niches:fresh")],
            [InlineKeyboardButton(text="⬅️ К совету", callback_data="ast:step")],
        ]
    )


def assistant_chat_keyboard(button: str = "", callback: str = "") -> InlineKeyboardMarkup:
    """Разговор с ассистентом: под ответом — кнопка того шага, что он советует (модель кнопок не
    называет: выдумывала несуществующие), и выход из разговора."""
    rows = (
        [[InlineKeyboardButton(text=button[:60], callback_data=callback)]] if button and callback else []
    )
    rows.append([InlineKeyboardButton(text="✖ Закончить разговор", callback_data="ast:stop")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _counted(title: str, count: int, word: str = "") -> str:
    """«🧑‍💻 Заказы в работе» — а когда там что-то есть, «… · 2» или «… · 1 ждёт»: видно с «Главного»."""
    return f"{title} · {count} {word}".rstrip() if count else title


def home_keyboard(
    notify_paused: bool,
    *,
    summary: bool = False,
    waiting: int = 0,
    inwork: int = 0,
    side: int = 0,
    publish: int = 0,
) -> InlineKeyboardMarkup:
    """Кнопки экрана «🏠 Главное». summary — кнопка «📊 Сводка за день» (у владельца): вечерняя
    сводка приходит сама, а эту можно попросить в любой момент. waiting, inwork, side — сколько
    заказчиков ждут ответа, заказов в работе и сторонних заданий в работе: числа стоят на кнопках
    разделов. publish — столько придуманных кворков ждут решения: тогда здесь же, одним касанием,
    кнопка «✅ Поставить все на Kwork» — без захода в «🛒 Кворки» (26.12.2026, просьба владельца
    «чтобы можно было не выходить из ТГ и делать всё оттуда»)."""
    notify = InlineKeyboardButton(
        text="🔔 Уведомления (пауза)" if notify_paused else "🔔 Уведомления",
        callback_data="home:notify",
    )
    tail = [[notify, InlineKeyboardButton(text="🧭 Ассистент", callback_data="ast:step")]]
    if summary:  # отдельной строкой: трём длинным кнопкам в ряду тесно на телефоне
        tail.append([InlineKeyboardButton(text="📊 Сводка за день", callback_data="home:summary")])
    sections = [
        [
            InlineKeyboardButton(
                text=_counted(BTN_INWORK, inwork), callback_data="home:inwork"
            )
        ],
        [
            InlineKeyboardButton(
                text=_counted(BTN_CHATS, waiting, "ждёт" if waiting == 1 else "ждут"),
                callback_data="home:chats",
            )
        ],
        [InlineKeyboardButton(text=_counted(BTN_SIDE, side), callback_data="home:side")],
    ]
    if publish:
        sections.append(
            [
                InlineKeyboardButton(
                    text=f"✅ Поставить все на Kwork ({publish})", callback_data="home:publish"
                )
            ]
        )
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="📚 Заказы", callback_data="home:orders"),
                InlineKeyboardButton(text="✍️ К отклику", callback_data="home:reply"),
                InlineKeyboardButton(text="🛠 Работы", callback_data="home:jobs"),
            ],
            *sections,
            *tail,
        ]
    )


def filters_keyboard(rules) -> InlineKeyboardMarkup:
    """Настройка фильтров: переключатели и кнопки правки значений."""
    free = "вкл ✅" if rules.only_free_reply else "выкл"
    risk_cycle = {"low": "medium", "medium": "high", "high": "low"}
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=f"💰 бюджет от ({rules.min_budget or 'любой'})",
                    callback_data="flt:min_budget",
                ),
                InlineKeyboardButton(
                    text=f"💰 до ({rules.max_budget or 'любой'})",
                    callback_data="flt:max_budget",
                ),
            ],
            [
                InlineKeyboardButton(
                    text=f"🔎 слова-фильтры ({len(rules.include_any)})",
                    callback_data="flt:include_any",
                ),
                InlineKeyboardButton(
                    text=f"🚫 стоп-слова ({len(rules.exclude)})",
                    callback_data="flt:exclude",
                ),
            ],
            [
                InlineKeyboardButton(
                    text=f"🆓 только бесплатные: {free}", callback_data="flt:free"
                ),
                InlineKeyboardButton(
                    text=f"⚠️ макс. риск: {rules.max_risk} → {risk_cycle[rules.max_risk]}",
                    callback_data="flt:risk",
                ),
            ],
        ]
    )


NOTIFY_MODES = {"all": "📥 Все заказы", "best": "⭐ Только лучшие", "muted": "🔕 Пауза"}


def notify_keyboard(mode: str) -> InlineKeyboardMarkup:
    """Персональный режим уведомлений пользователя."""
    rows = []
    for key, label in NOTIFY_MODES.items():
        mark = "● " if key == mode else "○ "
        rows.append([InlineKeyboardButton(text=f"{mark}{label}", callback_data=f"ntf:{key}")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def logs_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="📄 Последние строки", callback_data="log:tail"),
                InlineKeyboardButton(text="💾 Файлом", callback_data="log:file"),
            ],
            [
                InlineKeyboardButton(text="⚠️ Только ошибки", callback_data="log:errors"),
                InlineKeyboardButton(text="🛠 Журналы работ", callback_data="log:jobs"),
            ],
        ]
    )


def confirm_send_keyboard(key: str) -> InlineKeyboardMarkup:
    """Шаг 2 отправки отклика: форма заполнена и снят скриншот — ждём подтверждения."""
    confirm = fit_key("sendgo:", key)
    cancel = fit_key("sendcancel:", key)
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="✅ Подтвердить отправку", callback_data=f"sendgo:{confirm}"),
                InlineKeyboardButton(text="❌ Отмена", callback_data=f"sendcancel:{cancel}"),
            ]
        ]
    )


def sent_answer_keyboard(key: str) -> InlineKeyboardMarkup:
    """Биржа не подтвердила отправку: «ушёл ли отклик?» — решает человек."""
    key = fit_key("sentok:", key)
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="✅ Да, отклик ушёл", callback_data=f"sentok:{key}"),
                InlineKeyboardButton(text="❌ Нет, не ушёл", callback_data=f"sentno:{key}"),
            ]
        ]
    )


# --- чат с заказчиком на Kwork после отклика ---


def chat_keyboard(login: str, *, drafted: bool, url: str = "") -> InlineKeyboardMarkup:
    """Сообщение заказчика: отправить готовый ответ, написать свой или открыть чат на бирже."""
    rows = []
    if drafted:
        rows.append([InlineKeyboardButton(text="📤 Отправить ответ", callback_data=f"chat:send:{login}")])
    rows.append(
        [
            InlineKeyboardButton(
                text="🔄 Другой ответ" if drafted else "✍️ Написать ответ",
                callback_data=f"chat:draft:{login}",
            ),
            InlineKeyboardButton(text="✏️ Своими словами", callback_data=f"chat:own:{login}"),
        ]
    )
    if url:
        rows.append([InlineKeyboardButton(text="🔗 Открыть чат на Kwork", url=url)])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def waiting_keyboard(login: str, url: str) -> InlineKeyboardMarkup:
    """Заказчик ждёт ответа: кнопки ответа и «✅ Уже ответил» — снять напоминание, когда ответ дан
    не через бота."""
    board = chat_keyboard(login, drafted=False, url=url)
    return InlineKeyboardMarkup(
        inline_keyboard=[
            *board.inline_keyboard,
            [InlineKeyboardButton(text="✅ Уже ответил", callback_data=f"chat:done:{login}")],
        ]
    )


def side_start_keyboard() -> InlineKeyboardMarkup:
    """Раздел «📄 Стороннее ТЗ», черновика нет: начать новое задание."""
    return InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text="➕ Новое задание", callback_data="sec:side:new")]]
    )


def side_keyboard() -> InlineKeyboardMarkup:
    """Панель черновика стороннего ТЗ: выполнить, очистить, отменить."""
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="▶️ Выполнить", callback_data="sec:side:run"),
                InlineKeyboardButton(text="🗑 Очистить", callback_data="sec:side:clear"),
            ],
            [InlineKeyboardButton(text="❌ Отмена", callback_data="sec:side:cancel")],
        ]
    )


def chat_confirm_keyboard(login: str) -> InlineKeyboardMarkup:
    """Сообщение набрано в чате и показано на снимке — ждёт подтверждения."""
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="✅ Подтвердить отправку", callback_data=f"chat:go:{login}"),
                InlineKeyboardButton(text="❌ Отмена", callback_data=f"chat:no:{login}"),
            ]
        ]
    )


# --- кворки и примеры работ ---


def money(amount: int) -> str:
    """«2 500 ₽» — с пробелом между разрядами."""
    return f"{amount:,}".replace(",", " ") + " ₽"


def market_keyboard(
    items: list[tuple[str, str]] = (), *, publish_all: str = ""
) -> InlineKeyboardMarkup:
    """Панель «🛒 Кворки»: кворк или пример работы — по анкете либо на свою тему; выше — то, что
    уже придумано и ждёт решения (текст кнопки и её callback_data). publish_all — надпись кнопки
    «поставить все ждущие кворки сразу»: пустая — кнопки нет (ждущих нет или нет входа на Kwork)."""
    rows = [[InlineKeyboardButton(text=text, callback_data=data)] for text, data in items[:12]]
    if publish_all:
        rows.append([InlineKeyboardButton(text=publish_all, callback_data="kw:go:all")])
    return InlineKeyboardMarkup(
        inline_keyboard=[
            *rows,
            [
                InlineKeyboardButton(text="✨ Придумать кворк", callback_data="kw:new"),
                InlineKeyboardButton(text="💡 Кворк на свою тему", callback_data="kw:hint"),
            ],
            [InlineKeyboardButton(text="✨ Сразу 5 кворков", callback_data="kw:batch")],
            [
                InlineKeyboardButton(text="🖼 Нарисовать пример работы", callback_data="pf:new"),
                InlineKeyboardButton(text="💡 Пример на свою тему", callback_data="pf:hint"),
            ],
            [InlineKeyboardButton(text="🖼 Сразу 5 примеров", callback_data="pf:batch")],
        ]
    )


def kwork_keyboard(draft_id: str, *, can_form: bool, price: int, days: int) -> InlineKeyboardMarkup:
    """Кворк-черновик: заполнить форму на Kwork, поправить цену и срок, поправить текст, другой
    вариант, убрать."""
    locked = InlineKeyboardButton(
        text="🔒 Форма на Kwork — сначала вход: «🌐 Биржи»", callback_data="noop"
    )
    form = (
        InlineKeyboardButton(text="📦 Заполнить форму на Kwork", callback_data=f"kw:form:{draft_id}")
        if can_form
        else locked
    )
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [form],
            [
                InlineKeyboardButton(text=f"💰 {money(price)} →", callback_data=f"kw:price:{draft_id}"),
                InlineKeyboardButton(
                    text=f"📅 {days} {plural_days(days)} →", callback_data=f"kw:days:{draft_id}"
                ),
            ],
            [
                InlineKeyboardButton(text="✏️ Название", callback_data=f"kw:edit:{draft_id}:title"),
                InlineKeyboardButton(text="✏️ Описание", callback_data=f"kw:edit:{draft_id}:description"),
                InlineKeyboardButton(text="✏️ Заказчику", callback_data=f"kw:edit:{draft_id}:instruction"),
            ],
            [
                InlineKeyboardButton(text="🔄 Другой вариант", callback_data=f"kw:more:{draft_id}"),
                InlineKeyboardButton(text="🗑 Убрать", callback_data=f"kw:drop:{draft_id}"),
            ],
        ]
    )


def confirm_kwork_keyboard(draft_id: str) -> InlineKeyboardMarkup:
    """Шаг 2 кворка: форма заполнена и сняты снимки — ждём «Готово»."""
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="✅ Готово — ставлю на Kwork", callback_data=f"kw:go:{draft_id}")],
            [InlineKeyboardButton(text="❌ Отмена", callback_data="noop")],
        ]
    )


def sample_keyboard(work_id: str, *, can_form: bool) -> InlineKeyboardMarkup:
    """Пример работы: заполнить форму на Kwork, другой вариант, убрать."""
    form = (
        InlineKeyboardButton(text="📤 Заполнить форму на Kwork", callback_data=f"pf:form:{work_id}")
        if can_form
        else InlineKeyboardButton(text="🔒 Форма на Kwork — сначала вход: «🌐 Биржи»", callback_data="noop")
    )
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [form],
            [
                InlineKeyboardButton(text="🔄 Другой вариант", callback_data=f"pf:more:{work_id}"),
                InlineKeyboardButton(text="🗑 Убрать", callback_data=f"pf:drop:{work_id}"),
            ],
        ]
    )


def confirm_sample_keyboard(work_id: str) -> InlineKeyboardMarkup:
    """Шаг 2 примера: форма заполнена и сняты снимки — ждём «Сохранить»."""
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="✅ Сохранить — ставлю в портфолио", callback_data=f"pf:go:{work_id}"
                )
            ],
            [InlineKeyboardButton(text="❌ Отмена", callback_data="noop")],
        ]
    )


def placed_answer_keyboard(prefix: str, item_id: str) -> InlineKeyboardMarkup:
    """Биржа не подтвердила публикацию: «всё получилось?» — решает тот, кто видит свой кабинет."""
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="✅ Да, всё стоит", callback_data=f"{prefix}:yes:{item_id}"),
                InlineKeyboardButton(text="❌ Нет", callback_data=f"{prefix}:no:{item_id}"),
            ]
        ]
    )


def job_keyboard(key: str, *, finished: bool, deliver: bool = False) -> InlineKeyboardMarkup:
    """Работа и её файлы. deliver — заказчику известен чат на Kwork: работу можно отправить ему.

    Доработка остаётся и после «Сдано заказчику»: заказчик вправе попросить правки уже после
    сдачи. «Как сдать заказ» — пояснение по шагам, кнопками шагов можно воспользоваться тут же.
    """
    key = fit_key("deliver:", key)
    rows = []
    if finished:
        rows.append([InlineKeyboardButton(text="🔧 Доработать", callback_data=f"fix:{key}")])
    else:
        rows.append(
            [
                InlineKeyboardButton(text="🔧 Доработать", callback_data=f"fix:{key}"),
                InlineKeyboardButton(text="✅ Сдано заказчику", callback_data=f"done:{key}"),
            ]
        )
        if deliver:
            rows.append(
                [
                    InlineKeyboardButton(
                        text="📤 Отправить заказчику в чат Kwork", callback_data=f"deliver:{key}"
                    )
                ]
            )
    rows.append(
        [
            InlineKeyboardButton(text="📦 Как сдать заказ", callback_data=f"how:{key}"),
            InlineKeyboardButton(text="📁 Архив работы", callback_data=f"zip:{key}"),
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def rework_keyboard(key: str, *, noted: bool = False) -> InlineKeyboardMarkup:
    """Панель правок к готовой работе: запустить доработку, очистить список, закрыть."""
    key = fit_key("fixclear:", key)
    rows = [[InlineKeyboardButton(text="▶️ Доработать", callback_data=f"fixgo:{key}")]]
    if noted:
        rows.append([InlineKeyboardButton(text="🗑 Очистить правки", callback_data=f"fixclear:{key}")])
    rows.append([InlineKeyboardButton(text="❌ Отмена", callback_data=f"fixcancel:{key}")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def handover_keyboard(*, logged: bool) -> InlineKeyboardMarkup:
    """Экран «📦 Как сдать заказ» у новичка: порядок общий, кнопки шагов — под самой работой."""
    rows: list[list[InlineKeyboardButton]] = []
    if not logged:
        rows.append([InlineKeyboardButton(text="🌐 Вход на Kwork", callback_data="nb:login")])
    rows.append([InlineKeyboardButton(text="◀️ К новичку", callback_data="nb:start")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def request_access_keyboard(user_id: int, *, paid: bool = False) -> InlineKeyboardMarkup:
    """Кнопка под текстом о доступе: «Я оплатил» — в платной копии, «Запросить доступ» — в личной."""
    label = "💳 Я оплатил" if paid else "🙋 Запросить доступ"
    return InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text=label, callback_data=f"req:{user_id}")]]
    )


def access_decision_keyboard(user_id: str, *, renew: bool = False) -> InlineKeyboardMarkup:
    """Решение владельца по заявке: новая оплата — «Пустить», продление — «Продлить на месяц»."""
    label = "✅ Продлить на месяц" if renew else "✅ Пустить"
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text=label, callback_data=f"usr:{user_id}:approve"),
                InlineKeyboardButton(text="🚫 Отказать", callback_data=f"usr:{user_id}:deny"),
            ]
        ]
    )


def access_panel_keyboard(users: dict[str, dict], now: float | None = None) -> InlineKeyboardMarkup:
    """Панель владельца: по строке кнопок на каждого пользователя.

    Подписчик, оплативший продление, помечен renew: он подписан, пока владелец не решит.
    """
    rows = []
    for user_id, info in users.items():
        name = (info.get("name") or user_id)[:24]
        status = info.get("status")
        if status == "pending":
            rows.append(access_decision_keyboard(user_id).inline_keyboard[0])
        elif status == "approved" and info.get(RENEW):
            rows.append(access_decision_keyboard(user_id, renew=True).inline_keyboard[0])
        elif subscribed(info, now):
            rows.append(
                [
                    InlineKeyboardButton(
                        text=f"🚫 Закрыть доступ — {name}",
                        callback_data=f"usr:{user_id}:block",
                    )
                ]
            )
        elif status in {"blocked", "approved"}:  # заблокирован или подписка кончилась
            rows.append(
                [
                    InlineKeyboardButton(
                        text=f"🗑 Убрать из списка — {name}",
                        callback_data=f"usr:{user_id}:deny",
                    )
                ]
            )
    return InlineKeyboardMarkup(inline_keyboard=rows)
