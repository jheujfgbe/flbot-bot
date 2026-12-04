"""Единый запуск браузера: на компьютере — установленный Edge или Chrome, на сервере — Chromium.

Windows: берётся Edge или Chrome по стандартным путям (канал Playwright); не нашлось —
встроенный Chromium из Playwright. На Linux-сервере — он же. Профиль браузера на сервер
не переносится (cookies зашифрованы ключом Windows), поэтому сессии ездят зашифрованными
файлами — см. session_store и session_window ниже.
"""

from __future__ import annotations

import os
import platform
from contextlib import contextmanager
from pathlib import Path

IS_WINDOWS = platform.system() == "Windows"
VIEWPORT = {"width": 1366, "height": 900}  # размер окна как у обычного монитора

EDGE_CANDIDATES = (
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    r"%LOCALAPPDATA%\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe",
)


def browser_path() -> str | None:
    """Edge или Chrome на Windows: путь с раскрытыми переменными окружения."""
    for candidate in EDGE_CANDIDATES:
        expanded = Path(os.path.expandvars(candidate))
        if expanded.exists():
            return str(expanded)
    return None


def browser_channel() -> str | None:
    """Канал Playwright: 'msedge', 'chrome' или None — встроенный Chromium."""
    if not IS_WINDOWS:
        return None
    path = (browser_path() or "").lower().replace("/", "\\")
    name = path.rsplit("\\", 1)[-1]
    if name == "msedge.exe":
        return "msedge"
    if name == "chrome.exe":
        return "chrome"
    return None


def bundled_chromium_path() -> str | None:
    """Встроенный Chromium Playwright: запасной браузер там, где нет ни Edge, ни Chrome."""
    try:
        from playwright.sync_api import sync_playwright

        with sync_playwright() as playwright:
            path = Path(playwright.chromium.executable_path)
    except Exception:  # noqa: BLE001 — Playwright мог не установиться
        return None
    return str(path) if path.exists() else None


def _options(headless: bool) -> dict:
    options: dict = {"headless": headless}
    channel = browser_channel()
    if channel:
        options["channel"] = channel
    return options


def launch_browser(playwright, *, headless: bool = True):
    """Обычный браузер без профиля: чтение каталогов, доступных без входа."""
    return playwright.chromium.launch(**_options(headless))


def launch_profile(playwright, profile_dir: Path | str, *, headless: bool = True):
    """Браузер с постоянным профилем: сессии бирж, отправка откликов."""
    Path(profile_dir).mkdir(parents=True, exist_ok=True)
    return playwright.chromium.launch_persistent_context(str(profile_dir), **_options(headless))


def launch_profile_viewport(playwright, profile_dir: Path | str, *, headless: bool = True):
    """То же, что launch_profile, с размером окна как у обычного монитора."""
    Path(profile_dir).mkdir(parents=True, exist_ok=True)
    options = {"viewport": VIEWPORT, **_options(headless)}
    return playwright.chromium.launch_persistent_context(str(profile_dir), **options)


@contextmanager
def session_window(playwright, session: dict, *, headless: bool = True):
    """Браузер с переносимой сессией из файла: cookies и localStorage берутся из session['state'].

    Работает на любой машине, где стоит Chromium, — на сервере тоже. Открывшему контекст
    хватает закрыть: браузер закрывается вместе с ним.
    """
    browser = playwright.chromium.launch(**_options(headless))
    try:
        context = browser.new_context(
            storage_state=session["state"],
            user_agent=session.get("user_agent") or None,
            viewport=VIEWPORT,
            locale="ru-RU",
        )
        try:
            yield context
        finally:
            context.close()
    finally:
        browser.close()
