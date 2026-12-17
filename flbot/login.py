"""Вход на биржи со своего компьютера — сам бот для этого не нужен.

python -m flbot.login            — выбрать биржу в меню
python -m flbot.login kwork      — сразу нужную (несколько через пробел)

Открывает обычное окно браузера, ждёт, пока человек войдёт, и складывает сессию
в зашифрованный файл data/sessions/<биржа>-<telegram id>.flbot. Файл отправляют боту
в Telegram (перетащить в чат): с ним бот откликается от имени этого аккаунта где угодно,
на сервере в том числе. Пароль знает только биржа — бот его не видит.

Секретов инструменту не нужно: файл шифруется открытым ключом бота из кода, поэтому
его можно ставить на компьютер любого пользователя.

Работает на Windows (установщик SETUP-PC.bat) и на macOS (SETUP-MAC.command): окно
браузера, ожидание входа и папка с файлом — на каждой системе своими средствами.
"""

from __future__ import annotations

import asyncio
import os
import select
import subprocess
import sys
import time
from pathlib import Path

from flbot.config import ROOT
from flbot.platforms import session_store
from flbot.platforms.browser import ON_MAC, ON_WINDOWS, PLATFORMS, logged_in

DB_PATH = ROOT / "data" / "flbot.db"  # отсюда берём ID владельца — ответ по умолчанию
WAIT_MIN = 10  # сколько ждать, пока человек войдёт
STEP_SEC = 3  # пауза между проверками «уже вошёл?»
IN, CLOSED, FORCED, TIMEOUT = "in", "closed", "forced", "timeout"  # чем кончилось ожидание
clock, sleep = time.monotonic, time.sleep  # своими именами: тесты их подменяют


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


def look(context, platform: str) -> tuple[bool | None, str]:
    """(вход уже есть?, адрес, на котором оказалась закрытая страница). None — окно закрыли."""
    try:
        pages = context.pages
        response = context.request.get(PLATFORMS[platform]["private_url"], timeout=20_000)
    except Exception:  # noqa: BLE001 — окно могли закрыть, сеть могла моргнуть
        try:
            closed = not context.pages
        except Exception:  # noqa: BLE001
            closed = True
        return (None if closed else False), ""
    if not pages:
        return None, ""
    return logged_in(platform, response.url) is True, response.url


def probe(context, platform: str) -> bool | None:
    """True — вход уже есть, False — ещё нет, None — окно закрыли."""
    return look(context, platform)[0]


def enter_pressed() -> bool:
    """В окне программы нажали Enter: человек сам подтверждает вход, когда биржа молчит."""
    try:
        if not ON_WINDOWS:
            return _enter_posix()
        import msvcrt

        if not msvcrt.kbhit():
            return False
        return msvcrt.getwch() in ("\r", "\n")
    except Exception:  # noqa: BLE001 — окна консоли может не быть
        return False


def _enter_posix() -> bool:
    """Терминал macOS: ждать нельзя — окно входа живёт в этом же потоке, — поэтому читаем
    только то, что уже набрано. Строка целиком (с текстом или пустая) считается Enter."""
    if not sys.stdin.isatty():
        return False
    if not select.select([sys.stdin], [], [], 0)[0]:
        return False
    typed = os.read(sys.stdin.fileno(), 256)
    return b"\n" in typed or b"\r" in typed


def wait_login(context, platform: str, *, minutes: int = WAIT_MIN) -> tuple[str, str]:
    """Ждёт входа в открытом окне: (чем кончилось, последний адрес закрытой страницы).

    IN — биржа подтвердила вход; CLOSED — окно закрыли; FORCED — человек нажал Enter и
    подтверждает вход сам (биржа открыла адрес, которого нет в таблице); TIMEOUT — время вышло.
    """
    deadline = clock() + minutes * 60
    last = ""
    while clock() < deadline:
        sleep(STEP_SEC)
        state, last = look(context, platform)
        if state is None:
            return CLOSED, last
        if state:
            sleep(2)  # браузер доделывает свои дела после входа
            return IN, last
        if enter_pressed():
            return FORCED, last
    return TIMEOUT, last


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


def _timeout_text(platform: str, last: str) -> str:
    title = PLATFORMS[platform]["title"]
    if logged_in(platform, last) is False:
        return (
            f"⏱ {title}: {WAIT_MIN} минут прошли, входа не было — биржа всё это время показывала "
            "форму входа. Загляни в окно: не отвергла ли биржа пароль, не ждёт ли капча — "
            "и запусти снова."
        )
    return (
        f"⏱ {title}: {WAIT_MIN} минут прошли. Закрытая страница открывала адрес {last[:90]} — "
        "это не форма входа и не тот адрес, которого я жду. Если в окне ты уже вошёл, запусти "
        "снова и нажми Enter в этом окне программы: сохраню файл, а вход проверит сам бот."
    )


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
                    f"\nОткрыл окно входа на {info['title']} — {info['note']}.\n"
                    f"Войди как обычно — SMS и капча сами. Следить буду сам, раз в {STEP_SEC} сек, "
                    f"до {WAIT_MIN} минут. Окно не закрывай: закроешь — вход не засчитаю.\n"
                    "Если через минуту после входа файл так и не появился, а в окне ты уже "
                    "вошёл — нажми Enter здесь: сохраню файл, вход проверит сам бот."
                )
                outcome, last = wait_login(context, platform)
                if outcome == CLOSED:
                    print(f"⚠ {info['title']}: окно закрыли, вход не выполнен.")
                    return None
                if outcome == TIMEOUT:
                    print(_timeout_text(platform, last))
                    return None
                path = save(context, platform, chat_id)
                if outcome == FORCED:
                    print(
                        f"✅ {info['title']}: сохраняю по твоему Enter — вход проверит сам бот, "
                        f"когда получит файл.\n   {path}"
                    )
                else:
                    print(f"✅ {info['title']}: вход подтверждён, сессия сложена в файл\n   {path}")
                return path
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
        f"  {index}) {info['title']} — {info['note']}"
        for index, info in enumerate(PLATFORMS.values(), 1)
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
        if ON_MAC:
            subprocess.run(["open", "-R", str(paths[0])], check=False)  # Finder выделяет файл
        else:
            subprocess.run(["explorer", f"/select,{paths[0]}"], check=False)
    except OSError:
        pass


def main() -> None:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    if not ON_WINDOWS and not ON_MAC:
        sys.exit("Вход делается с компьютера под Windows или macOS: здесь окно браузера не открыть.")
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
