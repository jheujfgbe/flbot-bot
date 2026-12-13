"""Точка входа.

python -m flbot                       — запустить бота
python -m flbot --dry-run [--limit N] — отбор и черновики в консоль, без Telegram
python -m flbot --job kwork:3275761   — выполнить ТЗ одного заказа и сложить файлы в папку
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

from aiogram.exceptions import TelegramConflictError

from flbot.config import ROOT, BotConfig, Env, load_config
from flbot.core.filters import FilterEngine
from flbot.core.persona import Persona, adopt_legacy_persona, working_persona
from flbot.core.pipeline import Pipeline, order_card
from flbot.db import Database
from flbot.engine.chain import Chain
from flbot.platforms.http_utils import HttpClient
from flbot.platforms.registry import Registry
from flbot.telegram.access import OWNER_KEY
from flbot.telegram.logtail import TailHandler, setup_logging

DB_PATH = ROOT / "data" / "flbot.db"
SETTINGS_PATH = ROOT / "config" / "settings.yaml"
LOG_FILE = ROOT / "workspace" / "bot.log"
ALREADY_RUNNING = (
    "\n⚡ Бот уже работает в другом месте — на сервере (GitHub) или на другом компьютере.\n"
    "   Две копии с одним токеном мешают друг другу, эта копия закрыта.\n\n"
    "   • Нужен вход на биржу — запусти «ВХОД НА БИРЖИ.bat»: для этого сам бот не нужен.\n"
    "   • Хочешь работать с этого ПК — останови сервер: GitHub → Actions → flbot → "
    "Stop workflow, потом запусти снова."
)


async def build(db_path: Path) -> tuple[Env, BotConfig, Database, HttpClient, Pipeline, Registry]:
    """Собирает все части бота вокруг базы данных по указанному пути."""
    config = load_config(SETTINGS_PATH)
    env = Env()
    db = await Database.open(db_path)
    http = HttpClient()
    chain = Chain(env, config.engine.call_timeout_sec)
    pipeline = Pipeline(db, FilterEngine(config.filters), chain)
    registry = Registry(
        http,
        config.telegram_channels,
        config.kwork.categories,
        kwork_quick=config.kwork.quick,
        freelancer_pages=config.freelancer_pages,
        mql5_pages=config.mql5_pages,
        workzilla_profile=ROOT / "workspace" / "profiles" / "workzilla",
        workzilla_token=env.session_key,
    )
    return env, config, db, http, pipeline, registry


async def dry_run(limit: int) -> None:
    """Заказы → фильтры → модель → карточки в консоль.

    Ничего не отправляет и не трогает рабочую базу: заказы кладёт во временную,
    анкету берёт у владельца.
    """
    _, _, db, http, pipeline, registry = await build(Path(":memory:"))
    try:
        production = await Database.open(DB_PATH)
        owner = await production.kv_get(OWNER_KEY)
        persona = await working_persona(production, owner) if owner else Persona()
        await production.close()
        print(f"Модели: {pipeline.chain.models}")
        print("Анкета: " + persona.as_text()[:300])
        pending = await pipeline.pending(registry, limit=limit)
        print(f"Заказов в очереди: {len(pending)}\n")
        shown = 0
        for order in pending:
            item = await pipeline.process_one(order, persona)
            if not item.verdict.ok or item.declined:
                continue
            shown += 1
            print("=" * 70)
            print(order_card(item))
            print()
        print(f"Показано карточек: {shown}")
    finally:
        await http.aclose()
        await db.close()


async def run_job(ref: str) -> None:
    """Выполнить ТЗ одного заказа из базы: для проверки исполнителя без Telegram."""
    _, _, db, http, pipeline, _ = await build(DB_PATH)
    try:
        platform, external_id = ref.split(":", 1)
        order = await db.get_order(platform, external_id)
        if order is None:
            sys.exit(f"Заказ {ref} не найден в базе — сначала выполните сканирование.")
        owner = await db.kv_get(OWNER_KEY)
        if owner is None:
            sys.exit("Владелец ещё не писал боту — анкеты нет.")
        await adopt_legacy_persona(db, owner)
        persona = await working_persona(db, owner)
        from flbot.executor.runner import JobRunner

        folder = ROOT / "workspace" / "jobs" / f"{platform}-{external_id}"
        folder.mkdir(parents=True, exist_ok=True)
        print(f"Папка работы: {folder}")
        runner = JobRunner(pipeline.chain, order, folder, persona.as_text())
        report, review = await runner.execute()
        print(f"\nКругов: {runner.rounds} · действий: {runner.steps} · вызовов модели: {pipeline.chain.used}")  # noqa: E501
        print("ПРОВЕРКА:", review["ok"], "—", review["summary"])
        for issue in review["issues"]:
            print("  — ", issue)
        print("\nОТЧЁТ:\n" + report)
        print("\nФАЙЛЫ:\n" + runner.tools.list_files())
    finally:
        await http.aclose()
        await db.close()


async def run(tail: TailHandler) -> None:
    from flbot.telegram.bot import BotApp

    env, config, db, http, pipeline, registry = await build(DB_PATH)
    if not env.telegram_bot_token:
        sys.exit("Нет TELEGRAM_BOT_TOKEN — заполни .env (токен от @BotFather)")
    app = BotApp(env, config, db, pipeline, tail=tail)
    try:
        await app.run(registry, config.poll_interval_sec, config.poll_jitter_sec)
    except TelegramConflictError:
        sys.exit(ALREADY_RUNNING)
    finally:
        await http.aclose()
        await db.close()


def main() -> None:
    # Журнал — в консоль, в файл и в буфер для кнопки «📋 Логи».
    tail = setup_logging(LOG_FILE)
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")

    parser = argparse.ArgumentParser(prog="flbot")
    parser.add_argument("--dry-run", action="store_true", help="без Telegram и без записи в базу")
    parser.add_argument("--limit", type=int, default=8, help="сколько заказов обработать в dry-run")
    parser.add_argument("--job", metavar="БИРЖА:ID", help="выполнить ТЗ одного заказа")
    args = parser.parse_args()
    if args.job:
        asyncio.run(run_job(args.job))
    elif args.dry_run:
        asyncio.run(dry_run(args.limit))
    else:
        asyncio.run(run(tail))


if __name__ == "__main__":
    main()
