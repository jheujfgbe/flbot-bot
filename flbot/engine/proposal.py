"""Оценка заказа и черновик отклика: один вызов модели, ответ — строгий JSON.

Модель заполняет части отклика, а текст собирает код: так отклик всегда имеет нужную
структуру, а обещания из каждой части можно проверить регулярками.
"""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass, field

from flbot.engine.chain import Chain
from flbot.engine.style import check_style
from flbot.models import CURRENCY_SYMBOLS, Order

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

Отклик строится по схеме 70/20/10: заказчик видит, что его выслушали, а не получили рассылку.
— 70% текста — о задаче заказчика: opening, insight и plan. Это основная часть.
— 20% — о себе: about, один абзац заметно короче всего остального.
— 10% — следующий шаг: terms и question, одна-две фразы в конце.
Пропорции проверяет программа: о задаче пиши подробнее всего, о себе — коротко, в конце — сжато.

Части отклика (каждая — один короткий абзац своими словами, без списков внутри):
- opening: суть задачи своими словами — что нужно сделать и зачем заказчику. Без приветствий \
и «меня заинтересовало».
- insight: одна неочевидная деталь, риск или развилка в задаче — видно, что ты вчитался. Не \
выдумывай технических фактов: не уверен в детали — назови простой риск (объём, сроки, доступы).
- plan: 2–4 шага работы, коротко. Если бюджет заказа крупный (от 30 000 ₽, от 300 $ или €), это \
набросок решения: из каких частей состоит работа и как они связаны.
- about: один короткий абзац о себе — только то из анкеты, что относится к этой задаче: умения, \
инструменты, описанные в анкете работы. Для каждого заказа бери из анкеты разное — что ближе \
к его задаче. Пересказывай своими словами и без слов «кейс», «портфолио», «проект»; без лет, \
цифр, клиентов и работ, которых нет в анкете. Если в анкете нет ничего подходящего — одно \
предложение о том, какие умения из анкеты здесь пригодятся.
- terms: срок и цена одной фразой, с обоснованием. Цена — ровно та, что указана для отклика; если \
её нет — в бюджете заказа. Срок — короткий, но реальный: не меньше оценки часов при шести \
рабочих часах в день; назови его одним из чисел 1, 2, 3, 5, 7, 10, 14 дней и продублируй в поле \
days. Никаких других условий: без оплат по результату, гарантий и бесплатных проверок.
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
 "days": <срок из списка: 1, 2, 3, 5, 7, 10 или 14>,
 "opening": "...", "insight": "...", "plan": ["...", "..."], \
 "about": "...", "terms": "...", "question": "..."}"""

USER_TEMPLATE = """АНКЕТА ИСПОЛНИТЕЛЯ:
{persona}

ЗАКАЗ ({platform}):
Категория: {category}
Бюджет: {budget}{price}
Заголовок: {title}

Описание:
{description}"""

PRICE_LINE = "\nЦена для отклика: {amount} — назови в terms ровно её"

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
    """Собирает текст отклика из частей: задача заказчика → о себе → срок и цена → вопрос."""
    opening, insight = _clean(parts.get("opening")), _clean(parts.get("insight"))
    about, terms = _clean(parts.get("about")), _clean(parts.get("terms"))
    question = _clean(parts.get("question"))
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
    blocks += [block for block in (about, terms, question) if block]
    return "\n\n".join(blocks), problems


NO_PERSONA = "(анкета не заполнена)"
# Схема отклика 70/20/10 — о задаче заказчика / о себе / следующий шаг. Допуски широкие:
# у короткого отклика доли измеряются грубо; важен порядок частей, а не точное соотношение.
SCHEME = {"о задаче": (0.55, 0.80), "о себе": (0.10, 0.30), "следующий шаг": (0.05, 0.22)}


def _size(text: str) -> int:
    """Длина текста в знаках без пробелов — так части отклика сравниваются честно."""
    return len(re.sub(r"\s+", "", text))


def scheme_problems(task: str, about: str, closing: str) -> list[str]:
    """Держится ли отклик на схеме 70/20/10: что именно вышло за свою долю."""
    total = _size(task) + _size(about) + _size(closing)
    if not total:
        return []
    problems = []
    for (name, (low, high)), text in zip(SCHEME.items(), (task, about, closing), strict=True):
        share = _size(text) / total
        if not low <= share <= high:
            problems.append(f"«{name}» — {share:.0%} текста, нужно {low:.0%}–{high:.0%}")
    return problems


def about_problems(about: str, persona: str) -> list[str]:
    """В «о себе» — только анкета: цифр, которых в ней нет, там быть не должно."""
    invented = sorted(set(re.findall(r"\d+", about)) - set(re.findall(r"\d+", persona)))
    if not invented:
        return []
    return [f"в «о себе» есть цифры, которых нет в анкете: {', '.join(invented)}"]


_PRICE = re.compile(r"(\d[\d\s\xa0]*)\s*(?:₽|руб)")


def price_problems(
    terms: str,
    budget_min: float | None,
    budget_max: float | None,
    wanted: float | None = None,
) -> list[str]:
    """Цена из черновика должна укладываться в бюджет заказа — не завышать и не демпинговать.

    wanted — цена, которую задали для отклика: в тексте должна быть ровно она, потому что
    ту же цифру бот поставит в форму на бирже.
    """
    found = _PRICE.search(terms)
    if not found:
        return []
    price = float(found.group(1).replace("\xa0", "").replace(" ", ""))
    if wanted is not None and abs(price - wanted) >= 1:
        same, written = f"{wanted:_.0f}".replace("_", " "), f"{price:_.0f}".replace("_", " ")
        return [f"в terms цена должна быть ровно {same} ₽, а написано {written} ₽"]
    if budget_max and price > budget_max * 1.25:
        text = f"цена {price:_.0f} ₽ выше бюджета заказа ({budget_max:_.0f} ₽)"
    elif budget_min and budget_min >= 1000 and price < budget_min * 0.5:
        text = f"цена {price:_.0f} ₽ сильно ниже бюджета заказа ({budget_min:_.0f} ₽)"
    else:
        return []
    return [text.replace("_", " ")]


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
) -> Assessment:
    """Ответ модели → оценка и текст отклика с перечнем проблем.

    persona — текст анкеты, по которой писался отклик: без него «о себе» не проверить,
    и схема 70/20/10 не проверяется вовсе. price — цена, которую задали для отклика.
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
        return Assessment(can_execute=False, **base)  # заказ не берём — черновик не нужен
    proposal, fill_problems = assemble(data)
    if proposal:
        terms, about = _clean(data.get("terms")), _clean(data.get("about"))
        problems = fill_problems + check_style(proposal)
        problems += price_problems(terms, budget_min, budget_max, price)
        if problem := days_problem(data.get("days"), hours):
            problems.append(problem)
        if persona and persona != NO_PERSONA:
            task = " ".join(
                filter(None, [_clean(data.get("opening")), _clean(data.get("insight"))])
            ) + " ".join(_clean(item) for item in data.get("plan") or [])
            closing = f"{terms} {_clean(data.get('question'))}"
            problems += scheme_problems(task, about, closing)
            problems += about_problems(about, persona)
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
    price = order.offer_price
    price_line = ""
    if price is not None:
        # Число с разделителем тысяч — как бот пишет суммы везде; модель назовёт его тем же видом.
        symbol = CURRENCY_SYMBOLS.get(order.currency or "", "")
        amount = f"{price:_.0f}".replace("_", "\u00a0") + (f" {symbol}" if symbol else "")
        price_line = PRICE_LINE.format(amount=amount)
    user = USER_TEMPLATE.format(
        persona=persona or "(анкета не заполнена)",
        platform=order.platform,
        category=order.category or "—",
        budget=order.budget_text,
        price=price_line,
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
        assessment = parse_answer(data, order.budget_min, order.budget_max, persona, price)
        if not assessment.can_execute:
            return assessment  # заказ не берём — отклик не нужен
        if best is None or len(assessment.problems) < len(best.problems):
            best = assessment
        if not best.problems:
            break
    return best
