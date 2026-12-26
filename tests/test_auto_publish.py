"""Авто-постановка: придуманные кворки и примеры работ уходят на Kwork сами, без кнопки человека.
27 декабря 2026 владелец написал: «настрой всю автоматизацию — ничего не работает: не отправляет
сообщения, не кидает кворки на биржу и примеры тоже». Настоящий Kwork не нужен: публикация
заменена загушкой — важно, кто, когда и что говорит человеку."""

from __future__ import annotations

import time

from flbot.config import Env
from flbot.db import Database
from flbot.market.publisher import PublishResult
from flbot.market.samples import SampleWork
from flbot.telegram import bot as bot_module
from tests.test_market_bot import (
    PLACED,
    SIBLINGS,
    TITLES,
    market_app,
    publisher,
    three_waiting,
    waiting_kworks,
)
from tests.test_sessions_transfer import TOKEN, FakeCallback, make_app
from tests.test_subscription import assert_well_formed
from tests.test_tz_files import Click, callbacks

SAVED = "✅ Пример сохранён в портфолио."
SAMPLES = ("Пример: бот записи для барбершопа", "Пример: парсер цен в таблицу")
SLOW = (
    "Форма не заполнилась: Kwork отвечает медленно. Первый заход остановился на шаге "
    "«открытие страницы», второй, одним пакетом, — на шаге «открытие страницы»."
)
UNCONFIRMED = PublishResult(
    False, "Kwork не подтвердил создание кворка", unconfirmed=True, after_text="Кворк создан"
)


async def two_waiting_samples(db) -> list[str]:
    """Два примера работ ждут решения."""
    items = {
        f"s{number}": {
            "work": SampleWork(
                title=title, category="Разработка и IT", section="Создание сайта", attribute="Бот"
            ).to_dict(),
            "hint": "",
            "created": float(number),
        }
        for number, title in enumerate(SAMPLES, 1)
    }
    await db.kv_set("pf_drafts:1", items)
    return list(items)


def saving(outcomes: dict[str, PublishResult], calls: list[str]):
    """Подставное сохранение примера в портфолио."""

    async def fake_save(sessions, chat_id, work):
        calls.append(work.title)
        return outcomes.get(work.title, PublishResult(True, SAVED))

    return fake_save


async def note_of(db, kind: str = "kwork") -> dict | None:
    return await db.kv_get(f"{bot_module.AUTOPUB_KV}:{kind}:1")


async def due(db, kind: str = "kwork") -> None:
    """Назначенное время повтора наступило."""
    note = await note_of(db, kind)
    note["at"] = time.time() - 1
    await db.kv_set(f"{bot_module.AUTOPUB_KV}:{kind}:1", note)


async def test_auto_publish_switches_are_off_by_default_and_work_in_any_mode(tmp_path, monkeypatch):
    app, db, _engine = await market_app(tmp_path, monkeypatch)
    auto = await app.person_auto(1)
    assert not auto.auto_kworks and not auto.auto_samples
    panel = callbacks(await app.mode_panel(1))
    assert panel[panel.index("cfg:auto_chat") + 1 : panel.index("cfg:auto_chat") + 3] == [
        "cfg:auto_kworks",
        "cfg:auto_samples",
    ]
    on = FakeCallback(1, "cfg:auto_kworks")
    await app.cb_auto(on)
    assert (await app.person_auto(1)).auto_kworks and not (await app.person_auto(1)).auto_samples
    assert "Авто-кворки включены" in on.answers[-1] and "Правила бирж запрещают" in on.answers[-1]
    assert "режиме «Авто»" not in on.answers[-1]  # постановка работает и в ручном режиме
    await app.cb_auto(FakeCallback(1, "cfg:auto_samples"))
    text = await app.mode_text(1)
    assert "🛒 <b>Авто-кворки</b>" in text and "На биржу придуманное уходит само" in (
        await app.market_panel(1)
    )[0]
    await db.close()


async def test_waiting_kworks_and_samples_are_put_on_kwork_by_the_bot_itself(tmp_path, monkeypatch):
    """Переключатели выключены — ничего не уходит; без входа на Kwork — тоже. Включены — всё ждущее
    ставится по очереди, снимки и результат приходят человеку, в журнале — строка на каждую попытку."""
    app, db, _engine = await market_app(tmp_path, monkeypatch)
    ids = await three_waiting(db)
    await two_waiting_samples(db)
    calls: list[str] = []
    saves: list[str] = []
    monkeypatch.setattr(bot_module, "publish_kwork", publisher({}, calls))
    monkeypatch.setattr(bot_module, "save_sample", saving({}, saves))

    await app.autopublish_round()
    app.config.auto.auto_kworks = app.config.auto.auto_samples = True
    await db.kv_set(f"{bot_module.SESSIONS_KV}:1", {"kwork": False})
    await app.autopublish_round()
    assert calls == [] and saves == [] and app.bot.sent == []  # выключено и без входа — молча

    await db.kv_set(f"{bot_module.SESSIONS_KV}:1", {"kwork": True})
    await app.autopublish_round()
    assert calls == list(TITLES) and saves == list(SAMPLES)
    stored = await db.kv_get("kwork_drafts:1", {})
    assert all(stored[item_id]["sent"] for item_id in ids)
    assert all(item["sent"] for item in (await db.kv_get("pf_drafts:1", {})).values())
    said = "\n".join(app.bot.sent)
    assert "🤖 Ставлю на Kwork сам, по очереди: 3" in said and "заполняю форму…" in said
    assert "Готово: поставлено 3 из 3" in said and PLACED in said
    assert "🤖 Сохраняю в портфолио Kwork сам, по очереди: 2" in said
    assert "загружаю в портфолио…" in said and "Готово: сохранено 2 из 2" in said and SAVED in said
    assert "Попробую ещё раз" not in said and not app._market_busy
    assert await note_of(db, "kwork") is None and await note_of(db, "sample") is None
    await app.autopublish_round()  # всё поставлено — повторять нечего
    assert len(calls) == len(TITLES) and len(saves) == len(SAMPLES)
    await db.close()


async def test_a_failed_auto_publish_is_retried_later_and_told_briefly_the_second_time(
    tmp_path, monkeypatch
):
    """26.12.2026: Kwork не открыл страницу создания кворка — бот дважды сдался и попросил нажать
    ещё раз. Теперь сбой повторяется сам: сперва через десять минут; о той же причине второй раз —
    одной строкой, без вступления и снимков. Вышло — дальше очередь едет сама."""
    app, db, _engine = await market_app(tmp_path, monkeypatch)
    ids = await three_waiting(db)
    calls: list[str] = []
    monkeypatch.setattr(
        bot_module, "publish_kwork", publisher({TITLES[0]: PublishResult(False, SLOW)}, calls)
    )
    app.config.auto.auto_kworks = True
    await app.autopublish_round()
    assert calls == [TITLES[0]]  # на первом сбое очередь остановилась
    assert SLOW in app.bot.sent[-2] and "Парсер цен" not in "\n".join(app.bot.sent)
    assert "Остальные (3) тоже ставлю сам" in app.bot.sent[-1] and "Попробую ещё раз сам" in (
        app.bot.sent[-1]
    )
    note = await note_of(db)
    assert note["retry"] is True and note["tries"] == 1 and note["last"] == SLOW
    assert 0 < note["at"] - time.time() <= bot_module.AUTOPUB_DELAYS[0]

    app.bot.sent.clear()
    await app.autopublish_round()
    assert calls == [TITLES[0]] and app.bot.sent == []  # время повтора ещё не пришло

    await due(db)
    await app.autopublish_round()
    assert calls == [TITLES[0], TITLES[0]] and len(app.bot.sent) == 1  # та же причина — коротко
    assert "опять не вышло — та же причина" in app.bot.sent[0] and "Kwork отвечает медленно" in (
        app.bot.sent[0]
    )
    assert "заполняю форму" not in app.bot.sent[0]
    note = await note_of(db)
    assert note["tries"] == 2 and 0 < note["at"] - time.time() <= bot_module.AUTOPUB_DELAYS[1]

    monkeypatch.setattr(bot_module, "publish_kwork", publisher({}, calls))
    await due(db)
    await app.autopublish_round()
    assert calls == [TITLES[0], TITLES[0], *TITLES]  # Kwork ответил — поставлены все три
    stored = await db.kv_get("kwork_drafts:1", {})
    assert all(stored[item_id]["sent"] for item_id in ids) and await note_of(db) is None
    assert app.bot.sent[-1].count(PLACED) == 1 and "Готово: поставлено" not in app.bot.sent[-1]
    await db.close()


async def test_another_failure_after_a_quiet_one_is_told_in_full(tmp_path, monkeypatch):
    """Молчаливый повтор — только про ту же ошибку: новая причина рассказывается целиком."""
    app, db, _engine = await market_app(tmp_path, monkeypatch)
    await three_waiting(db)
    calls: list[str] = []
    changed = PublishResult(False, "На форме нет кнопки «Продолжить» — страница изменилась.")
    monkeypatch.setattr(bot_module, "publish_kwork", publisher({TITLES[0]: changed}, calls))
    app.config.auto.auto_kworks = True
    await db.kv_set(f"{bot_module.AUTOPUB_KV}:kwork:1", {"at": 0, "tries": 2, "last": SLOW})
    await app.autopublish_round()
    assert calls == [TITLES[0]] and changed.text in app.bot.sent[0]
    assert "опять не вышло" not in "\n".join(app.bot.sent) and "Попробую ещё раз сам" in (
        app.bot.sent[-1]
    )
    await db.close()


async def test_auto_publish_waits_for_the_person_when_kwork_did_not_confirm(tmp_path, monkeypatch):
    """«Получилось?» — решает человек: пока он не ответил, бот не ставит ни этот кворк, ни следующие
    (вдруг тот уже создан). Ответил «да» — очередь едет дальше."""
    app, db, _engine = await market_app(tmp_path, monkeypatch)
    ids = await three_waiting(db)
    calls: list[str] = []
    monkeypatch.setattr(bot_module, "publish_kwork", publisher({TITLES[0]: UNCONFIRMED}, calls))
    app.config.auto.auto_kworks = True
    await app.autopublish_round()
    assert calls == [TITLES[0]] and "получилось?" in app.bot.sent[-1]
    assert f"kw:yes:{ids[0]}" in callbacks(app.bot.markups[-1]) and await note_of(db) is None
    await app.autopublish_round()
    assert calls == [TITLES[0]] and len(app.bot.sent) == 3  # ждёт ответа, форму не будит

    monkeypatch.setattr(bot_module, "publish_kwork", publisher({}, calls))
    await app.cb_market(Click(1, f"kw:yes:{ids[0]}"))
    await app.autopublish_round()
    assert calls == [TITLES[0], TITLES[1], TITLES[2]]
    stored = await db.kv_get("kwork_drafts:1", {})
    assert all(stored[item_id]["sent"] for item_id in ids)
    await db.close()


async def test_twins_left_alone_do_not_wake_the_form_every_round(tmp_path, monkeypatch):
    app, db, _engine = await market_app(tmp_path, monkeypatch)
    await waiting_kworks(db, SIBLINGS)
    calls: list[str] = []
    monkeypatch.setattr(bot_module, "publish_kwork", publisher({}, calls))
    app.config.auto.auto_kworks = True
    await app.autopublish_round()
    assert calls == [SIBLINGS[0][0], SIBLINGS[2][0]]
    said = len(app.bot.sent)
    for _ in range(3):
        await app.autopublish_round()
    assert len(calls) == 2 and len(app.bot.sent) == said  # одни близнецы: о них сказано один раз
    await db.close()


async def test_a_sample_that_did_not_save_is_retried_too(tmp_path, monkeypatch):
    app, db, _engine = await market_app(tmp_path, monkeypatch)
    await two_waiting_samples(db)
    saves: list[str] = []
    broken = PublishResult(False, "Kwork не принял пример: Загрузите изображение.")
    monkeypatch.setattr(bot_module, "save_sample", saving({SAMPLES[0]: broken}, saves))
    app.config.auto.auto_samples = True
    await app.autopublish_round()
    assert saves == [SAMPLES[0]] and broken.text in app.bot.sent[-2]
    assert "Остальные (2) ждут своей очереди." in app.bot.sent[-1] and "Попробую ещё раз сам" in (
        app.bot.sent[-1]
    )
    note = await note_of(db, "sample")
    assert note["retry"] is True and note["last"] == broken.text
    await due(db, "sample")
    await app.autopublish_round()
    assert saves == [SAMPLES[0], SAMPLES[0]] and "опять не вышло" in app.bot.sent[-1]
    await db.close()


async def test_a_batch_says_that_it_goes_to_kwork_by_itself(tmp_path, monkeypatch):
    app, db, _engine = await market_app(tmp_path, monkeypatch)

    async def made(kind, chat_id, **kwargs):
        return True

    monkeypatch.setattr(app, "make_market", made)
    assert await app.make_batch(bot_module.KW, 1) == 5
    assert "все в «🛒 Кворки»" in app.bot.sent[-1]  # переключатель выключен — как раньше, кнопками
    app.bot.sent.clear()
    app.config.auto.auto_kworks = app.config.auto.auto_samples = True
    assert await app.make_batch(bot_module.PF, 1) == 5
    assert "5 примеров ждут решения" in app.bot.sent[-1] and "сохраняю в портфолио Kwork сам" in (
        app.bot.sent[-1]
    )
    app.bot.sent.clear()
    await app.make_batch(bot_module.KW, 1)
    assert "5 кворков ждут решения" in app.bot.sent[-1] and "ставлю на Kwork сам" in app.bot.sent[-1]
    await db.close()


async def test_the_owner_gets_everything_switched_on_once(tmp_path):
    """«Настрой всю автоматизацию»: один раз бот включает владельцу то, что было за его кнопками,
    и снимает паузу уведомлений. Дальше его настройки неприкосновенны; свежая установка и платный
    бот — как раньше."""
    db = await Database.open(tmp_path / "bot.db")
    fresh = await Database.open(tmp_path / "fresh.db")
    paid_db = await Database.open(tmp_path / "paid.db")
    try:
        app = make_app(fresh)
        app.owner_id = 1
        await app.restore_state()
        assert not app.config.auto.auto_kworks and app.owner_replies_note == ""
        assert await fresh.kv_get(bot_module.OWNER_EVERYTHING_KV) is True

        app = make_app(db)
        app.owner_id = 1
        await db.kv_set("mode", "auto")  # прежние просьбы владельца уже исполнены — скажет только новое
        await db.kv_set(
            "auto_config",
            {
                "lightning": True,
                "auto_replies": True,
                "auto_jobs": True,
                "auto_delivery": True,
                "auto_chat": True,
            },
        )
        await db.kv_set(f"{bot_module.USER_MODE_KV}:1", "muted")
        await db.kv_set(f"{bot_module.MUTED_AT_KV}:1", time.time())
        await app.restore_state()
        auto = app.config.auto
        assert auto.auto_chat and auto.auto_kworks and auto.auto_samples and auto.lightning
        assert (await db.kv_get("auto_config"))["auto_samples"] is True
        assert await db.kv_get(f"{bot_module.USER_MODE_KV}:1") == "all"  # заказы снова приходят
        assert await db.kv_get(f"{bot_module.MUTED_AT_KV}:1") is None
        note = app.owner_replies_note
        assert "Вся автоматика — включил сам" in note and "авто-кворки" in note
        assert "авто-примеры" in note and "сняты с паузы" in note
        assert "авто-ответы в чате" not in note.split(".")[0]  # что уже работало — не засчитано
        assert_well_formed([note])

        app.config.auto.auto_kworks = False  # потом выключил сам
        await app.save_person_auto(1, app.config.auto)
        app.owner_replies_note = ""
        await app.restore_state()
        assert not app.config.auto.auto_kworks and app.owner_replies_note == ""

        paid = make_app(paid_db)
        paid.env = Env(telegram_bot_token=TOKEN, payment_text="Подписка: 15 000 ₽ в месяц")
        paid.owner_id = 1
        await paid_db.kv_set("auto_config", {"lightning": True})
        await paid.restore_state()
        assert not paid.config.auto.auto_kworks and paid.owner_replies_note == ""
        assert await paid.autopublishers() == [] and (await app.autopublishers()) == [1]
    finally:
        await db.close()
        await fresh.close()
        await paid_db.close()
