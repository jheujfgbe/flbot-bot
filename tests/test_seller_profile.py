"""Черновик личного профиля: факты, раздельные данные и явная проверка пользователя."""

from __future__ import annotations

import pytest

from flbot.core import newbie, seller_profile
from flbot.core.persona import Persona, save_persona, working
from flbot.telegram.keyboards import guide_keyboard, seller_safety_keyboard
from tests.test_market_bot import market_app
from tests.test_tz_files import Click, Note, callbacks


def test_profile_uses_only_own_facts_and_is_different_for_different_people():
    first = Persona(name="Алексей", skills=["лендинги на Tilda"], tools=["Tilda"], hours="по вечерам")
    second = Persona(name="Лена", skills=["перевод"], tools=["Word"], cases=["Перевела каталог мебели"])
    a = seller_profile.make_draft(first, {"languages": "русский", "preferences": "лендинги"})
    b = seller_profile.make_draft(second, {"services": "перевод каталогов", "languages": "английский"})
    assert a != b and "Алексей" in a.about and "Лена" in b.about
    assert "Tilda" in a.about and "перевод каталогов" in b.headline
    assert "Примеры моих работ" not in a.about and "Перевела каталог мебели" in b.about
    assert "Python" not in a.about and "SQL" not in b.about
    assert "по вечерам" in a.about and "английский" in b.about
    assert seller_profile.make_draft(Persona()).missing
    with pytest.raises(ValueError):
        seller_profile.make_draft(working(first))


async def test_profile_questions_preview_and_confirm_are_personal(tmp_path, monkeypatch):
    app, db, _engine = await market_app(tmp_path, monkeypatch)
    try:
        await save_persona(db, 1, Persona(name="Лена", skills=["переводы"]))
        await save_persona(db, 5, Persona(name="Пётр", skills=["вёрстка"]))
        await app.cb_persona(Click(1, "pers:profile_edit"))
        for answer in ("перевод описаний", "русский и английский", "не более 3 проектов в неделю"):
            await app.on_text(Note(1, answer))
        token, draft = app._profile_preview[1]
        assert "перевод описаний" in draft.headline and "английский" in draft.about
        assert "Пётр" not in draft.about and "Python" not in draft.about
        assert await db.kv_get(seller_profile.draft_key(1)) is None
        assert await db.kv_get(seller_profile.details_key(5)) is None
        await app.cb_persona(Click(5, f"pers:profile_save:{token}"))
        assert await db.kv_get(seller_profile.draft_key(5)) is None
        await app.cb_persona(Click(1, f"pers:profile_save:{token}"))
        assert await db.kv_get(seller_profile.draft_key(1)) == draft.as_record()
        assert "На бирже ничего не изменилось" in app.bot.sent[-1]
        await app.cb_persona(Click(5, "pers:profile"))
        assert "Пётр" in app._profile_preview[5][1].about
        assert "перевод описаний" not in app._profile_preview[5][1].about
    finally:
        await db.close()


async def test_old_preview_is_stale_and_safety_does_not_mark_completion(tmp_path, monkeypatch):
    app, db, _engine = await market_app(tmp_path, monkeypatch)
    try:
        await save_persona(db, 1, Persona(name="Лена", skills=["переводы"]))
        await app.cb_persona(Click(1, "pers:profile"))
        token, _draft = app._profile_preview[1]
        await save_persona(db, 1, Persona(name="Лена", skills=["редактура"]))
        await app.cb_persona(Click(1, f"pers:profile_save:{token}"))
        assert await db.kv_get(seller_profile.draft_key(1)) is None
        await app.cb_persona(Click(1, "pers:safety"))
        assert "самостоятельно" in app.bot.sent[-1] and "не проходит тест" in app.bot.sent[-1]
        assert await app.newbie_done(1) == {}
        links = [b.url for row in seller_safety_keyboard().inline_keyboard for b in row if b.url]
        assert seller_profile.LESSONS_URL in links and seller_profile.FAQ_URL in links
        assert "pers:safety" in callbacks(guide_keyboard(newbie.KWORK))
        assert "pers:profile" in callbacks(guide_keyboard(newbie.KWORK))
    finally:
        await db.close()
