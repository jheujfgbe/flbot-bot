"""Конвейер: биржи → дедупликация → фильтры → оценка модели → карточка для Telegram."""

from __future__ import annotations

import html
import json
from dataclasses import dataclass
from datetime import UTC, datetime

from flbot.core.filters import FilterEngine, Verdict
from flbot.core.persona import Persona
from flbot.db import Database, order_from_row
from flbot.engine.base import EngineBusy, EngineError, humanize
from flbot.engine.chain import Chain
from flbot.engine.proposal import Assessment, assess_and_propose
from flbot.models import Order

PLATFORM_TITLES = {
    "flru": "FL.ru",
    "kwork": "Kwork",
    "mql5": "MQL5",
    "freelancer": "Freelancer.com",
    "workzilla": "Workzilla",
    "zelenka": "Zelenka.work",
}
DRAFT_PREVIEW = 1500  # знаков черновика в карточке: длиннее Telegram не примет
DESCRIPTION_PREVIEW = 1200  # знаков текста заказа в полной карточке
OVERLOAD_NOTE = "модель перегружена — отклик напишет кнопка «✍️» чуть позже"
LATE_OFFERS = 30  # столько откликов у заказа — прибыть поздно: помечаем, чтобы не тратить время
OVERDUE = "⏰ уже поздно"


@dataclass
class Processed:
    order: Order
    verdict: Verdict
    assessment: Assessment | None = None
    note: str | None = None  # почему карточка пришла без черновика
    declined: str | None = None  # почему заказ не берём
    busy: bool = False  # модель была перегружена: заказ вернётся в следующем круге

    @property
    def has_draft(self) -> bool:
        return self.assessment is not None and bool(self.assessment.proposal)

    def to_dict(self) -> dict:
        """Решение по заказу без самого заказа — так оно хранится в базе."""
        return {
            "assessment": self.assessment.to_dict() if self.assessment else None,
            "note": self.note,
            "declined": self.declined,
            "in_scope": self.verdict.in_scope,
            "rule_risk": self.verdict.risk,
        }

    @classmethod
    def from_row(cls, row: dict, order: Order | None = None) -> Processed:
        """Восстанавливает решение по строке базы: для показа другому пользователю.

        order — уже собранный из этой же строки заказ, если он есть под рукой.
        """
        data = json.loads(row["decision"] or "{}")
        verdict = Verdict(True, "", data.get("rule_risk") or "medium", (), data.get("in_scope", True))
        return cls(
            order=order or order_from_row(row),
            verdict=verdict,
            assessment=Assessment.from_dict(data["assessment"]) if data.get("assessment") else None,
            note=data.get("note"),
            declined=data.get("declined"),
        )


def platform_title(order: Order) -> str:
    if order.platform == "tg":
        return f"Telegram {order.client_name}"
    return PLATFORM_TITLES.get(order.platform, order.platform)


def _left_text(order: Order) -> str:
    """Сколько заказ ещё висит; у Kwork и Freelancer это пишут прямо в карточке."""
    minutes_left = order.raw.get("minutes_left")
    if minutes_left is not None:
        return f"ещё ~{max(1, round(minutes_left / 60))} ч"
    days_left = order.raw.get("days_left")
    if days_left is not None:
        return f"ещё {days_left} дн."
    moment = order.published_at
    return f"{moment.astimezone():%d.%m %H:%M}" if moment else ""


GONE_NOTE = (
    "⛔ Заказ пропал из выдачи биржи — закрыт или исполнителя нашли. Новый отклик уже поздно; "
    "если заказчик выбрал тебя — «🛠 Выполнить ТЗ» работает."
)


def order_card(
    processed: Processed, markup: bool = False, gone: bool = False, tz_note: str = ""
) -> str:
    """Карточка заказа. markup=True — HTML для Telegram, иначе чистый текст.

    gone — биржа больше не показывает заказ: говорим об этом сразу, а ТЗ оставляем —
    по нему ещё могут работать.
    tz_note — строка о том, что ТЗ здесь поправлено самим человеком (у каждого своя правка).
    """
    order, assessment = processed.order, processed.assessment
    esc = html.escape if markup else (lambda text: text)
    title = esc(order.title)
    if markup:
        title = f"<b>{title}</b>"

    head = [f"🌐 {platform_title(order)}", f"💰 {order.budget_with_rub}"]
    offers = order.raw.get("offers")
    if offers is not None:
        head.append(f"👥 откл. {offers}")
        if offers >= LATE_OFFERS:
            head.append(OVERDUE)
    when = _left_text(order)
    if when:
        head.append(f"⏳ {when}")
    lines = [title, " · ".join(head)]
    if order.category:
        lines.append(f"🏷 {esc(order.category)}")
    if not markup and order.url:
        lines.append(order.url)
    if gone:
        lines.append(esc(GONE_NOTE))
    if order.description:
        # Текст заказа: по нему решают, браться ли. Длинное обрезаем — карточка должна влезть.
        text = esc(order.description[:DESCRIPTION_PREVIEW])
        lines.append(
            f"\n📄 <b>ТЗ</b>\n<blockquote expandable>{text}</blockquote>" if markup else f"\nТЗ:\n{text}"
        )  # noqa: E501
    if order.files:
        # Файлы, приложенные к заказу на самой бирже: имена видны всем, сами файлы отдаёт вход на биржу.
        names = ", ".join(str(item.get("name") or "файл")[:40] for item in order.files[:8])
        lines.append(
            f"\n📎 <b>Файлы заказчика с заказа</b> ({len(order.files)}): {esc(names)}"
            + ("…" if len(order.files) > 8 else "")
        )
    if tz_note:
        lines.append(f"\n{esc(tz_note)}")

    if gone:
        return "\n".join(lines)
    if not processed.verdict.ok:
        return "\n".join([*lines, f"\n⛔ {esc(processed.verdict.reason)}"])
    if processed.declined:
        return "\n".join([*lines, f"\n✗ Модель не берёт: {esc(processed.declined)}"])

    if assessment is not None:
        lines.append(
            f"⭐ {assessment.fit}/10 · {_effort(assessment)} · 📋 ТЗ {assessment.clarity}/10"
        )  # noqa: E501
    if processed.has_draft:
        draft = esc(assessment.proposal[:DRAFT_PREVIEW])
        if markup:
            lines.append(f"\n📝 <b>Черновик отклика</b>\n<blockquote>{draft}</blockquote>")
        else:
            lines.append(f"\nЧерновик отклика:\n—\n{draft}\n—")
        if assessment.problems:
            lines.append("⚠ Проверь перед отправкой: " + esc("; ".join(assessment.problems)))
    elif processed.note:
        lines.append(f"\nℹ️ Без черновика: {esc(processed.note)}")
    return "\n".join(lines)


def _hours(hours: float | None) -> str:
    return "—" if hours is None else f"{hours:g}"


def _effort(assessment) -> str:
    """Сколько работы в заказе; быстрый — работы на пару часов — отмечен: с таких берут первые заказы."""
    if assessment.quick:
        return f"⚡ ~{_hours(assessment.hours)} ч — быстрый заказ"
    return f"🕐 ~{_hours(assessment.hours)} ч"


def digest_line(processed: Processed, number: int, markup: bool = False) -> str:
    """Одна строка дайджеста: заказ целиком не влезет в общее сообщение."""
    order, assessment = processed.order, processed.assessment
    esc = html.escape if markup else (lambda text: text)
    head = [f"💰 {order.budget_with_rub}", f"🌐 {platform_title(order)}"]
    offers = order.raw.get("offers")
    if offers is not None:
        head.append(f"👥 {offers}")
        if offers >= LATE_OFFERS:
            head.append(OVERDUE)  # конкурентов уже полно: шанс низкий
    minutes_left = order.raw.get("minutes_left")
    if minutes_left is not None:
        head.append(f"⏳ ~{max(1, round(minutes_left / 60))} ч")
    if order.files:
        head.append(f"📎 {len(order.files)}")  # задание — ещё и в файлах
    days_left = order.raw.get("days_left")
    if days_left is not None:
        head.append(f"⏳ {days_left} дн.")
    line = f"{number}. <b>{esc(order.title[:80])}</b>\n   {' · '.join(head)}"
    if assessment is not None:
        line += (
            f"\n   ⭐ {assessment.fit}/10 · 📋 ТЗ {assessment.clarity}/10 · {_effort(assessment)}"
        )  # noqa: E501
    return line


def split_pages(items: list[Processed], page_size: int = 8) -> list[list[Processed]]:
    """Заказы по страницам дайджеста: столько, чтобы текст и кнопки влезли в сообщение."""
    pages: list[list[Processed]] = []
    for start in range(0, len(items), page_size):
        pages.append(items[start : start + page_size])
    return pages


def digest_page(
    items: list[Processed], page: int, pages: int, start: int = 1, title: str = "", note: str = ""
) -> str:
    """Текст одной страницы: заголовок со счётчиком и строки заказов.

    title — свой заголовок вместо «📡 Заказы — время» (у «📚 Заказы» — «открыты сейчас»);
    note — строка под заголовком, например про паузу уведомлений.
    """
    now = datetime.now().astimezone()
    header = (
        f"{title or f'📡 <b>Заказы — {now:%d.%m %H:%M}</b>'} · стр. {page + 1}/{pages}\n"
        + (f"{note}\n" if note else "")
        + "👇 «✍️ N» — отклик на заказ N · «🔗» — открыть на бирже\n\n"
    )
    body = "\n\n".join(digest_line(item, start + offset, markup=True) for offset, item in enumerate(items))
    return header + body


def priority(order: Order) -> tuple[int, int, float]:
    """Порядок внутри одной биржи: где меньше конкурентов, тем раньше — Kwork, MQL5 и Freelancer.com
    пишут число откликов прямо в карточке; у кого счётчика нет, те идут свежими вперёд.

    Биржи между собой равны: раньше Kwork стоял первым всегда, и при лимите черновиков за круг
    остальные ждали. Теперь их чередует fair_order.
    """
    offers = order.raw.get("offers")
    moment = order.published_at or order.fetched_at
    stamp = moment.timestamp() if moment else 0.0
    return (0, offers, -stamp) if offers is not None else (1, 0, -stamp)


def fair_order(orders: list[Order], limit: int, first: tuple[str, ...] = ()) -> list[Order]:
    """Очередь на круг: по одному заказу от каждой биржи по очереди. Какая бы ни была плодовитая,
    ни одна не занимает лимит черновиков целиком. Внутри биржи — priority; чья очередь в раунде
    первой — у кого заказ свежее. limit — сколько заказов взять всего.

    first — биржи, чьи заказы встают впереди очереди, все сразу: лимита черновиков за круг
    хватает той бирже, с которой человек может отправить отклик. 14.12.2026 на круг приходилось
    по одному заказу от каждой из шести бирж, и у Kwork тринадцать прошедших отбор заказов
    получили семь писем — остальные ждали позади Freelancer.com, откуда владелец отправить
    отклик не может. Когда first пуст, биржи по-прежнему равны."""
    lanes: dict[str, list[Order]] = {}
    for order in sorted(orders, key=priority):
        lanes.setdefault(order.platform, []).append(order)
    queues = sorted(lanes.values(), key=lambda lane: priority(lane[0])[2])  # у priority третье — минус время
    ahead = [queue for queue in queues if queue[0].platform in first]
    rest = [queue for queue in queues if queue[0].platform not in first]
    result: list[Order] = []
    for queue in ahead:
        while queue and len(result) < limit:
            result.append(queue.pop(0))
    while len(result) < limit and any(rest):
        for queue in rest:
            if queue and len(result) < limit:
                result.append(queue.pop(0))
    return result


def rank(item: Processed) -> tuple:
    """Порядок в списке уже оценённых заказов: первыми — быстрые, работы на пару часов; за ними
    где меньше конкурентов и что свежее. Новичку без отзывов заказчики достаются на том,
    что нужно сегодня, поэтому такие заказы не должны прятаться в конце списка."""
    quick = item.assessment is not None and item.assessment.quick
    return (not quick, *priority(item.order))


class Pipeline:
    def __init__(self, db: Database, filters: FilterEngine, chain: Chain) -> None:
        self.db = db
        self.filters = filters
        self.chain = chain
        self.seen_ok: dict[str, datetime] = {}  # биржа → когда её в последний раз удалось прочитать

    def gone(self, order: Order) -> bool:
        """Заказ пропал из выдачи биржи: закрыт или исполнителя нашли — откликываться поздно."""
        return order.gone(self.seen_ok.get(order.platform))

    def outdated(self, order: Order) -> bool:
        """Заказ старше суток с даты публикации — тот же предел, что действует при отборе.

        Лента FL.ru держит заказ и после того, как он закрылся, поэтому для бирж с датой
        публикации свежесть считают по дате, а не только по присутствию в ленте.
        """
        hours = self.filters.rules.max_age_hours
        if not order.published_at or not hours:
            return False
        published = order.published_at
        published = published if published.tzinfo else published.replace(tzinfo=UTC)
        return (datetime.now(UTC) - published).total_seconds() > hours * 3600

    async def pending(
        self, registry, limit: int = 60, quick: bool = False, first: tuple[str, ...] = ()
    ) -> list[Order]:
        """Свежие заказы с бирж плюс те, что не успели обработать в прошлый круг.

        Биржи идут наравне: по одному заказу от каждой по очереди, внутри биржи — где меньше
        конкурентов; first — биржи, которые встают вперёд этой очереди (fair_order).
        quick=True — быстрый обход: только самое новое с бирж, которые это умеют.
        """
        orders = await registry.fetch_orders(quick=quick)
        if not quick and any(o.platform == "kwork" for o in orders):
            await self._restore_overlaps(orders)
        await self.db.add_orders(orders)
        # Прочитана только та биржа, что обновила время: у прочих «давно не видели» ничего не значит.
        now = datetime.now(UTC)
        self.seen_ok = {platform: now for platform in getattr(registry, "fetched", ())}
        return fair_order(await self.db.pending_orders(limit), limit, first)

    async def _restore_overlaps(self, orders: list[Order]) -> None:
        """Однократно вернуть только видимые на бирже заказы со старым отсевом по цене."""
        key = "kwork_overlap_restored_v1"
        if await self.db.kv_get(key):
            return
        live = {o.external_id for o in orders if o.platform == "kwork"}
        rows = await self.db.conn.execute(
            "SELECT * FROM orders WHERE platform='kwork' AND status='skipped' AND decision='{}'"
        )
        for row in await rows.fetchall():
            if row["external_id"] not in live:
                continue
            old = order_from_row(row)
            if self.filters.budget_failure(old) and self.filters.check(old).ok:
                await self.db.conn.execute(
                    "UPDATE orders SET status='new' WHERE platform='kwork' "
                    "AND external_id=? AND status='skipped' AND decision='{}'",
                    (old.external_id,),
                )
        await self.db.kv_set(key, True)

    async def process_one(
        self,
        order: Order,
        persona: Persona,
        previous_replies: list[str] | tuple[str, ...] = (),
        allow_draft: bool = True,
        price_level: str = "mid",
    ) -> Processed:
        """price_level — какую цену назвать в письме: у того, под чью анкету пишется черновик, своя."""
        verdict = self.filters.check(order)
        if not verdict.ok:
            return Processed(order, verdict)
        note = (
            self._draft_blocker(persona)
            if allow_draft
            else "лимит черновиков на этот скан — нажми «✍️» рядом с заказом"
        )
        if note:
            return Processed(order, verdict, note=note)
        try:
            assessment = await assess_and_propose(
                self.chain,
                order,
                persona.as_text(),
                previous_replies,
                with_cases=bool(persona.cases),
                price_level=price_level,
            )
        except EngineError as exc:
            return Processed(order, verdict, note=humanize(exc), busy=isinstance(exc, EngineBusy))
        if assessment is None:
            return Processed(order, verdict, note="модель ответила не по формату")
        declined = assessment.declined
        if declined is None and not verdict.in_scope and assessment.risk != "low":
            # Заказ вне привычных категорий: верим модели только при её низкой оценке риска.
            declined = f"вне привычных категорий, модель оценила риск как {assessment.risk}"
        if declined and verdict.in_scope and not assessment.can_execute and not assessment.flags:
            # Правила считают заказ посильным, модель сомневается. Заказ не прячем:
            # карточка приходит без черновика, отклик можно заказать кнопкой.
            return Processed(
                order, verdict, assessment, note=f"модель сомневается, что справится ({declined})"
            )
        return Processed(order, verdict, assessment, declined=declined)

    async def process(self, orders: list[Order], persona: Persona) -> list[Processed]:
        results: list[Processed] = []
        for order in orders:
            results.append(await self.process_one(order, persona))
        return results

    def _draft_blocker(self, persona: Persona) -> str | None:
        """Причина, по которой черновик сейчас написать нельзя; None — можно."""
        if not persona.filled:
            return "анкета не заполнена («📝 Анкета»)"
        if not self.chain.ready:
            return "не задан ключ модели (LLM_API_KEY в .env)"
        if self.chain.down_for is not None:
            if self.chain.busy:
                return OVERLOAD_NOTE
            return "модель недоступна, попробуй позже"
        return None
