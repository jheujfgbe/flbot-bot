"""Пример работы для портфолио: сюжет придумывает модель по анкете, а картинку рисует код.

Образец честный: это не вымышленный заказчик, а рисунок по придуманному сюжету — на каждом кадре
стоит пометка «пример · нарисовано кодом». Кадры 1920×1280 — столько советует сама биржа.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, fields, replace

from flbot.engine.chain import Chain
from flbot.engine.proposal import extract_json
from flbot.market.drafts import _BANNED, _CAPS, _MARKDOWN, NO_PERSONA, _plain, unknown_tools

TITLE_MAX = 40  # знаков названия работы — столько разрешает Kwork
SCREEN_LIMIT = 3
KINDS = ("bot", "landing", "script", "table", "dashboard", "doc")
KIND_WORDS = {  # чем это умение названо в анкете
    "bot": r"\bбот",
    "landing": r"сайт|лендинг|страниц",
    "script": r"скрипт|автоматизир|парс",
    "table": r"таблиц|excel|google sheets|csv|выгрузк",
    "dashboard": r"дашборд|визуализир|аналитик|график",
    "doc": r"доклад|отч[её]т|презентац|стать|документ|word|pdf|текст",
}
# Рубрики портфолио Kwork, в которых бот честно может показать пример: подрубрики и значения их поля.
# Остальные рубрики биржи (звук, видео, полиграфия…) кодом не нарисуешь — туда бот не предлагает.
PF_TREE = {
    "Разработка и IT": {
        "Создание сайта": ("Новый сайт", "Копия сайта"),
        "Верстка": ("Верстка по макету", "Доработка и адаптация верстки"),
        "Мобильные приложения": ("Android", "iOS"),
        "Игры": ("Разработка игр", "Готовые игры", "Игровой сервер"),
    },
    "Дизайн": {"Презентации и инфографика": ("Презентации", "Инфографика", "Карта и схема")},
    "Тексты и переводы": {
        "Резюме и вакансии": ("Текст вакансии", "Составление резюме", "Сопроводительные письма"),
        "Тексты и наполнение сайта": (
            "Статьи",
            "SEO-тексты",
            "Карточки товаров",
            "Комментарии",
            "Художественные тексты",
            "Сценарии",
            "Корректура",
        ),
        "ИИ-тексты": ("ИИ-генерация статей", "ИИ-обработка текстов"),
    },
}
# Родная подрубрика каждой рубрики: сюда встаёт пример, чьей подрубрики на бирже нет.
PF_HOME = {
    "Разработка и IT": ("Создание сайта", "Новый сайт"),
    "Дизайн": ("Презентации и инфографика", "Презентации"),
    "Тексты и переводы": ("Тексты и наполнение сайта", "Статьи"),
}
NEED = {  # что обязательно в кадре каждого вида: (поле, минимум, максимум)
    "bot": (("items", 5, 7),),
    "landing": (("items", 3, 4),),
    "script": (("code", 10, 18), ("items", 2, 4)),
    "table": (("table", 5, 9),),
    "dashboard": (("numbers", 3, 4),),
    "doc": (("items", 4, 7),),
}
FIELD_WORDS = {
    "items": "строк текста (items)",
    "code": "строк кода (code)",
    "table": "строк таблицы (table): строка заголовков и строки данных",
    "numbers": "показателей (numbers): пары «подпись, значение»",
}

SYSTEM = """Ты помогаешь фрилансеру собрать портфолио на бирже Kwork. По его анкете придумай ОДИН пример \
работы — яркую демонстрацию того, что он умеет. Картинки к примеру рисует программа по твоему описанию, \
поэтому придумай правдоподобный сюжет: как будто работа сделана для типичного заказчика. Названия \
компаний, имена и цифры — выдуманные, но правдоподобные; реальные бренды не используй.

Верни ТОЛЬКО JSON:
{"title": "<название работы, до 40 знаков, начинается с «Пример: »>",
 "category": "<рубрика портфолио: Разработка и IT | Дизайн | Тексты и переводы>",
 "section": "<подрубрика этой рубрики — из списка ниже>",
 "attribute": "<значение поля подрубрики — из списка ниже>",
 "screens": [
  {"kind": "<bot | landing | script | table | dashboard | doc>",
   "heading": "<заголовок кадра, до 60 знаков: название бота, сайта, файла, отчёта>",
   "subheading": "<подзаголовок, до 90 знаков>",
   "items": ["<строки текста — что в них писать, зависит от kind, см. ниже>"],
   "numbers": [["<подпись, до 24 знаков>", "<значение, до 10 знаков>"]],
   "table": [["<заголовки столбцов>"], ["<строка данных>"]],
   "code": ["<строка кода>"]}
 ]}

Что писать в кадре по kind (кадров от 1 до 3, лучше 2; в каждом только нужные поля, остальные — []):
— bot: переписка в Telegram. items — 5–7 реплик по очереди, начиная с клиента, каждая начинается с \
«Клиент: » или «Бот: ». numbers — 3–4 показателя работы бота. heading — имя бота.
— landing: сайт. items — 3–4 преимущества вида «Название — пояснение». numbers — 3 тарифа: \
название и цена в рублях. heading — название сайта, subheading — слоган.
— script: программа. code — 12–16 строк настоящего кода на языке из анкеты. items — 3–4 строки \
вывода при запуске. heading — имя файла, например main.py.
— table: таблица с данными. table — строка заголовков и 6–8 строк по 4–5 ячеек. heading — название \
таблицы. numbers — 3–4 итога по данным.
— dashboard: панель с показателями. numbers — 4 показателя. table — заголовки и 4–5 строк. \
heading — название панели.
— doc: документ (отчёт, статья, презентация). items — 5–7 названий разделов. table — небольшая \
таблица, если уместна. heading — название документа, subheading — подзаголовок.

Рубрики портфолио:
{tree}

Правила:
— Только то, что исполнитель умеет по анкете.
— Без телефонов, ссылок, почт и ников, без реальных брендов и имён известных людей.
— Без слов «опыт», «стаж», «гарантирую», «лучший», без markdown, без эмодзи."""

USER_TEMPLATE = """АНКЕТА ИСПОЛНИТЕЛЯ
{persona}

ЗАДАНИЕ
Придумай один пример работы{hint}"""
AVOID_NOTE = "\n\nТакие примеры у него уже есть — придумай заметно другие:\n{titles}"
RETRY_NOTE = """

ПРЕДЫДУЩИЙ ВАРИАНТ НЕ ПРОШЁЛ ПРОВЕРКУ
{problems}
Напиши другой вариант без этих ошибок."""


def tree_text() -> str:
    lines = []
    for parent, sections in PF_TREE.items():
        parts = [f"{section} ({' | '.join(options)})" for section, options in sections.items()]
        lines.append(f"{parent}: " + "; ".join(parts))
    return "\n".join(lines)


def _line(value: object, limit: int) -> str:
    lines = _plain(value, limit * 3).splitlines()
    return lines[0][:limit] if lines else ""


def _strings(value: object, limit: int, max_items: int) -> tuple[str, ...]:
    items = []
    for item in value if isinstance(value, (list, tuple)) else ():
        text = _plain(item, limit + 20)[:limit] if isinstance(item, str) else ""
        if text and text not in items:
            items.append(text)
        if len(items) >= max_items:
            break
    return tuple(items)


def _pairs(value: object, max_items: int) -> tuple[tuple[str, str], ...]:
    pairs = []
    for pair in value if isinstance(value, (list, tuple)) else ():
        if isinstance(pair, (list, tuple)) and len(pair) >= 2:
            pairs.append((_line(pair[0], 24), _line(pair[1], 12)))
        if len(pairs) >= max_items:
            break
    return tuple(pairs)


def _table(value: object) -> tuple[tuple[str, ...], ...]:
    rows = []
    for row in value if isinstance(value, (list, tuple)) else ():
        if isinstance(row, (list, tuple)) and len(row) >= 2:
            rows.append(tuple(_line(cell, 20) for cell in row[:6]))
        if len(rows) >= 10:
            break
    width = min((len(row) for row in rows), default=0)
    return tuple(row[:width] for row in rows) if width >= 2 else ()


def _code(value: object) -> tuple[str, ...]:
    lines = []
    for line in value if isinstance(value, (list, tuple)) else ():
        text = str(line or "").replace("\t", "    ").strip()[:72]
        if text and text not in ("```",):
            lines.append(text)
        if len(lines) >= 18:
            break
    return tuple(lines)


@dataclass
class Screen:
    """Один кадр примера: вид рисунка и тексты к нему."""

    kind: str = "landing"
    heading: str = ""
    subheading: str = ""
    items: tuple[str, ...] = ()
    numbers: tuple[tuple[str, str], ...] = ()
    table: tuple[tuple[str, ...], ...] = ()
    code: tuple[str, ...] = ()


_SCREEN_NAMES = {item.name for item in fields(Screen)}


@dataclass
class SampleWork:
    """Пример работы целиком: название, рубрика портфолио и кадры."""

    title: str = ""
    category: str = ""
    section: str = ""
    attribute: str = ""
    screens: tuple[Screen, ...] = ()

    def to_dict(self) -> dict:
        return asdict(self)  # кортежи JSON превращает в списки; from_dict возвращает их обратно

    @classmethod
    def from_dict(cls, data: dict) -> SampleWork:
        values = {key: value for key, value in (data or {}).items() if key in _NAMES}
        screens = []
        for raw in values.pop("screens", None) or []:
            screen = Screen(**{key: value for key, value in raw.items() if key in _SCREEN_NAMES})
            screen.items = tuple(screen.items)
            screen.numbers = tuple(tuple(pair) for pair in screen.numbers)
            screen.table = tuple(tuple(row) for row in screen.table)
            screen.code = tuple(screen.code)
            screens.append(screen)
        return cls(**values, screens=tuple(screens))


_NAMES = {item.name for item in fields(SampleWork)}


def native_rubric(work: SampleWork) -> SampleWork:
    """Рубрика, которая точно есть на бирже.

    Примеры, придуманные до списка рубрик, несут подрубрику, которой на Kwork нет («Веб-приложения»),
    или название самой рубрики вместо подрубрики: 27 декабря 2026 из-за этого четвёртый пример
    владельца не ставился, а первый встал в первую попавшуюся. Такой пример встаёт в родную подрубрику
    своей рубрики — с первым значением её поля."""
    category = work.category if work.category in PF_TREE else "Разработка и IT"
    if work.section in PF_TREE[category]:
        return replace(work, category=category)
    section, attribute = PF_HOME[category]
    return replace(work, category=category, section=section, attribute=attribute)


def from_answer(data: dict) -> SampleWork:
    screens = []
    for raw in data.get("screens") or []:
        if not isinstance(raw, dict) or len(screens) >= SCREEN_LIMIT:
            continue
        kind = str(raw.get("kind") or "").strip().lower()
        screens.append(
            Screen(
                kind=kind if kind in KINDS else "landing",
                heading=_line(raw.get("heading"), 60),
                subheading=_line(raw.get("subheading"), 90),
                items=_strings(raw.get("items"), 110, 7),
                numbers=_pairs(raw.get("numbers"), 4),
                table=_table(raw.get("table")),
                code=_code(raw.get("code")),
            )
        )
    category = _line(data.get("category"), 40)
    section = _line(data.get("section"), 40)
    options = PF_TREE.get(category, {}).get(section, ())
    attribute = _line(data.get("attribute"), 40)
    return SampleWork(
        title=_line(data.get("title"), TITLE_MAX),
        category=category,
        section=section,
        attribute=attribute if attribute in options else "",
        screens=tuple(screens),
    )


def sample_problems(work: SampleWork, persona: str = "", known: frozenset = frozenset()) -> list[str]:
    """Что не так с примером по правилам биржи и по анкете; пусто — годится."""
    problems = []
    if not work.title:
        problems.append("нет названия")
    elif len(work.title) > TITLE_MAX:
        problems.append(f"название длиннее {TITLE_MAX} знаков")
    if not work.screens:
        problems.append('нет ни одного кадра: "screens" пуст')
    if work.category not in PF_TREE:
        problems.append(f'"category" должен быть одной из: {", ".join(PF_TREE)}')
    elif work.section not in PF_TREE[work.category]:
        problems.append(f'"section" не из рубрики «{work.category}» — возьми из списка рубрик')
    else:
        options = PF_TREE[work.category][work.section]
        if work.attribute not in options:
            problems.append(f'"attribute" для этой подрубрики — один из: {" | ".join(options)}')
    texts = [work.title]
    for screen in work.screens:
        texts += [screen.heading, screen.subheading, *screen.items]
        texts += [cell for row in screen.table for cell in row]
        texts += [label for label, _ in screen.numbers]
        if not screen.heading:
            problems.append(f'в кадре kind={screen.kind} нет "heading"')
        for field, low, high in NEED[screen.kind]:
            count = len(getattr(screen, field))
            if not low <= count <= high:
                problems.append(
                    f'в кадре kind={screen.kind} нужно {low}–{high} {FIELD_WORDS[field]}, а не {count}'
                )
    for text in texts:
        found = _BANNED.search(text)
        if found:
            problems.append(f"в тексте запрещённое «{found.group(0)}»: без контактов и обещаний")
            break
    if any(_MARKDOWN.search(text) or _CAPS.search(text) for text in texts):
        problems.append("в тексте есть разметка или ЦЕЛИКОМ ЗАГЛАВНЫЕ слова — нужен обычный текст")
    if persona and persona != NO_PERSONA:
        if work.screens and not any(
            re.search(KIND_WORDS[screen.kind], persona, re.I) for screen in work.screens
        ):
            problems.append(
                "в анкете нет умения для такого примера — придумай пример того, что исполнитель умеет"
            )
        unknown = unknown_tools(texts, persona, known, names=False)  # имена проектов — не обещания
        if unknown:
            problems.append(f"в анкете нет такого инструмента, как {', '.join(unknown[:3])}")
    return problems


async def draft_sample(
    chain: Chain,
    persona: str,
    avoid: tuple[str, ...] | list[str] = (),
    hint: str = "",
    known: frozenset = frozenset(),
) -> tuple[SampleWork | None, list[str]]:
    """Один пример работы по анкете: (лучший пример, что в нём ещё не так) и (None, []) — модель
    ответила не JSON. Перегрузка — EngineBusy, остальные сбои — EngineError."""
    user = USER_TEMPLATE.format(persona=persona or NO_PERSONA, hint=f" ({hint.strip()})" if hint else "")
    if avoid:
        user += AVOID_NOTE.format(titles="\n".join(f"— {title}" for title in avoid[-12:]))
    best: SampleWork | None = None
    best_problems: list[str] = []
    for _ in range(3):
        prompt = user
        if best is not None and best_problems:
            prompt += RETRY_NOTE.format(problems="; ".join(best_problems))
        raw = await chain.complete(SYSTEM.replace("{tree}", tree_text()), prompt)
        try:
            data = extract_json(raw)
        except ValueError:
            continue
        work = from_answer(data)
        problems = sample_problems(work, persona, known)
        if best is None or len(problems) < len(best_problems):
            best, best_problems = work, problems
        if not problems:
            break
    return best, best_problems
