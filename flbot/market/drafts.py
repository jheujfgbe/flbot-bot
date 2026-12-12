"""Кворк из головы модели: какую услугу выставить на Kwork, как назвать, описать и сколько стоить.

Модель предлагает — код проверяет: длины, цены и сроки, которые допускает сама биржа, запрет на
контакты и на выдуманный опыт. Кворк придумывается только по анкете: чего человек не сказал, что
умеет, — того в услуге не будет.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, fields, replace

from flbot.engine.chain import Chain
from flbot.engine.proposal import extract_json
from flbot.engine.style import similarity

TITLE_MAX = 70  # знаков названия — столько разрешает Kwork
DESCRIPTION_RANGE = (100, 1200)  # знаков описания
DESCRIPTION_GOOD = (250, 950)  # короче выходит вода, длиннее никто не читает
INSTRUCTION_RANGE = (100, 500)  # знаков «что нужно от покупателя»
INSTRUCTION_GOOD = (120, 420)
VOLUME_MAX = 30  # знаков на «объём услуги»: «1 бот», «1 парсер»
DAYS_ASKED = 7  # модель выбирает срок из этого предела; форма биржи допускает и больше
TYPE_PARENT, CATEGORY = "11", "41"  # Разработка и IT → «Скрипты, боты и mini apps»
CATEGORY_NAME = "Скрипты, боты и mini apps"  # рубрика, в которую кворки встают по умолчанию
TYPE_MAX = 60  # знаков на «вид работы» в любой другой рубрике
TYPES = (
    "Парсеры",
    "Чат-боты",
    "Скрипты",
    "Telegram Mini Apps",
    "ИИ-агенты",
    "ИИ-боты",
    "Машинное обучение",
)
TYPE_WORDS = {  # чем это умение названо в анкете; нет ни одного слова — кворк не по анкете
    "Парсеры": r"парс",
    "Чат-боты": r"\bбот",
    "Скрипты": r"скрипт",
    "Telegram Mini Apps": r"mini[\s-]?apps|мини[\s-]?апп",
    "ИИ-агенты": r"агент",
    "ИИ-боты": r"\bбот",
    "Машинное обучение": r"машинн\w+ обучени|нейросет|нейрон|\bml\b",
}
KIND = "Написание и доработка"  # пункт «Вид» в этой рубрике
LANGUAGES = ("Python", "JavaScript", "PHP", "1С", "VBA", "Google scripts", "Java", "C#", "Go")
LANGUAGE_LABELS = {  # как эти языки подписаны в форме биржи
    "Python": ("Python",),
    "JavaScript": ("JS", "JavaScript"),
    "PHP": ("PHP",),
    "1С": ("1С",),
    "VBA": ("VBA",),
    "Google scripts": ("Google scripts",),
    "Java": ("Java",),
    "C#": ("C#",),
    "Go": ("Go",),
}
BOT_TYPE = "Чат-боты"  # только у этого типа в форме есть «Платформа»
PLATFORMS = ("ВКонтакте", "Telegram", "MAX", "Сайт", "Slack", "Discord", "Kik", "Email", "SMS")
PLATFORMS += ("WhatsApp", "Другие")
PLATFORM_LIMIT = 3
# Цены для покупателя из списка самой биржи: шаг 500 ₽ до 5000, дальше крупнее.
PRICES = (
    *range(500, 5001, 500),
    *range(6000, 25_001, 1000),
    27_000,
    30_000,
    33_000,
    35_000,
    37_000,
    40_000,
    43_000,
    45_000,
    47_000,
    50_000,
    *range(55_000, 285_001, 5000),
)
PRICE_MAX_ASKED = 10_000  # модель выбирает из этого предела: дороже без разговоров не продаётся
# Первые кворки — для старта: у продавца без отзывов заказывают то, что недорого и быстро.
STARTER_PRICE_MAX = 1500
STARTER_DAYS_MAX = 2
COMMISSION = 0.8  # столько от цены получает продавец — так считает сама биржа

SYSTEM = """Ты помогаешь фрилансеру выставить услугу на бирже Kwork — «кворк». По его анкете придумай ОДИН \
кворк: конкретную работу, которую он действительно сделает за компьютером и за которую заказчик готов \
заплатить. Пиши так, как написал бы сам исполнитель, — живым языком, по делу, без рекламы.

Верни ТОЛЬКО JSON:
{"type": <<TYPE>>,
 "title": "<название, до 70 знаков: что получит заказчик, например «Сделаю Telegram-бота \
для записи клиентов»>",
 "description": "<описание услуги, 300–900 знаков, 2–4 абзаца обычным текстом: что входит, \
как идёт работа, что получает заказчик>",
 "instruction": "<что нужно от заказчика, 120–400 знаков: какие данные и доступы приготовить>",
 "volume": "<объём одной услуги, до 30 знаков: «1 бот», «1 парсер», «1 скрипт»>",
 "price": <цена для заказчика в рублях — число из списка ниже>,
 "days": <срок выполнения, целое число дней от 1 до 7>,
 "languages": [<языки, на которых исполнитель делает эту работу по своей анкете, до 3: Python | \
JavaScript | PHP | 1С | VBA | Google scripts | Java | C# | Go>],
 "platforms": [<только для «Чат-боты»: где работает бот, до 3: ВКонтакте | Telegram | MAX | Сайт | \
Slack | Discord | Kik | Email | SMS | WhatsApp | Другие>; иначе []>],
 "cover_tag": "<надпись-рубрика на обложке, до 14 знаков, заглавными>",
 "cover_title": "<заголовок обложки, до 36 знаков>",
 "cover_subtitle": "<подзаголовок обложки, до 60 знаков>"}

Правила:
— Только то, что исполнитель умеет по анкете. Опыт, заказчиков, отзывы и сроки стажа не выдумывать; \
слов «опыт», «стаж», «гарантирую», «лучший», «100%» не использовать.
— Без телефонов, ссылок, ников и почт, без просьб перейти в другие мессенджеры: биржа это запрещает.
— Без ЦЕЛИКОМ ЗАГЛАВНЫХ слов, без «!!!», без эмодзи, без markdown и списков.
— Название начинается с действия («Сделаю», «Напишу», «Настрою», «Спарсю») и без точки в конце.
— Цена для заказчика — одно из чисел: 500, 1000, 1500, 2000, 2500, 3000, 3500, 4000, 4500, 5000, \
6000, 7000, 8000, 9000, 10000. Простая работа — ближе к нижним, ёмкая — к средним."""
# Чем заполнить «type»: в родной рубрике — готовый список типов формы, в любой другой — свободная
# фраза (какие наборы характеристик там откроются, форме известно лучше нас).
TYPE_ENUM = '"<один из: Парсеры | Чат-боты | Скрипты | Telegram Mini Apps | ИИ-агенты | ИИ-боты | Машинное обучение>"'  # noqa: E501
TYPE_FREE = '"<вид работы одной фразой, до 40 знаков: например «Тестирование сайта», «Чистка базы данных»>"'  # noqa: E501


def system_prompt(rubric: str = "") -> str:
    """Системный текст для рубрики: пустая или родная — со списком типов, другая — со свободным видом."""
    return SYSTEM.replace("<<TYPE>>", TYPE_ENUM if rubric in ("", CATEGORY_NAME) else TYPE_FREE)


def rubric_notes(rubric: str, demand=()) -> str:
    """Что добавить к заданию, когда кворк идёт в другую рубрику: сама рубрика и свежий спрос в ней."""
    if not rubric or rubric == CATEGORY_NAME:
        return ""
    note = RUBRIC_NOTE.format(rubric=rubric)
    titles = [str(title) for title in demand if title][:8]
    if titles:
        note += DEMAND_NOTE.format(titles="\n".join(f"— {title[:100]}" for title in titles))
    return note

USER_TEMPLATE = """АНКЕТА ИСПОЛНИТЕЛЯ
{persona}

ЗАДАНИЕ
Придумай один кворк{hint}."""
AVOID_NOTE = "\n\nЭти услуги у него уже есть — придумай заметно другую:\n{titles}"
# Кворки на бирже ещё не стоят — отзывы брать неоткуда. Первые заказы приходят на небольшую работу,
# за которую не жалко заплатить несправившемуся продавцу.
STARTER_NOTE = """

У продавца на бирже ещё нет отзывов, и это его первые кворки. Придумай небольшую услугу, которую \
заказывают не раздумывая: одна понятная работа на пару часов, срок — 1 или 2 дня, цена — не выше \
1 500 ₽. Инструкции, примеры и описания — как обычно."""
RETRY_NOTE = """

ПРЕДЫДУЩИЙ ВАРИАНТ НЕ ПРОШЁЛ ПРОВЕРКУ
{problems}
Напиши другой вариант без этих ошибок."""
NO_PERSONA = "(анкета не заполнена)"
RUBRIC_NOTE = """

РУБРИКА БИРЖИ
Кворк встаёт в рубрику «{rubric}». Это должна быть работа, которую заказывают именно в этой рубрике \
и которую исполнитель умеет делать по анкете; в названии и описании — тот же предмет, что в заказах \
этой рубрики."""
DEMAND_NOTE = "\nВот что заказывали в ней за последнюю неделю:\n{titles}"

_BANNED = re.compile(
    r"https?://|www\.|[\w.]+@[\w.]+|\+?\d[\d\s()\-]{9,}\d"  # контакты
    r"|гарантир|лучши\w+|100\s*%|(?:больш\w+|огромн\w+|многолетн\w+) опыт|\d+\s*(?:лет|года)\b"
    r"|дешевл\w+|скидк|акци|срочн\w* за час",
    re.I,
)
_MARKDOWN = re.compile(r"^#{1,6}\s|\*\*|^\s*[-*+]\s+|^\s*\d+[.)]\s+", re.M)
_CAPS = re.compile(r"[А-ЯЁA-Z]{6,}")
_ACTION = re.compile(
    r"^(?:сдела\w+|напиш\w+|настр\w+|спарс\w+|создам|разработа\w+|помог\w+|собер\w+|перевер\w+|"
    r"заполн\w+)"
)
_LATIN = re.compile(r"[A-Za-z][A-Za-z0-9+#.]{2,}")

# Что исполнитель и так умеет: на этом бот сам делает заказы, анкета этого может не называть.
TOOLS = frozenset(
    (
        "python pandas numpy sqlite excel google sheets pdf word powerpoint json csv xml api html css "
        "javascript php sql telegram bot bots chatbot mini apps openai gpt chatgpt ai llm docker "
        "linux windows github git rest http https url web pydantic fastapi flask django selenium "
        "playwright requests bs4 lxml openpyxl reportlab matplotlib kwork ru"
    ).split()
)


# Не умение, а словарь биржи и информатики: эти слова в тексте ничего не обещают.
COMMON = frozenset(("kwork ru bot bots mini apps http https url id").split())
ALIASES = {  # как то же самое называется в анкете по-русски
    "telegram": ("телеграм", "тг"),
    "python": ("питон",),
    "excel": ("эксель",),
    "whatsapp": ("ватсап", "вотсап"),
    "javascript": ("джаваскрипт",),
    "java": ("джава",),
    "bitrix": ("битрикс",),
    "wordpress": ("вордпресс",),
    "openai": ("опенаи", "open ai"),
}


def unknown_tools(
    texts, persona: str, known: frozenset = frozenset(), *, names: bool = True
) -> list[str]:
    """Латинские названия из текста, которых нет ни в анкете, ни в известном стеке — модель
    пообещала то, про что человек не говорил.

    names=False — придуманные имена («FoodExpressBot», «ShopBot») инструментом не считать: в примере
    работы это название выдуманного проекта, а не обещание умения. Узнаются по заглавной букве
    не в начале слова или по концовке «bot».
    """
    told = persona.lower()
    found = set()
    for text in texts:
        for raw in _LATIN.findall(text):
            inner_caps = any(letter.isupper() for letter in raw[1:])
            if not names and (inner_caps or raw.lower().endswith("bot")):
                continue
            name = raw.lower().rstrip(".")  # точка в конце предложения — не часть названия
            if name in known or name in COMMON or re.search(re.escape(name), told):
                continue
            if any(alias in told for alias in ALIASES.get(name, ())):
                continue
            found.add(name)
    return sorted(found)


def _plain(value: object, limit: int) -> str:
    """Текст для формы: без markdown-акцентов, с нормальными пробелами и переносами."""
    text = str(value or "").replace("\r\n", "\n").replace("\\n", "\n").strip().strip("`").strip()
    text = re.sub(r"(\*\*|__|``?)", "", text)
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n\s*\n+", "\n\n", text)
    text = re.sub(r"\s*\n\s*", "\n\n", text)
    return text.strip()[:limit]


def clean_field(value: object) -> str:
    """Текст поля кворка, как он уйдёт в форму: без markdown-акцентов, с нормальными пробелами."""
    return _plain(value, 4000)


def _languages(value: object) -> tuple[str, ...]:
    """Языки из ответа модели — только те, что есть в форме биржи; ни одного — Python."""
    if isinstance(value, str):
        value = [value]
    picked = []
    for item in value if isinstance(value, (list, tuple)) else ():
        name = str(item or "").strip()
        known = next((lang for lang in LANGUAGES if lang.lower() == name.lower()), None)
        if known and known not in picked:
            picked.append(known)
    return tuple(picked[:3]) or ("Python",)


def _platforms(value: object) -> tuple[str, ...]:
    if not isinstance(value, (list, tuple)):
        return ()
    picked = []
    for item in value:
        name = str(item or "").strip()
        if name in PLATFORMS and name not in picked:
            picked.append(name)
    return tuple(picked[:PLATFORM_LIMIT])


@dataclass
class KworkDraft:
    title: str = ""
    description: str = ""
    instruction: str = ""
    volume: str = ""
    price: int = 0  # сколько платит заказчик
    days: int = 0
    type: str = ""
    category: str = CATEGORY_NAME  # подрубрика биржи, в которую кворк встанет
    kind: str = KIND
    languages: tuple[str, ...] = ("Python",)
    platforms: tuple[str, ...] = ()
    cover_tag: str = ""
    cover_title: str = ""
    cover_subtitle: str = ""

    @property
    def seller_price(self) -> int:
        """Сколько получает продавец после комиссии биржи — так пишется в списке цен."""
        return round(self.price * COMMISSION)

    @property
    def language(self) -> str:
        return self.languages[0] if self.languages else "Python"

    def to_dict(self) -> dict:
        data = asdict(self)
        data["languages"] = list(self.languages)
        data["platforms"] = list(self.platforms)
        return data

    @classmethod
    def from_dict(cls, data: dict) -> KworkDraft:
        known = {item.name for item in fields(cls)}
        return cls(
            **{
                key: tuple(value) if isinstance(value, list) else value
                for key, value in (data or {}).items()
                if key in known
            }
        )


def snap_price(price: object) -> int:
    """Ближайшая цена из списка биржи; вне списка — в пределах, которые просим у модели."""
    try:
        value = int(float(price))
    except (TypeError, ValueError):
        return 0
    if not 0 < value <= PRICE_MAX_ASKED:
        return 0
    return min(PRICES, key=lambda allowed: abs(allowed - value))


def from_answer(data: dict, category: str = CATEGORY_NAME) -> KworkDraft:
    draft = KworkDraft(
        title=_plain(data.get("title"), TITLE_MAX + 20),
        description=_plain(data.get("description"), 2500),
        instruction=_plain(data.get("instruction"), 1200),
        volume=_plain(data.get("volume"), VOLUME_MAX + 10)[:VOLUME_MAX],
        price=snap_price(data.get("price")),
        days=int(data["days"]) if str(data.get("days", "")).isdigit() else 0,
        type=str(data.get("type") or "").strip(),
        category=category,
        languages=_languages(data.get("languages", data.get("language"))),
        cover_tag=re.sub(r"[^А-ЯЁA-Z0-9 \-+]", "", _plain(data.get("cover_tag"), 30).upper())[:14].strip(),
        cover_title=_plain(data.get("cover_title"), 80)[:36],
        cover_subtitle=_plain(data.get("cover_subtitle"), 120)[:60],
    )
    draft.platforms = _platforms(data.get("platforms")) if draft.type == BOT_TYPE else ()
    return draft


def kwork_problems(
    draft: KworkDraft, persona: str = "", known: frozenset = frozenset(), starter: bool = False
) -> list[str]:
    """Что не так с кворком по правилам биржи и здравого смысла; пусто — годится.

    known — что исполнитель умеет и без анкеты (сам бот делает заказы на этом стеке).
    starter — кворк из первых, когда на бирже ещё нет отзывов: небольшой и недорогой.
    """
    problems = []
    title = draft.title
    if not title:
        problems.append("нет названия")
    else:
        if len(title) > TITLE_MAX:
            problems.append(f"название длиннее {TITLE_MAX} знаков")
        if title.endswith("."):
            problems.append("название не должно заканчиваться точкой")
        if not _ACTION.match(title.lower()):
            problems.append("название должно начинаться с действия: «Сделаю …», «Напишу …»")
    if starter and draft.price > STARTER_PRICE_MAX:
        problems.append(
            f"для первых кворков цена не выше {STARTER_PRICE_MAX} ₽: у продавца без отзывов "
            "заказывают недорогое"
        )
    if starter and draft.days > STARTER_DAYS_MAX:
        problems.append(f"для первых кворков срок — не больше {STARTER_DAYS_MAX} дней")
    for name, text, limits, good in (
        ("описание", draft.description, DESCRIPTION_RANGE, DESCRIPTION_GOOD),
        ("«что нужно от заказчика»", draft.instruction, INSTRUCTION_RANGE, INSTRUCTION_GOOD),
    ):
        if not limits[0] <= len(text) <= limits[1]:
            problems.append(f"{name} — {len(text)} знаков, нужно от {limits[0]} до {limits[1]}")
        elif not good[0] <= len(text) <= good[1]:
            problems.append(f"{name} короче {good[0]} знаков — распиши подробнее")
    if not draft.price:
        problems.append(f"цена — не число из списка: от 500 до {PRICE_MAX_ASKED}, шагом 500")
    if not 1 <= draft.days <= DAYS_ASKED:
        problems.append(f"срок — целое число дней от 1 до {DAYS_ASKED}")
    if draft.category != CATEGORY_NAME:  # другая рубрика: вида работы в форме нет, тип — свободная фраза
        if not draft.type:
            problems.append("не указан вид работы («type»)")
        elif len(draft.type) > TYPE_MAX:
            problems.append(f"вид работы («type») длиннее {TYPE_MAX} знаков")
    elif draft.type not in TYPES:
        problems.append(f"«type» должен быть одним из: {', '.join(TYPES)}")
    elif persona and persona != NO_PERSONA and not re.search(TYPE_WORDS[draft.type], persona, re.I):
        problems.append(f"в анкете нет умения, из которого делается кворк «{draft.type}»")
    for name, text in (
        ("название", draft.title),
        ("описание", draft.description),
        ("«что нужно от заказчика»", draft.instruction),
    ):
        found = _BANNED.search(text)
        if found:
            problems.append(f"в поле «{name}» запрещённое «{found.group(0)}»: без контактов и обещаний")
        if _MARKDOWN.search(text):
            problems.append(f"в поле «{name}» есть разметка — нужен обычный текст")
        caps = _CAPS.search(text)
        if caps:
            problems.append(f"в поле «{name}» слово целиком заглавными («{caps.group(0)}»)")
    if draft.description and draft.instruction and similarity(draft.description, draft.instruction) > 0.7:
        problems.append("описание и «что нужно от заказчика» почти совпадают — это разные тексты")
    if persona and persona != NO_PERSONA:
        unknown = unknown_tools(
            (draft.title, draft.description, draft.instruction), persona, known
        )
        if unknown:
            problems.append(f"в анкете нет такого инструмента, как {', '.join(unknown[:3])}")
    return problems


async def draft_kwork(
    chain: Chain,
    persona: str,
    avoid: tuple[str, ...] | list[str] = (),
    hint: str = "",
    known: frozenset = frozenset(),
    starter: bool = False,
    rubric: str = "",
    demand: list[str] | tuple[str, ...] = (),
) -> tuple[KworkDraft | None, list[str]]:
    """Один кворк по анкете: (лучший кворк, что в нём ещё не так). Забракованный проверкой вариант
    модель переписывает. (None, []) — модель ответила не JSON. Перегрузка — EngineBusy, остальные
    сбои — EngineError. starter — первые кворки продавца без отзывов: небольшая работа до 1 500 ₽.
    rubric — подрубрика биржи, если не родная; demand — свежие заказы в ней, чтобы услуга попала
    в настоящий спрос."""
    user = USER_TEMPLATE.format(persona=persona or NO_PERSONA, hint=f" ({hint.strip()})" if hint else "")
    if avoid:
        user += AVOID_NOTE.format(titles="\n".join(f"— {title}" for title in avoid[-12:]))
    if starter:
        user += STARTER_NOTE
    user += rubric_notes(rubric, demand)
    system = system_prompt(rubric)
    best: KworkDraft | None = None
    best_problems: list[str] = []
    for _ in range(3):
        prompt = user
        if best is not None and best_problems:
            prompt += RETRY_NOTE.format(problems="; ".join(best_problems))
        raw = await chain.complete(system, prompt)
        try:
            data = extract_json(raw)
        except ValueError:
            continue
        draft = from_answer(data, rubric or CATEGORY_NAME)
        problems = kwork_problems(draft, persona, known, starter=starter)
        problems += [
            f"слишком похоже на «{title}»" for title in avoid if similarity(draft.title, title) > 0.6
        ]
        if best is None or len(problems) < len(best_problems):
            best, best_problems = draft, problems
        if not problems:
            break
    return best, best_problems


IDEAS_SYSTEM = """Ты помогаешь фрилансеру выставить услуги на бирже Kwork. По его анкете придумай 12 РАЗНЫХ \
конкретных услуг — по одной на типичный запрос покупателей. Каждая идея — одним предложением: для кого \
услуга и что именно делается. Идеи заметно отличаются друг от друга сюжетом: разные ниши заказчиков и \
разные задачи. Пиши конкретно («бот записи клиентов для барбершопа», «парсер цен конкурентов в таблицу»), \
а не общо («бот под вашу задачу»). Только то, что исполнитель умеет по анкете. Без контактов, без реальных \
брендов, без markdown и эмодзи.

Верни ТОЛЬКО JSON: {"ideas": ["<идея>", "<идея>", ...]}"""
IDEAS_USER = """АНКЕТА ИСПОЛНИТЕЛЯ
{persona}
{avoid}
ЗАДАНИЕ
Придумай 12 разных идей услуг."""
IDEAS_AVOID = "\n\nЭти услуги у него уже есть или он их только что отверг — придумай другие:\n{titles}\n"
IDEAS_LIMIT = 12
IDEAS_STARTER = "\n\nУ продавца на бирже ещё нет отзывов. Для каждой идеи — небольшая работа на пару часов, которую заказывают не раздумывая: одна конкретная услуга за 500–1 500 ₽, сроком в день-два."  # noqa: E501


async def kwork_ideas(
    chain: Chain,
    persona: str,
    avoid: tuple[str, ...] | list[str] = (),
    known: frozenset = frozenset(),
    starter: bool = False,
    rubric: str = "",
    demand: list[str] | tuple[str, ...] = (),
) -> list[str]:
    """Идеи услуг по анкете — чем конкретнее тема, тем менее шаблонным выходит кворк, а разные темы
    не дают модели повторяться. Пусто — модель ответила не по формату или ничего не придумала по
    анкете. Перегрузка — EngineBusy, остальные сбои — EngineError. starter — идеи для первых кворков
    продавца без отзывов: небольшие и недорогие. rubric с demand — идеи под другую рубрику."""
    avoid = [title for title in avoid if title][-12:]
    note = IDEAS_AVOID.format(titles="\n".join(f"— {title}" for title in avoid)) if avoid else ""
    prompt = IDEAS_USER.format(persona=persona or NO_PERSONA, avoid=note)
    prompt += IDEAS_STARTER if starter else ""
    prompt += rubric_notes(rubric, demand)
    raw = await chain.complete(IDEAS_SYSTEM, prompt)
    try:
        data = extract_json(raw)
    except ValueError:
        return []
    ideas: list[str] = []
    offered = data.get("ideas") if isinstance(data, dict) else None
    for item in offered if isinstance(offered, list) else []:  # строка вместо списка — не идеи
        plain = _plain(item, 400)
        text = plain.splitlines()[0][:160] if plain else ""
        if text and text not in ideas and not unknown_tools([text], persona, known):
            ideas.append(text)
    return ideas[:IDEAS_LIMIT]


FIELD_LABELS = {
    "title": "название",
    "description": "описание",
    "instruction": "текст «что нужно от заказчика»",
}
FIELD_ASK = {
    "title": "новое название — до 70 знаков, начинай с действия: «Сделаю …», «Напишу …», «Настрою …»",
    "description": "новое описание — от 100 до 1200 знаков, лучше 250–950",
    "instruction": "новый текст «что нужно от заказчика» — от 100 до 500 знаков, лучше 120–420",
}


def field_problems(
    draft: KworkDraft, field: str, value: str, persona: str = "", known: frozenset = frozenset()
) -> list[str]:
    """Что не так с новым значением одного поля кворка — только новые замечания: то, что модель уже
    оставила в других полях, человека не останавливает."""
    if field not in FIELD_LABELS:
        return ["такого поля в кворке нет"]
    try:
        candidate = replace(draft, **{field: _plain(value, 4000)})
    except TypeError:
        return ["не получилось подставить текст"]
    old = set(kwork_problems(draft, persona, known))
    return [problem for problem in kwork_problems(candidate, persona, known) if problem not in old]
