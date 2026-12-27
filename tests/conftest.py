"""Общее для всех проверок."""

from __future__ import annotations

import asyncio

import aiosqlite
import pytest

from flbot.telegram import bot as bot_module
from flbot.telegram.bot import BotApp


@pytest.fixture(autouse=True)
def no_holds(monkeypatch):
    """Проверки логики автоотправки не ждут человеческой выдержки перед откликом — иначе каждый
    тест с очередью держал бы минуту. Сама выдержка проверяется отдельно (tests/test_auto_pacing.py)
    с явными сроками: там тест ставит свои значения поверх этих нулей."""
    monkeypatch.setattr(BotApp, "HOLDS", {"lightning": (0, 0), "auto_replies": (0, 0)})


@pytest.fixture(autouse=True)
def connects_unread(monkeypatch):
    """Счётчик коннектов Kwork в проверках не читается с биржи: настоящий браузер не нужен. Тест,
    которому нужен остаток, подменяет чтение своим (tests/test_connects.py) или кладёт остаток прямо
    в базу — так его кладёт и сам бот."""

    async def unread(*args, **kwargs):
        return "проверка: счётчик коннектов не читается"

    monkeypatch.setattr(bot_module, "read_connects", unread)


@pytest.fixture(autouse=True)
def no_publish_gap(monkeypatch):
    """Между кворками и примерами очереди бот держит паузу в десятки секунд — в проверках очередь
    идёт без пауз: сама пауза — просто sleep, проверять в тесте нечего."""

    monkeypatch.setattr(bot_module, "PUBLISH_GAP", (0, 0))


@pytest.fixture(autouse=True)
def cabinet_unread(monkeypatch):
    """Перед постановкой кворков бот сверяется с кабинетом продавца на Kwork — в проверках настоящий
    браузер не нужен: сверки «нет». Тест, которому она нужна, подменяет её своей
    (tests/test_auto_publish.py)."""

    async def unread(self, chat_id):
        return None

    monkeypatch.setattr(BotApp, "exchange_titles", unread)


@pytest.fixture(autouse=True)
async def tidy_loop(monkeypatch):
    """Каждый тест оставляет после себя чистый цикл: открытые за тест базы закрываются, пока цикл
    работает, и фоновые задачи бота останавливаются.

    Поток sqlite живёт, пока жив объект соединения. Отчёт о провалившемся тесте держит кадры
    его стека — а в них базу, — так что без закрытия поток остаётся навсегда и pytest не
    завершается: в общем прогоне это выглядело бы как таймаут вместо настоящего провала.
    Незакрытая база и брошенная задача, доделывающая свой запрос к базе в закрытом цикле, —
    ещё и предупреждения, за которыми не видно настоящих.
    """
    opened: list[aiosqlite.Connection] = []
    connect = aiosqlite.connect

    def remember(*args, **kwargs) -> aiosqlite.Connection:
        connection = connect(*args, **kwargs)
        opened.append(connection)
        return connection

    monkeypatch.setattr(aiosqlite, "connect", remember)
    yield
    current = asyncio.current_task()
    pending = [task for task in asyncio.all_tasks() if task is not current]
    for task in pending:
        task.cancel()
    await asyncio.gather(*pending, return_exceptions=True)
    for connection in opened:
        await connection.close()
