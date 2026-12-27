"""Повторные и устаревшие кнопки отклика: только подставные отправки, без биржи."""

from __future__ import annotations

import asyncio

from flbot.db import Database
from flbot.platforms.browser import SendResult
from flbot.telegram import bot as bot_module
from tests.test_speed_lightning import REPLY, FakeCallback, best, lightning_app, stored


def fake_offer(monkeypatch):
    submitted = []

    async def prepare(*args):
        return SendResult(False, "Форма заполнена", needs_confirm=True)

    async def submit(sessions, platform, chat_id, external_id, text, price, days, title):
        submitted.append((chat_id, external_id, text))
        await asyncio.sleep(0.03)
        return SendResult(True, "ок")

    monkeypatch.setattr(bot_module, "prepare_offer", prepare)
    monkeypatch.setattr(bot_module, "submit_offer", submit)
    return submitted


async def test_double_click_confirms_only_once_and_old_preview_cannot_confirm_new(tmp_path, monkeypatch):
    db = await Database.open(tmp_path / "bot.db")
    try:
        app = await lightning_app(db, checked=False)
        await stored(db, best())
        submitted = fake_offer(monkeypatch)
        await app.cb_send(FakeCallback(1, "send:kwork:1"))
        old = app._pending_send[1]["token"]
        assert await app.auto_act(1, best()) is None  # ждёт решения человека
        await app.cb_send(FakeCallback(1, "send:kwork:1"))
        current = app._pending_send[1]["token"]
        assert old != current
        await app.cb_send_go(FakeCallback(1, f"sendgo:{old}"))
        assert not submitted and app._pending_send[1]["token"] == current
        await asyncio.gather(*(app.cb_send_go(FakeCallback(1, f"sendgo:{current}")) for _ in range(2)))
        assert submitted == [(1, "1", REPLY)]
        assert (await app.stats.snapshot())["today"]["sent"] == 1
    finally:
        await db.close()


async def test_one_touch_double_click_submits_only_once(tmp_path, monkeypatch):
    db = await Database.open(tmp_path / "bot.db")
    try:
        app = await lightning_app(db)
        await stored(db, best())
        submitted = fake_offer(monkeypatch)
        await asyncio.gather(*(app.cb_send(FakeCallback(1, "send:kwork:1")) for _ in range(2)))
        assert submitted == [(1, "1", REPLY)]
        assert (await app.stats.snapshot())["today"]["sent"] == 1
    finally:
        await db.close()


async def test_changed_draft_or_cancelled_preview_cannot_be_sent(tmp_path, monkeypatch):
    db = await Database.open(tmp_path / "bot.db")
    try:
        app = await lightning_app(db, checked=False)
        await stored(db, best())
        submitted = fake_offer(monkeypatch)
        await app.cb_send(FakeCallback(1, "send:kwork:1"))
        token = app._pending_send[1]["token"]
        await db.save_proposal("kwork", "1", REPLY + " Изменён.", persona_key="1")
        await app.cb_send_go(FakeCallback(1, f"sendgo:{token}"))
        assert not submitted and 1 not in app._pending_send

        await app.cb_send(FakeCallback(1, "send:kwork:1"))
        token = app._pending_send[1]["token"]
        await app.cb_send_cancel(FakeCallback(1, f"sendcancel:{token}"))
        await app.cb_send_go(FakeCallback(1, f"sendgo:{token}"))
        assert not submitted and await app.auto_act(1, best()) is None
    finally:
        await db.close()


async def test_ambiguous_attempts_stay_separate_and_survive_restart(tmp_path, monkeypatch):
    db = await Database.open(tmp_path / "bot.db")
    try:
        app = await lightning_app(db)
        for item in (best(), best("2")):
            await stored(db, item)
            await app.report_send(1, item.order, SendResult(False, "Не подтверждено", unconfirmed=True))
        first = app._unconfirmed[(1, "kwork", "1")][0]
        second = app._unconfirmed[(1, "kwork", "2")][0]
        assert first != second

        app = await lightning_app(db)
        await app.restore_reply_questions()
        submitted = fake_offer(monkeypatch)
        await app.cb_send(FakeCallback(1, "send:kwork:1"))
        assert not submitted and await app.auto_act(1, best()) is None
        await app.cb_sent_answer(FakeCallback(5, f"sentok:{first}"))
        assert (1, "kwork", "1") in app._unconfirmed  # чужая кнопка не отвечает
        await asyncio.gather(*(app.cb_sent_answer(FakeCallback(1, f"sentok:{first}")) for _ in range(2)))
        assert (await app.stats.snapshot())["today"]["sent"] == 1
        assert ("kwork", "1") in await app.replied_keys(1)
        assert app._unconfirmed[(1, "kwork", "2")][0] == second
        await app.cb_sent_answer(FakeCallback(1, f"sentno:{second}"))
        assert await app.auto_act(1, best("2")) is None
        assert not app._unconfirmed
        assert not await db.kv_items(f"{bot_module.REPLY_UNCONFIRMED_KV}:")
    finally:
        await db.close()
