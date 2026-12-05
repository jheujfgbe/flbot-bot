"""Двигатели — источник «мозга» с одним и тем же интерфейсом."""

from __future__ import annotations

import re
from abc import ABC, abstractmethod


class EngineError(Exception):
    """Двигатель не смог ответить."""


class EngineBusy(EngineError):
    """Модель временно не отвечает: сервис перегружен, лимит запросов, нет связи.

    Проходит само — такое ждут и повторяют, а не бросают дело с руганью.
    """


_CLASS = re.compile(r"^(?:[\w.]+(?:Error|Exception):\s*)+")  # RateLimitError:, APIConnectionError:
_CODE = re.compile(r"Error code:\s*(\d+)")  # Error code: 429
_LEAD = re.compile(r"^(?:[a-z0-9_.\-]+:\s*)+")  # openai_compat: glm-4.7-flash: — адреса двигателя и модели


def humanize(error: object) -> str:
    """Причина сбоя двигателя словами для человека — без имён классов, кодов и повторов.

    То, что двигатель уже объяснил словами («лимит запросов к модели»), остаётся как есть.
    """
    whole = str(error) or (type(error).__name__ if isinstance(error, BaseException) else "")
    phrases: list[str] = []
    for part in whole.split(";"):
        raw = _LEAD.sub("", part.strip()) if ":" in part else part.strip()
        code = _CODE.search(raw)
        text = _CLASS.sub("", raw[: code.start()] + raw[code.end() :] if code else raw).strip(" -—")
        low = raw.lower()  # вместе с именем класса: «TimeoutError» без текста тоже о чём-то говорит
        status = code.group(1) if code else ""
        if not raw.isascii():  # наши объяснения — по-русски; остальное пишет SDK
            phrase = raw
        elif "overload" in low:
            phrase = "сервис модели перегружен"
        elif "rate limit" in low or "too many" in low or "concurrency" in low or status == "429":
            phrase = "лимит запросов к модели"
        elif "timed out" in low or "timeout" in low or status in {"408", "504"}:
            phrase = "модель не ответила вовремя"
        elif "connection" in low or status.startswith("5"):
            phrase = "нет связи с сервисом модели"
        elif "balance" in low or "insufficient" in low or status == "402":
            phrase = "закончились средства на сервисе модели"
        elif "api key" in low or "unauthorized" in low or "forbidden" in low or status in {"401", "403"}:
            phrase = "ключ модели не подходит (LLM_API_KEY)"
        elif "not found" in low or status == "404":
            phrase = "модель с таким именем не найдена (LLM_MODELS в .env)"
        elif status in {"400", "413", "422"}:
            phrase = f"модель не приняла запрос (код {status})"
        elif status:
            phrase = f"ошибка сервиса модели (код {status})"
        else:
            phrase = text[:200] or "модель не ответила"
        if phrase and phrase not in phrases:
            phrases.append(phrase)
    return "; ".join(phrases) or "модель не ответила"


class Engine(ABC):
    """Минимальный контракт: вопрос-ответ текстом. Метод chat с инструментами — по желанию."""

    id: str

    @abstractmethod
    async def complete(self, system: str, user: str, *, timeout_sec: int = 90) -> str:
        """Возвращает ответ модели текстом. Ошибки — EngineError, временные — EngineBusy."""
