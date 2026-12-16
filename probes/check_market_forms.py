"""Живая проверка форм «свой кворк» и «пример работы» на Kwork — маршрутами бота, но БЕЗ публикации.

    python -m probes.check_market_forms            обе формы
    python -m probes.check_market_forms kwork      только форма кворка (или sample — окно примера)

Форма кворка (kwork.ru/new): название, рубрика, характеристики, обложка, описание, цена и срок,
три пакета «Эконом / Стандарт / Бизнес» с описаниями, сроками, ценами и своими опциями.
Окно «Загрузить работу» (kwork.ru/portfolio): название, рубрика двумя списками, картинки. Обе
заполняются теми же функциями, что зовёт бот, но только шаг 1: «Готово» и «Сохранить» скрипт
не нажимает никогда, страницы закрываются неотправленными.

Побочный эффект известен владельцу: Kwork хранит заполненную форму кворка в «Черновиках», а
картинки примера уходят во временное хранилище биржи. Вход — из последнего сохранения состояния
сервера (ветка state); токен читается из .env и никуда не выводится.
"""

from __future__ import annotations

import logging
import sys
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from flbot.market import art  # noqa: E402
from flbot.market.drafts import KworkDraft, KworkOption  # noqa: E402
from flbot.market.portfolio import run_portfolio_page  # noqa: E402
from flbot.market.publisher import run_kwork_page  # noqa: E402
from flbot.market.samples import SampleWork, Screen  # noqa: E402
from probes.check_offer_form import live_session  # noqa: E402

OUT = Path(tempfile.gettempdir()) / "flbot_check" / "market"

DRAFT = KworkDraft(
    title="Сделаю Telegram-бота для приёма заявок под вашу задачу",
    description=(
        "Сделаю Telegram-бота под вашу задачу: приём заявок, запись клиентов, рассылки, опросы, "
        "напоминания, выгрузка заявок в таблицу. Бот работает на Python, код остаётся у вас вместе "
        "с инструкцией по запуску.\n\n"
        "Что входит: сценарий диалога, кнопки и проверка ввода, сохранение заявок, уведомления "
        "администратору, инструкция для запуска.\n\n"
        "Перед началом обсудим сценарий, чтобы бот решал именно вашу задачу. Показываю результат "
        "в тестовом боте, правки по замечаниям — до сдачи."
    ),
    instruction=(
        "Опишите задачу своими словами: что бот должен делать, кто им будет пользоваться, куда "
        "сохранять заявки и кому отправлять уведомления. Если есть пример бота, который нравится, "
        "расскажите, что в нём удобно."
    ),
    volume="1 бот",
    price=2500,
    days=3,
    type="Чат-боты",
    platforms=("Telegram", "Сайт"),
    package_texts={  # как их пишет модель: код проверяет форму с настоящими описаниями пакетов
        "standard": "Бот по одному сценарию: кнопки, приём заявок, уведомления админу, инструкция",
        "medium": "Всё из «Эконом» + база данных, выгрузка заявок в таблицу, два круга правок",
        "premium": "Всё из «Стандарт» + оплата, рассылка, запуск на сервере, поддержка неделю",
    },
    options=(
        KworkOption("Инструкция", "Как запустить бота у себя", (True, True, True)),
        KworkOption("Выгрузка в таблицу", "Заявки уходят в Google Таблицу", (False, True, True)),
        KworkOption("Запуск на сервере", "Бот работает круглосуточно", (False, False, True)),
    ),
)

WORK = SampleWork(
    title="Пример: бот записи для барбершопа",
    category="Разработка и IT",
    section="Создание сайта",
    attribute="Новый сайт",
    screens=(
        Screen(
            kind="bot",
            heading="Бот записи «Бритва»",
            subheading="Записи за неделю",
            items=(
                "Клиент: Здравствуйте, хочу записаться на стрижку",
                "Бот: Привет! Выберите мастера: Антон, Игорь или Марат",
                "Клиент: К Антону на завтра после работы",
                "Бот: У Антона свободно 18:00 и 19:30. Какое время удобнее?",
                "Клиент: В 19:30",
                "Бот: Записал: завтра в 19:30, мастер Антон. Напомню за час",
            ),
            numbers=(("Записей за неделю", "38"), ("Переносов", "2"), ("Средний чек", "1 200 ₽")),
        ),
        Screen(
            kind="dashboard",
            heading="Записи по мастерам",
            subheading="Октябрь 2026, обновлено сегодня в 9:00",
            numbers=(("Записей", "384"), ("Клиентов", "212"), ("Средний чек", "1 200 ₽"), ("Отмен", "4 %")),
            table=(
                ("Мастер", "Записей", "Выручка", "Отмен"),
                ("Антон", "128", "154 000 ₽", "3 %"),
                ("Игорь", "116", "138 500 ₽", "5 %"),
                ("Марат", "140", "168 000 ₽", "4 %"),
            ),
        ),
    ),
)


class LiveSessions:
    """Вход из сохранения состояния — в памяти; теми же тремя методами, что зовут формы бота."""

    def __init__(self, session: dict) -> None:
        self.session = session

    def sources(self, platform: str, chat_id: int) -> list[str]:
        return ["state"]

    @contextmanager
    def open_context(self, playwright, platform: str, chat_id: int, source: str):
        launched = playwright.chromium.launch(headless=True)  # как на сервере
        context = launched.new_context(
            storage_state=self.session["state"],
            user_agent=self.session.get("user_agent") or None,
            viewport=art.SIZE,
            locale="ru-RU",
        )
        try:
            yield context
        finally:
            context.close()
            launched.close()

    def remember(self, *args) -> None:
        pass  # файл сессии проверка не трогает


def report(name: str, result) -> list[str]:
    shots = [str(path) for path in (result.screenshot, *result.extra_shots) if path is not None]
    print(f"   {name}: {'✔' if result.needs_confirm else '✘'} {result.text}")
    print(f"      снимки: {len(shots)} · режим подтверждения: {result.needs_confirm}")
    for path in shots:
        print(f"        {path}")
    return [] if result.needs_confirm else [f"{name}: {result.text}"]


def main(wanted: list[str] | None = None) -> list[str]:
    """Возвращает список проблем; пустой — обе формы заполняются. Ничего не публикует.

    wanted — какие формы проверять: "kwork", "sample" (по умолчанию обе).
    """
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    session = live_session()
    if session is None:
        return ["в сохранении состояния нет входа на Kwork — проверить формы нечем"]
    print(f"  вход на Kwork из сохранения от {session['saved_at']}")
    sessions = LiveSessions(session)
    wanted = [part.strip().lower() for part in wanted] or ["seller", "kwork", "sample"]
    problems: list[str] = []
    started = time.monotonic()
    if "seller" in wanted:
        from flbot.market.seller import read_seller_kworks

        started = time.monotonic()
        kworks = read_seller_kworks(sessions, 0)  # только чтение кабинета продавца
        if isinstance(kworks, str):
            problems.append(f"кабинет продавца: {kworks}")
        else:
            active = sum(1 for kwork in kworks if kwork.active)
            print(f"   кабинет продавца: ✔ кворков {len(kworks)}, из них активных {active}")
            for kwork in kworks:
                print(f"     {kwork.group or '?':8}{'· активный ' if kwork.active else '· остановлен'}: "
                      f"«{kwork.title[:60]}» · описание {len(kwork.description)} зн. · "
                      f"{kwork.url[-40:]} · {time.monotonic() - started:.0f} с")
    if "kwork" in wanted:
        try:
            # Только шаг 1 (submit=False): «Готово» здесь не нажимается никогда.
            problems += report("форма кворка", run_kwork_page(sessions, 0, DRAFT, False))
        except Exception as exc:  # noqa: BLE001 — любая ошибка и есть результат проверки
            problems.append(f"форма кворка: {exc.__class__.__name__}: {str(exc)[:200]}")
        time.sleep(3)
    if "sample" in wanted:
        try:
            # Только шаг 1 (submit=False): «Сохранить» здесь не нажимается никогда.
            problems += report("окно примера работы", run_portfolio_page(sessions, 0, WORK, False))
        except Exception as exc:  # noqa: BLE001
            problems.append(f"окно примера: {exc.__class__.__name__}: {str(exc)[:200]}")
    print(f"  {'✔' if not problems else '✘'} формы кворка и примера · {time.monotonic() - started:.0f} с")
    for problem in problems:
        print(f"      - {problem}")
    print("  ничего не опубликовано: «Готово» и «Сохранить» не нажимались")
    return problems


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    raise SystemExit(1 if main(sys.argv[1:]) else 0)
