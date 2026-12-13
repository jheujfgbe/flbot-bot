"""Черновик отклика — под анкету каждого человека: пользователь платного бота получает готовые
письма сам, чужое письмо не видит, а двойники считаются только среди его собственных."""

from __future__ import annotations

import json
from datetime import UTC, datetime

import aiosqlite

from flbot.config import Env
from flbot.core.filters import Verdict
from flbot.core.persona import Persona, save_persona
from flbot.core.pipeline import Processed
from flbot.db import Database
from flbot.engine.base import EngineBusy
from flbot.engine.chain import Chain
from flbot.models import Order
from flbot.telegram import bot as bot_module
from flbot.telegram.access import APPROVED, USERS_KEY, subscription_end
from tests.test_bot_parts import GOOD_PARTS, GOOD_REPLY, StubEngine, _order
from tests.test_sessions_transfer import make_app
from tests.test_tz_files import Click, FakeBot

OWNER, USER, STRANGER = 1, 5, 6
MINE = Persona(name="Пётр", skills=["парсеры на python"], tools=["python", "pandas"])
HIS = Persona(name="Владимир", skills=["парсеры на python"], tools=["python", "pandas"])


class Named(StubEngine):
    """Модель-заглушка: годное письмо; помнит запросы, чтобы видеть, чья анкета в них ушла."""

    def __init__(self, fit: int = 8) -> None:
        super().__init__(None)
        self.fit = fit
        self.prompts: list[str] = []

    async def complete(self, system: str, user: str, *, timeout_sec: int = 90) -> str:
        self.calls += 1
        self.prompts.append(user)
        return json.dumps({**GOOD_PARTS, "fit": self.fit}, ensure_ascii=False)


async def build(tmp_path, engine: StubEngine):
    """Бот с базой во временной папке: владелец с анкетой, заказы Kwork читаются."""
    db = await Database.open(tmp_path / "bot.db")
    chain = Chain(Env(llm_api_key=""), timeout_sec=5)
    chain.engines = [engine]
    app = make_app(db, chain)
    app.bot, app.owner_id = FakeBot(), OWNER
    app.pipeline.seen_ok = {"kwork": datetime.now(UTC)}
    await save_persona(db, OWNER, HIS)
    return app, db


async def approve(db, chat_id: int, persona: Persona) -> None:
    await save_persona(db, chat_id, persona)
    await db.kv_set(USERS_KEY, {str(chat_id): {"status": APPROVED, "until": subscription_end()}})


async def passed_order(db, key: str, title: str) -> Order:
    """Прошедший отбор заказ; владельцу он уже показан — тесты следят за пользователем."""
    order = _order(external_id=key, title=title, url=f"https://kwork.ru/projects/{key}")
    await db.add_orders([order])
    await db.save_decision(
        order.platform, order.external_id, passed=True, decision=Processed(order, Verdict(True)).to_dict()
    )
    await db.mark_delivered(OWNER, [(order.platform, order.external_id)])
    return order


async def test_every_person_has_their_own_draft_and_nobody_sees_a_foreign_one(tmp_path):
    engine = Named()
    app, db = await build(tmp_path, engine)
    try:
        await approve(db, USER, MINE)
        order = await passed_order(db, "1", "Сделать парсер товаров")

        his = await app.draft_for(order, OWNER, HIS, redo=False)
        assert isinstance(his, Processed) and his.has_draft
        for viewer in (USER, STRANGER):
            view = await app.load_card(viewer, "kwork", "1")
            assert view is not None and view.assessment is None  # письмо владельца — не их

        done = await app.draft_for(order, USER, MINE, redo=False)
        assert isinstance(done, Processed) and done.has_draft
        assert "Пётр" in engine.prompts[-1] and "Владимир" not in engine.prompts[-1]
        own = await app.load_card(USER, "kwork", "1")
        assert own is not None and own.has_draft and own.assessment.fit == 8
        stranger = await app.load_card(STRANGER, "kwork", "1")
        assert stranger is not None and stranger.assessment is None
        owner = await app.load_card(OWNER, "kwork", "1")
        assert owner is not None and owner.has_draft
        keys = await db.conn.execute("SELECT persona_key FROM proposals WHERE external_id = '1'")
        assert sorted(row["persona_key"] for row in await keys.fetchall()) == ["1", "5"]

        click = Click(USER, "text:kwork:1")
        await app.cb_card_action(click)
        assert click.answers[-1] is None and app.bot.sent[-1] == GOOD_REPLY
        click = Click(STRANGER, "text:kwork:1")
        await app.cb_card_action(click)
        assert "Черновика ещё нет" in click.answers[-1] and len(app.bot.sent) == 1

        calls = engine.calls
        stored, problem = await app.draft_for_send(order, USER)
        assert problem is None and stored["text"] == GOOD_REPLY and stored["persona_key"] == "5"
        assert engine.calls == calls  # свой черновик уже есть — модель не зовём
        # Человек, который о себе ничего не рассказывал: раньше — «сначала заполни анкету», теперь
        # письмо пишется на умениях бота — под его же рабочую анкету.
        stored, problem = await app.draft_for_send(order, STRANGER)
        assert problem is None and stored is not None and stored["persona_key"] == "6"
        assert engine.calls == calls + 1 and len(app.bot.sent) == 1
        assert await app.offer_days(order, USER) == 2 and await app.offer_days(order, OWNER) == 2
        assert await app.offer_days(order, STRANGER) == 2
    finally:
        await db.close()


async def test_delivery_writes_drafts_for_a_user_under_their_own_questionnaire(tmp_path):
    engine = Named()
    app, db = await build(tmp_path, engine)
    try:
        await approve(db, USER, MINE)
        await passed_order(db, "1", "Сделать парсер товаров")
        await passed_order(db, "2", "Выгрузка каталога в Excel")
        assert await app.deliver() == 2
        sent = app.bot.sent
        assert len(sent) == 3 and "Заказы" in sent[0]  # список — и сразу две карточки с откликами
        assert all("Черновик отклика" in text for text in sent[1:])
        assert all("Пётр" in prompt and "Владимир" not in prompt for prompt in engine.prompts)
        assert await app.user_drafts_left(USER) == app.config.engine.user_drafts_per_day - 2
        assert await app.deliver() == 0 and len(app.bot.sent) == 3  # показанное не повторяется
    finally:
        await db.close()


async def test_user_drafts_are_limited_per_round_and_per_day(tmp_path):
    engine = Named()
    app, db = await build(tmp_path, engine)
    try:
        await approve(db, USER, MINE)
        for key in ("1", "2", "3"):
            await passed_order(db, key, f"Заказ {key}")
        app.config.engine.user_drafts_per_scan = 1
        assert await app.deliver() == 3
        assert len(app.bot.sent) == 2 and engine.calls == 1  # список и одна карточка
        assert (await db.kv_get(f"{bot_module.USER_DRAFTS_KV}:{USER}"))["count"] == 1
        app.config.engine.user_drafts_per_day = 0  # на сегодня лимит исчерпан
        await passed_order(db, "4", "Заказ 4")
        assert await app.deliver() == 1 and engine.calls == 1
        assert len(app.bot.sent) == 3 and "Черновик отклика" not in app.bot.sent[-1]
    finally:
        await db.close()


async def test_only_the_best_mode_brings_a_user_ready_cards_and_no_list(tmp_path):
    engine = Named(fit=4)
    app, db = await build(tmp_path, engine)
    try:
        await approve(db, USER, MINE)
        await db.kv_set(f"{bot_module.USER_MODE_KV}:{USER}", "best")
        await passed_order(db, "1", "Сделать парсер товаров")
        assert await app.deliver() == 1 and app.bot.sent == []  # слабый заказ не показываем вовсе
        engine.fit = 8
        await passed_order(db, "2", "Выгрузка каталога в Excel")
        assert await app.deliver() == 1
        assert len(app.bot.sent) == 1 and "Черновик отклика" in app.bot.sent[0]
    finally:
        await db.close()


async def test_overloaded_model_leaves_the_list_without_drafts(tmp_path):
    app, db = await build(tmp_path, StubEngine(EngineBusy("перегружена")))
    try:
        await approve(db, USER, MINE)
        await passed_order(db, "1", "Сделать парсер товаров")
        assert await app.deliver() == 1
        assert len(app.bot.sent) == 1  # список ушёл, молчания нет — черновик даст кнопка «✍️»
    finally:
        await db.close()


async def test_duplicates_are_counted_only_among_a_persons_own_letters(tmp_path):
    engine = Named()
    app, db = await build(tmp_path, engine)
    try:
        await approve(db, USER, MINE)
        await passed_order(db, "1", "Сделать парсер товаров")
        # владелец уже получил то же самое письмо — для пользователя это не двойник
        await db.save_proposal("kwork", "9", GOOD_REPLY, persona_key=str(OWNER))
        await db.save_proposal("kwork", "8", "Ещё одно", persona_key=str(STRANGER))
        assert await db.recent_proposals(persona_key=str(USER)) == []
        assert await db.recent_proposals(persona_key=str(OWNER)) == [GOOD_REPLY]
        assert len(await db.recent_proposals()) == 2
        done = await app.draft_for(await passed_order(db, "2", "Второй заказ"), USER, MINE, redo=False)
        assert isinstance(done, Processed) and done.assessment.problems == [] and engine.calls == 1
    finally:
        await db.close()


async def test_old_single_draft_table_is_split_and_kept(tmp_path):
    path = tmp_path / "old.db"
    conn = await Database.open(path)
    await conn.close()
    raw = await aiosqlite.connect(path)
    await raw.executescript(  # база первой версии: один черновик на заказ
        "DROP TABLE proposals;"
        "CREATE TABLE proposals (platform TEXT NOT NULL, external_id TEXT NOT NULL, "
        "text TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL, "
        "persona_key TEXT NOT NULL DEFAULT '', PRIMARY KEY (platform, external_id));"
        "INSERT INTO proposals VALUES ('kwork', '1', 'Письмо владельца', '2026-12-01', '1');"
        "INSERT INTO proposals VALUES ('kwork', '2', 'Старое без пометки', '2026-12-02', '');"
    )
    await raw.commit()
    await raw.close()
    db = await Database.open(path)
    try:
        keys = await db.conn.execute("PRAGMA table_info(proposals)")
        assert [row["name"] for row in await keys.fetchall() if row["pk"]] == [
            "platform",
            "external_id",
            "persona_key",
        ]
        owner = await db.get_proposal("kwork", "1", "1")
        assert owner["text"] == "Письмо владельца" and owner["decision"] is None
        # старое без пометки читается как запасное — кому оно принадлежит, решает бот (владельцу)
        legacy = await db.get_proposal("kwork", "2", "5")
        assert legacy["text"] == "Старое без пометки" and legacy["persona_key"] == ""
        assert (await db.get_proposal("kwork", "2"))["text"] == "Старое без пометки"
        await db.save_proposal("kwork", "1", "Письмо пользователя", persona_key="5", decision={"days": 4})
        assert (await db.get_proposal("kwork", "1", "1"))["text"] == "Письмо владельца"
        assert (await db.get_proposal("kwork", "1", "5"))["decision"] == {"days": 4}
        assert await db.drafts_of(5) == {("kwork", "1")}
    finally:
        await db.close()
    again = await Database.open(path)  # повторное открытие ничего не теряет
    try:
        assert (await again.get_proposal("kwork", "1", "5"))["decision"] == {"days": 4}
    finally:
        await again.close()
