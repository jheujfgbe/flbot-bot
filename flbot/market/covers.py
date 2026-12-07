"""Обложка кворка и картинки для портфолио — рисуются кодом: HTML-страница, снятая браузером.

Обложка нужна минимум 660×440; делаем 1320×880, чтобы на retina смотрелась чётко.
"""

from __future__ import annotations

import hashlib
import html
from pathlib import Path

COVER_SIZE = {"width": 1320, "height": 880}
# (начало градиента, конец градиента, текст, плашка, текст на плашке)
PALETTES = (
    ("#0f172a", "#1d4ed8", "#ffffff", "#22c55e", "#052e16"),  # ночное небо → синий
    ("#064e3b", "#059669", "#ffffff", "#fde047", "#422006"),  # хвоя → изумруд
    ("#4c1d95", "#7c3aed", "#ffffff", "#fb923c", "#431407"),  # фиолет → аметист
    ("#7f1d1d", "#dc2626", "#ffffff", "#fef3c7", "#78350f"),  # бордо → алый
    ("#0c4a6e", "#0284c7", "#ffffff", "#fdba74", "#7c2d12"),  # глубина → небо
    ("#1c1917", "#57534e", "#fafaf9", "#a3e635", "#1a2e05"),  # графит → камень
)


def _escape(text: object) -> str:
    return html.escape(str(text or ""), quote=True)


def palette(seed: str) -> tuple[str, str, str, str, str]:
    """Раскраска обложки: стабильная для одного кворка и разная у разных."""
    number = int(hashlib.sha1(seed.encode("utf-8")).hexdigest(), 16) % len(PALETTES)
    return PALETTES[number]


def cover_html(draft) -> str:
    dark, light, text, chip, chip_text = palette(draft.title)
    tag = _escape(draft.cover_tag or draft.type.upper())
    title = _escape(draft.cover_title or draft.title)
    subtitle = _escape(draft.cover_subtitle or draft.volume)
    terms = " · ".join(
        part
        for part in (
            f"{draft.price:,} ₽".replace(",", " ") if draft.price else "",
            f"{draft.days} дн." if draft.days else "",
        )
        if part
    )
    width, height = COVER_SIZE["width"], COVER_SIZE["height"]
    # Длинное название (осталось без короткого заголовка обложки) — мельче, чтобы влезло в две строки
    heading = draft.cover_title or draft.title
    size = 92 if len(heading) <= 34 else 74 if len(heading) <= 50 else 60
    return f"""<!doctype html><html><head><meta charset="utf-8"><style>
    body {{ margin:0; width:{width}px; height:{height}px; overflow:hidden; box-sizing:border-box;
      font-family:'Segoe UI','Helvetica Neue',Arial,sans-serif; color:{text};
      background:linear-gradient(135deg,{dark} 0%,{light} 100%);
      display:flex; flex-direction:column; justify-content:center; padding:0 96px }}
    .orb {{ position:absolute; border-radius:50%; background:rgba(255,255,255,.07) }}
    .a {{ width:620px; height:620px; right:-160px; top:-200px }}
    .b {{ width:420px; height:420px; right:120px; bottom:-220px }}
    .tag {{ position:relative; font-size:40px; letter-spacing:4px; opacity:.85; font-weight:600 }}
    h1 {{ position:relative; font-size:{size}px; line-height:1.1; margin:28px 0 22px; font-weight:800;
      max-width:1050px }}
    p {{ position:relative; font-size:42px; line-height:1.3; opacity:.92; margin:0; max-width:980px }}
    .chip {{ position:relative; margin-top:54px; display:inline-block; width:max-content;
      font-size:38px; font-weight:700; background:{chip}; color:{chip_text};
      padding:18px 40px; border-radius:999px }}
    </style></head><body><div class="orb a"></div><div class="orb b"></div>
    <div class="tag">{tag}</div><h1>{title}</h1><p>{subtitle}</p><div class="chip">{_escape(terms)}</div>
    </body></html>"""


def render_cover(browser, draft, target: Path) -> Path:
    """Снять обложку в PNG. Браузер — уже запущенный Playwright; файл перезаписывается."""
    target.parent.mkdir(parents=True, exist_ok=True)
    page = browser.new_page(viewport=COVER_SIZE)
    try:
        page.set_content(cover_html(draft), wait_until="load")
        page.screenshot(path=str(target), type="png")
    finally:
        page.close()
    return target


def render_cover_sync(draft, target: Path) -> Path:
    """То же из отдельного потока: сам запускает и закрывает браузер."""
    from playwright.sync_api import sync_playwright

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        try:
            return render_cover(browser, draft, target)
        finally:
            browser.close()
