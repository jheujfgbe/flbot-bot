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
OVERLOAD_STRIKES = 3  # столько раз подряд «перегружена» — и модель отдыхает, как после лимита
ATTEMPTS = 3  # попыток при обрыве связи или 5xx, с короткими паузами — у последней модели
FIRST_TRY_SEC = 25  # срок первой попытки, пока есть запасная модель: зависшая не должна тормозить
HANG_COOLDOWN_SEC = 300  # модель висела до таймаута — столько отдыхает, пока работает запасная
GLITCH_COOLDOWN_SEC = 30  # обрыв связи или 5xx у модели с запасной: короткий отдых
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
        self._strikes: dict[str, int] = {}  # модель → сколько раз подряд сказала «перегружена»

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
        awake = [model for model in self.models if not self.resting(model)]
        for model in self.models:
            if model not in awake:
                busy.append((model, "лимит запросов к модели"))
                continue
            # Запасная — следующая модель, которая сейчас не отдыхает. Пока она есть, эта модель
            # не удерживает запрос: одна попытка и короткий срок, а зависшая уходит отдыхать.
            spare = awake.index(model) < len(awake) - 1
            try:
                return await self._request(model, messages, tools, timeout_sec, spare=spare)
            except EngineBusy as exc:
                busy.append((model, str(exc)))
            except EngineError as exc:
                faults.append((model, str(exc)))
        for model, reason in faults + busy:
            log.warning("модель %s не ответила: %s", model, reason)
        if not busy:
            raise EngineError(_unique(faults))
        raise EngineBusy(_unique(busy))

    def _rest(self, model: str, seconds: int) -> None:
        self._cooldown[model] = time.monotonic() + seconds

    async def _request(
        self,
        model: str,
        messages: list[dict],
        tools: list[dict] | None,
        timeout_sec: int,
        *,
        spare: bool,
    ):
        """Одна модель. У последней (запасных нет) — все попытки и весь срок: обрыв связи или 5xx
        повторяются до ATTEMPTS раз с короткими паузами. Пока есть запасная — одна попытка короче
        полного срока: модель, которая виснет, не должна держать отклик лишние минуты."""
        attempts = 1 if spare else ATTEMPTS
        budget = min(timeout_sec, FIRST_TRY_SEC) if spare else timeout_sec
        for attempt in range(attempts):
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
                    timeout=budget,
                )
            except Exception as exc:  # noqa: BLE001 — SDK кидает много своих исключений
                log.info("модель %s, попытка %d: %s", model, attempt + 1, exc)
                kind = _kind(exc)
                if kind == "busy":
                    if _limited(exc):
                        self._rest(model, COOLDOWN_SEC)
                        raise EngineBusy("лимит запросов к модели") from exc
                    self._strikes[model] = self._strikes.get(model, 0) + 1
                    if self._strikes[model] >= OVERLOAD_STRIKES:
                        # Третья «перегрузка» подряд: не долбить её каждым запросом — дать отдохнуть.
                        self._strikes[model] = 0
                        self._rest(model, COOLDOWN_SEC)
                    raise EngineBusy("сервис модели перегружен") from exc
                if kind == "permanent":
                    raise EngineError(humanize(exc)) from exc
                if spare:
                    # Обрыв связи, 5xx или таймаут — а запасная ждёт: не задерживаемся.
                    hung = isinstance(exc, TimeoutError) or "tim" in str(exc).lower()
                    self._rest(model, HANG_COOLDOWN_SEC if hung else GLITCH_COOLDOWN_SEC)
                    raise EngineBusy(humanize(exc)) from exc
                if attempt == ATTEMPTS - 1:
                    raise EngineBusy(humanize(exc)) from exc
                await _sleep(2 * (attempt + 1))
                continue
            self._strikes[model] = 0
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
