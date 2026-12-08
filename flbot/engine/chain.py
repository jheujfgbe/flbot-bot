"""Цепочка двигателей.

Своего дневного лимита нет: расход ограничивает сам тариф Z.ai, а цепочка держит паузы
(2 с между запросами, охлаждение модели при 429 с переключением на следующую) и считает
вызовы только для статистики.

Перегруженная бесплатная модель — не поломка: после такого сбоя цепочка делает короткую
паузу (заказы едут дальше, без черновиков) и пробует снова. Когда двигатель падает подряд
несколько раз по-настоящему, пауза длинная — чтобы не долбить API на каждом заказе.

Запрос по кнопке человека — другой случай: он ждёт результата, а не совета нажать ещё раз.
Внутри `patience(...)` такие запросы пережидают перегрузку сами и общую паузу цепочки
не слушаются.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from contextvars import ContextVar
from dataclasses import dataclass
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
PATIENT_WAIT_SEC = 300.0  # сколько запрос по кнопке человека пережидает перегруженную модель
PATIENT_STEP = 30.0  # пауза между попытками, пока модель перегружена
_sleep = asyncio.sleep  # ожидание перегрузки; тесты подменяют


@dataclass
class Patience:
    """Запрос по кнопке человека: перегрузку пережидают, а не отсылают «нажми ещё раз»."""

    budget: float = PATIENT_WAIT_SEC
    on_wait: Callable[[], Awaitable[None]] | None = None  # сказать один раз, что бот ждёт модель
    said: bool = False


_patient: ContextVar[Patience | None] = ContextVar("flbot_patient", default=None)


@asynccontextmanager
async def patience(on_wait: Callable[[], Awaitable[None]] | None = None) -> AsyncIterator[None]:
    """Запросы к модели внутри блока — по кнопке человека: перегрузку они пережидают, а не
    отсылают «нажми ещё раз», и общую паузу цепочки не слушаются — человек ждёт результата.
    on_wait — сказать один раз, что бот ждёт модель."""
    token = _patient.set(Patience(on_wait=on_wait))
    try:
        yield
    finally:
        _patient.reset(token)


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

        Модель не ответила — EngineError; перегружена (пройдёт само) — EngineBusy. Внутри
        `patience` перегрузку пережидают — по PATIENT_STEP секунд, до PATIENT_WAIT_SEC.
        """
        patient = _patient.get()
        if patient is None:
            return await self._chat(messages, tools)
        waited = 0.0
        while True:
            try:
                return await self._chat(messages, tools, insist=True)
            except EngineBusy:
                if waited >= patient.budget:
                    raise
                if not patient.said:
                    patient.said = True
                    if patient.on_wait is not None:
                        await patient.on_wait()
                nap = min(PATIENT_STEP, patient.budget - waited)
                await _sleep(nap)
                waited += nap

    async def _chat(self, messages: list[dict], tools: list[dict] | None, *, insist: bool = False) -> Any:
        """Сам запрос. insist — не считаться с общей паузой после перегрузки: человек ждёт."""
        if self.down_for is not None:
            if self._down_kind == "busy":
                if not insist:
                    raise EngineBusy("модель перегружена, попробуй через пару минут")
            else:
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
