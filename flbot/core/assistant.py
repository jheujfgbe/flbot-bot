"""Личный ассистент: что делать сейчас, чтобы скорее взять заказ, и какие ниши стоят того.

Ассистент смотрит на цифры самого человека — анкета, входы, кворки, примеры, отклики и их
просмотры — и указывает на самое узкое место, с кнопкой, которая его закрывает. Нишу он
разбирает по двум половинкам: спрос считает код по заказам, которые бот сам прочитал на бирже
за неделю (сколько в день, бюджет, сколько на заказ претендентов), а «справится ли бот с
типичным заказом рубрики» оценивает модель по свежим названиям заказов. Где спрос есть,
конкурентов мало и бот справится — там ассистент и предлагает поставить кворки. На биржу
кворки всё равно уходят только после кнопки человека.
"""

from __future__ import annotations

import json
import re
import statistics
from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from flbot.engine.chain import Chain
from flbot.engine.proposal import extract_json
from flbot.market.drafts import CATEGORY_NAME
from flbot.platforms.kwork import CATEGORY_TITLES, KworkAdapter

DAYS = 7  # за сколько дней считать спрос: меньше — шумно, больше — биржа успевает поменяться
LOW_RIVALS = 5  # столько предложений на заказ и меньше — конкурентов мало
MIN_ORDERS = 6  # меньше заказов за срок — рубрика слишком редкая, чтобы о ней судить
GOOD_FIT = 60  # оценка модели, начиная с которой боту можно доверить заказы рубрики
# Общие ленты каталога: заказы в них те же, что в подрубриках, а кворк в общую ленту не ставят.
FEEDS = frozenset(CATEGORY_TITLES[number] for number in (5, 7, 11, 15, 17, 45, 83))
NICHE_EDGE = 1.5  # во столько раз рубрика должна быть лучше нынешней, чтобы звать туда кворки


@dataclass(frozen=True)
class Niche:
    """Рубрика каталога на глазах бота: спрос, бюджет и конкуренты за срок."""

    category: str
    total: int
    per_day: float
    budget: float | None  # медиана желаемого бюджета
    rivals: float | None  # медиана «Предложений» на заказ
    calm: float  # доля заказов, где претендентов не больше LOW_RIVALS

    @property
    def score(self) -> float:
        """Спрос против конкурентов, с поправкой на бюджет: больше — вероятнее возьмут."""
        rivals = self.rivals if self.rivals is not None else 50.0
        budget = min(1.0, (self.budget or 1000) / 3000)
        return self.per_day / (rivals + 5) * (1 + self.calm) * budget


@dataclass(frozen=True)
class Verdict:
    """Что модель думает о рубрике: справится ли бот с типичным заказом."""

    fit: int  # 0–100
    hours: int
    why: str
    idea: str


def _raw(value: object) -> dict:
    if isinstance(value, dict):
        return value
    try:
        data = json.loads(str(value or "{}"))
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def niche_table(orders: list[dict], days: int = DAYS, now: datetime | None = None) -> list[Niche]:
    """Рубрики по заказам, впервые увиденным за срок, — от лучшей к худшей.

    orders — что вернула Database.niche_orders. Общие ленты каталога не считаются: у них
    те же заказы, что в подрубриках, и завышенный спрос.
    """
    since = ((now or datetime.now(UTC)) - timedelta(days=days)).isoformat(timespec="seconds")
    groups: dict[str, list[dict]] = defaultdict(list)
    for order in orders:
        category = str(order.get("category") or "")
        if category in FEEDS or category.startswith("Kwork ·"):
            continue
        if str(order.get("fetched_at") or "") >= since:
            groups[category].append(order)
    niches = []
    for category, items in groups.items():
        budgets = [float(order["budget_min"]) for order in items if order.get("budget_min")]
        offers = []
        for order in items:
            value = _raw(order.get("raw")).get("offers")
            if isinstance(value, int):
                offers.append(value)
        niches.append(
            Niche(
                category=category,
                total=len(items),
                per_day=len(items) / days,
                budget=statistics.median(budgets) if budgets else None,
                rivals=statistics.median(offers) if offers else None,
                calm=sum(1 for value in offers if value <= LOW_RIVALS) / len(offers) if offers else 0.0,
            )
        )
    return sorted(niches, key=lambda niche: niche.score, reverse=True)


def ranked(niches: list[Niche], verdicts: dict[str, Verdict]) -> list[tuple[Niche, Verdict | None]]:
    """Достаточно частые рубрики по итоговому рангу: спрос × уверенность, что бот справится."""
    rows = []
    for niche in niches:
        verdict = verdicts.get(niche.category)
        if niche.total < MIN_ORDERS or (verdict is not None and verdict.fit < GOOD_FIT):
            continue
        rows.append((niche.score * (verdict.fit / 100 if verdict else 0.5), niche, verdict))
    return [(niche, verdict) for _score, niche, verdict in sorted(rows, key=lambda row: -row[0])]


def better_niche(
    rows: list[tuple[Niche, Verdict | None]], current: Niche | None
) -> tuple[Niche, Verdict] | None:
    """Рубрика, куда стоит позвать кворки: лучшая из тех, где бот справится, и заметно спокойнее
    нынешней. Нет такой — None: пора работать с тем, что стоит."""
    for niche, verdict in rows:
        if verdict is None or niche.category == CATEGORY_NAME:
            continue
        edge = NICHE_EDGE if current is not None and current.total >= MIN_ORDERS else 1.0
        if current is None or niche.score >= current.score * edge:
            return niche, verdict
        return None
    return None


RATE_SYSTEM = """Ты — личный ассистент на бирже Kwork. Исполнитель — не человек, а бот: он делает работу \
сам, за компьютером — пишет код и тексты, разбирает данные, собирает таблицы и документы, тестирует \
сайты. По анкете исполнителя и свежим заказам рубрик оцени, где бот возьмётся за типичный заказ и \
сделает его хорошо с первого раза. Не льсти: если рубрика требует того, чего бот не умеет (звонки, \
съёмка, сложный дизайн, личный опыт), ставь низкую оценку.

Верни ТОЛЬКО JSON:
{"rubrics": [{"category": "<название рубрики точно как дано>",
 "fit": <целое 0–100: насколько бот справится с типичным заказом рубрики>,
 "hours": <целое: сколько часов займёт типичный заказ>,
 "why": "<одно предложение до 120 знаков: почему такая оценка>",
 "idea": "<одна конкретная услуга-кворк для этой рубрики, до 80 знаков>"}]}
По каждой рубрике — ровно одна запись."""

RATE_USER = """АНКЕТА ИСПОЛИТЕЛЯ
{persona}

РУБРИКИ СО СВЕЖИМИ ЗАКАЗАМИ
{rubrics}"""


def _clip(value: object, limit: int) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()[:limit]


def _int(value: object, low: int, high: int) -> int:
    try:
        number = int(float(value))
    except (TypeError, ValueError):
        return low
    return max(low, min(high, number))


def parse_verdicts(raw: str, categories: list[str]) -> dict[str, Verdict]:
    """Оценки модели по рубрикам: только те, что были в задании; пропущенная рубрика — не оценена."""
    try:
        data = extract_json(raw)
    except ValueError:
        return {}
    verdicts: dict[str, Verdict] = {}
    offered = data.get("rubrics") if isinstance(data, dict) else None
    for item in offered if isinstance(offered, list) else []:
        if not isinstance(item, dict) or _clip(item.get("category"), 80) not in categories:
            continue
        category = _clip(item.get("category"), 80)
        if category not in verdicts:
            verdicts[category] = Verdict(
                fit=_int(item.get("fit"), 0, 100),
                hours=_int(item.get("hours"), 1, 80),
                why=_clip(item.get("why"), 160),
                idea=_clip(item.get("idea"), 100),
            )
    return verdicts


async def rate_niches(
    chain: Chain, persona: str, rows: list[tuple[Niche, list[str]]]
) -> dict[str, Verdict]:
    """Оценка «справится ли бот» по каждой рубрике со свежими заказами. Модель не ответила по формату —
    пусто: ассистент покажет один спрос. Перегрузка — EngineBusy, остальные сбои — EngineError."""
    if not rows:
        return {}
    rubrics = "\n".join(
        f"— {niche.category}: заказов в день {niche.per_day:.1f}, бюджет около {_round(niche.budget)} ₽, "
        f"претендентов на заказ около {_round(niche.rivals)}.\n"
        + "\n".join(f"   · {title[:90]}" for title in titles[:8])
        for niche, titles in rows
    )
    raw = await chain.complete(RATE_SYSTEM, RATE_USER.format(persona=persona, rubrics=rubrics))
    return parse_verdicts(raw, [niche.category for niche, _titles in rows])


def _round(value: float | None) -> str:
    return f"{value:.0f}" if value is not None else "—"


@dataclass
class Facts:
    """Что у человека уже стоит на пути к заказу — по ним ассистент находит узкое место."""

    persona: bool = False
    kwork_login: bool = False
    kworks_on_exchange: int = 0
    kworks_waiting: int = 0
    samples_waiting: int = 0
    samples_saved: int = 0
    shown_week: int = 0  # заказов в ленте за неделю — спрос, который человек мог застать
    sent_total: int = 0  # откликов отправлено
    viewed: int = 0  # из них заказчики просмотрели
    orders: int = 0  # из них оформлено заказов
    auto: bool = False
    automation: bool = True  # можно ли этому человеку включать автоматику: владельцу платного бота — нет
    niche: tuple[Niche, Verdict] | None = None  # рубрика спокойнее нынешней, где бот справится
    current: Niche | None = None  # нынешняя рубрика кворков — с ней сравниваем
    rubrics: frozenset = frozenset()  # рубрики, где у человека уже есть кворки: туда звать незачем


@dataclass(frozen=True)
class Step:
    """Совет ассистента: что делать и какой кнопкой; callback — кнопка бота, которая это закрывает."""

    title: str
    text: str
    button: str
    callback: str


def _plural(count: int, one: str, few: str, many: str) -> str:
    few_ok = count % 10 in {2, 3, 4} and count % 100 not in {12, 13, 14}
    return f"{count} {one if count == 1 else few if few_ok else many}"


def facts_text(facts: Facts, *, asking: bool = False) -> str:
    """Цифры человека словами — для экрана ассистента и для вопроса модели (asking: добавляется,
    чего модели предлагать нельзя)."""
    automation = "доступна" if facts.automation else "недоступна в этой копии бота"
    if asking and not facts.automation:
        automation += " — она только у подписчиков, не предлагай её включить"
    return "\n".join(
        (
            f"Анкета заполнена: {'да' if facts.persona else 'нет'}",
            f"Вход на Kwork: {'есть' if facts.kwork_login else 'нет'}",
            f"Кворков на бирже: {facts.kworks_on_exchange}",
            f"Кворков придумано и ждут решения: {facts.kworks_waiting}",
            f"Примеров работ сохранено: {facts.samples_saved}, ждут решения: {facts.samples_waiting}",
            f"Откликов отправлено всего: {facts.sent_total}",
            f"Из них просмотрено заказчиками: {facts.viewed}",
            f"Из них оформлено заказов: {facts.orders}",
            f"Заказов прошло в ленте за неделю: {facts.shown_week}",
            f"Режим: {'автоматический' if facts.auto else 'ручной'}",
            f"Автоматика бота: {automation}",
        )
    )


def next_step(facts: Facts) -> Step:
    """Что делать сейчас: первое незакрытое место пути «анкета → вход → кворки → примеры →
    отклики → заказы». Порядок и есть логика: бессмысленно звать в новую рубрику человека,
    у которого кворки ещё не поставлены."""
    if not facts.persona:
        return Step(
            "Заполни анкету",
            "По анкете пишутся отклики и придумываются кворки — без неё работать не с чего.",
            "📝 Анкета",
            "pers:ask",
        )
    if not facts.kwork_login:
        return Step(
            "Войди на Kwork",
            "Без входа бот не откликается от твоего имени и не ставит кворки.",
            "🌐 Войти на Kwork",
            f"ses:login:{KworkAdapter.id}",
        )
    if facts.kworks_waiting:
        return Step(
            "Поставь кворки на биржу",
            f"Придумано: {_plural(facts.kworks_waiting, 'кворк', 'кворка', 'кворков')}. Пока они ждут "
            "решения, на бирже их нет — заказчики их не видят.",
            "🛒 Кворки",
            "ast:market",
        )
    if not facts.kworks_on_exchange:
        return Step(
            "Сделай первые кворки",
            "На бирже нет ни одной услуги — заказчику нечего заказать. Бот придумает пять по твоей "
            "анкете, первые — недорогие и быстрые.",
            "✨ Сразу 5 кворков",
            "kw:batch",
        )
    if facts.samples_waiting:
        return Step(
            "Сохрани примеры работ",
            f"Нарисовано: {_plural(facts.samples_waiting, 'пример', 'примера', 'примеров')}. На бирже их "
            "ещё нет, а заказчик смотрит примеры раньше, чем пишет.",
            "🛒 Кворки",
            "ast:market",
        )
    if not facts.samples_saved:
        return Step(
            "Добавь примеры работ",
            "Портфолио пустое: без примеров заказчик выбирает того, у кого они есть. Бот нарисует пять "
            "по твоей анкете.",
            "🖼 Сразу 5 примеров",
            "pf:batch",
        )
    if not facts.sent_total:
        by_hand = " или доверь это авто-режиму" if facts.automation else ""
        return Step(
            "Отправь первый отклик",
            "Кворки и примеры стоят, откликов ещё не было. Заказы приходят на отклики: открой заказы и "
            f"отправь готовое письмо{by_hand}.",
            "📚 Заказы",
            "home:orders",
        )
    if facts.automation and facts.shown_week >= 5 and facts.sent_total < 3 and not facts.auto:
        return Step(
            "Включи авто-режим",
            f"За неделю в ленте было заказов: {facts.shown_week}, а откликов почти не отправляли. "
            "Заказы уходят, пока ты не нажимаешь. Авто-режим отправляет сам то, что бот написал "
            "и проверил.",
            "🤖 Авто-режим",
            "mode:auto",
        )
    if facts.niche is not None:
        niche, verdict = facts.niche
        text = (
            f"В рубрике сейчас легче взять заказ, чем там, где стоят твои кворки: заказов в день "
            f"{niche.per_day:.1f}, претендентов на заказ около {_round(niche.rivals)}, бюджет около "
            f"{_round(niche.budget)} ₽. Бот справится: {verdict.why}".rstrip(" .")
        )
        if facts.sent_total >= 5 and not facts.orders:
            text += (
                f" Откликов {facts.sent_total}, просмотрено {facts.viewed}, а заказов пока нет — "
                "здесь за заказ борется меньше исполнителей."
            )
        if verdict.idea and verdict.idea not in {"—", "-"}:
            text += f" Например: «{verdict.idea}»."
        return Step(
            f"Кворки в рубрику «{niche.category[:32]}»",
            text,
            "✨ 5 кворков в этой рубрике",
            "ast:niche",  # номер рубрики бот припишет сам: название в кнопку не влезает
        )
    if facts.sent_total >= 5 and facts.viewed < facts.sent_total * 0.35:
        return Step(
            "Отклики открывают редко",
            f"Отправлено {facts.sent_total}, просмотрено {facts.viewed}. Заказчик решает по профилю, "
            "читать ли письмо: проверь в кабинете Kwork фото, описание и цены первых кворков — без "
            "отзывов берут недорогое и быстрое.",
            "🛒 Кворки",
            "ast:market",
        )
    if facts.sent_total >= 5 and not facts.orders:
        return Step(
            "Тебя читают, но не берут",
            f"Отправлено {facts.sent_total}, просмотрено {facts.viewed}, заказов пока нет. Без "
            "отзывов заказывают небольшую работу: держи первые кворки недорогими (до 1 500 ₽) и "
            "за день-два.",
            "🛒 Кворки",
            "ast:market",
        )
    return Step(
        "Всё расставлено — дело за откликами",
        f"Откликов всего {facts.sent_total}, просмотрено {facts.viewed}, заказов {facts.orders}. Если "
        "письма открывают, а не отвечают — первым делом смотри на цену первых кворков.",
        "📚 Заказы",
        "home:orders",
    )


def niche_line(niche: Niche, verdict: Verdict | None) -> str:
    """Строка рубрики для экрана ниш — числа без прикрас."""
    line = (
        f"{niche.category}: заказов в день {niche.per_day:.1f} · бюджет около {_round(niche.budget)} ₽ · "
        f"претендентов на заказ около {_round(niche.rivals)}"
    )
    if verdict is not None:
        line += f" · бот справится на {verdict.fit}/100"
        if verdict.why:
            line += f" — {verdict.why}"
    return line


ASK_SYSTEM = """Ты — личный ассистент фрилансера, который берёт заказы на бирже Kwork с помощью бота: бот \
пишет отклики и делает работу сам, человек решает и нажимает кнопки. Отвечай на вопрос по его настоящим \
цифрам — они даны ниже. Простым языком, по-русски, на «ты», коротко — до 700 знаков, без разметки и эмодзи. \
Главный совет уже посчитан по этим цифрам и дан ниже. Если вопрос о том, что делать, — ответом будет он: \
объясни своими словами, почему именно это, и как сделать это кнопками бота, а не на сайте биржи. Другого \
совета не предлагай. Если вопрос о другом — ответь по цифрам; чего в них нет, того не выдумывай и честно \
скажи, что этого не знаешь. Не обещай результата. Кнопки по имени не называй: нужную бот покажет сам."""

ASK_USER = """ЦИФРЫ
{facts}

ГЛАВНЫЙ СОВЕТ
{advice}

ВОПРОС
{question}"""
# «нажми кнопку „Запустить бота“» — модель звала к кнопкам, которых в боте нет (видно на живой пробе).
_NAMED_BUTTON = re.compile(r"кнопк\w*[^.!?«»]{0,30}«[^»]+»|«[^»]{1,40}»[^.!?]{0,20}кнопк", re.I)


def plain_answer(raw: str) -> str:
    """Ответ модели — обычным текстом: без разметки, списков и фраз про кнопки, которых модель могла
    выдумать. Опустел — вернуть совет, что уже посчитан."""
    text = raw.replace("**", "").replace("__", "")
    text = re.sub(r"(?m)^\s{0,3}#{1,6}\s+", "", text)
    text = re.sub(r"(?m)^\s*[-*+]\s+", "", text)
    text = re.sub(r"[ \t]{2,}", " ", text).strip()
    kept = [part for part in re.split(r"(?<=[.!?])\s+", text) if not _NAMED_BUTTON.search(part)]
    return re.sub(r"\s{2,}", " ", " ".join(kept)).strip()


async def answer_question(chain: Chain, facts: str, question: str, advice: str = "") -> str:
    """Ответ ассистента на вопрос человека: по его цифрам, коротко, вокруг совета, что уже посчитан
    кодом (advice — «заголовок. пояснение»). Перегрузка — EngineBusy, остальные сбои — EngineError."""
    raw = await chain.complete(
        ASK_SYSTEM, ASK_USER.format(facts=facts, advice=advice or "не посчитан", question=question)
    )
    return (plain_answer(raw) or advice)[:1200]
