"""Контроль реалистичности отклика без модели: штампы, длина, повторы."""

from __future__ import annotations

import re

# Штампы, по которым отклик узнают как шаблонную рассылку, и обещания, которые бот не вправе
# делать от имени исполнителя. Каждая строка — регулярное выражение.
BANNED = (
    "меня заинтересовало",
    "заинтересовало ваше",
    "имею большой опыт",
    "гарантирую качество",
    "гарантия качества",
    "качественно и в срок",
    "быстро и качественно",
    "обращайтесь, буду рад",
    "буду рад сотрудничеству",
    "готов выполнить",
    "выполню ваш заказ",
    "под ключ",
    "огромный опыт работы",
    r"\d+ лет опыта",
    r"опыт работы \d+",
    "уважаемый заказчик",
    "с удовольствием возьмусь",
    "гарантия 100",
    "точно в срок",
    "как искусственный интеллект",
    "как языковая модель",
    "я бот",
    # Выдуманный опыт и обещания.
    r"\bкейс",
    "портфолио",
    r"сво[ийх] проект",
    "бесплатно",
    r"скидк",
    "пробн(ый|ую|ая|ого) (период|недел|этап|модул|верси|работ)",
    r"\bбонус",
    "мой минимум",
    # Условия, которые бот не вправе предлагать от имени исполнителя.
    r"при результате",
    r"по результату",
    r"за результат",  # «оплата только за результат» — обещание работать бесплатно до результата
    r"оплат\w* после",
    r"гарантир",
)

_EMOJI = re.compile("[\U0001f300-\U0001faff\u2600-\u27bf\ufe0f]")
_WORD = re.compile(r"[а-яёa-z0-9]+")
STOPWORDS = frozenset(
    "и в во не что он на я с со как а но его ее её это к по мы вы ты они она оно они "
    "из у о об от до за для на при будет буду можно бы же ли".split()
)


def similarity(a: str, b: str) -> float:
    """Насколько два текста совпадают по набору слов: 0 — ничего общего, 1 — одно и то же."""
    sets = []
    for text in (a, b):
        words = {word for word in _WORD.findall(text.lower()) if word not in STOPWORDS}
        sets.append(words)
    union = sets[0] | sets[1]
    return len(sets[0] & sets[1]) / len(union) if union else 0.0


def check_style(
    proposal: str, previous: list[str] | tuple[str, ...] = (), *, max_length: int = 1100
) -> list[str]:
    """Возвращает список проблем; пустой список — отклик годен."""
    problems: list[str] = []
    text = proposal.strip()
    if len(text) < 250:
        problems.append(f"слишком короткий ({len(text)} знаков, нужно от 400)")
    if len(text) > max_length:
        problems.append(f"слишком длинный ({len(text)} знаков, нужно до 900)")
    lowered = text.lower()
    for pattern in BANNED:
        if re.search(pattern, lowered):
            problems.append(f"штамп «{pattern}»")
    if len(_EMOJI.findall(text)) > 1:
        problems.append("больше одного эмодзи")
    paragraphs = [part.strip() for part in re.split(r"\n\s*\n|\n", text) if part.strip()]
    if len(paragraphs) < 2:
        problems.append("один сплошной абзац вместо 3–5 коротких")
    if previous:
        for old in previous[-20:]:
            score = similarity(text, old)
            if score > 0.55:
                problems.append(f"похож на прошлый отклик на {round(score * 100)}%")
                break
    return problems
