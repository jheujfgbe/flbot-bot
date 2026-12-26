"""Вежливый HTTP-клиент: заголовок обычного браузера, таймауты, повторы с паузой."""

from __future__ import annotations

import asyncio
import logging

import httpx

log = logging.getLogger(__name__)

BROWSER_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36 Edg/131.0.0.0"
)
# 403 — тоже повтор: с сервера биржи отказывают выборочно (FL.ru отвечала 403 одному запросу
# и 200 соседним), так что короткий повтор чаще выручает, чем ждёт своей очереди.
RETRY_STATUS = {403, 429, 500, 502, 503, 504}


class FetchError(Exception):
    """Лента или страница не отдались."""


class HttpClient:
    def __init__(self, retries: int = 2, timeout: float = 30.0) -> None:
        self.retries = retries
        self._client = httpx.AsyncClient(
            headers={"User-Agent": BROWSER_UA, "Accept-Language": "ru-RU,ru;q=0.9,en;q=0.6"},
            timeout=timeout,
            follow_redirects=True,
        )

    async def get_text(self, url: str) -> str:
        """GET с повторами на перегрузке и отказе; всё, что не 200, считает ошибкой."""
        error: FetchError | None = None
        refused = 0
        for attempt in range(self.retries + 1):
            try:
                response = await self._client.get(url)
                if response.status_code == 200:
                    if refused:
                        # в журнал — только имя сайта: адреса с параметрами там не место
                        log.info(
                            "биржа отказала (HTTP %s), повтором отдалась: %s", refused, httpx.URL(url).host
                        )
                    return response.text
                error = FetchError(f"HTTP {response.status_code}")
                if response.status_code not in RETRY_STATUS:
                    break
                refused = response.status_code
            except httpx.HTTPError as exc:
                error = FetchError(exc.__class__.__name__)
            await asyncio.sleep(2 * (attempt + 1))
        raise FetchError(f"{error} — {url}")

    async def aclose(self) -> None:
        await self._client.aclose()
