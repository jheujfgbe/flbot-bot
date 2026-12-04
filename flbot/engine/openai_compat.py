"""OpenAI-совместимый API: Z.ai, BigModel, DeepSeek, OpenRouter — что угодно с ключом.

Моделей может быть несколько: они пробуются по порядку. У бесплатных моделей Z.ai лимит
запросов отдельный на каждую, поэтому когда одна упирается в лимит, она «отдыхает», а
запросы уходят следующей.
"""

from __future__ import annotations

import asyncio
import json
import time

from openai import AsyncOpenAI

from flbot.engine.base import Engine, EngineError

# Перегрузка на стороне API и обрывы связи лечатся повтором; прочие ошибки — нет.
_TRANSIENT_STATUS = {408, 409, 429, 500, 502, 503, 504}
_RATE_LIMITED = "rate limit reached"  # код 1302: лимит запросов именно на эту модель
COOLDOWN_SEC = 90  # сколько отдыхает модель после лимита
ATTEMPTS = 3


def _transient(exc: Exception) -> bool:
    if getattr(exc, "status_code", None) in _TRANSIENT_STATUS:
        return True
    return isinstance(exc, (asyncio.TimeoutError, TimeoutError, ConnectionError))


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
        """Полный запрос; возвращает сообщение модели: текст и/или вызовы инструментов."""
        errors: list[str] = []
        for model in self.models:
            if self.resting(model):
                errors.append(f"{model}: лимит запросов")
                continue
            try:
                return await self._request(model, messages, tools, timeout_sec)
            except EngineError as exc:
                errors.append(f"{model}: {exc}")
        raise EngineError("; ".join(errors))

    async def _request(self, model: str, messages: list[dict], tools: list[dict] | None, timeout_sec: int):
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
                text = f"{exc.__class__.__name__}: {str(exc)[:200]}"
                if _RATE_LIMITED in str(exc).lower():
                    self._cooldown[model] = time.monotonic() + COOLDOWN_SEC
                    raise EngineError("лимит запросов") from exc
                if not _transient(exc) or attempt == ATTEMPTS - 1:
                    raise EngineError(text) from exc
                await asyncio.sleep(2 * (attempt + 1))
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
