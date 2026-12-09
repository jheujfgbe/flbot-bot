"""Оценка заказа и черновик отклика: один вызов модели, ответ — строгий JSON.

Отклик — цельное письмо. Модель пишет его свободно, как живой человек, а код проверяет только
то, что нельзя доверить модели: цена ровно та, что уйдёт в форму, срок — из списка биржи и назван
в тексте, о себе — только анкета, без штампов, канцелярита и двойников среди прошлых писем.
"""

from __future__ import annotations

import json
import logging
import math
import re
from collections import Counter
from dataclasses import dataclass, field

from flbot.engine.chain import Chain
from flbot.engine.style import check_style
from flbot.models import CURRENCY_SYMBOLS, Order

log = logging.getLogger(__name__)

SYSTEM = """Ты — фрилансер, который откликается на заказ на бирже. Оцени заказ и напиши отклик — \
письмо, которое заказчик прочтёт как письмо живого человека, профессионала, вчитавшегося в его \
задачу, и захочет ответить.

Сначала оцени заказ:
- can_execute — можно ли выполнить работу полностью за компьютером силами разработчика-универсала \
со скриптами, серверами и ИИ-инструментами. Он берёт: код, ботов, парсеры, сайты и правки, \
интеграции API, базы данных и перенос сайтов, настройку по доступам, скрипты для таблиц, тексты, \
переводы, презентации и документы, работу с PDF. Не берёт: физическую работу (выезд, съёмку, \
установку на телефон), ручной труд человека (обзвон, набор текста, тесты руками, отзывы), \
действия в чужих рекламных кабинетах и соцсетях, сопровождение на недели и месяцы, монтаж видео \
и аудио, рисунки и дизайн в графических редакторах, лицензионные работы. Для задачи по коду или \
данным, где сомневаешься, ставь true.
- clarity — насколько ТЗ ясно и полно от 0 до 10: 8–10 «всё описано, можно делать», 4–7 «есть \
вопросы», 0–3 «описания почти нет».
- hours — честная оценка часов работы.
- fit — насколько заказ подходит анкете исполнителя от 0 до 10.
- risk — low, medium или high: high, если заказ сомнительный по закону или этике, требует \
доступа к чужим данным или обхода защит — в том числе боты, которые перехватывают слоты записи, \
массово дёргают сайт или меняют прокси, чтобы уйти от блокировок.
- flags — короткие пометки сомнительного: обман, спам, чужие кабинеты, вредоносный код, \
нелегальное. Если нечего брать — can_execute=false и причину в reason.

Отклик — одно письмо на 350–800 знаков, 3–4 коротких абзаца. Пиши так:
— От первого лица и прямо заказчику: что вы сделаете и что он получит. Не пересказывай задание в \
третьем лице («Нужно сделать…», «Вам требуется…») — заказчик и так знает, что ему нужно.
— Покажи, что вчитался: назови одну практическую деталь, развилку или риск, от которых зависит \
результат, и как ты это решишь. Обычными словами.
— Скажи коротко, почему тебе это по силам: одна-две фразы о себе — что умеешь и на чём делаешь, — \
только то, что есть в анкете, без цены и срока. Если в анкете описана работа по теме — уместна \
одна из них, в одной фразе: что сделали и что получилось. Слова «кейс» и «портфолио» \
не употребляй.
— Назови срок и цену буднично, как их называют люди: «Сделаю за два дня, к четвергу. Цена — \
6 000 ₽». Срок — одно из чисел 1, 2, 3, 5, 7, 10, 14 (дней), не меньше оценки часов при шести \
рабочих часах в день; назови его в тексте и продублируй в поле days.
— Последней строкой — один короткий вопрос о том, что меняет работу: данные, доступы, объём. \
Не спрашивай о том, что уже написано в заказе, и о деталях, на которые всё равно ответит \
«как удобнее». Других вопросов в письме не задавай.
— Меняй форму от письма к письму: где-то хватит прозы, где-то уместен один список из 2–4 пунктов \
(пункты начинай со «—»). Приветствие — не в каждом письме. Список — не больше одного, без \
заголовков и нумерации.

Перед тем как отдать JSON, проверь письмо по списку:
1) от 350 до 800 знаков и не одним абзацем;
2) цена в письме — ровно указанная для отклика, других сумм с валютой в письме нет;
3) срок назван в тексте числом дней и совпадает с полем days;
4) ровно один вопрос, последней строкой;
5) в анкете описаны реальные работы — в письме есть фраза о себе со ссылкой на одну из них;
6) ни одной фразы из образцов внизу — программа находит скопированное и бракует письмо.

Чем письмо не должно быть:
— шаблоном: «Готов выполнить», «Меня заинтересовало ваше задание», одинаковый порядок фраз в \
каждом письме, «Умею работать с…», «включая…», «которое позволит…», «исходя из объёма задач»;
— канцеляритом: «основная сложность заключается в…», «осуществлять», «производить», «в рамках», \
«на предмет», «данный», «с использованием», «что позволяет обеспечить», «соответствующим \
образом»;
— перечислением этапов ради объёма («Анализ…», «Создание…», «Финальная проверка…») — скажи, что \
именно появится и как это будет работать;
— выдумками: кейсы, клиенты, годы опыта, сертификаты, цифры — только то, что есть в анкете; \
в анкете их нет — не упоминай. Опыт не подчёркивают словами «регулярно», «уже делал подобные», \
«не раз», «многолетний» — достаточно сказать, что ты делаешь и на чём;
— обещаниями: «гарантирую», «бесплатные правки», «оплата по результату», «точно в срок», \
«под ключ»;
— разговором о том, что текст пишет ИИ или бот. Без эмодзи, мата, панибратства и просьб перейти \
в другие мессенджеры.

Тон: спокойный профессионал, который говорит по делу. Короткие фразы. Обращение — на «вы» или \
как в заказе. Язык — язык заказа. Кавычки в тексте — «ёлочки».

Верни ТОЛЬКО JSON, без markdown и пояснений:
{"can_execute": <true или false>,
 "reason": "<почему нельзя выполнить, если can_execute=false; иначе пусто>",
 "clarity": <0-10>, "hours": <число>, "fit": <0-10>,
 "risk": <"low", "medium" или "high">,
 "flags": [] или ["..."],
 "days": <1, 2, 3, 5, 7, 10 или 14>,
 "reply": "<письмо целиком>"}"""

# Два образца тона и формы: маленькой модели примеры говорят больше, чем правила. Она же норовит
# из них копировать — поэтому скопированные фразы ловит copied_from_examples.
EXAMPLES = """

Два образца тона и формы. Копировать из них фразы нельзя: они показывают, как говорит профессионал,
а не что писать.
Образец 1, проза:
«Здравствуйте! Сделаю бота для записи клиентов: человек выбирает услугу и время кнопками, а \
заявка приходит вам в чат и в таблицу. Напоминания о записи тоже можно поставить в того же бота.

Единственное, что нужно от вас заранее, — токен бота и чат, куда падают заявки: без этого \
показать рабочую версию не получится.

Делаю ботов на Python — с базой и кнопками. По срокам — три дня: на второй день пришлю версию, \
чтобы вы всё нажали руками и успели поправить детали. Цена — 8 000 ₽.

Какие услуги принимает запись и сколько времени занимает одна?»

Образец 2, с одним списком:
«Задача — собрать цены из каталога в одну таблицу, чтобы сравнить с конкурентами. Возьмусь: \
как раз делаю парсеры и выгрузки в Excel.

В каталоге часть цен стоит за упаковку, а не за штуку. Приведу всё к цене за штуку и оставлю \
колонку с исходником — так сравнение будет честным.

Как сделаю:
— обойду каталог и заберу цены, остатки и названия;
— сверю выборку вручную, чтобы поймать пропуски;
— сложу в Excel с фильтрами по категориям.

По срокам уложусь за два дня, цена — 6 000 ₽. Один вопрос: у каталога есть региональные цены \
или версия одна для всех?»"""

USER_TEMPLATE = """АНКЕТА ИСПОЛНИТЕЛЯ:
{persona}

ЗАКАЗ ({platform}):
Категория: {category}
Бюджет: {budget}{price}
Заголовок: {title}

Описание:
{description}{openers}"""

PRICE_LINE = "\nЦена для отклика: {amount} — назови в письме ровно её"
# В анкете нет ни одной реальной работы — модель тогда сочиняет прошлые заказы и довольных
# клиентов. Говорим об этом прямо там, где она читает анкету: одного правила в системном
# тексте мало (проба 2026-12-07: четыре письма из пяти с выдуманным опытом).
NO_WORKS_NOTE = (
    "\n\nРеальных работ в анкете нет. Поэтому о себе — только то, что делаешь и на чём: "
    "«Пишу ботов на Python». Никаких историй о прошлых заказах — «делал для клиента», "
    "«уже несколько лет», «успешно реализовал подобное», «клиент остался доволен»: "
    "программа бракует такие фразы."
)
OPENERS_NOTE = (
    "\n\nПрошлые письма начинались так. Начни иначе — другими словами и, если можно, другой формой:\n"
    "{openers}"
)

RETRY_NOTE = """

Твой прошлый вариант не прошёл проверку: {problems}.
Текст: «{previous}»
Напиши письмо заново, иначе: другие первые слова, другой порядок мыслей, другой формат (был \
список — обойдись прозой, и наоборот). Устрани замечания и верни JSON целиком."""

INSIST_NOTE = """

Владелец всё равно решил откликнуться на этот заказ. Поставь can_execute=true и напиши отклик."""

FILES_NOTE = """

К заказу приложены файлы ({count}): {names}
Исполнитель получит их целиком перед работой, а здесь видны только имена. Их содержание не выдумывай. \
Если без файлов задание неполное — скажи в clarity, что ясности не хватает, но отклик напиши: одной \
фразой, что посмотришь файлы перед началом. Такая фраза вопросом не считается."""


@dataclass
class Assessment:
    can_execute: bool = False
    reason: str = ""
    clarity: int = 0
    fit: int = 0
    hours: float | None = None
    risk: str = "medium"
    flags: list[str] = field(default_factory=list)
    proposal: str = ""
    problems: list[str] = field(default_factory=list)
    days: int | None = None  # срок, названный в отклике: его же поставим в форму на бирже

    @property
    def declined(self) -> str | None:
        """Причина, по которой заказ не берём; None — берём."""
        if not self.can_execute:
            return self.reason or "нельзя выполнить за компьютером"
        if self.flags:
            return "флаги: " + "; ".join(self.flags)
        if self.risk == "high":
            return "высокий риск"
        return None

    def to_dict(self) -> dict:
        return {
            "can_execute": self.can_execute,
            "reason": self.reason,
            "clarity": self.clarity,
            "fit": self.fit,
            "hours": self.hours,
            "risk": self.risk,
            "flags": list(self.flags),
            "proposal": self.proposal,
            "problems": list(self.problems),
            "days": self.days,
        }

    @classmethod
    def from_dict(cls, data: dict) -> Assessment:
        return cls(
            can_execute=bool(data.get("can_execute")),
            reason=str(data.get("reason") or ""),
            clarity=int(data.get("clarity") or 0),
            fit=int(data.get("fit") or 0),
            hours=data.get("hours"),
            risk=str(data.get("risk") or "medium"),
            flags=[str(flag) for flag in data.get("flags") or []],
            proposal=str(data.get("proposal") or ""),
            problems=[str(problem) for problem in data.get("problems") or []],
            days=_whole(data.get("days")),
        )


def _repair(body: str) -> dict:
    """Кавычки внутри письма модель могла не экранировать. Закрывающая — та, после которой идёт
    запятая, двоеточие или конец объекта; остальные экранируем."""
    out: list[str] = []
    in_string = False
    index = 0
    while index < len(body):
        char = body[index]
        if not in_string:
            in_string = char == '"'
            out.append(char)
        elif char == "\\":
            out.append(body[index : index + 2])
            index += 1
        elif char == '"':
            rest = body[index + 1 :].lstrip()
            in_string = not (not rest or rest[0] in ",:}]")
            out.append(char if not in_string else '\\"')
        else:
            out.append(char)
        index += 1
    return json.loads("".join(out), strict=False)


def extract_json(text: str) -> dict:
    """Достаёт JSON из ответа модели: в markdown-рамке, с болтовнёй, с настоящими переносами строк
    внутри письма и даже с неэкранированными кавычками в его тексте."""
    fenced = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.S)
    match = re.search(r"\{.*\}", fenced.group(1) if fenced else text, re.S)
    if not match:
        raise ValueError("в ответе нет JSON-объекта")
    body = match.group(0)
    for loader in (json.loads, lambda value: json.loads(value, strict=False), _repair):
        try:
            data = loader(body)
        except ValueError:
            continue
        if isinstance(data, dict):
            return data
    raise ValueError("ответ не разобрать как JSON")


def _number(value) -> float | None:
    try:
        return float(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def _clean(value) -> str:
    """Одна строка: схлопываем переносы и срезаем маркеры списка."""
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    return re.sub(r"^(?:[-–—•*]+|\d+[).])\s*", "", text).strip()


def _letter(value) -> str:
    """Письмо целиком: абзацы и пункты «—» остаются, мусор разметки убирается."""
    text = str(value or "").replace("\r\n", "\n").replace("\\n", "\n").strip().strip("`").strip()
    text = re.sub(r"<br\s*/?>", "\n", text, flags=re.I)
    text = re.sub(r"(\*\*|__|``?)(.+?)\1", r"\2", text, flags=re.S)
    text = re.sub(r"^#{1,6}\s*", "", text, flags=re.M)
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r" - ", " — ", text)
    text = re.sub(r"\n\s*\n+", "\n\n", text)
    text = re.sub(r"^\s*[-*•]+\s+", "— ", text, flags=re.M)
    text = re.sub(r"^\s*\d+[).]\s*", "", text, flags=re.M)
    return split_paragraphs(text.strip())


# Приветствие в начале письма: с ним первый абзац не выглядит оторванным от дела.
_GREETING_START = re.compile(
    r"^(?:привет\w*|здравств\w*|добр(?:ый|ое) (?:день|вечер|утро)|доброе утро|хай|здорово)[!,.—\s]*$",
    re.I,
)
_SENTENCE_END = re.compile(r"(?<=[.!?…])\s+(?=[А-ЯЁA-Z«\"(])")


def split_paragraphs(text: str) -> str:
    """Письмо одним сплошным абзацем — разбить на короткие, не трогая ни слова.

    Маленькая модель то и дело присылает письмо без абзацев, и словами её это не исправить:
    три перегенерации дают тот же сплошной текст. Абзацы расставляются по предложениям:
    приветствие с первым делом, подробности, слова о себе и вопрос — каждый отдельно.
    """
    if len(re.split(r"\n\s*\n|\n", text.strip())) >= 2:
        return text
    sentences = [part.strip() for part in _SENTENCE_END.split(text.strip()) if part.strip()]
    if len(sentences) < 3:
        return text
    first = sentences[:1]
    rest = sentences[1:]
    if _GREETING_START.match(first[0]) and rest:
        first.append(rest.pop(0))
    last = []
    if rest and rest[-1].endswith("?"):
        last.append(rest.pop())  # вопрос заказчику — всегда отдельной последней строкой
    return "\n\n".join(" ".join(group) for group in [first, *_paragraphs_of(rest), last])


PARAGRAPH_LIMIT = 450  # знаков на абзац: длиннее читается как стена текста


def _paragraphs_of(sentences: list[str]) -> list[list[str]]:
    """Остальные предложения — короткими абзацами; о себе исполнитель говорит с нового абзаца."""
    groups: list[list[str]] = []
    for number, sentence in enumerate(sentences):
        fresh = not groups or (number > 0 and _SELF_MARK.match(sentence.lower()))
        if fresh or sum(len(part) for part in groups[-1]) + len(sentence) > PARAGRAPH_LIMIT:
            groups.append([sentence])
        else:
            groups[-1].append(sentence)
    return groups


NO_PERSONA = "(анкета не заполнена)"
# Слова, которыми в письме говорят о себе. Отдельное поле «о себе» маленькая модель заполняла
# пересказом задачи — и контроль проходил впустую; поэтому ищем эти фразы в самом письме.
_SELF_MARK = re.compile(
    r"\b(?:пишу|программирую|работаю|делаю|делал|делала|занимаюсь|специализируюсь|владе[юешь]|"
    r"знаю|умею|использую|верстаю|настраиваю|разрабатываю|создал|создавал|разработал|мой|моя|"
    r"мои|мо[её]|для меня|мне знаком|опыт)\b"
    r"|\bя\s+(?:разработчик|программист|переводчик|дизайнер|верстальщик|копирайтер|редактор|"
    r"инженер|аналитик|тестировщик)\b"
)
_SENTENCE = re.compile(r"[^.!?…\n]+[.!?…]?")
# Цифры, которыми подчёркивают опыт. В анкете их нет — значит, выдуманы.
_EXPERIENCE = re.compile(r"\d+\s*(?:лет|год\w*|проект\w*|клиент\w*|заказ\w*|сайтов|ботов|стаж\w*)")


def self_sentences(reply: str) -> list[str]:
    """Предложения письма, в которых исполнитель говорит о себе: что умеет, на чём делает."""
    return [
        sentence.group(0).strip()
        for sentence in _SENTENCE.finditer(reply)
        if _SELF_MARK.search(sentence.group(0).lower())
    ]


NO_ABOUT = (
    "в письме нет ни слова о себе — уместно сослаться на реальную работу из анкеты: "
    "что сделали и что получилось"
)


def self_problems(reply: str, persona: str, *, required: bool = False) -> list[str]:
    """Фразы о себе — из анкеты: цифры опыта в них только те, что есть в анкете.

    required — в анкете описаны реальные работы: ссылка на одну из них — главный аргумент
    отклика, и письмо без фразы о себе бракуем. Когда в анкете работ нет, письмо без «о себе»
    годится: выдумывать нечего, а три перегенерации из-за этого стоили минуты на заказ.
    """
    mine = self_sentences(reply)
    if not mine:
        return [NO_ABOUT] if required else []
    problems = []
    known = set(re.findall(r"\d+", persona))
    found = [match.group(0).strip() for sentence in mine for match in _EXPERIENCE.finditer(sentence)]
    invented = sorted({item for item in found if item.split()[0] not in known}, key=lambda item: float(item.split()[0]))  # noqa: E501
    if invented:
        problems.append(f"о себе есть цифры, которых нет в анкете: {', '.join(invented)}")
    return problems


# Приветствия чередуем сами: модель пишет «Приветствую!» три письма подряд и не слышит
# замечаний, а одинаковые начала читаются как рассылка. Берём то, что встречалось реже.
GREETINGS = (
    ("Здравствуйте!", "здравствуйте"),
    ("Добрый день!", "добрый день"),
    ("Добрый вечер!", "добрый вечер"),
    ("Привет!", "привет"),
)
_GREETING = re.compile(
    r"^(приветствую(?: вас)?|здравствуй(?:те)?|привет|добр(?:ый|ого|ое)\s+"
    r"(?:день|дня|вечер|вечера|утро|утра|времени суток))[!,.\s]*",
    re.I,
)
_GREETING_FORMS = {
    "здравствуй": "здравствуйте",
    "доброго": "добрый",
    "доброе": "добрый",
    "дня": "день",
    "вечера": "вечер",
    "утра": "утро",
}


def _greeting_key(text: str) -> str:
    """Приветствие в начале письма одним ключом: «Доброго дня», «Добрый день» — одно и то же."""
    match = _GREETING.match(text.strip())
    if not match:
        return ""
    words = [_GREETING_FORMS.get(word, word) for word in match.group(1).lower().split()]
    if words[0].startswith("здравствуй"):
        words[0] = "здравствуйте"
    return "добрый вечер" if "времени" in words else " ".join(words)


def vary_greeting(reply: str, previous: list[str] | tuple[str, ...] = ()) -> str:
    """Письмо с тем же текстом, но с самым редким из недавних приветствий."""
    match = _GREETING.match(reply)
    if not match:
        return reply
    rest = reply[match.end() :].lstrip()
    if match.group(0).rstrip().endswith(",") and rest[:1].isupper():
        return reply  # «Здравствуйте, Анна!» — за приветствием обращение, его не трогаем
    used: Counter[str] = Counter(key for old in previous if (key := _greeting_key(str(old))))
    current = _greeting_key(reply)
    rarest = min(used.get(key, 0) for key in [key for _, key in GREETINGS] + [current])
    if used.get(current, 0) == rarest:
        return reply  # своё приветствие и так редкое — оставляем
    text = next(text for text, key in GREETINGS if used.get(key, 0) == rarest)
    return f"{text} {rest[:1].upper()}{rest[1:]}"


def _shingles(text: str, size: int = 6) -> list[tuple[str, ...]]:
    """Все цепочки из size слов подряд, по порядку текста — по ним узнаётся скопированная фраза."""
    words = re.findall(r"[а-яёa-z0-9]+", text.lower())
    return [tuple(words[index : index + size]) for index in range(len(words) - size + 1)]


_EXAMPLE_SHINGLES = frozenset(_shingles(EXAMPLES))


def copied_from_examples(reply: str) -> str:
    """Первая фраза из образцов, перекочевавшая в письмо, — или ''. Маленькая модель тянется
    копировать пример, особенно когда заказ похож на него."""
    return next(
        (" ".join(shingle) for shingle in _shingles(reply) if shingle in _EXAMPLE_SHINGLES), ""
    )


# День в письме: цифрой или словом, перед единицей измерения; «за неделю» — без числа.
_NUMBER_WORDS = {
    "один": 1, "одну": 1, "одно": 1, "два": 2, "две": 2, "три": 3, "четыре": 4, "пять": 5,
    "шесть": 6, "семь": 7, "восемь": 8, "девять": 9, "десять": 10, "четырнадцать": 14, "пару": 2,
}
_UNIT = re.compile(r"\b(дн\.?|день|дня|дней|недел\w*|месяц\w*)\b")
_BEFORE = re.compile(
    r"(\d+|один|одну|одно|два|две|три|четыре|пять|шесть|семь|восемь|девять|десять|четырнадцать|пару)"
    r"\s+(?:[а-яё]+\s+)?$",
    re.I,
)
_PREPOSITION = re.compile(r"(?:за|через|спустя|на|под|в течение|в)\s*$")


def _days_named(text: str) -> set[int]:
    """Какие сроки в днях названы в тексте: «за два дня», «2 недели», «за неделю», «завтра».

    День без числа считается только после предлога («за день», «в течение дня»), чтобы
    «добрый день» не сошёл за срок.
    """
    found: set[int] = set()
    lowered = text.lower()
    for unit in _UNIT.finditer(lowered):
        word = unit.group(0)
        scale = 7 if word.startswith("недел") else 30 if word.startswith("месяц") else 1
        before_text = lowered[max(0, unit.start() - 24) : unit.start()]
        before = _BEFORE.search(before_text)
        number = 0
        if before:
            token = before.group(1).lower()
            number = int(token) if token.isdigit() else _NUMBER_WORDS[token]
        if not number and scale == 1 and not _PREPOSITION.search(before_text):
            continue
        found.add((number or 1) * scale)
    if re.search(r"завтра|сегодня", lowered):
        found.add(1)
    return found


def letter_problems(reply: str, days: int | None) -> list[str]:
    """Что в письме не так, кроме стиля и цены: срок в тексте и вопрос заказчику.

    Второй вопрос посреди письма не бракуем: «Уточните, есть ли капча?» в абзаце о риске —
    нормальная живая речь, а перегенерация из-за него стоила двух лишних вызовов модели.
    """
    problems = []
    if days and days not in _days_named(reply):
        problems.append(f"в письме не назван срок — напиши, за сколько дней сделаешь ({days} дн.)")
    questions = reply.count("?")
    if not questions:
        problems.append("в письме нет вопроса заказчику — последней строкой задай один короткий вопрос")
    elif questions > 2:
        problems.append(f"в письме {questions} вопроса — оставь один, последней строкой")
    return problems


# Сумма с валютой: «6 000 ₽», «5 000 рублей», «$50», «50 $», «30 евро».
_PRICE = re.compile(
    r"(?:[$€]\s*)(\d[\d\s\u00a0]*)|(\d[\d\s\u00a0]*?)\s*(?:₽|руб\.?|[$€]|usd|евро)",
    re.I,
)


def _amounts(text: str) -> list[float]:
    values = []
    for found in _PRICE.finditer(text):
        digits = found.group(1) or found.group(2) or ""
        values.append(float(digits.replace("\u00a0", "").replace(" ", "")))
    return values


def price_problems(
    text: str,
    budget_min: float | None,
    budget_max: float | None,
    wanted: float | None = None,
) -> list[str]:
    """В письме должна стоять ровно та цена, которую бот поставит в форму, — и никакая другая.

    wanted — цена для отклика. Без неё (у заказа нет бюджета) цена просто должна укладываться
    в бюджет заказа: не завышать и не демпинговать.
    """
    amounts = _amounts(text)
    if wanted is None:
        if not amounts:
            return []
        price = amounts[0]
    else:
        same = f"{wanted:_.0f}".replace("_", " ")
        if not amounts:
            return [f"в письме не названа цена — напиши её: {same} ₽"]
        others = sorted({f"{value:_.0f}".replace("_", " ") for value in amounts if abs(value - wanted) >= 1})
        if others:
            return [f"в письме цена должна быть ровно {same} ₽, а написано {', '.join(others)} ₽"]
        return []
    if budget_max and price > budget_max * 1.25:
        note = f"цена {price:_.0f} ₽ выше бюджета заказа ({budget_max:_.0f} ₽)"
    elif budget_min and budget_min >= 1000 and price < budget_min * 0.5:
        note = f"цена {price:_.0f} ₽ сильно ниже бюджета заказа ({budget_min:_.0f} ₽)"
    else:
        return []
    return [note.replace("_", " ")]


# Сроки, которые можно назвать в отклике, — те же, что предлагает форма Kwork (platforms/browser.py).
DEADLINE_CHOICES = (1, 2, 3, 5, 7, 10, 14)
WORK_HOURS_PER_DAY = 6  # столько часов в день исполнитель реально занят заказом


def _whole(value) -> int | None:
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return None


def suggest_days(hours: float | None) -> int:
    """Срок для формы отклика, если модель его не назвала: двойной запас к оценке часов."""
    need = math.ceil((hours or 3) * 2 / WORK_HOURS_PER_DAY)
    return next((days for days in DEADLINE_CHOICES if days >= need), DEADLINE_CHOICES[-1])


def days_problem(value, hours: float | None) -> str | None:
    """Срок, названный моделью, — из списка биржи и не короче оценки часов; иначе замечание."""
    if value is None:
        return None  # срок не назван — код поставит свой
    days = _whole(value)
    if days is None or days not in DEADLINE_CHOICES:
        return f"срок «{str(value)[:20]}» не из списка {', '.join(map(str, DEADLINE_CHOICES))}"
    if hours and days * WORK_HOURS_PER_DAY < hours:
        return f"срок {days} дн. нереален при оценке {hours:g} ч — назови дольше"
    return None


def parse_answer(
    data: dict,
    budget_min: float | None = None,
    budget_max: float | None = None,
    persona: str = "",
    price: float | None = None,
    previous: list[str] | tuple[str, ...] = (),
    with_cases: bool = False,
) -> Assessment:
    """Ответ модели → оценка и письмо с перечнем проблем; пустой перечень — письмо готово.

    persona — текст анкеты, по которой писалось письмо: без него «о себе» не проверить.
    with_cases — в анкете есть реальные работы: фраза о себе обязательна.
    price — цена, которую задали для отклика. previous — прошлые отклики: с ними письмо
    не должно быть двойником, а приветствие — повторяться.
    """
    hours = _number(data.get("hours"))
    base = dict(
        reason=_clean(data.get("reason")),
        clarity=max(0, min(10, int(_number(data.get("clarity")) or 0))),
        fit=max(0, min(10, int(_number(data.get("fit")) or 0))),
        hours=hours,
        risk=str(data.get("risk") or "medium"),
        flags=[str(flag) for flag in data.get("flags") or []],
        days=_whole(data.get("days")),
    )
    if not data.get("can_execute"):
        return Assessment(can_execute=False, **base)  # заказ не берём — отклик не нужен
    reply = vary_greeting(_letter(data.get("reply")), previous)
    if not reply:
        return Assessment(can_execute=True, problems=["модель не написала текст"], **base)
    problems = check_style(reply, previous, with_cases=with_cases)
    problems += price_problems(reply, budget_min, budget_max, price)
    if problem := days_problem(data.get("days"), hours):
        problems.append(problem)
    problems += letter_problems(reply, base["days"])
    if copied := copied_from_examples(reply):
        problems.append(f"скопирована фраза из образца: «{copied}…» — пиши своими словами")
    if persona and persona != NO_PERSONA:
        problems += self_problems(reply, persona, required=with_cases)
    return Assessment(can_execute=True, proposal=reply, problems=problems, **base)


def _openers(previous: list[str] | tuple[str, ...], limit: int = 4) -> str:
    """Первые строки прошлых писем — чтобы новое начиналось иначе."""
    lines = []
    for reply in previous:
        first = next((line.strip() for line in str(reply).splitlines() if line.strip()), "")
        if first:
            lines.append(f"«{first[:80]}»")
        if len(lines) == limit:
            break
    return "\n".join(lines)


async def assess_and_propose(
    chain: Chain,
    order: Order,
    persona: str,
    previous_replies: list[str] | tuple[str, ...] = (),
    attempts: int = 3,
    insist: bool = False,
    with_cases: bool = False,
) -> Assessment | None:
    """Оценивает заказ и пишет отклик. Забракованный контролем текст перегенерирует; если снова
    с замечаниями — вернёт вариант, где замечаний меньше.

    with_cases — в анкете есть реальные работы: без фразы о себе письмо не годится.
    insist=True — владелец решил откликнуться сам, отказ модели не учитывается.
    Бросает EngineError, если модель не ответила; None — если ответила не JSON.
    """
    price = order.offer_price
    price_line = ""
    if price is not None:
        # Число с разделителем тысяч — как бот пишет суммы везде; модель назовёт его тем же видом.
        symbol = CURRENCY_SYMBOLS.get(order.currency or "", "")
        amount = f"{price:_.0f}".replace("_", "\u00a0") + (f" {symbol}" if symbol else "")
        price_line = PRICE_LINE.format(amount=amount)
    openers = _openers(previous_replies)
    user = USER_TEMPLATE.format(
        persona=persona or "(анкета не заполнена)",
        platform=order.platform,
        category=order.category or "—",
        budget=order.budget_text,
        price=price_line,
        title=order.title,
        description=order.description[:4000],
        openers=OPENERS_NOTE.format(openers=openers) if openers else "",
    )
    if persona and persona != NO_PERSONA and not with_cases:
        user += NO_WORKS_NOTE
    if insist:
        user += INSIST_NOTE
    names = [str(item.get("name") or "") for item in order.files]
    if names:
        user += FILES_NOTE.format(
            count=len(names), names=", ".join(name[:60] for name in names[:15])
        )
    best: Assessment | None = None
    for attempt in range(1, attempts + 1):
        prompt = user
        if best is not None and best.problems:
            problems = "; ".join(best.problems)
            prompt += RETRY_NOTE.format(problems=problems, previous=best.proposal[:700])
        raw = await chain.complete(SYSTEM + EXAMPLES, prompt)
        try:
            data = extract_json(raw)
            if insist:
                data["can_execute"] = True
        except ValueError:
            log.info("отклик «%s», попытка %d: ответ не JSON", order.title[:40], attempt)
            continue
        assessment = parse_answer(
            data,
            order.budget_min,
            order.budget_max,
            persona,
            price,
            previous_replies,
            with_cases=with_cases,
        )
        # Что не понравилось контролю — в журнал: по нему видно, какое правило мешает чаще прочих.
        log.info(
            "отклик «%s», попытка %d: %s",
            order.title[:40],
            attempt,
            "; ".join(assessment.problems) or "чисто",
        )
        if not assessment.can_execute:
            return assessment  # заказ не берём — отклик не нужен
        if best is None or len(assessment.problems) < len(best.problems):
            best = assessment
        if not best.problems:
            break
    return best
