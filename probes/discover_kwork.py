"""Ищет, каким запросом kwork.ru загружает каталог заказов.

Открывает каталог в Edge, записывает все JSON-ответы сети в workspace/kwork_network.json
и печатает сводку: адреса запросов и структуру ответов. Ничего не отправляет и не логинится.
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

from playwright.async_api import async_playwright

CATALOG = "https://kwork.ru/projects"
OUT = Path("workspace/kwork_network.json")
PAGE = Path("workspace/kwork_page.html")
MAX_BODY = 400_000


def _shape(value, depth=0):
    """Краткое описание структуры JSON: ключи и длины списков, без самих данных."""
    if isinstance(value, dict):
        if depth >= 2:
            return f"dict({len(value)})"
        return {key: _shape(item, depth + 1) for key, item in list(value.items())[:25]}
    if isinstance(value, list):
        return [f"list({len(value)})", _shape(value[0], depth + 1) if value else None]
    return type(value).__name__


async def record(headless: bool) -> list[dict]:
    hits: list[dict] = []
    async with async_playwright() as p:
        browser = await p.chromium.launch(channel="msedge", headless=headless)
        context = await browser.new_context(locale="ru-RU", viewport={"width": 1366, "height": 900})
        page = await context.new_page()

        async def on_response(response) -> None:
            if "json" not in response.headers.get("content-type", ""):
                return
            try:
                body = await response.text()
            except Exception:
                return
            hits.append(
                {
                    "url": response.url,
                    "method": response.request.method,
                    "post_data": response.request.post_data,
                    "status": response.status,
                    "body": body[:MAX_BODY],
                }
            )

        page.on("response", lambda response: asyncio.create_task(on_response(response)))
        await page.goto(CATALOG, wait_until="domcontentloaded", timeout=60_000)
        await page.wait_for_timeout(8_000)
        PAGE.write_text(await page.content(), encoding="utf-8")
        print(f"[headless={headless}] title: {await page.title()}")
        await browser.close()
    return hits


async def main() -> None:
    OUT.parent.mkdir(parents=True, exist_ok=True)
    for headless in (True, False):
        try:
            hits = await record(headless)
        except Exception as exc:  # noqa: BLE001 — пробник печатает любую ошибку и идёт дальше
            print(f"[headless={headless}] не открылось: {exc!r}")
            continue
        OUT.write_text(json.dumps(hits, ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"[headless={headless}] JSON-ответов: {len(hits)}")
        for hit in hits:
            try:
                shape = _shape(json.loads(hit["body"]))
            except ValueError:
                shape = "не JSON"
            print(f"\n{hit['method']} {hit['status']} {hit['url'][:160]}")
            if hit["post_data"]:
                print(f"  body: {hit['post_data'][:300]}")
            print(f"  {json.dumps(shape, ensure_ascii=False)[:900]}")
        if hits:
            return
    sys.exit("Kwork не отдал ни одного JSON-ответа")


if __name__ == "__main__":
    asyncio.run(main())
