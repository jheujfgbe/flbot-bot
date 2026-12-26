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
from datetime import datetime, timedelta, timezone

from flbot.engine.chain import Chain
from flbot.engine.style import STOPWORDS, check_style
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
— От первого лица и с первой фразы — сразу дело: что вы сделаете для этого заказчика и что он \
получит. Не пересказывай задание — ни в третьем лице («Нужно сделать…», «Вам требуется…»), ни через \
«Задача — …»: заказчик и так знает, что ему нужно.
— Покажи, что вчитался: назови одну практическую деталь, развилку или риск, от которых зависит \
результат, и как ты это решишь. Обычными словами.
— О себе — одна фраза, и только о предмете этого заказа: тот же вид работы (заказ на бота — о \
ботах, на таблицу — о таблицах) или технология, названная в заказе. В анкете есть работа по теме — \
уместна одна из них: что сделали и что получилось. В анкете нет ничего по теме заказа — о себе не \
пиши вовсе: постороннее («пишу ботов» в письме о сайте) читается как шаблон. Всё — только то, что \
есть в анкете, без цены и срока. Слова «кейс» и «портфолио» не употребляй.
— Назови срок и цену буднично, как их называют люди: «Сделаю за два дня, к четвергу. Цена — \
6 000 ₽». Срок — одно из чисел 1, 2, 3, 5, 7, 10, 14 (дней), он считается от оценки часов: до шести \
часов работы — 1 день, до двенадцати — 2, дальше — 3 и более; назови его в тексте и продублируй в \
поле days. Работы на три часа или меньше — напиши «сделаю сегодня» (время в заказе позже 18:00 — \
«завтра») и поставь days=1.
— О ключах, паролях, доступах, серверах и аккаунтах в первом письме не спрашивай и не проси их: они \
понадобятся после заказа. Если без них не показать результат, скажи одной фразой, что понадобится \
после оформления и что до этого покажешь рабочую версию на своём.
— Последней строкой — простой следующий шаг для заказчика, а не вопрос, на который нужно \
собирать ответ. По умолчанию позови оформить заказ, скажи, когда начнёшь, и добавь, что по деталям \
можно написать в чат: «Если план понятен — оформляйте заказ, начну сразу. Что-то иначе — напишите в \
чат». Формулировку меняй от письма к письму и не обещай скорость ответа в чате. Вопрос в последней \
строке — только когда без уточнения не обойтись: один, короткий, с ответом в одно слово («Подходит \
такой план?», «Прайс нужен одним файлом или по разделам?»). О форматах, объёме, примерах, сроках, \
файлах и доступах в первом письме не спрашивай — это выяснится в чате. Других вопросов в письме \
не задавай.
— Меняй форму от письма к письму: где-то хватит прозы, где-то уместен один список из 2–4 пунктов \
(пункты начинай со «—»). Приветствие — не в каждом письме. Список — не больше одного, без \
заголовков и нумерации.

Перед тем как отдать JSON, проверь письмо по списку:
1) от 350 до 800 знаков и не одним абзацем;
2) цена в письме — ровно указанная для отклика, других сумм с валютой в письме нет;
3) срок назван в тексте и совпадает с полем days; работы на три часа или меньше — «сегодня»;
4) последняя строка зовёт заказчика к простому шагу — оформить заказ или написать в чат — либо это \
один короткий вопрос с ответом в одно слово; других вопросов в письме нет;
5) в анкете есть реальная работа по теме заказа — в письме есть фраза о себе со ссылкой на одну из \
них; по теме нет ни одной — о себе в письме нет ничего;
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

# Три образца тона и формы: маленькой модели примеры говорят больше, чем правила. Она же норовит
# из них копировать — поэтому скопированные фразы ловит copied_from_examples.
EXAMPLES = """

Три образца тона и формы. Копировать из них фразы нельзя: они показывают, как говорит профессионал,
а не что писать.
Образец 1, проза:
«Здравствуйте! Сделаю бота для записи клиентов: человек выбирает услугу и время кнопками, а \
заявка приходит вам в чат и в таблицу. Напоминания о записи тоже можно поставить в того же бота.

На второй день пришлю рабочую версию на тестовом боте — вы всё нажмёте руками и успеете поправить \
детали. Токен и чат для заявок понадобятся уже после заказа, при запуске.

Делаю ботов на Python — с базой и кнопками. По срокам — три дня. Цена — 8 000 ₽.

Если план понятен — оформляйте заказ, начну в тот же день. По деталям — напишите в чат, обсудим до \
заказа.»

Образец 2, с одним списком:
«Соберу цены из каталога в одну таблицу, чтобы вы сравнили их с конкурентами. Делаю парсеры и \
выгрузки в Excel.

В каталоге часть цен стоит за упаковку, а не за штуку. Приведу всё к цене за штуку и оставлю \
колонку с исходником — так сравнение будет честным.

Как сделаю:
— обойду каталог и заберу цены, остатки и названия;
— сверю выборку вручную, чтобы поймать пропуски;
— сложу в Excel с фильтрами по категориям.

Сделаю за два дня, цена — 6 000 ₽. Оформляйте заказ — начну сегодня. Если удобнее сначала обсудить \
— пишите в чат.»

Образец 3 кончается вопросом, на который отвечают одним словом: так можно, только если без \
уточнения не обойтись. В остальных письмах последняя строка — шаг: оформить заказ или написать в чат.

Образец 3, работы на пару часов:
«Приведу прайс-лист к одному виду в Excel: единые единицы товара, без повторов, с фильтрами по \
разделам. Сделаю сегодня, к вечеру. Цена — 1 000 ₽.

Таблицы собираю в Excel и скриптами на Python — правки в таком формате идут за один проход.

Прайс нужен одним файлом или разбить по разделам?»"""

USER_TEMPLATE = """АНКЕТА ИСПОЛНИТЕЛЯ:
{persona}

ЗАКАЗ ({platform}):
Категория: {category}
Бюджет: {budget}{price}
Заголовок: {title}
Время сейчас: {now}

Описание:
{description}{openers}"""

PRICE_LINE = "\nЦена для отклика: {amount} — назови в письме ровно её"
# В анкете нет ни одной реальной работы — модель тогда сочиняет прошлые заказы и довольных
# клиентов. Говорим об этом прямо там, где она читает анкету: одного правила в системном
# тексте мало (проба 2026-12-07: четыре письма из пяти с выдуманным опытом).
NO_WORKS_NOTE = (
    "\n\nРеальных работ в анкете нет. Поэтому о себе — только то, что делаешь и на чём: "
    "«Пишу ботов на Python», и только если это о предмете заказа. Никаких историй о прошлых "
    "заказах — «делал для клиента», «уже несколько лет», «успешно реализовал подобное», "
    "«клиент остался доволен»: программа бракует такие фразы."
)
# Что в анкете совпадает с этим заказом — код считает по общим основам слов (topic_skills). Без
# такой подсказки модель ставит в каждое письмо своё главное умение: «Пишу ботов на Python» — в
# отклик на сайт (2026-12-12).
TOPIC_NOTE = "\n\nС заказом совпадает то, что ты умеешь: {skills}. О себе — одна фраза только об этом."
NO_TOPIC_NOTE = (
    "\n\nС заказом не совпадает ничего из того, что ты умеешь. Поэтому о себе в письме не пиши "
    "вовсе — ни умений, ни прошлых работ: только о работе заказчика."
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
    def quick(self) -> bool:
        """Быстрый заказ: работы на пару часов — успеть можно сегодня."""
        return self.can_execute and is_quick(self.hours)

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
    # Модель то и дело пишет «"risk": low» — слово без кавычек; из-за одной такой описки письмо
    # переспрашивалось целиком (проба 2026-12-12: пять ответов подряд).
    quoted = re.sub(r'("(?:risk|reason)"\s*:\s*)(low|medium|high)\b', r'\1"\2"', body)
    for loader in (
        json.loads,
        lambda value: json.loads(value, strict=False),
        lambda value: json.loads(quoted),
        _repair,
        lambda value: _repair(quoted),
    ):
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

# Последняя строка письма — простой следующий шаг для заказчика. До 25 декабря 2026 каждое письмо
# кончалось уточняющим вопросом: «Какой формат аудио-файлов в архиве?», «Какой опыт с ПК-играми на
# выживание у вас есть?». Владелец: «не поддерживают диалоги, а ещё не отвечают на поставленные
# вопросы заказчику» — 33 отклика, 16 просмотрено, в чат написал один. Вопрос, на который заказчику
# надо собирать сведения, читается как «с него что-то требуют до заказа» и остаётся без ответа.
_NEXT_STEP = re.compile(r"оформ|чат|напиши|пишите|обращайтесь|выбирайте|выбрать|кнопк", re.I)
# Вопрос, ответ на который заказчику предстоит выяснять. «Нужно ли», «или» — отвечают одним словом.
_GATHERING = re.compile(
    r"\b(?:как(?:ой|ие|ая|ое|их|ими|ого|ому|ую|ем|ая)?|скольк\w*|куда|где|когда|кого|кому|чей|почему|"
    r"зачем|кто)\b",
    re.I,
)
_ONE_WORD = re.compile(
    r"\sили\s|\b(?:нужно ли|надо ли|стоит ли|удобно ли|есть ли|подходит|устраива|верно|правильн|"
    r"начинаем|готовы|согласны)\b",
    re.I,
)
NO_STEP_NOTE = (
    "в последней строке нет следующего шага для заказчика — позови оформить заказ или написать в чат "
    "(или задай один короткий вопрос, если без уточнения не обойтись)"
)
GATHERING_NOTE = (
    "последний вопрос заставляет заказчика собирать сведения («какой», «сколько») — позови к простому "
    "шагу: оформить заказ или написать в чат; или спроси то, на что отвечают одним словом"
)


def split_paragraphs(text: str) -> str:
    """Письмо одним сплошным абзацем — разбить на короткие, не трогая ни слова.

    Маленькая модель то и дело присылает письмо без абзацев, и словами её это не исправить:
    три перегенерации дают тот же сплошной текст. Абзацы расставляются по предложениям:
    приветствие с первым делом, подробности, слова о себе и последний шаг — каждый отдельно.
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
    if rest and (rest[-1].endswith("?") or _NEXT_STEP.search(rest[-1])):
        last.append(rest.pop())  # вопрос или шаг заказчику — всегда отдельной последней строкой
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


# --- о себе — только по предмету заказа --------------------------------------------------
# «Пишу ботов на Python» в отклике на сайт читается как шаблон, а модель ставит туда своё главное
# умение в каждом письме. Тему фразы о себе и заказа сравнивает код — по основе слова: у них должна
# быть общая («бот», «таблиц», «wordpress»). Фразу не по теме он убирает сам, без перегенерации:
# письмо остаётся о деле заказчика.
_SAME = {  # как один и тот же инструмент написан в анкете и в заказе
    "wordpress": ("вордпресс", "ворд прес"),
    "tilda": ("тилда", "тильда"),
    "excel": ("эксель", "xlsx"),
    "telegram": ("телеграм", "тг"),
    "python": ("питон",),
    "bitrix": ("битрикс",),
    "api": ("апи",),
}
_ENDINGS = (  # окончания, по которым слово приводится к основе: «ботов», «боты», «бота» → «бот»
    "иями", "ями", "ами", "иях", "ях", "ими", "ых", "их", "ым", "им", "ого", "его", "ому", "ему", "инг",
    "ов", "ев", "ей", "ой", "ый", "ий", "ая", "яя", "ое", "ее", "ые", "ие", "ах", "ам", "ям", "ом", "ем",
    "у", "ю", "а", "я", "о", "е", "ы", "и", "ь", "й",
)
# Слова, которыми говорят о себе, — они есть в каждой фразе «я умею», и с заказом их не сравнивают.
_SELF_NOISE = frozenset(
    "могу буду делал делала делали есть это этими этим этими такими такой такая такое тоже также "
    "очень всегда любой каждая умею умеешь имею".split()
)
_SELF_TAILS = ("аю", "ую", "юю", "ею", "юсь", "усь", "уюсь", "шу", "ишь", "ешь", "ите", "ете")
_MORE_STOP = frozenset("ее всё либо при про без под над нами вами ими".split())


def _normalized(text: str) -> str:
    text = text.lower().replace("ё", "е")
    text = text.replace("bot", "бот")  # «SaleBot», «chatbot» — про ботов, как и «бот»
    for name, aliases in _SAME.items():
        for alias in aliases:
            text = re.sub(rf"(?<![а-яa-z0-9]){alias}(?![а-яa-z0-9])", name, text)
    return text


def _stem(word: str) -> str:
    """Основа слова: «ботов», «боты», «бота» → «бот», «prices» → «price»; короче трёх букв не бывает."""
    if "парс" in word:
        return "парс"  # «парсер» и «спарсить» — одно умение, написанное по-разному
    if word.isascii():
        return word[:-1] if len(word) > 4 and word.endswith("s") else word
    while len(word) > 3:
        ending = next((item for item in _ENDINGS if word.endswith(item)), None)
        if ending is None:
            break
        word = word[: -len(ending)]
    return word


def _words(text: str, *, about: bool = False) -> set[str]:
    """Основы значащих слов текста. about=True — как во фразе о себе: без слов «я умею», «я делаю»."""
    words = set()
    # «1С» — одно слово, а не «1» и «С»: иначе умение «1С Битрикс» совпадёт с любым заказом, где есть
    # цифра 1. Числа сами по себе темой заказа не считаются.
    for word in re.findall(r"[а-яё0-9]+|[a-z0-9]+", _normalized(text)):
        if len(word) < 3 and not any(char.isdigit() for char in word):
            continue
        if word.isdigit() or word in STOPWORDS or word in _MORE_STOP:
            continue
        if about and (word in _SELF_NOISE or word.endswith(_SELF_TAILS)):
            continue
        words.add(_stem(word))
    return words


def _touches(text: str, order_words: set[str], order_plain: str) -> bool:
    """Есть ли у текста с заказом общая основа слова. Латинскую короткую основу ищут и внутри слова
    заказа («excel» в «google-sheets-excel»); русская должна совпасть целиком — иначе «бот»
    находится в «разработке»."""
    mine = _words(text, about=True)
    if mine & order_words:
        return True
    return any(word.isascii() and len(word) <= 6 and word in order_plain for word in mine)


def topic_skills(persona: str, topic: str) -> list[str]:
    """Умения и реальные работы из анкеты, у которых с заказом есть общая основа слова."""
    order_words, order_plain = _words(_normalized(topic)), _normalized(topic)
    found: list[str] = []
    for line in persona.splitlines():
        label, _, value = line.partition(": ")
        if label not in ("Умею", "Реальные работы"):
            continue
        found += [
            skill.strip()
            for skill in value.split(";")
            if skill.strip() and _touches(skill, order_words, order_plain)
        ]
    return found


def offtopic_sentences(reply: str, topic: str) -> list[str]:
    """Фразы письма о себе, у которых с заказом нет ничего общего."""
    order_words, order_plain = _words(_normalized(topic)), _normalized(topic)
    return [
        sentence.group(0).strip()
        for sentence in _SENTENCE.finditer(reply)
        if _SELF_MARK.search(sentence.group(0).lower())
        and not sentence.group(0).rstrip().endswith("?")  # вопрос — о задаче, его судят свои правила
        and not re.search(r"₽|руб", sentence.group(0), re.I)  # цена и срок из письма не пропадают
        and not _touches(sentence.group(0), order_words, order_plain)
    ]


def without_offtopic(reply: str, topic: str) -> str:
    """Письмо без фраз о себе не по предмету заказа; остальное — ни буквой не тронуто.

    Приветствие, оставшееся одно в абзаце, переезжает к следующему абзацу.
    """
    doomed = offtopic_sentences(reply, topic)
    if not doomed:
        return reply
    text = reply
    for sentence in doomed:  # каждую фразу вырезаем из того, что осталось от письма
        found = re.search(re.escape(sentence), text)
        if found:
            text = text[: found.start()] + " " + text[found.end() :]
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r" ?\n ?", "\n", text)
    paragraphs = [part.strip() for part in re.split(r"\n\s*\n", text) if part.strip()]
    merged: list[str] = []
    for part in paragraphs:
        if merged and _GREETING_START.match(merged[-1]):
            merged[-1] = f"{merged[-1]} {part}"
        else:
            merged.append(part)
    return "\n\n".join(merged) or reply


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


# Формулы, которыми образцы показывают правила письма на старте, разрешено повторять дословно:
# «сделаю сегодня, к вечеру», «рабочую версию на тестовом боте», «понадобятся после заказа».
# Без этого модель, честно исполняя правило, копирует его словами образца — и бракуется (проба
# 2026-12-12: три письма из двенадцати). Остальное из образцов копировать нельзя.
_WELCOME = (("сегодня",), ("вечеру",), ("рабочую",), ("тестов",), ("после", "заказа"))
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+")
_CHAT_WORDS = re.compile(r"напиш|пиш|обращай|обсуд")


def _next_step(sentence: str) -> bool:
    """Предложение — последний шаг для заказчика: «оформляйте заказ», «напишите в чат», «обсудим
    в чате». Это формула правила, и модель пишет её словами образца."""
    lowered = sentence.lower()
    return "оформл" in lowered or ("чат" in lowered and bool(_CHAT_WORDS.search(lowered)))


def _without_next_step(text: str) -> str:
    """Текст без предложений последнего шага — где бы они ни стояли. Журнал 26 декабря: «Если план
    понятен — оформляйте заказ, начну сразу» стояло отдельной строкой перед «Что-то иначе —
    напишите в чат», в другом письме — в строке к цене («Цена — 8 000 ₽. Если план понятен…»), и
    почти каждое письмо уходило на две-три лишние попытки модели."""
    return "\n".join(part for part in _SENTENCE_END.split(text) if not _next_step(part))


_EXAMPLE_SHINGLES = frozenset(
    shingle
    for shingle in _shingles(_without_next_step(EXAMPLES))
    if not any(all(word in shingle for word in words) for words in _WELCOME)
)


def copied_from_examples(reply: str) -> str:
    """Первая фраза из образцов, перекочевавшая в письмо, — или ''. Маленькая модель тянется
    копировать пример, особенно когда заказ похож на него.

    Последний шаг — «оформляйте заказ», «напишите в чат» — не считается, где бы он ни стоял, и
    короткий вопрос последней строкой тоже: это формы правила, а не чужие слова. В пробе 2026-12-25
    шесть писем из десяти браковались за «…6 000 ₽. Если план понятен — оформляйте заказ», три не
    прошли и с третьего раза.
    """
    lines = reply.strip().splitlines()
    if len(lines) > 1 and lines[-1].rstrip().endswith("?"):
        lines = lines[:-1]
    text = _without_next_step("\n".join(lines))
    found = (shingle for shingle in _shingles(text) if shingle in _EXAMPLE_SHINGLES)
    return next((" ".join(shingle) for shingle in found), "")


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
    """Что в письме не так, кроме стиля и цены: срок в тексте и последняя строка — шаг для заказчика.

    Второй вопрос посреди письма не бракуем: «Уточните, есть ли капча?» в абзаце о риске —
    нормальная живая речь, а перегенерация из-за него стоила двух лишних вызовов модели.
    """
    problems = []
    if days and days not in _days_named(reply):
        problems.append(f"в письме не назван срок — напиши, за сколько дней сделаешь ({days} дн.)")
    questions = reply.count("?")
    if questions > 2:
        problems.append(f"в письме {questions} вопроса — оставь не больше одного, последней строкой")
    lines = [line.strip() for line in reply.strip().splitlines() if line.strip()]
    last = lines[-1] if lines else ""
    if last.endswith("?"):
        if _GATHERING.search(last) and not _ONE_WORD.search(last):
            problems.append(GATHERING_NOTE)
    elif not _NEXT_STEP.search(last):
        problems.append(NO_STEP_NOTE)
    return problems


# Просьба дать доступы до заказа: ключи, пароли, аккаунты, свой сервер. В настоящих письмах
# (2026-12-12) — каждое третье: «нужен API-ключ и ID плательщика», «какой у вас сервер?».
# Заказчик читает это как «с меня что-то требуют до заказа», а исполнителю без отзывов и так не верят.
_CREDENTIALS = (
    r"(?<![а-яa-z])(?:ключ(?!ев)\w*|токен\w*|парол\w*|доступ(?!н)\w*|логин\w*|аккаунт\w*|"
    r"хостинг\w*|сервер(?!н)\w*|vps\w*)"
)  # «ключевые блоки», «доступные форматы», «включить в сборку» — о деле, не о доступах
_NEED = r"(?:нужен|нужна|понадоб\w*)"  # «нужно/надо» — про работу («нужно настроить доступ»), не про просьбу
_GIVE = r"(?:пришл(?:ите|ете|ёте)|предостав\w*|передай\w*|скиньте|да[йв]{1,2}те|подел\w*тесь)"
# «нужен API-ключ», «пришлите токен бота», «заранее — доступы», «ключ понадобится»: просимое стоит
# рядом со словами просьбы, а не в конце фразы о работе.
_ASK_EARLY = re.compile(
    rf"{_NEED}[^.!?\n]{{0,25}}?(?<![а-яa-z])(?:{_CREDENTIALS})"
    rf"|(?:{_CREDENTIALS})[^.!?\n]{{0,25}}?{_NEED}"
    rf"|{_GIVE}[^.!?\n]{{0,30}}?(?<![а-яa-z])(?:{_CREDENTIALS})"
    rf"|заранее[^.!?\n]{{0,40}}?(?<![а-яa-z])(?:{_CREDENTIALS})",
    re.I,
)
# «Токен понадобится после заказа» — не просьба, а объяснение: так говорить о доступах можно.
_AFTER_ORDER = re.compile(
    r"после заказа|после оформлени|после утверждени|после согласован|после оплат|когда заказ|"
    r"когда оформите|уже в работе|в ходе работы|при запуске",
    re.I,
)
ACCESS_NOTE = (
    "письмо просит у заказчика доступы, ключи или сервер до заказа («{ask}») — не проси и не "
    "спрашивай о них: они понадобятся после заказа; спроси лучше о задаче"
)


def access_problem(reply: str) -> str | None:
    """Письмо просит у заказчика ключи, доступы или сервер до заказа — или спрашивает о них."""
    for sentence in _SENTENCE.finditer(reply):
        text = sentence.group(0).strip()
        lowered = text.lower()
        if not re.search(_CREDENTIALS, lowered) or _AFTER_ORDER.search(lowered):
            continue
        if lowered.endswith("?") or _ASK_EARLY.search(lowered):
            return ACCESS_NOTE.format(ask=text[:70])
    return None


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
    if budget_max and price > budget_max:
        note = f"цена {price:_.0f} ₽ выше бюджета заказа ({budget_max:_.0f} ₽)"
    elif budget_min and budget_min >= 1000 and price < budget_min * 0.5:
        note = f"цена {price:_.0f} ₽ сильно ниже бюджета заказа ({budget_min:_.0f} ₽)"
    else:
        return []
    return [note.replace("_", " ")]


def with_price(reply: str, wanted: float) -> str:
    """Письмо, в котором каждая сумма — ровно wanted.

    Черновик могли написать, когда цена для отклика считалась иначе: перед отправкой сумма в тексте
    должна совпасть с той, что уходит в форму, — иначе заказчик увидит в письме одно, а в отклике другое.
    """
    same = f"{wanted:_.0f}".replace("_", " ")

    def swap(found: re.Match) -> str:
        digits = 1 if found.group(1) is not None else 2  # «$50» — первая группа, «50 $» — вторая
        return (
            found.group(0)[: found.start(digits) - found.start()]
            + same
            + found.group(0)[found.end(digits) - found.start() :]
        )

    return _PRICE.sub(swap, reply)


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


TOO_BIG_NOTE = "работа на"  # с этих слов начинается замечание о работе длиннее любого срока биржи


def days_problem(value, hours: float | None) -> str | None:
    """Срок, названный моделью, — из списка биржи и не короче оценки часов; иначе замечание."""
    if value is None:
        return None  # срок не назван — код поставит свой
    days = _whole(value)
    if days is None or days not in DEADLINE_CHOICES:
        return f"срок «{str(value)[:20]}» не из списка {', '.join(map(str, DEADLINE_CHOICES))}"
    if hours and hours > DEADLINE_CHOICES[-1] * WORK_HOURS_PER_DAY:
        # Длиннее максимального срока биржи работу не вернуть в срок, и модель тут бессильна:
        # переспрашивать нечего — письмо остаётся только для отправки руками.
        return (
            f"{TOO_BIG_NOTE} {hours:g} ч не влезает в максимальный срок биржи "
            f"({DEADLINE_CHOICES[-1]} дней) — отклик только вручную"
        )
    if hours and days * WORK_HOURS_PER_DAY < hours:
        # Модель ставит «сегодня» работе на восемь часов и с третьего раза стоит на своём —
        # говорим, какой срок пройдёт проверку.
        least = next((choice for choice in DEADLINE_CHOICES if choice * WORK_HOURS_PER_DAY >= hours), days)
        return (
            f"срок {days} дн. нереален при оценке {hours:g} ч — назови дольше, не меньше {least} дн."
        )
    return None


QUICK_HOURS = 4  # столько работы — заказ быстрый: делается за пару часов, успеть можно сегодня
EVENING_HOUR = 18  # по Москве; позже «сегодня» в письме не обещают
MOSCOW = timezone(timedelta(hours=3))
QUICK_NOTE = "работы здесь примерно на"  # с этих слов начинается замечание о сроке быстрого заказа


def msk_hour(now: datetime | None = None) -> int:
    """Который сейчас час по Москве: по нему решаем, уместно ли «сделаю сегодня»."""
    return (now or datetime.now(MOSCOW)).astimezone(MOSCOW).hour


def is_quick(hours: float | None) -> bool:
    return hours is not None and 0 < hours <= QUICK_HOURS


def today_problem(reply: str, hours: float | None, days: int | None) -> str | None:
    """Быстрый заказ, а в письме «за три дня»: тому, кому нужно сейчас, важнее услышать «сегодня».

    Замечание — повод один раз переспросить модель, а не брак: письмо со сроком «за два дня» годится.
    """
    if is_quick(hours) and days is not None and days > 1:
        return f"{QUICK_NOTE} {hours:g} ч — напиши «сделаю сегодня» и поставь days=1"
    return None


def to_tomorrow(reply: str) -> str:
    """Поздним вечером «сегодня» в письме — это завтра. Слово меняет код, а не перегенерация."""
    text = reply.replace("сегодняшн", "завтрашн").replace("Сегодняшн", "Завтрашн")
    return re.sub(
        r"\bсегодня\b",
        lambda found: "Завтра" if found.group(0)[0].isupper() else "завтра",
        text,
        flags=re.I,
    )


def parse_answer(
    data: dict,
    budget_min: float | None = None,
    budget_max: float | None = None,
    persona: str = "",
    price: float | None = None,
    previous: list[str] | tuple[str, ...] = (),
    with_cases: bool = False,
    *,
    topic: str = "",
    now_hour: int | None = None,
) -> Assessment:
    """Ответ модели → оценка и письмо с перечнем проблем; пустой перечень — письмо готово.

    persona — текст анкеты, по которой писалось письмо: без него «о себе» не проверить.
    with_cases — в анкете есть реальные работы: фраза о себе обязательна — если в анкете найдётся
    что сказать по теме заказа.
    price — цена, которую задали для отклика. previous — прошлые отклики: с ними письмо
    не должно быть двойником, а приветствие — повторяться.
    topic — заказ (заголовок, описание, категория): фразы о себе не по его предмету убираются.
    now_hour — который час по Москве: вечером «сегодня» превращается в «завтра».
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
    problems = []
    late_today = now_hour is not None and now_hour >= EVENING_HOUR and re.search(r"\bсегодня", reply, re.I)
    if late_today and "завтра" in reply.lower():
        problems.append("уже вечер — не обещай «сегодня»: напиши «завтра»")
    elif late_today:
        reply = to_tomorrow(reply)
    if topic:
        reply = without_offtopic(reply, topic)  # о себе — только о предмете заказа
    problems += check_style(reply, previous, with_cases=with_cases)
    problems += price_problems(reply, budget_min, budget_max, price)
    if problem := days_problem(data.get("days"), hours):
        problems.append(problem)
    problems += letter_problems(reply, base["days"])
    if problem := access_problem(reply):
        problems.append(problem)
    if problem := today_problem(reply, hours, base["days"]):
        problems.append(problem)
    if copied := copied_from_examples(reply):
        problems.append(f"скопирована фраза из образца: «{copied}…» — пиши своими словами")
    if persona and persona != NO_PERSONA:
        # Фраза о себе обязательна, только когда в анкете есть что сказать по теме этого заказа.
        required = with_cases and (not topic or bool(topic_skills(persona, topic)))
        problems += self_problems(reply, persona, required=required)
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
    price_level: str = "mid",
) -> Assessment | None:
    """Оценивает заказ и пишет отклик. Забракованный контролем текст перегенерирует; если снова
    с замечаниями — вернёт вариант, где замечаний меньше.

    with_cases — в анкете есть реальные работы: без фразы о себе письмо не годится.
    insist=True — владелец решил откликнуться сам, отказ модели не учитывается.
    price_level — какую цену назвать в письме (Order.offer_price): у каждого человека своя.
    Бросает EngineError, если модель не ответила; None — если ответила не JSON.
    """
    price = order.offer_price(price_level)
    price_line = ""
    if price is not None:
        # Число с разделителем тысяч — как бот пишет суммы везде; модель назовёт его тем же видом.
        symbol = CURRENCY_SYMBOLS.get(order.currency or "", "")
        amount = f"{price:_.0f}".replace("_", "\u00a0") + (f" {symbol}" if symbol else "")
        price_line = PRICE_LINE.format(amount=amount)
    openers = _openers(previous_replies)
    # Что в анкете совпадает с заказом — модель узнаёт из подсказки, а фразы не по теме уберёт код.
    topic = f"{order.title}\n{order.description}\n{order.category or ''}"
    on_topic = topic_skills(persona, topic) if persona and persona != NO_PERSONA else []
    user = USER_TEMPLATE.format(
        persona=persona or "(анкета не заполнена)",
        platform=order.platform,
        category=order.category or "—",
        budget=order.budget_text,
        price=price_line,
        title=order.title,
        now=f"{datetime.now(MOSCOW):%H:%M} по Москве",
        description=order.description[:4000],
        openers=OPENERS_NOTE.format(openers=openers) if openers else "",
    )
    if persona and persona != NO_PERSONA:
        user += NO_WORKS_NOTE if not with_cases else ""
        user += TOPIC_NOTE.format(skills=", ".join(on_topic[:4])) if on_topic else NO_TOPIC_NOTE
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
            topic=topic,
            now_hour=msk_hour(),
        )
        if attempt > 1:
            # «Сегодня» быстрому заказу модель уже предлагали; «за два дня» письму не вредит —
            # не тратим на это третью перегенерацию и не держим из-за него отправку.
            assessment.problems = [
                problem for problem in assessment.problems if not problem.startswith(QUICK_NOTE)
            ]
        # Что не понравилось контролю — в журнал: по нему видно, какое правило мешает чаще прочих.
        log.info(
            "отклик «%s», попытка %d: %s",
            order.title[:40],
            attempt,
            "; ".join(assessment.problems) or "чисто",
        )
        if not assessment.can_execute:
            return assessment  # заказ не берём — отклик не нужен
        if any(problem.startswith(TOO_BIG_NOTE) for problem in assessment.problems):
            return assessment  # реалистичный срок здесь невозможен — переспрашивать нечего
        if best is None or len(assessment.problems) < len(best.problems):
            best = assessment
        if not best.problems:
            break
    return best
