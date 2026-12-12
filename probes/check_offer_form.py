"""Живая проверка формы отклика Kwork — тем же маршрутом, что ходит бот, но БЕЗ отправки.

    python -m probes.check_offer_form              четыре заказа из каталога
    python -m probes.check_offer_form 1234567:14   свой заказ и срок (дней)

Страница заказа → «Предложить услугу» → форма → заполнение (описание, цена, срок из списка,
название, если поле есть). Кнопку «Предложить» скрипт не нажимает никогда: после заполнения
страница просто закрывается, отклик никуда не уходит.

Вход на Kwork — вход владельца из последнего сохранения состояния сервера (ветка state); токен
читается из .env и никуда не выводится. Снимки заполненных форм — во временной папке flbot_check/form.
"""

from __future__ import annotations

import io
import os
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from flbot.platforms import browser, session_store, vault  # noqa: E402
from flbot.platforms.browser_launch import VIEWPORT  # noqa: E402

OUT = Path(tempfile.gettempdir()) / "flbot_check" / "form"
STATE_BRANCH = "state"
ORDERS = 4  # сколько заказов из каталога проверять по умолчанию: меньше — бережём вход владельца
DEADLINES = (2, 14, 5, 7)  # «2 недели» биржа хранит как «14 дней» — проверяем оба написания
COMMENT = (
    "Здравствуйте! Соберу из каталога таблицу с товарами: название, цена, наличие и ссылка "
    "на карточку. Один момент учту сразу: каталог подгружает список частями, поэтому заберу "
    "данные запросами, с паузами между обращениями.\n\n"
    "Пишу парсеры на Python, такие выгрузки делаю в pandas. Работу сдам за два дня. "
    "В таблице нужны все разделы каталога или только выбранные?"
)
CARDS_JS = """
() => [...document.querySelectorAll('.want-card')].map(card => {
    const link = card.querySelector('.wants-card__header-title a');
    return link ? (link.getAttribute('href') || '').match(/projects\\/(\\d+)/)[1] : null;
}).filter(Boolean)
"""
STATE_JS = """
() => {
  const root = document.querySelector('.duration-select');
  if (!root) return 'списка срока на странице нет';
  const chosen = root.querySelector('.duration-select__selected-option');
  return 'вариантов=' + document.querySelectorAll('.vs__dropdown-option').length +
    ' · выбрано=' + (chosen ? JSON.stringify(chosen.value) : 'нет');
}
"""


def _token() -> str:
    """Токен бота из .env — им запечатано состояние; в вывод не попадает."""
    for line in (ROOT / ".env").read_text(encoding="utf-8").splitlines():
        if line.startswith("TELEGRAM_BOT_TOKEN="):
            return line.split("=", 1)[1].strip()
    raise RuntimeError("в .env нет TELEGRAM_BOT_TOKEN")


def live_session(platform: str = "kwork") -> dict | None:
    """Вход владельца на биржу из сохранения сервера — в памяти, без копий на диске.

    Только владельца: в состоянии лежат и входы других людей, пользующихся ботом, — их аккаунт
    бот открывает лишь для их собственных дел, а не для проб хозяина.
    """
    token = _token()
    subprocess.run(
        ["git", "-C", str(ROOT), "fetch", "--quiet", "--depth=1", "origin", STATE_BRANCH],
        check=True,
        env={**os.environ, "GCM_INTERACTIVE": "never"},
    )
    packed = subprocess.run(
        ["git", "-C", str(ROOT), "show", "FETCH_HEAD:state.bin"], capture_output=True, check=True
    ).stdout
    owner = ""
    files: dict[str, bytes] = {}
    folder_prefix = f"data/sessions/{platform}-"
    with tarfile.open(fileobj=io.BytesIO(vault.unseal(packed, token)), mode="r:gz") as archive:
        for member in archive.getmembers():
            name = member.name.rsplit("/", 1)[-1]
            if member.name.startswith(folder_prefix) and name.endswith(".flbot"):
                who = name.removesuffix(".flbot").removeprefix(f"{platform}-")
                files[who] = archive.extractfile(member).read()
            elif member.name == "data/flbot.db":
                with tempfile.TemporaryDirectory(prefix="flbot-owner-") as folder:
                    copy = Path(folder) / "bot.db"
                    copy.write_bytes(archive.extractfile(member).read())
                    conn = sqlite3.connect(copy)
                    try:
                        rows = conn.execute("SELECT value FROM kv WHERE key = 'owner_chat_id'").fetchall()
                    finally:
                        conn.close()
                owner = str(rows[0][0]).strip('"') if rows else ""
    raw = files.get(owner)
    return session_store.parse(raw, token) if raw else None


def _context(launched, session: dict):
    return launched.new_context(
        storage_state=session["state"],
        user_agent=session.get("user_agent") or None,
        viewport=VIEWPORT,
        locale="ru-RU",
    )


def catalog(launched, session: dict, count: int) -> list[str]:
    ids: list[str] = []
    page = _context(launched, session).new_page()
    for category in (41, 11):
        page.goto(f"https://kwork.ru/projects?c={category}", wait_until="domcontentloaded", timeout=60_000)
        page.wait_for_timeout(3_000)
        for order_id in page.evaluate(CARDS_JS)[: count - len(ids)]:
            if order_id not in ids:
                ids.append(order_id)
        if len(ids) >= count:
            break
    page.close()
    return ids[:count]


def attempt(launched, session: dict, order_id: str, days: int) -> list[str]:
    """Заполнить форму, как это делает бот; вернуться проблемы (пусто — форма заполнена)."""
    problems: list[str] = []
    context = _context(launched, session)
    page = context.new_page()
    try:
        started = time.monotonic()
        page.goto(f"https://kwork.ru/projects/{order_id}", wait_until="domcontentloaded", timeout=60_000)
        page.wait_for_timeout(3_000)
        if "/login" in page.url:
            return ["вход на Kwork не сработал — сессия истекла"]
        browser._open_offer_form(page)
        low, high = browser._price_limits(page)
        price = min(max(6000, low or 0), high or 6000)
        missing, note = browser._fill_form(page, COMMENT, price, days, "Название заказа для проверки")
        print(
            f"   форма открыта, цена {price} ₽ ({time.monotonic() - started:.0f} с) · "
            f"{page.evaluate(STATE_JS)}"
        )
        if missing:
            problems.append("не заполнилось: " + ", ".join(missing))
        if note:
            problems.append(note)
        OUT.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(OUT / f"form-{order_id}-{days}.png"))
    except Exception as exc:  # noqa: BLE001 — любая ошибка и есть результат проверки
        problems.append(f"{exc.__class__.__name__}: {str(exc)[:200]}")
    finally:
        context.close()  # форма закрывается неотправленной — «Предложить» скрипт не нажимает
    return problems


def main() -> list[str]:
    """Возвращает список проблем; пустой — форма заполняется на всех проверенных заказах."""
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    session = live_session()
    if session is None:
        return ["в сохранении состояния нет входа на Kwork — проверить форму нечем"]
    print(f"  вход на Kwork из сохранения от {session['saved_at']}")
    wanted = [(order_id, int(days)) for order_id, days in (part.split(":") for part in sys.argv[1:])]
    from playwright.sync_api import sync_playwright

    with sync_playwright() as pw:
        launched = pw.chromium.launch(headless=True)  # как на сервере
        if not wanted:
            wanted = [
                (order_id, DEADLINES[index % len(DEADLINES)])
                for index, order_id in enumerate(catalog(launched, session, ORDERS))
            ]
        problems: list[str] = []
        for order_id, days in wanted:
            found = attempt(launched, session, order_id, days)
            print(f"   {'✔ заполнено' if not found else '✘ ' + '; '.join(found)}")
            problems += [f"заказ {order_id}, срок {days} дн.: {problem}" for problem in found]
            time.sleep(2)
        launched.close()
    failed = len({problem.split(": ", 1)[0] for problem in problems})
    print(
        f"  {'✔' if not problems else '✘'} форма отклика: {len(wanted) - failed} из {len(wanted)} "
        "заказов без замечаний · ничего не отправлено"
    )
    return problems


if __name__ == "__main__":
    raise SystemExit(1 if main() else 0)
