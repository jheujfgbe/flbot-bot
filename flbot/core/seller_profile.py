"""Персональный черновик профиля на бирже — только сведения от самого исполнителя."""

from __future__ import annotations

from dataclasses import dataclass

from flbot.core.persona import Persona

DETAILS_KV = "seller_profile_details"
DRAFT_KV = "seller_profile_draft"
FIELD_LIMIT = 350

QUESTIONS = (
    ("services", "Какие 1–3 конкретные услуги ты действительно оказываешь и хочешь продавать?"),
    ("languages", "На каких языках ты готов общаться с заказчиками?"),
    ("preferences", "Какие проекты, условия и режим работы тебе подходят?"),
)

LESSONS_URL = "https://kwork.ru/kwork_book"
FAQ_URL = "https://kwork.ru/faq"
SAFETY_INFO_URL = "https://blog.kwork.ru/updates/vesennie-obnovleniya-na-kwork"

SAFETY_TEXT = (
    "🎓 <b>Обучение и тест продавца Kwork</b>\n\n"
    "Открой официальные материалы, изучи уроки и пройди мини-тест самостоятельно. "
    "Бот может объяснять правила, но не отвечает за тебя, не отмечает чтение и не проходит тест. "
    "Результат проверяй в своём кабинете.\n\n"
    "Перед работой разберись с правилами безопасного общения и оплаты на бирже, "
    "не передавай посторонним пароли и коды, проверяй ссылки, файлы и условия заказа. "
    "Если площадка попросит подтвердить личность, статус или право работать, "
    "указывай только свои реальные данные. Не обещай услуг, которые не можешь оказать.\n\n"
    "Официальные уроки и справка — кнопками ниже."
)


def details_key(chat_id: int) -> str:
    return f"{DETAILS_KV}:{chat_id}"


def draft_key(chat_id: int) -> str:
    return f"{DRAFT_KV}:{chat_id}"


def clip(value: object, limit: int) -> str:
    """Одна строка с разумной длиной для полей и сообщений Telegram."""
    text = " ".join(str(value or "").split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def details(raw: object) -> dict[str, str]:
    saved = raw if isinstance(raw, dict) else {}
    return {field: clip(saved.get(field), FIELD_LIMIT) for field, _ in QUESTIONS}


@dataclass(frozen=True)
class ProfileDraft:
    headline: str
    about: str
    missing: tuple[str, ...]

    def as_record(self) -> dict[str, str]:
        return {"headline": self.headline, "about": self.about}


def make_draft(persona: Persona, preferences: object = None) -> ProfileDraft:
    """Не дополняем личный профиль умениями бота, чужими кейсами или выдуманным опытом."""
    if persona.with_base:
        raise ValueError("Для профиля нужна личная анкета, а не рабочая анкета с базой бота")
    prefs = details(preferences)
    name = clip(persona.name, 100)
    skills = clip("; ".join(persona.skills), 450)
    services = prefs["services"] or skills
    missing = tuple(
        label for absent, label in (
            (not name, "имя или псевдоним"), (not services, "реальные услуги и навыки")
        )
        if absent
    )
    if missing:
        return ProfileDraft("", "", missing)
    headline = clip(services, 80)
    parts = [f"Меня зовут {name}.", f"Услуги: {services}."]
    if skills and skills != services:
        parts.append(f"Навыки: {skills}.")
    if persona.tools:
        parts.append(f"Инструменты: {clip(', '.join(persona.tools), 350)}.")
    if persona.cases:
        parts.append(f"Примеры моих работ: {clip('; '.join(persona.cases), 550)}.")
    if persona.rates:
        parts.append(f"Желаемая ставка: {clip(persona.rates, 130)}.")
    if persona.hours:
        parts.append(f"Доступность: {clip(persona.hours, 130)}.")
    if prefs["languages"]:
        parts.append(f"Языки общения: {prefs['languages']}.")
    if prefs["preferences"]:
        parts.append(f"Предпочтения по проектам: {prefs['preferences']}.")
    return ProfileDraft(headline, "\n".join(parts), ())
