"""Реестр адаптеров бирж: собирает заказы и переживает падение отдельной биржи."""

from __future__ import annotations

import asyncio
import logging
import math
import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx

from flbot.models import Order
from flbot.platforms.base import NoSession, PlatformAdapter, PlatformError
from flbot.platforms.flru import FlruAdapter
from flbot.platforms.freelancercom import FreelancerAdapter
from flbot.platforms.http_utils import FetchError, HttpClient
from flbot.platforms.kwork import KworkAdapter
from flbot.platforms.mql5 import Mql5Adapter
from flbot.platforms.tg_channels import TelegramChannelsAdapter
from flbot.platforms.workzilla import WorkzillaAdapter
from flbot.platforms.zelenka import ZelenkaAdapter

log = logging.getLogger(__name__)

MAX_BACKOFF = timedelta(minutes=60)
NO_SESSION_RETRY = timedelta(minutes=30)  # входа на биржу нет — раз в полчаса: не появился ли
REFUSAL_PATIENCE = 2  # столько отказов биржи подряд пережидаем молча: перечитаем сами
REFUSED_HTTP = frozenset({"403", "429", "500", "502", "503", "504"})  # ответ «сейчас не отдам»
_HTTP_CODE = re.compile(r"\bHTTP (\d{3})\b")


def _http_code(result: BaseException) -> str | None:
    """Код HTTP-ответа в ошибке; ответа не было (сеть, чужое исключение) — None."""
    if isinstance(result, FetchError):
        found = _HTTP_CODE.search(str(result))
        return found.group(1) if found else None
    if isinstance(result, httpx.HTTPStatusError):
        return str(result.response.status_code)
    return None


def failure_of(result: BaseException) -> str:
    """Что писать в журнал о падении биржи. Журнал публичный: слова PlatformError — наши
    собственные, без адресов и cookie; чужая ошибка — только класс, у HTTP-ответа — ещё код:
    по одному «FetchError» не понять, то ли биржа не отдала ленту, то ли сеть пропала."""
    if isinstance(result, PlatformError):
        return str(result)[:160]
    code = _http_code(result)
    return f"{type(result).__name__} HTTP {code}" if code else type(result).__name__


def refusal_of(result: BaseException) -> str | None:
    """HTTP-код, которым биржа сама отказалась отдать ленту: это не поломка бота и не битая
    разметка — страница просто не отдалась в этот раз. Не отказ — None."""
    code = _http_code(result)
    return code if code in REFUSED_HTTP else None


@dataclass
class PlatformStatus:
    adapter: PlatformAdapter
    failures: int = 0
    retry_at: datetime | None = None
    error: str | None = None
    refused: str | None = None  # HTTP-код, которым биржа отказалась отдать ленту: не поломка
    failing_since: datetime | None = None  # когда началась нынешняя серия неудач подряд
    missing: str | None = None  # входа на биржу нет вовсе: не ошибка, только пояснение в строке
    last_count: int | None = None
    last_ok: datetime | None = None  # когда биржу в последний раз удалось прочитать
    prev_ok: datetime | None = None  # когда — в предыдущий раз: заказ, замеченный сейчас, не старше

    def available(self, now: datetime) -> bool:
        return self.retry_at is None or now >= self.retry_at

    def long_refusal(self) -> bool:
        """Отказ биржи затянулся — пора сказать владельцу. Разовый и двойной — не тревога:
        бот перечитывает сам, а строка в «📊 Статус» и так говорит, что происходит."""
        return self.refused is not None and self.failures > REFUSAL_PATIENCE

    def refusal_text(self, now: datetime) -> str:
        """Человеческими словами: как долго биржа не отдаёт заказы и когда следующая попытка."""
        minutes = max(1, int((now - (self.failing_since or now)).total_seconds() // 60))
        wait = self.retry_at - now if self.retry_at is not None else timedelta(0)
        soon = max(1, math.ceil(wait.total_seconds() / 60))
        return (
            f"биржа не отдаёт заказы (HTTP {self.refused}) уже {minutes} мин — попробую ещё раз "
            f"через {soon} мин. Это ответ самой биржи."
        )

    def line(self, now: datetime) -> str:
        title = self.adapter.title
        if self.last_count == 0 and isinstance(self.adapter, TelegramChannelsAdapter):
            return f"· {title}: каналы не заданы (telegram_channels в config/settings.yaml)"
        if self.missing:
            return f"· {title}: {self.missing}"
        if self.retry_at is not None and self.retry_at > now:
            wait = self.retry_at - now
            minutes = max(1, math.ceil(wait.total_seconds() / 60))  # 4 мин 59 с — это «через 5 мин»
            if self.refused:
                return (
                    f"· {title}: биржа сейчас не отдаёт заказы (HTTP {self.refused}) — "
                    f"прочитаю снова через {minutes} мин"
                )
            return f"· {title}: пауза на {minutes} мин после ошибки — {self.error}"
        count = f"{self.last_count} заказов" if self.last_count is not None else "ещё не опрашивалась"
        # пояснение биржи: почему заказов много, а в списке их нет
        remark = getattr(self.adapter, "remark", "")
        return f"· {title}: {count} — {remark}" if remark else f"· {title}: {count}"


class Registry:
    def __init__(
        self,
        http: HttpClient,
        channels: list[str] | None = None,
        kwork_catalog: dict[int, int] | None = None,
        *,
        kwork_quick: list[int] | None = None,
        freelancer_pages: int = 3,
        mql5_pages: int = 2,
        workzilla_profile: Path | None = None,
        workzilla_token: str = "",
        zelenka_pages: int = 2,
    ) -> None:
        self.http = http
        self.statuses = {}
        # Биржи, прочитанные в последнем обходе: по ним видно, что заказ ещё показывают.
        self.fetched: set[str] = set()
        workzilla = (
            [WorkzillaAdapter(http, workzilla_profile, workzilla_token)]
            if workzilla_profile is not None
            else []
        )
        for adapter in (
            FlruAdapter(http),
            KworkAdapter(http, kwork_catalog, quick=kwork_quick),
            TelegramChannelsAdapter(http, channels or []),
            Mql5Adapter(http, pages=mql5_pages),
            FreelancerAdapter(http, pages=freelancer_pages),
            ZelenkaAdapter(http, pages=zelenka_pages),
            *workzilla,
        ):
            self.statuses[adapter.id] = PlatformStatus(adapter)

    def set_owner(self, chat_id: int | None) -> None:
        """Кто владелец бота — тем входом биржа с общей лентой (Workzilla) её и читает."""
        for status in self.statuses.values():
            if hasattr(status.adapter, "owner_id"):
                status.adapter.owner_id = chat_id

    async def fetch_orders(self, quick: bool = False) -> list[Order]:
        """Заказы со всех бирж, которые сейчас в строю. Упавшая биржа получает паузу.

        quick=True — быстрый обход: читаются только биржи, умеющие отдавать самое новое
        (первые страницы каталога); остальные ждут полного обхода.
        """
        now = datetime.now(UTC)
        active = [
            status
            for status in self.statuses.values()
            if status.available(now) and (not quick or status.adapter.quick)
        ]
        calls = [
            status.adapter.fetch_orders(quick=True)
            if quick and status.adapter.quick
            else status.adapter.fetch_orders()
            for status in active
        ]
        results = await asyncio.gather(*calls, return_exceptions=True)
        orders: list[Order] = []
        self.fetched = set()
        for status, result in zip(active, results, strict=True):
            if isinstance(result, NoSession):
                # Входа на биржу нет вовсе — не сбой: без журнала и тревоги, только строка статуса.
                status.failures = 0
                status.retry_at = now + NO_SESSION_RETRY
                status.error = None
                status.refused = None
                status.failing_since = None
                status.missing = str(result)[:200]
            elif isinstance(result, BaseException):
                log.warning("%s не прочиталась: %s", status.adapter.title, failure_of(result))
                status.failures += 1
                status.error = str(result)[:200]
                status.refused = refusal_of(result)
                status.failing_since = status.failing_since or now
                status.missing = None
                status.retry_at = now + min(timedelta(minutes=5 * 2 ** (status.failures - 1)), MAX_BACKOFF)
            else:
                status.failures = 0
                status.retry_at = None
                status.error = None
                status.refused = None
                status.failing_since = None
                status.missing = None
                status.last_count = len(result)
                status.prev_ok, status.last_ok = status.last_ok, now
                self.fetched.add(status.adapter.id)
                orders.extend(result)
        return orders

    def fresh_window(self, platform: str) -> float | None:
        """Сколько секунд прошло между двумя последними удачными чтениями биржи: заказ, замеченный
        в последнем из них, появился не раньше. None — биржа прочитана впервые или с перебоем."""
        status = self.statuses.get(platform)
        if status is None or status.prev_ok is None or status.last_ok is None:
            return None
        return (status.last_ok - status.prev_ok).total_seconds()

    def report(self) -> str:
        now = datetime.now(UTC)
        return "\n".join(status.line(now) for status in self.statuses.values())
