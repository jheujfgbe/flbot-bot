"""Анкета из свободного рассказа: человек пишет о себе как удобно — модель раскладывает по вопросам.

Главное правило то же, что в откликах: в анкете не может быть того, чего человек сам не сказал.
Модель иногда «достраивает» правдоподобные умения и работы, поэтому каждый пункт после неё
сверяется с рассказом: нет в рассказе — в анкету не попадает.
"""

from __future__ import annotations

import re

from flbot.core.persona import Persona
from flbot.engine.chain import Chain
from flbot.engine.proposal import extract_json

STORY_LIMIT = 6000  # знаков рассказа, которые читает модель
STORY_MIN = 40  # короче этого — не рассказ, а обрывок: бот просит написать подробнее
LIST_LIMIT = {"skills": 10, "tools": 12, "cases": 6}
ITEM_LIMIT = 160  # знаков на один пункт списка
FIELDS = ("name", "skills", "tools", "cases", "rates", "hours")

STORY_SYSTEM = """Ты помогаешь фрилансеру заполнить анкету, по которой потом пишутся отклики на заказы. \
Человек рассказал о себе своими словами. Разложи рассказ по пунктам анкеты и верни ТОЛЬКО JSON, \
без пояснений:
{"name": "<имя или псевдоним, как представляться заказчикам>",
 "skills": ["<что умеет: конкретно, 3–8 пунктов>"],
 "tools": ["<языки, фреймворки, сервисы, программы>"],
 "cases": ["<реальные работы, которые человек описал: что сделал и что получилось>"],
 "rates": "<сколько хочет получать, если сказал>",
 "hours": "<сколько часов в день есть на заказы, если сказал>"}

Правила:
— Только то, что человек сказал сам. Ни одного умения, инструмента или работы, которых нет в \
рассказе: не сказал — оставь поле пустым (пустая строка или пустой список).
— Формулируй словами рассказа, коротко и конкретно: не «сайт», а «сайты на Tilda». Не заменяй \
его слова своими: если написал «телеграм боты», пиши так же.
— В работы попадает только то, что человек описал как уже сделанное. Заказчиков, сроки и \
результаты выдумывать нельзя.
— Ставка и часы — только если человек их назвал."""

_WORD = re.compile(r"[A-Za-zА-Яа-яЁё]{3,}")
_DIGIT = re.compile(r"\d+")
# Слова, которые есть в любом рассказе о работе: они не доказывают, что человек сказал именно это.
_STOP = frozenset(
    (
        "для чего кого кому этому этими этого эта эти или ещё также очень когда зачем чтобы "
        "потом раньше уже просто могу умею умеем делаю делал сделали сделать работа работы "
        "работает может можно проект проекта проекты заказы заказов заказ клиент клиенты клиентов "
        "если есть была было были лет года год месяц день дней час часа часов неделю неделя время "
        "много несколько любой любые свой свои моя моё мне меня собой сама своё наше всего только "
        "пока сейчас вот при под над без про"
    ).split()
)


def _words(text: str) -> set[str]:
    return {word.lower() for word in _WORD.findall(text) if word.lower() not in _STOP}


class Told:
    """Сказанное человеком: слова рассказа и числа из него."""

    def __init__(self, story: str) -> None:
        self.raw = story.casefold()
        words = _words(story)
        self.words = words
        self.prefixes = {word[:4] for word in words}  # «боты» и «ботов» — одно и то же
        self.numbers = set(_DIGIT.findall(story))

    def has(self, word: str) -> bool:
        return word in self.words or (len(word) >= 4 and word[:4] in self.prefixes)

    def item(self, text: str) -> bool:
        """Сказан ли пункт: значащих слов, которых нет в рассказе, не больше половины, а числа
        совпадают точно — цену и сроки нельзя «переводить»."""
        words = _words(text)
        if not set(_DIGIT.findall(text)) <= self.numbers:
            return False
        if not words:
            if _DIGIT.search(text):
                return True  # остались числа и служебные слова («5 часов в день») — число совпало
            return text.casefold().strip() in self.raw  # короткое имя вроде «Ян» или «Al» — ищем как есть
        return sum(self.has(word) for word in words) * 2 >= len(words)


def _clean(value: object) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()


def _items(value: object) -> list[str]:
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list):
        return []
    return [_clean(item)[:ITEM_LIMIT] for item in value if _clean(item)]


def merge_story(story: str, data: dict, current: Persona) -> Persona:
    """Анкета после модели: берётся только сказанное, пустые поля остаются как были."""
    told = Told(story + "\n" + current.as_text())  # и то, что человек уже говорил раньше
    fields = {name: getattr(current, name) for name in FIELDS}
    for name in ("name", "rates", "hours"):
        value = _clean(data.get(name))
        if value and len(value) <= 60 and told.item(value):
            fields[name] = value
    for name in ("skills", "tools", "cases"):
        merged = [item for item in fields[name] if _clean(item)]
        known = {old.casefold() for old in merged}
        for item in _items(data.get(name)):
            if len(merged) >= LIST_LIMIT[name]:
                break
            if item.casefold() not in known and told.item(item):
                merged.append(item)
                known.add(item.casefold())
        fields[name] = merged
    return Persona.model_validate(fields)


async def persona_from_story(chain: Chain, story: str, current: Persona) -> Persona | None:
    """Анкета из рассказа; None — модель ответила не по формату. Перегрузка модели — EngineBusy."""
    answer = await chain.complete(STORY_SYSTEM, story.strip()[:STORY_LIMIT])
    try:
        data = extract_json(answer)
    except ValueError:  # модель ответила словами, а не JSON
        return None
    return merge_story(story, data, current) if isinstance(data, dict) else None


def story_missing(persona: Persona) -> list[str]:
    """О чём человек ещё не рассказал — что стоит добавить, чтобы отклики были убедительнее."""
    labels = [
        ("cases", "реальные работы (это главный аргумент в отклике)"),
        ("tools", "инструменты: языки, фреймворки, программы"),
        ("rates", "ставку"),
        ("hours", "сколько часов в день есть на заказы"),
    ]
    return [label for field, label in labels if not getattr(persona, field)]
