"""Проверяет с этой машины, какие биржи отдают заказы без входа.

Ничего не отправляет. Ответы складывает в workspace/probe/, в консоль — таблицу.
"""

from __future__ import annotations

import asyncio
import re
import sys
from pathlib import Path

import httpx

from flbot.platforms.http_utils import BROWSER_UA

OUT = Path("workspace/probe")

# (имя, адрес, чем отличается заказ в ответе)
CANDIDATES: list[tuple[str, str, str]] = [
    ("flru_rss", "https://www.fl.ru/rss/all.xml", r"<item>"),
    ("kwork", "https://kwork.ru/projects", r'kwork-card|want-card|class="[^"]*card'),
    ("freelance_projects", "https://freelance.ru/projects/", r"проект|бюджет"),
    ("freelance_rss", "https://freelance.ru/rss/projects.xml", r"<item>"),
    ("weblancer", "https://www.weblancer.net/jobs/", r"page-content-item|бюджет"),
    ("weblancer_rss", "https://www.weblancer.net/jobs/rss/", r"<item>"),
    # лента Workzilla — только с входом, поэтому здесь страница входа в кабинет
    ("workzilla_login", "https://client.work-zilla.com/account/login", r"вход|email"),
    ("hh", "https://api.hh.ru/vacancies?text=фриланс&per_page=5", r'"items"'),
    ("mql5", "https://www.mql5.com/ru/job", r"job-item|бюджет"),
    ("freelancercom", "https://www.freelancer.com/jobs/", r"JobSearchCard|project"),
    ("youdo", "https://youdo.com/tasks/", r"task|задани"),
    ("tg_preview", "https://t.me/s/telegram", r"tgme_widget_message"),
]

BLOCK_MARKERS = (
    "captcha",
    "cf-chl",
    "just a moment",
    "attention required",
    "доступ ограничен",
    "робот",
    "403 forbidden",
    "access denied",
)


async def probe(client: httpx.AsyncClient, name: str, url: str, marker: str) -> str:
    try:
        response = await client.get(url)
    except httpx.HTTPError as exc:
        return f"{name:20} ОШИБКА     {exc.__class__.__name__}"
    text = response.text
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / f"{name}.txt").write_text(text[:300_000], encoding="utf-8")
    lowered = text[:20_000].lower()
    blocked = next((m for m in BLOCK_MARKERS if m in lowered), None)
    found = len(re.findall(marker, text, flags=re.I))
    status = "блок" if blocked and found == 0 else "есть" if found else "нет"
    return (
        f"{name:20} {status:10} HTTP {response.status_code} · {len(text):>8} байт · "
        f"совпадений {found}" + (f" · {blocked}" if blocked else "")
    )


async def main() -> None:
    async with httpx.AsyncClient(
        headers={"User-Agent": BROWSER_UA, "Accept-Language": "ru-RU,ru;q=0.9,en;q=0.6"},
        timeout=30,
        follow_redirects=True,
    ) as client:
        lines = await asyncio.gather(*(probe(client, *candidate) for candidate in CANDIDATES))
    print("\n".join(lines))
    print(f"\nОтветы лежат в {OUT}/")
    return None


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    asyncio.run(main())
