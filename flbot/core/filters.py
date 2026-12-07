"""Жёсткие фильтры: отсекают лишнее до любого обращения к модели."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal

from pydantic import BaseModel, Field

from flbot.core.capabilities import RISK_ORDER, normalize, rule_assess
from flbot.models import Order

RiskLevel = Literal["low", "medium", "high"]

# Штат и офис — это не разовая работа.
_EMPLOYMENT = (
    r"ваканси",
    r"\bштат",
    r"в офисе?\b",
    r"офисн\w* (работ|формат)",
    r"полна(?:я|ю) занятость",
    r"частичн\w* занятость",
    r"полный (день|рабочий)",
    r"график \d/\d",
    r"в команду на постоянн",
    r"на постоянн\w* основ",
    r"ежедневн\w* (работ|формат)",
    r"зарплат",
    r"оформлени\w* (по трудов|гпх|иван|самозан)",
    r"работа в (команде|штате)",
)
# Накрутки, спам, фейк. Формулировки точные: «спам» встречается и в заказе на фильтр почты.
_FRAUD = (
    r"накрут",
    r"фейков\w* (отзыв|аккаунт|профил)",
    r"отзыв\w* за (деньги|оплату|вознаграждени)",
    r"спам(?:ить|ер|-?(?:рассылк|атак|ботн|аккаунт))",
    r"рассыл\w+ в (?:комментариях|личк|директ|лс)",
    r"массов\w* (рассыл|регистрац)",
    r"регистраци\w+ аккаунт",
)
# Взлом, обход защит, поддельные документы.
_ABUSE = (
    r"взлом\w*\s+(?:аккаунт|страниц|профиля|почт|чат\w*|канал\w*)",
    r"взломайте|взломать",
    r"обход (антифрод|защит|блокировк|детект)",
    r"(?:обойти|обход\w*|обмануть)[^.\n]{0,25}(?:капч|cloudflare|защит|блокировк)",
    r"(?:блокиру\w*|не пуска\w*)[^.\n]{0,40}(?:cloudflare|капч)",
    r"антидетект",
    r"поддел\w* (документ|справк|подпис|печат)",
    r"(диплом|справк)\w* (купить|без обучени)",
    # Ловля слотов записи и т. п.: бот дёргает сайт и меняет прокси, чтобы уйти от бана.
    # Настоящий заказ (2026-12-07): «Бот для ловли слотов VFS Франция».
    r"(?:ловл\w*|охот\w*|монитор\w*|ловим|ловит\w*)[^.\n]{0,30}\bслот",
    r"слот\w*\s+(?:лов\w*|монитор\w*|бот)",
    r"(?:ротаци\w*|смен\w*|пул\w*)\s+прокси",
    r"(?:смен\w*|ротаци\w*|множеств\w*)\s+(?:ip\b|айпи|прокси)",
    r"(?:множеств\w*|нескольк\w*)\s+(?:аккаунт\w*|профил\w*)",
    r"(?:после|при)\s+бан[ае]\b[^.\n]{0,30}(?:ip|прокси|нов)",
    r"vfs\s+(?:франц\w*|герман\w*|итал\w*|испан\w*|виз\w*|запис\w*|назначен\w*|appointment)",
    r"(?:запис\w*|брон\w*)[^.\n]{0,25}(?:виз\w*|консульств|посольств)[^.\n]{0,40}(?:слот|бот|авто)",
)
# Оплата без гаранта.
_NO_ESCROW = (
    r"без гаранта",
    r"без безопасн\w* сделки",
    r"сначала результат,? потом оплат",
)

DEFAULT_STOPLIST: tuple[str, ...] = _EMPLOYMENT + _FRAUD + _ABUSE + _NO_ESCROW


class FilterRules(BaseModel):
    """Настройки из config/settings.yaml, раздел filters."""

    platforms: list[str] = Field(default_factory=list)
    include_any: list[str] = Field(default_factory=list)
    include_all: list[str] = Field(default_factory=list)
    exclude: list[str] = Field(default_factory=list)
    categories_include: list[str] = Field(default_factory=list)
    categories_exclude: list[str] = Field(default_factory=list)
    min_budget: float | None = None
    max_budget: float | None = None
    exclude_vacancies: bool = True
    only_free_reply: bool = True
    max_age_hours: float = 24
    languages: list[str] = Field(default_factory=list)
    max_risk: RiskLevel = "medium"
    use_default_stoplist: bool = True
    stoplist_extra: list[str] = Field(default_factory=list)


@dataclass(frozen=True)
class Verdict:
    ok: bool
    reason: str = ""
    risk: RiskLevel = "medium"
    capabilities: tuple[str, ...] = ()
    in_scope: bool = True  # заказ совпал с категорией, которую бот умеет делать

    def __str__(self) -> str:
        return "проходит" if self.ok else f"отсев: {self.reason}"


def detect_scripts(text: str) -> set[str]:
    """Возвращает, какие алфавиты реально встречаются в тексте: ru, en."""
    letters = [ch.lower() for ch in text if ch.isalpha()]
    cyrillic = sum("а" <= ch <= "я" for ch in letters)
    latin = sum("a" <= ch <= "z" for ch in letters)
    scripts = set()
    if cyrillic >= 10:
        scripts.add("ru")
    if latin >= 10:
        scripts.add("en")
    return scripts


def _keyword_pattern(word: str) -> re.Pattern[str]:
    """Слово ловится целиком или как начало слова: «бот» находит «бота», но не «работа»."""
    return re.compile(rf"(?<!\w){re.escape(normalize(word))}")


def _html_to_text(html: str) -> str:
    text = re.sub(r"<br\s*/?>|</p>|</li>|</div>", "\n", html, flags=re.I)
    text = re.sub(r"<[^>]+>", "", text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


class FilterEngine:
    def __init__(self, rules: FilterRules) -> None:
        self.rules = rules
        patterns = (list(DEFAULT_STOPLIST) if rules.use_default_stoplist else []) + list(rules.stoplist_extra)
        try:
            self.stoplist = [(pattern, re.compile(pattern)) for pattern in patterns]
        except re.error as exc:
            raise ValueError(f"Неверная регулярка в стоп-листе: {exc}") from None
        self._any = [_keyword_pattern(word) for word in rules.include_any]
        self._all = [_keyword_pattern(word) for word in rules.include_all]
        self._exclude = [_keyword_pattern(word) for word in rules.exclude]

    def check(self, order: Order, now: datetime | None = None) -> Verdict:
        """Возвращает первое правило, которое заказ не прошёл, или оценку риска."""
        rules = self.rules
        if rules.platforms and order.platform not in rules.platforms:
            return Verdict(False, "платформа выключена")

        if order.published_at is not None and rules.max_age_hours > 0:
            now = now or datetime.now(UTC)
            published = order.published_at
            if published.tzinfo is None:
                published = published.replace(tzinfo=UTC)
            age = (now - published).total_seconds() / 3600
            if age > rules.max_age_hours:
                return Verdict(False, f"старше {rules.max_age_hours:g} ч")

        if rules.exclude_vacancies and order.is_vacancy:
            return Verdict(False, "вакансия, а не разовое задание")
        if rules.only_free_reply and order.free_to_reply is False:
            return Verdict(False, "отклик платный")

        if order.budget is not None:
            # Нижнюю границу сравниваем с тем, что заказчик хочет заплатить, верхнюю —
            # с его потолком.
            wanted = order.budget_min if order.budget_min is not None else order.budget
            allowed = order.budget_max if order.budget_max is not None else order.budget
            if rules.min_budget is not None and wanted < rules.min_budget:
                return Verdict(False, f"бюджет ниже {rules.min_budget:_.0f}".replace("_", " "))
            if rules.max_budget is not None and allowed > rules.max_budget:
                return Verdict(False, f"бюджет выше {rules.max_budget:_.0f}".replace("_", " "))

        category = normalize(order.category)
        if rules.categories_include and not any(normalize(c) in category for c in rules.categories_include):  # noqa: E501 — длинная регулярка/формула
            return Verdict(False, "категория не в списке")
        if any(normalize(c) in category for c in rules.categories_exclude):
            return Verdict(False, "категория исключена")

        if rules.languages:
            scripts = detect_scripts(order.text)
            if not scripts & set(rules.languages):
                return Verdict(False, "язык не подходит")

        text = normalize(order.text)
        for pattern in self._exclude:
            hit = pattern.search(text)
            if hit:
                return Verdict(False, f"стоп-слово «{hit.group(0)[:40]}»")
        if self._any and not any(pattern.search(text) for pattern in self._any):
            return Verdict(False, "нет ни одного нужного слова")
        for pattern in self._all:
            if not pattern.search(text):
                return Verdict(False, "нет обязательного слова")
        for _source, pattern in self.stoplist:
            hit = pattern.search(text)
            if hit:
                return Verdict(False, f"стоп-лист: «{hit.group(0)[:40]}»")

        assessment = rule_assess(order)
        if RISK_ORDER[assessment.risk] > RISK_ORDER[rules.max_risk]:
            return Verdict(
                False,
                f"бот это не делает ({assessment.blocker.lower()})",
                assessment.risk,
                assessment.capabilities,
            )
        return Verdict(True, "", assessment.risk, assessment.capabilities, assessment.in_scope)
