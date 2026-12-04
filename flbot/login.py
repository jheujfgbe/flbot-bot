"""Вход на биржи со своего компьютера — сам бот для этого не нужен.

python -m flbot.login            — выбрать биржу в меню
python -m flbot.login kwork      — сразу нужную (несколько через пробел)

Открывает обычное окно браузера, ждёт, пока человек войдёт, и складывает сессию
в зашифрованный файл data/sessions/<биржа>-<telegram id>.flbot. Файл отправляют боту
в Telegram (перетащить в чат): с ним бот откликается от имени этого аккаунта где угодно,
на сервере в том числе. Пароль знает только биржа — бот его не видит.

Секретов инструменту не нужно: файл шифруется открытым ключом бота из кода, поэтому
его можно ставить на компьютер любого пользователя.
"""

from __future__ import annotations

import asyncio
import subprocess
import sys
import time
from pathlib import Path

from flbot.config import ROOT
from flbot.platforms import session_store
from flbot.platforms.browser import ON_WINDOWS, PLATFORMS, logged_in

DB_PATH = ROOT / "data" / "flbot.db"  # отсюда берём ID владельца — ответ по умолчанию
WAIT_MIN = 10  # сколько ждать, пока человек войдёт
STEP_SEC = 3  # пауза между проверками «уже вошёл?»


async def local_owner() -> int | None:
    """Владелец по локальной базе: его ID — ответ по умолчанию."""
    if not DB_PATH.exists():
        return None
    from flbot.db import Database
    from flbot.telegram.access import OWNER_KEY

    db = await Database.open(DB_PATH)
    try:
        return await db.kv_get(OWNER_KEY)
    finally:
        await db.close()


def probe(context, platform: str) -> bool | None:
    """True — вход уже есть, False — ещё нет, None — окно закрыли."""
    try:
        pages = context.pages
        response = context.request.get(PLATFORMS[platform]["private_url"], timeout=20_000)
    except Exception:  # noqa: BLE001 — окно могли закрыть, сеть могла моргнуть
        try:
            return None if not context.pages else False
        except Exception:  # noqa: BLE001
            return None
    if not pages:
        return None
    return logged_in(platform, response.url) is True


def save(context, platform: str, chat_id: int) -> Path:
    """Сессия, которую отдал браузер, — в зашифрованный файл."""
    user_agent = ""
    for page in reversed(context.pages):
        try:
            user_agent = page.evaluate("navigator.userAgent")
            break
        except Exception:  # noqa: BLE001 — вкладку могли закрыть, берём следующую
            continue
    return session_store.save(platform, chat_id, context.storage_state(), user_agent)


def login(platform: str, chat_id: int) -> Path | None:
    """Окно входа → ждёт → файл сессии. None — не вошёл, окно закрыли или профиль занят."""
    from playwright.sync_api import sync_playwright

    from flbot.platforms.browser_launch import launch_profile

    info = PLATFORMS[platform]
    profile = ROOT / "workspace" / "profiles" / f"{platform}-{chat_id}"
    try:
        with sync_playwright() as playwright:
            context = launch_profile(playwright, profile, headless=False)
            try:
                page = context.pages[0] if context.pages else context.new_page()
                page.goto(info["login_url"], wait_until="domcontentloaded")
                print(
                    f"\nОткрыл окно входа на {info['title']}. Войди как обычно — SMS и капча сами.\n"
                    f"Следить буду сам, раз в {STEP_SEC} сек, до {WAIT_MIN} минут. Окно не закрывай: "
                    "закроешь — придётся начать заново."
                )
                deadline = time.monotonic() + WAIT_MIN * 60
                while time.monotonic() < deadline:
                    time.sleep(STEP_SEC)
                    state = probe(context, platform)
                    if state is None:
                        print(f"⚠ {info['title']}: окно закрыли, вход не выполнен.")
                        return None
                    if state:
                        time.sleep(2)  # браузер доделывает свои дела после входа
                        path = save(context, platform, chat_id)
                        print(f"✅ {info['title']}: вход подтверждён, сессия сложена в файл\n   {path}")
                        return path
                print(f"⏱ {info['title']}: {WAIT_MIN} минут прошли, входа не было.")
                return None
            finally:
                context.close()
    except Exception as exc:  # noqa: BLE001 — человеку нужен текст, а не след
        print(
            f"⚠ Окно {info['title']} не открылось или закрылось раньше времени "
            f"({exc.__class__.__name__})."
        )
        if "profile" in str(exc).lower() or "user data dir" in str(exc).lower():
            print(
                "   Похоже, этот профиль уже открыт в другом окне — закрой окна браузера "
                "этой биржи и запусти снова."
            )
        return None


def ask_chat_id(owner: int | None) -> int:
    default = f" [Enter = {owner}]" if owner else ""
    while True:
        answer = input(f"\nТвой Telegram ID{default}: ").strip()
        if not answer and owner:
            return owner
        if answer.isdigit() and int(answer) > 0:
            return int(answer)
        print("ID — это число. Свой ID написан в боте: панель «🌐 Биржи», последняя строка.")


def ask_platforms() -> list[str]:
    lines = [
        f"  {index}) {info['title']} — {'отклики через бота' if key == 'kwork' else 'только чтение'}"
        for index, (key, info) in enumerate(PLATFORMS.items(), 1)
    ]
    print("\nКуда войти:\n" + "\n".join(lines) + "\n  0) все по очереди")
    numbers = list(PLATFORMS)
    while True:
        answer = input("Номер: ").strip()
        if answer == "0":
            return numbers
        if answer.isdigit() and 1 <= int(answer) <= len(numbers):
            return [numbers[int(answer) - 1]]
        print(f"Введи число от 0 до {len(numbers)}.")


def show_in_folder(paths: list[Path]) -> None:
    """Открыть папку с файлом: его нужно перетащить в чат с ботом."""
    try:
        subprocess.run(["explorer", f"/select,{paths[0]}"], check=False)
    except OSError:
        pass


def main() -> None:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    if not ON_WINDOWS:
        sys.exit("Вход делается с компьютера под Windows: здесь окно браузера не открыть.")
    wanted = [part.lower() for part in sys.argv[1:] if part]
    unknown = [part for part in wanted if part not in PLATFORMS]
    if unknown:
        sys.exit(f"Не знаю биржу: {', '.join(unknown)}. Есть: {', '.join(PLATFORMS)}.")

    print("=" * 50)
    print("  flbot: вход на биржи")
    print("  Открою окно браузера — войди как обычно.")
    print("  Пароль знает только биржа: бот его не видит.")
    print("=" * 50)
    try:
        owner = asyncio.run(local_owner())
    except Exception:  # noqa: BLE001 — без локальной базы просто спрошу ID
        owner = None
    chat_id = ask_chat_id(owner)
    platforms = wanted or ask_platforms()

    made = [path for platform in platforms if (path := login(platform, chat_id))]
    print()
    if not made:
        sys.exit("Файлов сессии нет — нечего отправлять боту. Запусти ещё раз, когда будешь готов войти.")
    print("Осталось одно — передать файлы боту:")
    for path in made:
        print(f"   • {path.name}")
    print(
        "Открою папку с файлом: перетащи его в чат с ботом в Telegram.\n"
        "Бот проверит вход и напишет результат в чате."
    )
    show_in_folder(made)


if __name__ == "__main__":
    main()
