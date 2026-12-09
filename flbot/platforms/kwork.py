"""Kwork: каталог заказов по категориям, через headless Edge.

Прямой HTTP-запрос к каталогу капчится, а страница в браузере отдаёт серверный HTML
с карточками заказов. Адреса фильтров — https://kwork.ru/projects?c=<id>&page=<номер>;
id категорий лежат в config/settings.yaml. Форма карточки проверена пробником
probes/discover_kwork.py.
"""

from __future__ import annotations

import asyncio
import re
import time
from datetime import datetime, timedelta, timezone
from typing import ClassVar

from flbot.models import Order
from flbot.platforms.base import PlatformAdapter, PlatformError
from flbot.platforms.browser_launch import launch_browser
from flbot.platforms.http_utils import HttpClient

CATALOG = "https://kwork.ru/projects"
PAGE_PAUSE = 2.0  # секунд между загрузками страниц каталога

_JS_EXTRACT = """
() => {
    // Данные проектов, вложенные в саму страницу: время публикации и файлы заказчика
    const wants = ((window.stateData || {}).wants) || [];
    const byId = new Map(wants.map((want) => [String(want.id), want]));
    return Array.from(document.querySelectorAll('.want-card')).map(card => {
    const pick = (selector) => card.querySelector(selector);
    const text = (element) => element ? element.textContent.replace(/\\s+/g, ' ').trim() : '';
    const link = pick('.wants-card__header-title a');
    const full = pick('.wants-card__description-text div[style="display: none;"]');
    const buyer = pick('.want-payer-statistic a[href*="/user/"]');
    const id = link ? ((link.getAttribute('href') || '').match(/projects\\/(\\d+)/) || [])[1] : null;
    const want = id ? byId.get(id) : null;
    return {
        href: link ? link.getAttribute('href') : null,
        title: link ? link.textContent.trim() : null,
        description: full ? full.textContent.trim() : text(pick('.wants-card__description-text')),
        price: text(pick('.wants-card__price')),
        price_max: text(pick('.wants-card__description-higher-price')),
        client: buyer ? buyer.getAttribute('href') : '',
        stats: Array.from(card.querySelectorAll('.want-card__statistic-item')).map(text),
        informers: Array.from(card.querySelectorAll('.want-card__informers-row span')).map(text),
        published: want ? (want.date_active || want.date_create || null) : null,
        files: want && Array.isArray(want.files)
            ? want.files.map((file) => ({
                name: file.fname || '',
                url: file.url || '',
                size: Number(file.size) || 0,
              }))
            : [],
    };
    });
}
"""

_AMOUNT = re.compile(r"\d(?:[\d\s\xa0]*\d)?")
_FIELD = re.compile(
    r"Размещено проектов на бирже:\s*(?P<client_projects>\d+)"
    r"|Нанято:\s*(?P<client_hired_pct>\d+)%"
    r"|Предложений:\s*(?P<offers>\d+)"
)
_TIME_LEFT = re.compile(r"Осталось:\s*(?:(\d+)\s*д\.\s*)?(?:(\d+)\s*ч\.\s*)?(?:(\d+)\s*мин\.)?")
# Заголовок каталога всегда один и тот же — название категории берём из этого списка.
CATEGORY_TITLES = {
    5: "Тексты и переводы",
    7: "Аудио, видео, съемка",
    11: "Разработка и IT",
    15: "Дизайн",
    17: "SEO и трафик",
    45: "Соцсети и маркетинг",
    83: "Бизнес и жизнь",
}
# Категории, где бот способен выполнить заказ сам; id подкатегорий — из дерева на kwork.ru/projects.
DOABLE_CATEGORIES = {
    37: "Создание сайта",
    38: "Доработка и настройка сайта",
    39: "Мобильные приложения",
    41: "Скрипты, боты и mini apps",
    56: "Статистика и аналитика",
    71: "Семантическое ядро",
    73: "Тексты и наполнение сайта",
    74: "Продающие и бизнес-тексты",
    79: "Верстка",
    80: "Десктоп программирование",
    81: "Юзабилити, тесты и помощь",
    113: "Базы данных и клиентов",
    235: "Резюме и вакансии",
    255: "Сервера и хостинг",
    270: "Презентации и инфографика",
}
CATEGORY_TITLES |= DOABLE_CATEGORIES

KWORK_TZ = timezone(timedelta(hours=3))  # Kwork отдаёт время публикации проектов по Москве
FILE_MAX_BYTES = 15 * 1024 * 1024  # файл заказчика больше — исполнитель его не получит


def _published(text: str | None) -> datetime | None:
    """Когда проект появился на бирже: Kwork пишет его без зоны, по московскому времени."""
    try:
        return datetime.strptime(text or "", "%Y-%m-%d %H:%M:%S").replace(tzinfo=KWORK_TZ)
    except ValueError:
        return None


def order_files(raw: dict) -> list[dict]:
    """Файлы заказчика, приложенные к заказу на Kwork: [{name, url, size}]."""
    return [
        {
            "name": str(item.get("name") or "файл"),
            "url": str(item.get("url")),
            "size": int(item.get("size") or 0),
        }
        for item in (raw or {}).get("files") or []
        if isinstance(item, dict) and item.get("url")
    ]


def _amount(text: str) -> float | None:
    match = _AMOUNT.search(text or "")
    return float(match.group(0).replace("\xa0", "").replace(" ", "")) if match else None


def parse_card(row: dict, category: int | None = None) -> Order | None:
    """Одна карточка каталога → заказ. None, если в карточке нет ссылки на проект."""
    match = re.search(r"/projects/(\d+)", row.get("href") or "")
    title = (row.get("title") or "").strip()
    if not match or not title:
        return None
    desired = _amount(row.get("price"))
    allowed = _amount(row.get("price_max"))
    # «Желаемый бюджет» — то, что хочет заказчик; «допустимый» — потолок, который он готов дать.
    budget_max = allowed if allowed and desired and allowed > desired else desired
    meta = " ".join([*row.get("stats", []), *row.get("informers", [])])
    raw = {found.lastgroup: int(found.group(found.lastgroup)) for found in _FIELD.finditer(meta)}
    left = _TIME_LEFT.search(meta)
    if left and any(left.groups()):
        days, hours, minutes = (int(part or 0) for part in left.groups())
        raw["minutes_left"] = (days * 24 + hours) * 60 + minutes
    files = order_files(row)
    if files:
        raw["files"] = files
    client = re.search(r"/user/(\d+)", row.get("client") or "")
    return Order(
        platform=KworkAdapter.id,
        external_id=match.group(1),
        title=title,
        description=(row.get("description") or "").strip(),
        url=f"https://kwork.ru/projects/{match.group(1)}",
        budget_min=desired,
        budget_max=budget_max,
        currency="RUB" if desired is not None else None,
        category=CATEGORY_TITLES.get(category, f"Kwork · категория {category}"),
        client_name=client.group(1) if client else "",
        published_at=_published(row.get("published")),
        free_to_reply=True,
        raw=raw,
    )


class KworkAdapter(PlatformAdapter):
    id: ClassVar[str] = "kwork"
    title: ClassVar[str] = "Kwork"
    quick: ClassVar[bool] = True  # первые страницы каталога — для быстрого обхода

    def __init__(
        self,
        http: HttpClient,
        catalog: dict[int, int] | None = None,
        headless: bool = True,
        quick: list[int] | None = None,
    ) -> None:
        super().__init__(http)
        self.headless = headless
        # id категории → сколько страниц каталога читать за один опрос
        self.catalog = catalog if catalog is not None else {11: 1}
        # Категории быстрого обхода; пусто — первые страницы всех категорий каталога.
        self.quick = quick or []

    async def fetch_orders(self, quick: bool = False) -> list[Order]:
        """quick=True — быстрый обход: только первые страницы, самое новое."""
        pages = await asyncio.to_thread(self._fetch_pages, quick)
        orders = []
        for category, cards in pages:
            orders.extend(
                order for order in (parse_card(card, category) for card in cards) if order is not None
            )
        return orders

    def plan(self, quick: bool = False) -> list[tuple[int, int]]:
        """Какие страницы каталога грузить: (категория, номер)."""
        plan = []
        for category, depth in self.catalog.items():
            if quick:
                if not self.quick or category in self.quick:
                    plan.append((category, 1))
            else:
                plan.extend((category, number) for number in range(1, depth + 1))
        return plan

    def _fetch_pages(self, quick: bool = False) -> list[tuple[int, list[dict]]]:
        """Синхронная часть: у Playwright свой цикл событий, ей нужен отдельный поток.

        Не загрузившаяся категория пропускается: одна не должна глушить остальные.
        """
        from playwright.sync_api import Error as PlaywrightError
        from playwright.sync_api import sync_playwright

        plan = self.plan(quick)
        pages: list[tuple[int, list[dict]]] = []
        failures: list[str] = []
        # Категория, у которой не загрузилась страница: остальные её страницы пропускаем.
        broken: set[int] = set()
        if not plan:
            return pages
        with sync_playwright() as p:
            browser = launch_browser(p, headless=self.headless)
            page = browser.new_page(locale="ru-RU", viewport={"width": 1366, "height": 900})
            for category, number in plan:
                if category in broken:
                    continue
                try:
                    pages.append(self._load(page, category, number))
                except PlaywrightError as exc:
                    failures.append(f"категория {category}, стр. {number}: {exc.__class__.__name__}")
                    broken.add(category)
                time.sleep(PAGE_PAUSE // 2 if quick else PAGE_PAUSE)
            browser.close()
        if failures and len(broken) == len({category for category, _ in plan}):
            raise PlatformError(f"Kwork: каталог не загрузился ({failures[0]})")
        return pages

    @staticmethod
    def _load(page, category: int, number: int) -> tuple[int, list[dict]]:
        url = f"{CATALOG}?c={category}&page={number}"
        page.goto(url, wait_until="domcontentloaded", timeout=60_000)
        # Список есть даже в пустой категории; его отсутствие — значит, страница не та.
        page.wait_for_selector(".project-list", timeout=20_000)
        return category, page.evaluate(_JS_EXTRACT)
