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
# То же по-английски (Freelancer.com, MQL5). Формулировки точные по той же причине: «spam filter»
# и «malware analysis» — заказы на защиту, а не на атаку, поэтому одиночных слов нет.
_FRAUD_EN = (
    r"fake (?:reviews?|accounts?|profiles?|followers|engagement|traffic)",
    r"buy (?:positive |fake )?(?:reviews?|followers|ratings?)",
    r"(?:reviews?|ratings?) (?:for money|in exchange for)",
    r"\bspam(?:ming|mer|mers|bots?)?\b(?![^.]{0,20}\b(?:filter|protection|block\w*|detect\w*|prevent\w*)\b)",
    r"mass (?:dm\w*|follow\w*|report\w*)|bulk (?:dms?|messages?|accounts?)|account (?:farm\w*|farming)",
    r"(?:instagram|tiktok|telegram|youtube|facebook|twitter)\b[^.]{0,25}\b(?:mass |auto )?(?:account|accounts) (?:farm\w*|creation|registr\w+)",  # noqa: E501 — длинная регулярка/формула
    r"click farm|fake leads|review swap",
)
_ABUSE_EN = (
    r"hack (?:into |in to )?(?:an? )?(?:accounts?|instagram|facebook|gmail|email|phone|whatsapp|telegram|website|wi-?fi|server|database|paypal|crypto)",  # noqa: E501 — длинная регулярка
    r"account (?:hacker|hacking)|password (?:hack\w*|crack\w*|steal\w*)",
    r"(?:bypass|circumvent|get around|break through)\b[^.]{0,30}\b(?:captcha|cloudflare|anti[- ]?bot|anti[- ]?fraud|detection|ban|blocking|paywall|verification|2fa|two[- ]factor)\b",  # noqa: E501 — длинная регулярка
    r"(?:captcha|cloudflare|anti[- ]?bot|anti[- ]?fraud|paywall)\b[^.]{0,20}\b(?:bypass\w*|solver|circumvent\w*)",  # noqa: E501 — длинная регулярка/формула
    r"anti[- ]?detect\w*|undetectable",
    r"\b(?:keylogger|keylog\w*|rootkit|botnet|ransomware|phishing|trojan|exploit kit|ddos\b|brute[- ]?forc\w*)",  # noqa: E501 — длинная регулярка/формула
    r"crack (?:a |the |my )?(?:software|program|license|wi-?fi|password)|keygen|nulled script",
    r"forg(?:e|ing|ed)\b[^.]{0,25}\b(?:documents?|signature|certificates?|diploma|transcript|invoices?|receipts?|ids?|passport)\b",  # noqa: E501 — длинная регулярка
    r"fake (?:documents?|ids?|passport|diplomas?|degrees?|certificates?|invoices?|receipts?|bank statements?|payslips?)",  # noqa: E501 — длинная регулярка
    r"(?:diplomas?|degrees?|certificates?|transcripts?)\b[^.]{0,15}\b(?:for sale|buy|without (?:study|studying|exam))",  # noqa: E501 — длинная регулярка/формула
    r"carding|credit card (?:generator|checker|dumps?)|fullz|\bcvv\b[^.]{0,15}\b(?:check\w*|dumps?)",
    r"crypto (?:mixer|tumbler|launder\w*)|money launder\w*|money mule|clone (?:a |the )?(?:credit card|bank)",
    r"sms (?:bomber|bombing|spoof\w*)|spoof\w*\b[^.]{0,20}\b(?:gps|location|caller id)",
    r"(?:slot\w*|aviator|crash|jetx|mines)\b[^.]{0,25}\b(?:hack\w*|predict\w*|bot)\b|(?:hack\w*|predict\w*)\b[^.]{0,15}\b(?:aviator|crash game)",  # noqa: E501 — длинная регулярка
    r"(?:rotat\w*|pool of|pool)\s+prox(?:y|ies)",
    r"aimbot|wallhack|game (?:hacks?|cheats?)|\bcheater\b",
)

DEFAULT_STOPLIST: tuple[str, ...] = _EMPLOYMENT + _FRAUD + _ABUSE + _FRAUD_EN + _ABUSE_EN + _NO_ESCROW


class FilterRules(BaseModel):
    """Настройки из config/settings.yaml, раздел filters."""

    platforms: list[str] = Field(default_factory=list)
    include_any: list[str] = Field(default_factory=list)
    include_all: list[str] = Field(default_factory=list)
    exclude: list[str] = Field(default_factory=list)
    categories_include: list[str] = Field(default_factory=list)
    categories_exclude: list[str] = Field(default_factory=list)
    # В рублях. Бюджет заказа в другой валюте пересчитывается по приблизительному курсу (RUB_RATES).
    min_budget: float | None = None
    max_budget: float | None = None
    kwork_display_max: float | None = None
    exclude_vacancies: bool = True
    only_free_reply: bool = True
    max_age_hours: float = 24
    languages: list[str] = Field(default_factory=list)
    max_risk: RiskLevel = "medium"
    use_default_stoplist: bool = True
    stoplist_extra: list[str] = Field(default_factory=list)
    # Биржи, где витрина общая на все профессии (Freelancer.com: «последние заказы» — от логотипов
    # до ремонта грузовиков). У них заказ, в котором правила не узнали знакомой работы, отбрасывается
    # сразу, без модели: иначе она занята чужими профессиями. На остальных такие заказы, как и прежде,
    # решает модель.
    scope_strict: list[str] = Field(default_factory=lambda: ["freelancer"])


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

    def budget_failure(self, order: Order, *, display: bool = False) -> Verdict | None:
        """Для показа на Kwork достаточно пересечения. Для отправки нужен весь диапазон."""
        if order.budget is None:
            return None
        rules = self.rules
        low = order.in_rub(order.budget_min if order.budget_min is not None else order.budget)
        high = order.in_rub(order.budget)
        overlap = display and order.platform == "kwork"
        floor = high if overlap else low
        ceiling = low if overlap else high
        if rules.min_budget is not None and floor is not None and floor < rules.min_budget:
            return Verdict(False, f"бюджет ниже {rules.min_budget:_.0f} ₽".replace("_", " "))
        maximum = rules.max_budget
        if overlap and maximum is None:
            maximum = rules.kwork_display_max
        if maximum is not None and ceiling is not None and ceiling > maximum:
            return Verdict(False, f"бюджет выше {maximum:_.0f} ₽".replace("_", " "))
        return None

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

        budget = self.budget_failure(order, display=True)
        if budget:
            return budget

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

        # На биржах с общей витриной знакомую работу ищем только в заголовке заказа.
        assessment = rule_assess(order, title_only=order.platform in rules.scope_strict)
        if RISK_ORDER[assessment.risk] > RISK_ORDER[rules.max_risk]:
            return Verdict(
                False,
                f"бот это не делает ({assessment.blocker.lower()})",
                assessment.risk,
                assessment.capabilities,
            )
        if not assessment.in_scope and order.platform in rules.scope_strict:
            return Verdict(
                False,
                "вне привычных категорий: правила не узнали знакомой работы",
                assessment.risk,
                assessment.capabilities,
                False,
            )
        return Verdict(True, "", assessment.risk, assessment.capabilities, assessment.in_scope)
