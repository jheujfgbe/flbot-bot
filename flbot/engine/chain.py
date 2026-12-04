"""Цепочка двигателей.

Своего дневного лимита нет: расход ограничивает сам тариф Z.ai, а цепочка держит паузы
(2 с между запросами, охлаждение модели при 429 с переключением на следующую) и считает
вызовы только для статистики. Когда двигатель падает подряд несколько раз, цепочка
делает паузу, чтобы не долбить API на каждом заказе.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

from flbot.config import Env
from flbot.engine.base import Engine, EngineError

FAILURES_BEFORE_PAUSE = 3
PAUSE_AFTER_FAILURES = timedelta(minutes=10)
MIN_INTERVAL = 2.0  # секунд между началами двух запросов


def parse_models(env: Env) -> list[str]:
    """Список моделей: сначала из LLM_MODELS через запятую, иначе одна LLM_MODEL."""
    names = [name.strip() for name in env.llm_models.split(",") if name.strip()]
    return names or [env.llm_model]


class Chain:
    def __init__(self, env: Env, timeout_sec: int) -> None:
        self.models = parse_models(env)
        self.engines: list[Engine] = []
        if env.llm_api_key:
            from flbot.engine.openai_compat import OpenAICompatEngine

            self.engines.append(
                OpenAICompatEngine(env.llm_base_url, env.llm_api_key, self.models, thinking=env.llm_thinking)
            )
        self.timeout_sec = timeout_sec
        self._count = 0  # успешные вызовы, только для статистики
        self._failures = 0
        self._down_until: datetime | None = None
        self._last_call: datetime | None = None
        self._lock = asyncio.Lock()
        self._call_lock = asyncio.Lock()

    @property
    def ready(self) -> bool:
        return bool(self.engines)

    @property
    def used(self) -> int:
        """Сколько успешных вызовов модели сделано с момента запуска."""
        return self._count

    @property
    def down_for(self) -> timedelta | None:
        """Сколько ещё двигатель считается недоступным; None — если он в строю."""
        if self._down_until is None:
            return None
        left = self._down_until - datetime.now(UTC)
        return left if left > timedelta(0) else None

    def status(self) -> str:
        if not self.engines:
            return "нет ключа модели (LLM_API_KEY в .env)"
        base = f"{self.models[0]} · вызовов {self._count} · лимит задаёт тариф Z.ai"
        if self.down_for is not None:
            return f"{base} · модель недоступна, пауза до {self._down_until:%H:%M}"
        return base

    async def complete(self, system: str, user: str) -> str:
        """Один вопрос — один ответ текстом."""
        message = await self.chat([{"role": "system", "content": system}, {"role": "user", "content": user}])
        content = message.content
        if not content:
            raise EngineError("пустой ответ модели")
        return content

    async def chat(self, messages: list[dict], tools: list[dict] | None = None) -> Any:
        """Полный запрос (для агента с инструментами). Возвращает сообщение модели:
        поле content с текстом и/или tool_calls со списком вызовов.
        """
        if self.down_for is not None:
            raise EngineError(f"модель недоступна до {self._down_until:%H:%M}")

        async with self._call_lock:
            if self._last_call is not None:
                wait = MIN_INTERVAL - (datetime.now(UTC) - self._last_call).total_seconds()
                if wait > 0:
                    await asyncio.sleep(wait)
            self._last_call = datetime.now(UTC)
            errors: list[str] = []
            for engine in self.engines:
                try:
                    native = getattr(engine, "chat", None)
                    if native is not None:
                        message = await native(messages, tools=tools)
                    elif tools is not None:
                        raise EngineError("двигатель не поддерживает инструменты")
                    else:
                        system = next((m["content"] for m in messages if m["role"] == "system"), "")
                        user = "\n\n".join(m["content"] for m in messages if m["role"] == "user")
                        text = await engine.complete(system, user)
                        message = SimpleNamespace(content=text, tool_calls=None)
                except EngineError as exc:
                    errors.append(f"{engine.id}: {exc}")
                    continue
                async with self._lock:
                    self._count += 1
                    self._failures = 0
                    self._down_until = None
                return message

        async with self._lock:
            self._failures += 1
            if self._failures >= FAILURES_BEFORE_PAUSE:
                self._down_until = datetime.now(UTC) + PAUSE_AFTER_FAILURES
        raise EngineError("; ".join(errors) or "нет двигателей")
