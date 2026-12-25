"""Цена в отклике — не минимум бюджета (25 декабря 2026 владелец заметил: «он берет минимальную
цену»). По умолчанию середина диапазона круглым числом; уровень у каждого человека свой — кнопка
«💰 Цена в отклике» в «🎛 Режим»; письмо и форма на бирже называют одну и ту же сумму."""

from __future__ import annotations

from types import SimpleNamespace

from flbot.core.persona import save_persona
from flbot.db import Database
from flbot.models import Order
from flbot.telegram import bot as bot_module
from tests.test_auto_mode import OWNER, owner_app
from tests.test_bot_parts import GOOD_PARTS, PERSONA, StubEngine, _order, stub_chain
from tests.test_connects import texts
from tests.test_sessions_transfer import FakeCallback, make_app
from tests.test_user_drafts import MINE, USER, approve

PRICE = "Цена для отклика: "


class Seen(StubEngine):
    """Заглушка, которая помнит задания модели: по ним видно, какую цену бот велел назвать."""

    def __init__(self) -> None:
        super().__init__(GOOD_PARTS)
        self.prompts: list[str] = []

    async def complete(self, system: str, user: str, *, timeout_sec: int = 90) -> str:
        self.prompts.append(user)
        return await super().complete(system, user, timeout_sec=timeout_sec)


def seeing_chain() -> tuple[object, Seen]:
    chain, _ = stub_chain(GOOD_PARTS)
    engine = Seen()
    chain.engines = [engine]
    return chain, engine


def priced(key: str) -> Order:
    """Заказ с диапазоном 10 000–50 000 ₽: минимум 10 000, середина 30 000, верх 50 000."""
    return _order(
        external_id=key,
        url=f"https://kwork.ru/projects/{key}",
        budget_min=10_000,
        budget_max=50_000,
        currency="RUB",
    )


async def test_owner_changes_the_price_level_by_the_button(tmp_path):
    db = await Database.open(tmp_path / "bot.db")
    try:
        app = await owner_app(db, tmp_path)
        assert "💰 Цена в отклике: середина бюджета" in texts(await app.mode_panel(OWNER))
        assert "💰 <b>Цена в отклике</b> — середина бюджета" in await app.mode_text(OWNER)
        click = FakeCallback(OWNER, "cfg:price")  # по кругу: середина → верх → минимум → середина
        await app.cb_auto(click)
        assert app.config.auto.price_level == "top" and await app.price_level(OWNER) == "top"
        assert (await db.kv_get(bot_module.AUTO_KV))["price_level"] == "top"  # переживёт перезапуск
        assert "Цена в отклике: верх бюджета" in click.answers[0] and "переклею" in click.answers[0]
        assert "💰 Цена в отклике: верх бюджета" in texts(await app.mode_panel(OWNER))
        await app.cb_auto(FakeCallback(OWNER, "cfg:price"))
        assert app.config.auto.price_level == "min"
        await app.cb_auto(FakeCallback(OWNER, "cfg:price"))
        assert app.config.auto.price_level == "mid"
    finally:
        await db.close()


async def test_scan_writes_the_owners_letter_at_the_level_he_picked(tmp_path):
    """Скан пишет письма под анкету владельца — и по его уровню цены, а не по общему умолчанию."""
    db = await Database.open(tmp_path / "bot.db")
    try:
        chain, engine = seeing_chain()
        app = make_app(db, chain)
        app.owner_id = OWNER
        await save_persona(db, OWNER, PERSONA)
        await db.kv_set(f"sessions:{OWNER}", {"kwork": True})

        async def scan(key: str) -> None:
            async def fetch(quick=False):
                return [priced(key)]

            app.registry = SimpleNamespace(
                statuses={}, fetched={"kwork"}, fetch_orders=fetch, fresh_window=lambda platform: 5.0
            )
            await app.run_scan()

        await scan("1")
        assert PRICE + "30\u00a0000 ₽" in engine.prompts[-1]  # по умолчанию — середина
        app.config.auto.price_level = "top"
        await scan("2")
        assert PRICE + "50\u00a0000 ₽" in engine.prompts[-1]
        await app.cb_auto(FakeCallback(OWNER, "cfg:price"))  # верх → минимум
        await scan("3")
        assert PRICE + "10\u00a0000 ₽" in engine.prompts[-1]
    finally:
        await db.close()


async def test_users_letter_is_written_at_their_own_level_and_the_owners_at_his(tmp_path):
    db = await Database.open(tmp_path / "bot.db")
    try:
        chain, engine = seeing_chain()
        app = make_app(db, chain)
        app.owner_id = OWNER
        await approve(db, USER, MINE)
        await db.kv_set(f"{bot_module.AUTO_KV}:{USER}", {"price_level": "top"})
        await app.draft_for(priced("1"), USER, MINE, redo=False)
        assert PRICE + "50\u00a0000 ₽" in engine.prompts[0]
        await app.draft_for(priced("2"), OWNER, PERSONA, redo=False)
        assert PRICE + "30\u00a0000 ₽" in engine.prompts[-1]  # у владельца — свой, не тронут
    finally:
        await db.close()
