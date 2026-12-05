"""Цепочка двигателей.

Своего дневного лимита нет: расход ограничивает сам тариф Z.ai, а цепочка держит паузы
(2 с между запросами, охлаждение модели при 429 с переключением на следующую) и считает
вызовы только для статистики.

Перегруженная бесплатная модель — не поломка: после такого сбоя цепочка делает короткую
паузу (заказы едут дальше, без черновиков) и пробует снова. Когда двигатель падает подряд
несколько раз по-настоящему, пауза длинная — чтобы не долбить API на каждом заказе.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

from flbot.config import Env
from flbot.engine.base import Engine, EngineBusy, EngineError

log = logging.getLogger(__name__)

FAILURES_BEFORE_PAUSE = 3
PAUSE_AFTER_FAILURES = timedelta(minutes=10)
BUSY_PAUSE = timedelta(seconds=60)  # перегрузка проходит быстро: длинная пауза тут ни к чему
MIN_INTERVAL = 2.0  # секунд между началами двух запросов


def parse_models(env: Env) -> list[str]:
    """Список моделей: сначала из LLM_MODELS через запятую, иначе одна LLM_MODEL."""
    names = [name.strip() for name in env.llm_models.split(",") if name.strip()]
    return names or [env.llm_model]


def _unique(reasons: list[tuple[str, str]]) -> str:
    """Причины без адресов двигателей и без повторов — человек читает уже готовые слова."""
    return "; ".join(dict.fromkeys(reason for _, reason in reasons))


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
        self._down_kind: str | None = None  # "busy" — модель перегружена, "broken" — двигатель падает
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

    @property
    def busy(self) -> bool:
        """Пауза из-за перегрузки модели, а не из-за поломки двигателя."""
        return self._down_kind == "busy" and self.down_for is not None

    def status(self) -> str:
        if not self.engines:
            return "нет ключа модели (LLM_API_KEY в .env)"
        base = f"{self.models[0]} · вызовов {self._count} · лимит задаёт тариф Z.ai"
        if self.down_for is not None:
            state = "модель перегружена" if self._down_kind == "busy" else "модель недоступна"
            return f"{base} · {state}, пауза до {self._down_until:%H:%M}"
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

        Модель не ответила — EngineError; перегружена (пройдёт само) — EngineBusy.
        """
        if self.down_for is not None:
            if self._down_kind == "busy":
                raise EngineBusy("модель перегружена, попробуй через пару минут")
            raise EngineError(f"модель недоступна до {self._down_until:%H:%M}")

        async with self._call_lock:
            if self._last_call is not None:
                wait = MIN_INTERVAL - (datetime.now(UTC) - self._last_call).total_seconds()
                if wait > 0:
                    await asyncio.sleep(wait)
            self._last_call = datetime.now(UTC)
            faults: list[tuple[str, str]] = []  # двигатель → причина, которую ожиданием не исправить
            busy: list[tuple[str, str]] = []  # двигатель → временная причина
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
                except EngineBusy as exc:
                    busy.append((engine.id, str(exc)))
                    continue
                except EngineError as exc:
                    faults.append((engine.id, str(exc)))
                    continue
                async with self._lock:
                    self._count += 1
                    self._failures = 0
                    self._down_until = self._down_kind = None
                return message

        for name, reason in faults + busy:
            log.warning("двигатель не ответил: %s — %s", name, reason)
        async with self._lock:
            if busy and not faults:
                self._down_until = datetime.now(UTC) + BUSY_PAUSE
                self._down_kind = "busy"
            else:
                self._failures += 1
                if self._failures >= FAILURES_BEFORE_PAUSE:
                    self._down_until = datetime.now(UTC) + PAUSE_AFTER_FAILURES
                    self._down_kind = "broken"
        if not busy:
            raise EngineError(_unique(faults) or "нет двигателей")
        raise EngineBusy(_unique(busy))
