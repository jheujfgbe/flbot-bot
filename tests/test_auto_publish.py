"""Авто-постановка: придуманные кворки и примеры работ уходят на Kwork сами, без кнопки человека.
27 декабря 2026 владелец написал: «настрой всю автоматизацию — ничего не работает: не отправляет
сообщения, не кидает кворки на биржу и примеры тоже». Настоящий Kwork не нужен: публикация
заменена загушкой — важно, кто, когда и что говорит человеку."""

from __future__ import annotations

import logging
import time

from flbot.config import Env
from flbot.db import Database
from flbot.market.publisher import PublishResult
from flbot.market.samples import SampleWork
from flbot.telegram import bot as bot_module
from flbot.telegram.bot import BotApp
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
from tests.test_tz_files import Click, FakeBot, callbacks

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
    assert calls == list(TITLES)  # сбой у первого — остальные за ним всё равно поставлены
    assert any(SLOW in message for message in app.bot.sent)  # причина рассказана целиком
    assert sum("заполняю форму" in message for message in app.bot.sent) == 3
    assert "Попробую ещё раз сам" in app.bot.sent[-1]  # итог круга: неудачный — повтором
    note = await note_of(db)
    assert note["retry"] is True and note["tries"] == 1 and note["last"] == SLOW
    assert 0 < note["at"] - time.time() <= bot_module.AUTOPUB_DELAYS[0]

    app.bot.sent.clear()
    await app.autopublish_round()
    assert calls == list(TITLES) and app.bot.sent == []  # время повтора ещё не пришло

    await due(db)
    await app.autopublish_round()
    assert calls == [*TITLES, TITLES[0]] and len(app.bot.sent) == 1  # та же причина — коротко
    assert "опять не вышло — та же причина" in app.bot.sent[0] and "Kwork отвечает медленно" in (
        app.bot.sent[0]
    )
    assert "заполняю форму" not in app.bot.sent[0]
    note = await note_of(db)
    assert note["tries"] == 2 and 0 < note["at"] - time.time() <= bot_module.AUTOPUB_DELAYS[1]

    monkeypatch.setattr(bot_module, "publish_kwork", publisher({}, calls))
    await due(db)
    await app.autopublish_round()
    assert calls == [*TITLES, TITLES[0], TITLES[0]]  # Kwork ответил — последний на месте
    stored = await db.kv_get("kwork_drafts:1", {})
    assert all(stored[item_id]["sent"] for item_id in ids) and await note_of(db) is None
    assert app.bot.sent[-1].count(PLACED) == 1 and "Готово: поставлено" not in app.bot.sent[-1]
    await db.close()


async def test_auto_queue_stops_when_the_next_kwork_fails_for_the_same_reason(tmp_path, monkeypatch):
    """Причина повторилась и у следующего кворка — неполадка общая (биржа не отвечает, вход пропал):
    дальше очередь не идёт, повтор — по расписанию. Один лишний заход вместо девяти."""
    app, db, _engine = await market_app(tmp_path, monkeypatch)
    await three_waiting(db)
    calls: list[str] = []
    lost = PublishResult(False, "нет входа на Kwork — сессия не сработалась")
    monkeypatch.setattr(bot_module, "publish_kwork", publisher({TITLES[0]: lost, TITLES[1]: lost}, calls))
    app.config.auto.auto_kworks = True
    await app.autopublish_round()
    assert calls == [TITLES[0], TITLES[1]]  # третий не трогали
    assert "Остальные (3) тоже ставлю сам" in app.bot.sent[-1]
    note = await note_of(db)
    assert note["retry"] is True and note["last"] == lost.text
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
    assert calls == list(TITLES) and changed.text in app.bot.sent[0]
    assert "опять не вышло" not in "\n".join(app.bot.sent) and "Попробую ещё раз сам" in (
        app.bot.sent[-1]
    )
    await db.close()


async def test_an_unclear_kwork_waits_for_the_person_and_the_queue_goes_on(tmp_path, monkeypatch):
    """«Получилось?» — решает человек: пока он не ответил, бот не трогает этот кворк (вдруг тот уже
    создан) — но очередь не стоит, остальные ставятся. 27.12.2026 один непонятный кворк держал девять
    ждущих до самого перезапуска. Ответил «нет» — кворк снова в очереди, «да» — отмечен."""
    app, db, _engine = await market_app(tmp_path, monkeypatch)
    ids = await three_waiting(db)
    held = f"{bot_module.UNCLEAR_KV}:kwork:1"
    calls: list[str] = []
    monkeypatch.setattr(bot_module, "publish_kwork", publisher({TITLES[0]: UNCONFIRMED}, calls))
    app.config.auto.auto_kworks = True
    await app.autopublish_round()
    assert calls == list(TITLES)  # непонятный не держит очередь: за ним поставлены остальные
    assert "получилось?" in app.bot.sent[-1]  # вопрос — нижним сообщением
    assert f"kw:yes:{ids[0]}" in callbacks(app.bot.markups[-1]) and await note_of(db) is None
    assert list(await db.kv_get(held)) == [ids[0]]
    stored = await db.kv_get("kwork_drafts:1", {})
    assert not stored[ids[0]].get("sent") and stored[ids[1]]["sent"] and stored[ids[2]]["sent"]
    sent = len(app.bot.sent)
    await app.autopublish_round()
    assert calls == list(TITLES) and len(app.bot.sent) == sent  # ждёт ответа, форму не будит

    await app.cb_market(Click(1, f"kw:no:{ids[0]}"))
    assert await db.kv_get(held) == {}  # «нет» — кворк снова в очереди
    await app.autopublish_round()
    assert calls == [*TITLES, TITLES[0]] and "получилось?" in app.bot.sent[-1]  # остальных не трогает
    monkeypatch.setattr(bot_module, "publish_kwork", publisher({}, calls))
    await app.cb_market(Click(1, f"kw:yes:{ids[0]}"))
    stored = await db.kv_get("kwork_drafts:1", {})
    assert all(stored[item_id]["sent"] for item_id in ids) and await db.kv_get(held) == {}
    await app.autopublish_round()
    assert calls == [*TITLES, TITLES[0]] and 1 not in app._market_unconfirmed
    await db.close()


async def test_a_question_whose_cause_is_already_fixed_does_not_hold_the_queue(tmp_path, monkeypatch):
    """27.12.2026: «Готово» нажат, биржа не подтвердила — и вопрос «получилось?» держал очередь
    кворков до самого перезапуска, хотя подпись на странице была из тех, что работающая версия уже
    поправила. Такая подпись — не вопрос, а сбой: сказано, и повтор придёт сам по расписанию."""
    app, db, _engine = await market_app(tmp_path, monkeypatch)
    await three_waiting(db)
    calls: list[str] = []
    fixed = PublishResult(
        False,
        "Kwork не подтвердил создание кворка",
        unconfirmed=True,
        after_text="… Бизнес и жизнь Пакеты недоступны для выбранной рубрики и классификаций …",
    )
    monkeypatch.setattr(bot_module, "publish_kwork", publisher({TITLES[0]: fixed}, calls))
    app.config.auto.auto_kworks = True
    await app.autopublish_round()
    said = "".join(app.bot.sent)
    assert calls == list(TITLES) and "получилось?" not in said and "Kwork не подтвердил" in said
    assert await db.kv_get(f"{bot_module.UNCONFIRMED_KV}:1") is None  # вопроса нет — очередь свободна
    assert 1 not in app._market_unconfirmed
    note = await note_of(db)
    assert note["retry"] and note["tries"] == 1 and "Попробую ещё раз сам" in said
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


async def test_an_unanswered_question_survives_a_restart(tmp_path, monkeypatch):
    """27.12.2026: каждый новый прогон бота забывал про вопрос «получилось?», снова открывал форму
    (в кабинете владельца от каждого прогона оставался черновик) и снова задавал тот же вопрос.
    Теперь вопрос переживает перезапуск: спрошенный кворк бот не трогает, повторного вопроса нет,
    через несколько часов молчания — одно напоминание с теми же кнопками. Ответ «нет» снимает
    вопрос и возвращает кворк в очередь."""
    app, db, _engine = await market_app(tmp_path, monkeypatch)
    ids = await three_waiting(db)
    calls: list[str] = []
    monkeypatch.setattr(bot_module, "publish_kwork", publisher({TITLES[0]: UNCONFIRMED}, calls))
    app.config.auto.auto_kworks = True
    await app.autopublish_round()
    asked = await db.kv_get(f"{bot_module.UNCONFIRMED_KV}:1")
    assert asked["kind"] == "kwork" and asked["id"] == ids[0] and asked["after"] == "Кворк создан"
    assert calls == list(TITLES)  # остальные за это время поставлены

    again = BotApp(Env(telegram_bot_token=TOKEN), app.config, db, app.pipeline)  # тот же бот, новая память
    again.bot = FakeBot()
    again.owner_id = 1
    await again.restore_market_questions()
    await again.autopublish_round()
    assert calls == list(TITLES) and again.bot.sent == []  # форму не открывал, вопроса не задавал
    assert 1 in again._market_unconfirmed

    await db.kv_set(
        f"{bot_module.UNCONFIRMED_KV}:1",
        {**asked, "asked": time.time() - bot_module.UNCONFIRMED_REMIND_SEC - 60},
    )
    await again.autopublish_round()
    assert "Жду ответа" in again.bot.sent[-1] and f"kw:yes:{ids[0]}" in callbacks(again.bot.markups[-1])
    again.bot.sent.clear()
    await again.autopublish_round()
    assert again.bot.sent == [] and calls == list(TITLES)  # второе напоминание — только через полсутка

    await again.cb_market(Click(1, f"kw:no:{ids[0]}"))
    assert 1 not in again._market_unconfirmed and await db.kv_get(f"{bot_module.UNCONFIRMED_KV}:1") is None
    assert await db.kv_get(f"{bot_module.UNCLEAR_KV}:kwork:1") == {}  # кворк снова в очереди
    await again.autopublish_round()
    assert calls == [*TITLES, TITLES[0]]  # «нет» — очередь пробует снова
    await db.close()


async def test_kwork_that_is_already_on_the_exchange_is_not_placed_twice(tmp_path, monkeypatch):
    """Кворк мог уйти на биржу руками из черновика или в прошлом прогоне: перед постановкой бот
    сверяется с кабинетом продавца и такой кворк отмечает поставленным, не открывая форму.
    Кабинет не прочитался — ставит как раньше, ничего не отмечая."""
    app, db, _engine = await market_app(tmp_path, monkeypatch)
    ids = await three_waiting(db)
    calls: list[str] = []
    monkeypatch.setattr(bot_module, "publish_kwork", publisher({}, calls))

    async def titles(self, chat_id):
        return {bot_module.title_key(TITLES[1])}

    monkeypatch.setattr(BotApp, "exchange_titles", titles)
    app.config.auto.auto_kworks = True
    await app.autopublish_round()
    assert calls == [TITLES[0], TITLES[2]]  # второй уже стоит — форма под него не открывалась
    stored = await db.kv_get("kwork_drafts:1", {})
    assert all(stored[item_id]["sent"] for item_id in ids)
    assert "Готово: поставлено 2 из 2" in app.bot.sent[-1]

    calls.clear()
    await three_waiting(db)

    async def unread(self, chat_id):
        return None

    monkeypatch.setattr(BotApp, "exchange_titles", unread)
    await app.autopublish_round()
    assert len(calls) == 3
    await db.close()


async def test_a_question_whose_cause_is_fixed_is_lifted_by_the_bot_itself(tmp_path, monkeypatch):
    """27.12.2026: кворк не встал из-за «1 Telegram-бот» в поле объёма — биржа требует русский текст.
    Причина поправлена в этой версии: вопрос «получилось?» с такой подписью бот снимает сам и
    пробует снова; вопрос с иной подписью по-прежнему ждёт человека. То же с отказом пакетов
    рубрики — такой кворк теперь ставится вторым заходом одним пакетом."""
    app, db, _engine = await market_app(tmp_path, monkeypatch)
    ids = list(await three_waiting(db))
    question = f"{bot_module.UNCONFIRMED_KV}:1"
    for caption in (
        "Не менее 35% текста должно быть написано на русском языке",
        "Пакеты недоступны для выбранной рубрики и классификаций",
    ):
        await db.kv_set(question, {"kind": "kwork", "id": ids[0], "after": f"… {caption}"})
        await app.restore_market_questions()
        assert app._market_unconfirmed == {} and await db.kv_get(question) is None
    other = {"kind": "kwork", "id": ids[0], "after": "Загрузите обложку", "asked": time.time()}
    await db.kv_set(question, other)
    await app.restore_market_questions()
    assert app._market_unconfirmed[1] == ("kwork", ids[0], other["after"])
    await db.close()


async def test_an_unanswered_question_expires_after_a_day(tmp_path, monkeypatch):
    """Сутки без ответа — «не получилось»: вопрос снимается, очередь пробует снова (сверка с
    кабинетом перед постановкой не даст поставить кворк дважды). Раньше суток — ждёт."""
    app, db, _engine = await market_app(tmp_path, monkeypatch)
    await three_waiting(db)
    calls: list[str] = []
    monkeypatch.setattr(bot_module, "publish_kwork", publisher({TITLES[0]: UNCONFIRMED}, calls))
    app.config.auto.auto_kworks = True
    await app.autopublish_round()
    assert calls == list(TITLES)
    saved = await db.kv_get(f"{bot_module.UNCONFIRMED_KV}:1")
    soon = time.time() - bot_module.UNCONFIRMED_EXPIRE_SEC + 600  # до суток ещё десять минут
    await db.kv_set(f"{bot_module.UNCONFIRMED_KV}:1", {**saved, "asked": soon})
    await db.kv_set(f"{bot_module.UNCLEAR_KV}:kwork:1", {saved["id"]: soon})
    await app.autopublish_round()
    assert calls == list(TITLES) and 1 in app._market_unconfirmed  # ещё не сутки
    old = time.time() - bot_module.UNCONFIRMED_EXPIRE_SEC - 60
    await db.kv_set(f"{bot_module.UNCONFIRMED_KV}:1", {**saved, "asked": old})
    await db.kv_set(f"{bot_module.UNCLEAR_KV}:kwork:1", {saved["id"]: old})
    await app.autopublish_round()
    assert calls == [*TITLES, TITLES[0]]  # вопрос снят — пробует снова
    assert await db.kv_get(f"{bot_module.UNCONFIRMED_KV}:1") is not None  # и снова ждёт ответа
    await db.close()


async def test_retries_are_not_kept_waiting_after_a_fix_of_publishing(tmp_path, monkeypatch):
    """Повтор после сбоя назначен на вечер — а ошибку только что поправили: после правки постановки
    все назначенные повторы сбрасываются, и очередь пробует сразу. Один раз на версию правки."""
    app, db, _engine = await market_app(tmp_path, monkeypatch)
    ids = await three_waiting(db)
    calls: list[str] = []
    monkeypatch.setattr(bot_module, "publish_kwork", publisher({}, calls))
    for kind in ("kwork", "sample"):
        await db.kv_set(
            f"{bot_module.AUTOPUB_KV}:{kind}:1", {"at": time.time() + 7200, "tries": 2, "retry": True}
        )
    # вопрос «получилось?», заданный до правки (страница об ошибке молчала), снимается тоже:
    # его причиной могло быть то самое, что поправлено, — очередь пробует снова
    asked = f"{bot_module.UNCONFIRMED_KV}:1"
    await db.kv_set(asked, {"kind": "kwork", "id": ids[0], "after": "Кворк создан", "asked": 1.0})
    app._market_unconfirmed[1] = ("kwork", ids[0], "Кворк создан")
    app.config.auto.auto_kworks = True
    await app.restore_state()
    assert await note_of(db) is None and await note_of(db, "sample") is None
    assert await db.kv_get(bot_module.PUBLISH_FIX_KV) == bot_module.PUBLISH_FIX
    assert await db.kv_get(asked) is None and 1 not in app._market_unconfirmed
    await app.autopublish_round()
    assert calls == list(TITLES)  # повтора не ждали — поставил сразу
    stored = await db.kv_get("kwork_drafts:1", {})
    assert all(stored[item_id]["sent"] for item_id in ids)
    late = {"at": time.time() + 7200, "tries": 1, "retry": True}
    await db.kv_set(f"{bot_module.AUTOPUB_KV}:sample:1", late)
    await app.restore_state()
    assert await note_of(db, "sample") is not None  # та же версия — назначенное время не трогается
    await db.close()


def test_the_log_line_keeps_the_words_of_the_exchange(caplog):
    """27.12.2026: в журнале осталось только «не подтвердил создание» — подписи самой биржи
    обрезались. Теперь неудача пишется с подписями и ответом биржи, без её идентификаторов."""
    caplog.set_level(logging.INFO, logger="flbot.telegram.bot")
    result = PublishResult(
        False,
        "Kwork не подтвердил создание кворка — и я ничего не отметил.\nПодписи биржи: Не более 12345678",
        note="HTTP 200, application/json; success: False | Не более 12345678",
    )
    BotApp._log_published("Кворк", result, 1, auto=True)
    line = caplog.records[-1].getMessage()
    assert "кворк не поставлен:" in line and "Подписи биржи: Не более <n>" in line and ", сам)" in line
    assert "HTTP 200" in line and "success: False" in line and "12345678" not in line
    assert BotApp._log_published("Пример", PublishResult(True, "✅ Пример сохранён в портфолио."), 1) is None
    assert "пример поставлен" in caplog.records[-1].getMessage()


async def test_a_sample_that_did_not_save_is_retried_too(tmp_path, monkeypatch):
    app, db, _engine = await market_app(tmp_path, monkeypatch)
    await two_waiting_samples(db)
    saves: list[str] = []
    broken = PublishResult(False, "Kwork не принял пример: Загрузите изображение.")
    monkeypatch.setattr(bot_module, "save_sample", saving({SAMPLES[0]: broken}, saves))
    app.config.auto.auto_samples = True
    await app.autopublish_round()
    assert saves == list(SAMPLES) and any(broken.text in message for message in app.bot.sent)
    assert "Остальные (1) ждут своей очереди." in app.bot.sent[-1] and "Попробую ещё раз сам" in (
        app.bot.sent[-1]
    )
    note = await note_of(db, "sample")
    assert note["retry"] is True and note["last"] == broken.text
    await due(db, "sample")
    await app.autopublish_round()
    assert saves == [*SAMPLES, SAMPLES[0]] and "опять не вышло" in app.bot.sent[-1]
    await db.close()


async def test_an_unclear_sample_does_not_hold_the_other_samples(tmp_path, monkeypatch):
    """То же для примеров: окно не закрылось понятным образом — этот пример ждёт ответа человека,
    следующий сохраняется."""
    app, db, _engine = await market_app(tmp_path, monkeypatch)
    await two_waiting_samples(db)
    calls: list[str] = []
    unclear = PublishResult(False, "Kwork не подтвердил сохранение примера", unconfirmed=True)
    monkeypatch.setattr(bot_module, "save_sample", saving({SAMPLES[0]: unclear}, calls))
    app.config.auto.auto_samples = True
    await app.autopublish_round()
    assert calls == list(SAMPLES) and "получилось?" in app.bot.sent[-1]
    assert len(await db.kv_get(f"{bot_module.UNCLEAR_KV}:sample:1")) == 1
    sent = len(app.bot.sent)
    await app.autopublish_round()
    assert calls == list(SAMPLES) and len(app.bot.sent) == sent  # ждёт ответа, окно не открывает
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


async def test_missing_site_portfolio_does_not_stop_other_services(tmp_path, monkeypatch):
    app, db, _engine = await market_app(tmp_path, monkeypatch)
    try:
        await three_waiting(db)
        calls = []
        missing = PublishResult(False, "Необходимо загрузить не менее 5 примеров работ.")
        monkeypatch.setattr(bot_module, "publish_kwork", publisher(dict.fromkeys(TITLES[:2], missing), calls))
        app.config.auto.auto_kworks = True
        await app.autopublish_round()
        assert calls == list(TITLES[:3])
    finally:
        await db.close()


async def test_login_loss_pauses_only_this_kwork_queue_until_verified(tmp_path, monkeypatch):
    from unittest.mock import AsyncMock

    app, db, _ = await market_app(tmp_path, monkeypatch)
    try:
        ids = await three_waiting(db)
        calls = []
        lost = PublishResult(False, "Kwork просит войти: сессия не сработала")
        monkeypatch.setattr(bot_module, "publish_kwork", publisher({TITLES[0]: lost}, calls))
        app.config.auto.auto_kworks = True
        await db.kv_set("sessions:2", {"kwork": True})
        await app.autopublish_round()
        await app.autopublish_round()
        assert calls == [TITLES[0]]
        assert not await app.can_send("kwork", 1)
        assert await app.can_send("kwork", 2)
        assert (await note_of(db))["last"] == lost.text
        monkeypatch.setattr(app.sessions, "check", AsyncMock(return_value=(True, "OK")))
        await app.check_session("kwork", 1)
        assert await note_of(db) is None
        monkeypatch.setattr(bot_module, "publish_kwork", publisher({}, calls))
        await app.autopublish_round()
        assert calls == [TITLES[0], *TITLES]
        saved = await db.kv_get("kwork_drafts:1")
        assert all(saved[key]["sent"] for key in ids)
    finally:
        await db.close()
