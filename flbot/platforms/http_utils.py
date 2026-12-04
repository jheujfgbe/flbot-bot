"""Вежливый HTTP-клиент: заголовок обычного браузера, таймауты, повторы с паузой."""

from __future__ import annotations

import asyncio

import httpx

BROWSER_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36 Edg/131.0.0.0"
)
RETRY_STATUS = {429, 500, 502, 503, 504}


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
        """GET с повторами на перегрузке; всё, что не 200, считает ошибкой."""
        error: FetchError | None = None
        for attempt in range(self.retries + 1):
            try:
                response = await self._client.get(url)
                if response.status_code == 200:
                    return response.text
                error = FetchError(f"HTTP {response.status_code}")
                if response.status_code not in RETRY_STATUS:
                    break
            except httpx.HTTPError as exc:
                error = FetchError(exc.__class__.__name__)
            await asyncio.sleep(2 * (attempt + 1))
        raise FetchError(f"{error} — {url}")

    async def aclose(self) -> None:
        await self._client.aclose()
