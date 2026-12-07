"""Персона исполнителя — на каждого пользователя своя: по ней пишутся его отклики."""

from __future__ import annotations

import re

from pydantic import BaseModel, Field, field_validator

from flbot.db import Database

LEGACY_KEY = "persona"  # анкета из первой версии — общая; переезжает к владельцу


def persona_key(chat_id: int) -> str:
    return f"persona:{chat_id}"


# Вопросы анкеты. Всего, чего в ответах нет, запрещено упоминать в откликах.
QUESTIONS = (
    ("name", "Как тебя звать в откликах (имя или псевдоним)?"),
    (
        "skills",
        "Что умеешь? Перечисли через запятую или с новой строки.\n"
        "Чем конкретнее, тем убедительнее отклики: не «сайт», а «сайты на Tilda, лендинги по макету».",
    ),
    ("tools", "Какими инструментами владеешь (языки, фреймворки, софт)?"),
    (
        "cases",
        "1–3 реальные работы, на которые можно честно сослаться: что сделали и что получилось.\n"
        "Это главный аргумент в отклике. «.» — пропустить.",
    ),
    ("rates", "Желаемая ставка (в час или за проект)?"),
    ("hours", "Сколько часов в день готов уделять заказам?"),
)

# Ответ, который означает «пропускаю»: точка, прочерк, «нет».
SKIPPED = {"", ".", "-", "—", "–", "..", "...", "нет", "не", "неа", "skip", "no"}


def _split_items(value) -> list[str]:
    """Список умений приходит из чата одной строкой — режем по строкам и точке с запятой."""
    if isinstance(value, list):
        items = [str(item) for item in value]
    else:
        items = re.split(r"[\n;]+", str(value))
    items = [item.strip(" \t-•") for item in items]
    items = [item for item in items if item and item.lower() not in SKIPPED]
    # Одна короткая строка с запятыми — это тоже список.
    if len(items) == 1 and items[0].count(",") >= 1 and len(items[0]) < 120:
        items = [part.strip() for part in items[0].split(",") if part.strip()]
    return items


class Persona(BaseModel):
    """Ответы анкеты. Без имени и умений черновики не пишутся."""

    name: str = ""
    skills: list[str] = Field(default_factory=list)
    tools: list[str] = Field(default_factory=list)
    cases: list[str] = Field(default_factory=list)
    rates: str = ""
    hours: str = ""
    reply_style: str = ""

    @field_validator("skills", "tools", "cases", mode="before")
    @classmethod
    def _coerce_list(cls, value) -> list[str]:
        return _split_items(value)

    @field_validator("name", "rates", "hours", "reply_style", mode="before")
    @classmethod
    def _skip_placeholder(cls, value) -> str:
        text = str(value or "").strip()
        return "" if text.lower() in SKIPPED else text

    @property
    def filled(self) -> bool:
        return bool(self.name and self.skills)

    @property
    def short(self) -> str:
        if not self.filled:
            return "пустая"
        return " · ".join([self.name, ", ".join(self.skills)])

    def answer(self, field: str, text: str) -> None:
        """Записывает ответ анкеты с проверкой типов. Точка — оставить как было."""
        if field not in self.model_fields or text.strip().lower() in SKIPPED:
            return
        updated = self.model_dump()
        updated[field] = text.strip()
        fresh = Persona.model_validate(updated)
        for name in self.model_fields:
            setattr(self, name, getattr(fresh, name))

    def current(self, field: str) -> str:
        value = getattr(self, field)
        if isinstance(value, list):
            return ", ".join(value)
        return value

    def as_text(self) -> str:
        if not self.filled:
            return "(анкета не заполнена)"
        parts = [f"Имя: {self.name}"]
        if self.skills:
            parts.append("Умею: " + "; ".join(self.skills))
        if self.tools:
            parts.append("Инструменты: " + ", ".join(self.tools))
        if self.cases:
            parts.append("Реальные работы: " + "; ".join(self.cases))
        if self.rates:
            parts.append(f"Ставка: {self.rates}")
        if self.hours:
            parts.append(f"Часов в день на заказы: {self.hours}")
        # Образец стиля (reply_style) в анкете остался от прежней анкеты, модели он не показывается:
        # вместо своих сообщений заказчикам туда попадали посты не по теме — и сбивали тон откликов.
        return "\n".join(parts)


async def load_persona(db: Database, chat_id: int) -> Persona:
    return Persona.model_validate(await db.kv_get(persona_key(chat_id), {}))


async def save_persona(db: Database, chat_id: int, persona: Persona) -> None:
    await db.kv_set(persona_key(chat_id), persona.model_dump(mode="json"))


async def adopt_legacy_persona(db: Database, owner_id: int) -> None:
    """Первая версия хранила одну анкету на всех — отдаём её владельцу."""
    legacy = await db.kv_get(LEGACY_KEY)
    if legacy and await db.kv_get(persona_key(owner_id)) is None:
        await db.kv_set(persona_key(owner_id), legacy)
    if legacy is not None:
        await db.kv_delete(LEGACY_KEY)
