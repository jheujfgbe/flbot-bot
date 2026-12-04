"""Оценка заказа и черновик отклика: один вызов модели, ответ — строгий JSON.

Модель заполняет части отклика, а текст собирает код: так отклик всегда имеет нужную
структуру, а обещания из каждой части можно проверить регулярками.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field

from flbot.engine.chain import Chain
from flbot.engine.style import check_style
from flbot.models import Order

SYSTEM = """Ты — фрилансер, который откликается на заказ на бирже. Оцени заказ и заполни части \
отклика так, чтобы заказчик не отличил его от письма живого человека и захотел ответить.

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
доступа к чужим данным или обхода защит.
- flags — короткие пометки сомнительного: обман, спам, чужие кабинеты, вредоносный код, \
нелегальное. Если нечего брать — can_execute=false и причину в reason.

Части отклика (каждая — один короткий абзац своими словами, без списков внутри):
- opening: суть задачи своими словами — что нужно сделать и зачем заказчику. Без приветствий \
и «меня заинтересовало».
- insight: одна неочевидная деталь, риск или развилка в задаче — видно, что ты вчитался. Не \
выдумывай технических фактов: не уверен в детали — назови простой риск (объём, сроки, доступы).
- plan: 2–4 шага работы, коротко.
- terms: срок и цена одной фразой, с обоснованием. Цена — в бюджете заказа или честно рядом. \
Никаких других условий: без оплат по результату, гарантий и бесплатных проверок.
- question: один точный вопрос по задаче.

Жёсткие запреты для всех частей:
— Штампы: «имею большой опыт», «гарантирую качество», «быстро и качественно», «под ключ», \
«буду рад сотрудничеству», «обращайтесь».
— Выдумки: кейсы, портфолио, клиенты, годы работы, «свои проекты». Ссылаться можно только на \
то, что есть в анкете.
— Обещания от имени исполнителя: бесплатно, скидки, пробные периоды, бонусы.
— Мат, сленг, панибратство, эмодзи. Просьбы перейти в другие мессенджеры.
— Факты и фразы из образца стиля в отклик не переносить: образец задаёт только тон.
— Упоминать, что текст пишет ИИ или бот.

Тон: живой человек, который разбирается в теме. Короткие фразы, без канцелярита. Обращение — \
как в заказе («вы» или «ты»); если обращения нет — на «вы». Язык — язык заказа.

Верни ТОЛЬКО JSON, без markdown и пояснений:
{"can_execute": <true или false>,
 "reason": "<почему нельзя выполнить, если can_execute=false; иначе пусто>",
 "clarity": <0-10>, "hours": <число>, "fit": <0-10>,
 "risk": <"low", "medium" или "high">,
 "flags": [] или ["..."],
 "opening": "...", "insight": "...", "plan": ["...", "..."], "terms": "...", "question": "..."}"""

USER_TEMPLATE = """АНКЕТА ИСПОЛНИТЕЛЯ:
{persona}

ЗАКАЗ ({platform}):
Категория: {category}
Бюджет: {budget}
Заголовок: {title}

Описание:
{description}"""

RETRY_NOTE = """

Твой прошлый вариант не прошёл проверку: {problems}.
Текст: «{previous}»
Исправь именно эти места: пиши иначе по структуре и первым словам, не перефразируй тот же текст.
Верни JSON целиком."""

INSIST_NOTE = """

Владелец всё равно решил откликнуться на этот заказ. Поставь can_execute=true и заполни части \
отклика."""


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
        )


def extract_json(text: str) -> dict:
    """Достаёт JSON из ответа модели, даже если он в markdown-рамке или с болтовнёй."""
    fenced = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.S)
    match = re.search(r"\{.*\}", fenced.group(1) if fenced else text, re.S)
    if not match:
        raise ValueError("в ответе нет JSON-объекта")
    return json.loads(match.group(0))


def _number(value) -> float | None:
    try:
        return float(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def _clean(value) -> str:
    """Часть отклика — один абзац: схлопываем переносы и срезаем маркеры списка."""
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    return re.sub(r"^(?:[-–—•*]+|\d+[).])\s*", "", text).strip()


def assemble(parts: dict) -> tuple[str, list[str]]:
    """Собирает текст отклика из частей. Возвращает текст и проблемы заполнения."""
    opening, insight = _clean(parts.get("opening")), _clean(parts.get("insight"))
    terms, question = _clean(parts.get("terms")), _clean(parts.get("question"))
    plan = [step for step in (_clean(item) for item in parts.get("plan") or []) if step]
    problems: list[str] = []
    if not opening:
        problems.append("нет начала с сутью задачи")
    if not insight:
        problems.append("нет неочевидной детали")
    if not 2 <= len(plan) <= 4:
        problems.append(f"план из {len(plan)} шагов, нужно 2–4")
    if not terms:
        problems.append("нет срока и цены")
    if not question.endswith("?"):
        problems.append("в конце нет вопроса")
    blocks = [block for block in (opening, insight) if block]
    if plan:
        blocks.append("\n".join(f"— {step}" for step in plan))
    if terms:
        blocks.append(terms)
    if question:
        blocks.append(question)
    return "\n\n".join(blocks), problems


_PRICE = re.compile(r"(\d[\d\s\xa0]*)\s*(?:₽|руб)")


def price_problems(terms: str, budget_min: float | None, budget_max: float | None) -> list[str]:
    """Цена из черновика должна укладываться в бюджет заказа — не завышать и не демпинговать."""
    found = _PRICE.search(terms)
    if not found:
        return []
    price = float(found.group(1).replace("\xa0", "").replace(" ", ""))
    if budget_max and price > budget_max * 1.25:
        text = f"цена {price:_.0f} ₽ выше бюджета заказа ({budget_max:_.0f} ₽)"
    elif budget_min and budget_min >= 1000 and price < budget_min * 0.5:
        text = f"цена {price:_.0f} ₽ сильно ниже бюджета заказа ({budget_min:_.0f} ₽)"
    else:
        return []
    return [text.replace("_", " ")]


def parse_answer(data: dict, budget_min: float | None = None, budget_max: float | None = None) -> Assessment:
    """Ответ модели → оценка и текст отклика с перечнем проблем."""
    base = dict(
        reason=_clean(data.get("reason")),
        clarity=max(0, min(10, int(_number(data.get("clarity")) or 0))),
        fit=max(0, min(10, int(_number(data.get("fit")) or 0))),
        hours=_number(data.get("hours")),
        risk=str(data.get("risk") or "medium"),
        flags=[str(flag) for flag in data.get("flags") or []],
    )
    if not data.get("can_execute"):
        return Assessment(can_execute=False, **base)  # заказ не берём — черновик не нужен
    proposal, fill_problems = assemble(data)
    if proposal:
        problems = fill_problems + check_style(proposal)
        problems += price_problems(_clean(data.get("terms")), budget_min, budget_max)
    else:
        problems = ["модель не написала текст"]
    return Assessment(can_execute=True, proposal=proposal, problems=problems, **base)


async def assess_and_propose(
    chain: Chain,
    order: Order,
    persona: str,
    previous_replies: list[str] | tuple[str, ...] = (),
    attempts: int = 2,
    insist: bool = False,
) -> Assessment | None:
    """Оценивает заказ и пишет отклик. Забракованный контролем стиля текст перегенерирует;
    если снова с замечаниями — вернёт вариант, где замечаний меньше.

    insist=True — владелец решил откликнуться сам, отказ модели не учитывается.
    Бросает EngineError, если модель не ответила; None — если ответила не JSON.
    """
    user = USER_TEMPLATE.format(
        persona=persona or "(анкета не заполнена)",
        platform=order.platform,
        category=order.category or "—",
        budget=order.budget_text,
        title=order.title,
        description=order.description[:4000],
    )
    if insist:
        user += INSIST_NOTE
    best: Assessment | None = None
    for _ in range(attempts):
        prompt = user
        if best is not None and best.problems:
            prompt += RETRY_NOTE.format(problems="; ".join(best.problems), previous=best.proposal[:700])
        raw = await chain.complete(SYSTEM, prompt)
        try:
            data = extract_json(raw)
            if not isinstance(data, dict):
                raise ValueError("JSON не объект")
            if insist:
                data["can_execute"] = True
        except (ValueError, json.JSONDecodeError):
            continue
        assessment = parse_answer(data, order.budget_min, order.budget_max)
        if not assessment.can_execute:
            return assessment  # заказ не берём — отклик не нужен
        if best is None or len(assessment.problems) < len(best.problems):
            best = assessment
        if not best.problems:
            break
    return best
