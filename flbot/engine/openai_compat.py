"""OpenAI-совместимый API: Z.ai, BigModel, DeepSeek, OpenRouter — что угодно с ключом.

Моделей может быть несколько: они пробуются по порядку. У бесплатных моделей Z.ai лимит
запросов отдельный на каждую, поэтому когда одна упирается в лимит, она «отдыхает», а
запросы уходят следующей.

Бесплатный сервис то и дело отвечает «429 — перегружен». Это не поломка: такой сбой
уходит наружу как EngineBusy словами для человека, а вызвавший ждёт и повторяет.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time

from openai import AsyncOpenAI

from flbot.engine.base import Engine, EngineBusy, EngineError, humanize

log = logging.getLogger(__name__)

_TRANSIENT_STATUS = {408, 409, 500, 502, 503, 504}  # обрыв на стороне API: лечится повтором
_RATE_LIMITED = ("rate limit reached", "rate limit has been reached", "concurrency")  # код 1302/1305
_STATUS = re.compile(r"Error code:\s*(\d+)")
COOLDOWN_SEC = 90  # сколько отдыхает модель после лимита запросов
ATTEMPTS = 3  # попыток при обрыве связи или 5xx, с короткими паузами
_sleep = asyncio.sleep  # паузы между повторами; тесты подменяют


def _kind(exc: Exception) -> str:
    """Сбой API: busy — переждать (перегрузка, лимит), transient — повторить сразу (5xx, обрыв
    связи), permanent — повторять незачем (ключ, имя модели, сам запрос)."""
    code = getattr(exc, "status_code", None)
    if code is None:
        found = _STATUS.search(str(exc))
        code = int(found.group(1)) if found else None
    text = str(exc).lower()
    if code == 429 or "overload" in text or any(mark in text for mark in _RATE_LIMITED):
        return "busy"
    if (
        code in _TRANSIENT_STATUS
        or "timed out" in text
        or "timeout" in text
        or "connection" in text
        or isinstance(exc, (TimeoutError, ConnectionError))
    ):
        return "transient"
    return "permanent"


def _limited(exc: Exception) -> bool:
    text = str(exc).lower()
    return any(mark in text for mark in _RATE_LIMITED)


def _unique(reasons: list[tuple[str, str]]) -> str:
    """Причины без повторов: обе модели чаще всего падают одинаково."""
    return "; ".join(dict.fromkeys(reason for _, reason in reasons))


class OpenAICompatEngine(Engine):
    id = "openai_compat"

    def __init__(self, base_url: str, api_key: str, models: list[str], *, thinking: bool = False) -> None:
        if not api_key:
            raise EngineError("нет ключа модели — заполните LLM_API_KEY в .env")
        self.models = list(models) or ["glm-4.7-flash"]
        self._client = AsyncOpenAI(base_url=base_url, api_key=api_key, timeout=120.0, max_retries=0)
        # «Думающие» модели по умолчанию пишут рассуждение: это в разы дольше, и рассуждение
        # съедает лимит токенов. Для откликов и работы с инструментами хватает ответа без него.
        self._thinking = {"thinking": {"type": "enabled" if thinking else "disabled"}}
        self._cooldown: dict[str, float] = {}

    def resting(self, model: str) -> bool:
        return self._cooldown.get(model, 0) > time.monotonic()

    def status(self) -> str:
        names = []
        for model in self.models:
            left = self._cooldown.get(model, 0) - time.monotonic()
            names.append(f"{model} (лимит, еще {left:.0f} с)" if left > 0 else model)
        return " → ".join(names)

    async def complete(self, system: str, user: str, *, timeout_sec: int = 90) -> str:
        message = await self.chat(
            [{"role": "system", "content": system}, {"role": "user", "content": user}],
            timeout_sec=timeout_sec,
        )
        if not message.content:
            raise EngineError("пустой ответ модели")
        return message.content

    async def chat(self, messages: list[dict], tools: list[dict] | None = None, *, timeout_sec: int = 90):
        """Полный запрос; возвращает сообщение модели: текст и/или вызовы инструментов.

        Перегрузка или лимит у всех моделей — EngineBusy: это пройдёт. Ошибка, которую
        повтором не исправить (ключ, имя модели), — EngineError, тоже словами.
        """
        faults: list[tuple[str, str]] = []  # модель → причина, которую не исправить ожиданием
        busy: list[tuple[str, str]] = []  # модель → временная причина
        for model in self.models:
            if self.resting(model):
                busy.append((model, "лимит запросов к модели"))
                continue
            try:
                return await self._request(model, messages, tools, timeout_sec)
            except EngineBusy as exc:
                busy.append((model, str(exc)))
            except EngineError as exc:
                faults.append((model, str(exc)))
        for model, reason in faults + busy:
            log.warning("модель %s не ответила: %s", model, reason)
        if not busy:
            raise EngineError(_unique(faults))
        raise EngineBusy(_unique(busy))

    async def _request(self, model: str, messages: list[dict], tools: list[dict] | None, timeout_sec: int):
        """Одна модель; при обрыве связи или 5xx — ещё до ATTEMPTS раз с короткими паузами."""
        for attempt in range(ATTEMPTS):
            try:
                response = await asyncio.wait_for(
                    self._client.chat.completions.create(
                        model=model,
                        messages=messages,
                        tools=tools,
                        temperature=0.6 if tools else 0.8,
                        max_tokens=4000 if tools else 2000,
                        extra_body=self._thinking,
                    ),
                    timeout=timeout_sec,
                )
            except Exception as exc:  # noqa: BLE001 — SDK кидает много своих исключений
                log.info("модель %s, попытка %d: %s", model, attempt + 1, exc)
                kind = _kind(exc)
                if kind == "busy":
                    if _limited(exc):
                        self._cooldown[model] = time.monotonic() + COOLDOWN_SEC
                        raise EngineBusy("лимит запросов к модели") from exc
                    raise EngineBusy("сервис модели перегружен") from exc
                if kind == "permanent":
                    raise EngineError(humanize(exc)) from exc
                if attempt == ATTEMPTS - 1:
                    raise EngineBusy(humanize(exc)) from exc
                await _sleep(2 * (attempt + 1))
                continue
            if not response.choices:
                raise EngineError("модель вернула пустой список вариантов")
            return response.choices[0].message
        raise EngineError("модель не ответила")


def tool_arguments(raw: str | None) -> dict:
    """Аргументы вызова инструмента приходят строкой JSON — не всегда аккуратной."""
    try:
        value = json.loads(raw or "{}")
    except json.JSONDecodeError:
        return {}
    return value if isinstance(value, dict) else {}
