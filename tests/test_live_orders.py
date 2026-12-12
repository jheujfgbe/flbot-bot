"""Живость заказов: список «📚 Заказы» и дайджесты — только то, что биржи показывают сейчас."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

from flbot.config import load_config
from flbot.core.filters import FilterEngine, Verdict
from flbot.core.pipeline import GONE_NOTE, Pipeline, Processed, digest_page, order_card
from flbot.db import Database
from flbot.engine.proposal import Assessment
from flbot.models import Order
from flbot.platforms.freelancercom import parse_page
from flbot.telegram.bot import SCAN_NOTHING, SCAN_PAUSED_RUNNING, SCAN_RUNNING, ScanStats
from flbot.telegram.keyboards import card_keyboard
from tests.test_bot_parts import _order
from tests.test_sessions_transfer import SETTINGS_PATH, FakeCallback, callbacks, make_app

PAUSED_NOTE = "🔕 Уведомления на паузе"


class Sender:
    """Бот без сети: запоминает, что и с какими кнопками должно было уйти."""

    def __init__(self) -> None:
        self.messages: list[tuple[int, str, object]] = []

    async def send_message(self, chat_id: int, text: str, reply_markup=None) -> None:
        self.messages.append((chat_id, text, reply_markup))

    def texts(self, chat_id: int) -> list[str]:
        return [text for chat, text, _ in self.messages if chat == chat_id]


def message(chat_id: int):
    """Сообщение пользователя: команда «📚 Заказы»."""
    shown: list[tuple[str, object]] = []

    async def answer(text: str, reply_markup=None) -> None:
        shown.append((text, reply_markup))

    return SimpleNamespace(chat=SimpleNamespace(id=chat_id), answer=answer), shown


async def keep(db, order: Order, seen: datetime, *, status: str = "passed") -> None:
    """Заказ в базе: в выдаче биржи его видели в последний раз в момент seen."""
    await db.add_orders([order])
    await db.conn.execute(
        "UPDATE orders SET fetched_at = ?, seen_at = ? WHERE platform = ? AND external_id = ?",
        (
            (seen - timedelta(minutes=5)).isoformat(timespec="seconds"),
            seen.isoformat(timespec="seconds"),
            order.platform,
            order.external_id,
        ),
    )
    if status == "passed":
        await db.save_decision(
            order.platform, order.external_id, passed=True, decision=Processed(order, Verdict(True)).to_dict()
        )
    else:
        await db.save_decision(order.platform, order.external_id, passed=False)
    await db.conn.commit()


def kwork(key: str, title: str) -> Order:
    return _order(external_id=key, title=title, url=f"https://kwork.ru/projects/{key}")


# --- признак живости ---

def test_order_is_gone_only_after_the_exchange_stopped_showing_it():
    now = datetime.now(UTC)
    fresh = Order(platform="kwork", external_id="1", title="Живой", seen_at=now - timedelta(minutes=5))
    old = Order(platform="kwork", external_id="2", title="Мёртвый", seen_at=now - timedelta(hours=3))
    assert fresh.gone(now) is False and old.gone(now) is True
    assert old.gone(None) is False  # биржу не читали — «давно не видели» ничего не значит
    assert Order(platform="kwork", external_id="3", title="Без истории").gone(now) is False
    naive = Order(
        platform="kwork",
        external_id="4",
        title="Время без зоны",
        seen_at=(now - timedelta(hours=3)).replace(tzinfo=None),
    )
    assert naive.gone(now) is True


async def test_first_seen_stays_and_last_seen_is_refreshed(tmp_path):
    db = await Database.open(tmp_path / "bot.db")
    try:
        await db.add_orders([kwork("1", "Парсер")])
        first = await db.get_order_full("kwork", "1")
        await db.conn.execute("UPDATE orders SET seen_at = '2026-01-01T00:00:00+00:00'")
        await db.conn.commit()
        await db.add_orders([kwork("1", "Парсер")])
        again = await db.get_order_full("kwork", "1")
        assert again["fetched_at"] == first["fetched_at"]  # первое знакомство не меняется
        assert again["seen_at"] >= first["fetched_at"]  # а «видели только что» — обновилось
    finally:
        await db.close()


async def test_orders_from_before_this_change_count_as_last_seen_at_first_sight(tmp_path):
    path = tmp_path / "bot.db"
    db = await Database.open(path)
    await db.add_orders([kwork("1", "Парсер")])
    await db.conn.execute("UPDATE orders SET seen_at = ''")
    await db.conn.commit()
    await db.close()
    db = await Database.open(path)  # при следующем запуске база дополняется сама
    try:
        row = await db.get_order_full("kwork", "1")
        assert row["seen_at"] == row["fetched_at"]
    finally:
        await db.close()


async def test_scan_remembers_when_each_exchange_was_last_read(tmp_path):
    db = await Database.open(tmp_path / "bot.db")
    try:
        pipeline = Pipeline(db, FilterEngine(load_config(SETTINGS_PATH).filters), object())

        class Registry:
            statuses = {
                "kwork": SimpleNamespace(error=None),
                "flru": SimpleNamespace(error="сеть недоступна"),
            }
            fetched = {"kwork"}  # Kwork прочитан, FL.ru — нет

            async def fetch_orders(self, quick=False):
                return [kwork("1", "Парсер")]

        await pipeline.pending(Registry())
        assert set(pipeline.seen_ok) == {"kwork"}  # упавшая биржа время не обновляет
        await pipeline.pending(Registry(), quick=True)  # быстрый обход — то же самое
        assert set(pipeline.seen_ok) == {"kwork"}
        old = kwork("2", "Старый")
        old.seen_at = datetime.now(UTC) - timedelta(hours=3)
        assert pipeline.gone(old) is True
        assert pipeline.gone(kwork("3", "Только что увиденный")) is False
        old.platform = "flru"
        assert pipeline.gone(old) is False  # FL.ru не читалась — заказ не считаем закрытым
    finally:
        await db.close()


# --- «📚 Заказы» ---

async def test_orders_list_shows_only_what_exchanges_list_now(tmp_path):
    db = await Database.open(tmp_path / "bot.db")
    try:
        app = make_app(db)
        app.bot, app.owner_id = Sender(), 1
        app.pipeline.seen_ok = {"kwork": datetime.now(UTC)}
        now = datetime.now(UTC)
        await keep(db, kwork("1", "Свежий, ещё не показанный"), now)
        await keep(db, kwork("2", "Закрытый"), now - timedelta(hours=3))
        await db.mark_delivered(1, [("kwork", "2")])
        await keep(db, kwork("3", "Отсеянный фильтрами"), now, status="skipped")
        await keep(db, kwork("4", "Скрытый владельцем"), now)
        await db.kv_set("hidden:1", [["kwork", "4"]])
        flru_old = _order(platform="flru", external_id="5", title="FL.ru давно не читалась", url="https://www.fl.ru/projects/5/")
        await keep(db, flru_old, now - timedelta(hours=3))
        await db.mark_delivered(1, [("flru", "5")])

        ask, shown = message(1)
        await app.cmd_orders(ask)
        assert len(app.bot.messages) == 1  # список ушёл, а не «заказов нет»
        chat, text, _ = app.bot.messages[0]
        assert chat == 1 and "Заказы — открыты сейчас" in text and "стр. 1/1" in text
        assert "Свежий, ещё не показанный" in text and "FL.ru давно не читалась" in text
        assert "Закрытый" not in text and "Отсеянный" not in text and "Скрытый" not in text
        assert shown == []
        # список послали — заказ показан, дайджестом его повторять не нужно; скрытый тоже не приедет
        assert await app.deliver() == 0
        assert len(app.bot.messages) == 1 and await db.undelivered(1, 6) == []
    finally:
        await db.close()


async def test_feed_orders_older_than_a_day_are_not_listed(tmp_path):
    db = await Database.open(tmp_path / "bot.db")
    try:
        app = make_app(db)
        app.bot, app.owner_id = Sender(), 1
        now = datetime.now(UTC)
        app.pipeline.seen_ok = {"flru": now}
        today = _order(platform="flru", external_id="7", title="Сегодняшний", url="https://www.fl.ru/projects/7/")
        today.published_at = now - timedelta(hours=5)
        old = _order(platform="flru", external_id="8", title="Вчерашний", url="https://www.fl.ru/projects/8/")
        old.published_at = now - timedelta(hours=30)
        await keep(db, today, now)
        await keep(db, old, now)  # лента держит и закрытые: в выдаче он ещё есть
        await app.cmd_orders(message(1)[0])
        text = app.bot.texts(1)[-1]
        assert "Сегодняшний" in text and "Вчерашний" not in text
    finally:
        await db.close()


async def test_paused_notifications_are_explained_in_the_orders_list(tmp_path):
    db = await Database.open(tmp_path / "bot.db")
    try:
        app = make_app(db)
        app.bot, app.owner_id = Sender(), 1
        app.pipeline.seen_ok = {"kwork": datetime.now(UTC)}
        now = datetime.now(UTC)
        await keep(db, kwork("1", "Первый"), now)
        await keep(db, kwork("2", "Второй"), now)
        await app.cmd_orders(message(1)[0])
        assert PAUSED_NOTE not in app.bot.texts(1)[-1]
        await db.kv_set("user_mode:1", "muted")
        await app.cmd_orders(message(1)[0])
        assert PAUSED_NOTE in app.bot.texts(1)[-1]
    finally:
        await db.close()


async def test_scan_button_shows_the_list_to_a_paused_user(tmp_path):
    db = await Database.open(tmp_path / "bot.db")
    try:
        app = make_app(db)
        app.bot, app.owner_id = Sender(), 1
        app.pipeline.seen_ok = {"kwork": datetime.now(UTC)}
        now = datetime.now(UTC)
        await keep(db, kwork("1", "Первый"), now)
        await keep(db, kwork("2", "Второй"), now)
        await db.kv_set("user_mode:1", "muted")
        answers: list[str] = []

        class Notice:
            async def edit_text(self, text: str, reply_markup=None) -> None:
                answers.append(text)

        async def answer(text: str, reply_markup=None) -> Notice:
            answers.append(text)
            return Notice()

        async def scan() -> ScanStats:
            return ScanStats()

        app.run_scan = scan
        await app.cmd_scan(SimpleNamespace(chat=SimpleNamespace(id=1), answer=answer))
        assert "Готово" in answers[-1]
        # дайджест на паузе не придёт — открытые заказы показываем сразу списком
        _, text, _ = app.bot.messages[-1]
        assert "Заказы — открыты сейчас" in text and "Первый" in text and PAUSED_NOTE in text
    finally:
        await db.close()


def scan_button():
    """Нажатие «🔍 Сканировать»: что кнопка ответила в чат (answers) — списки идут через бот."""
    answers: list[str] = []

    class Notice:
        async def edit_text(self, text: str, reply_markup=None) -> None:
            answers.append(text)

    async def answer(text: str, reply_markup=None) -> Notice:
        answers.append(text)
        return Notice()

    return SimpleNamespace(chat=SimpleNamespace(id=1), answer=answer), answers


async def scanable_app(db, *keys: str):
    """Бот с владельцем и открытым заказом под каждым ключом; биржу только что читали."""
    app = make_app(db)
    app.bot, app.owner_id = Sender(), 1
    app.pipeline.seen_ok = {"kwork": datetime.now(UTC)}
    for key in keys:
        await keep(db, kwork(key, f"Заказ {key}"), datetime.now(UTC))
    return app


def scan_returning(stats: ScanStats):
    """Подмена обхода: ничего не делает, считает вызовы и возвращает заданный итог."""

    async def scan() -> ScanStats:
        scan.calls += 1
        return stats

    scan.calls = 0
    return scan


async def test_scan_button_shows_open_orders_when_nothing_is_new(tmp_path):
    """Жалоба владельца 2026-12-09: с поиском трудно работать. Кнопка «🔍» отвечала «новых нет» —
    и на этом всё. Теперь вслед за этим сразу список того, что открыто сейчас."""
    db = await Database.open(tmp_path / "bot.db")
    try:
        app = await scanable_app(db, "1", "2")
        app.run_scan = scan_returning(ScanStats())
        press, answers = scan_button()
        await app.cmd_scan(press)
        assert answers[-1] == SCAN_NOTHING
        _, text, _ = app.bot.messages[-1]
        assert "Заказы — открыты сейчас" in text and "Заказ 1" in text and "Заказ 2" in text
    finally:
        await db.close()


async def test_scan_button_while_a_round_is_running_shows_orders_at_once(tmp_path):
    """Круг уже идёт (он занимает минуты: модель пишет черновики) — раньше человек получал
    «результат придёт через минуту» и больше ничего. Теперь уже показанные открытые заказы — сразу,
    без второго круга; то, что круг отберёт, приедет дайджестом с черновиком, а не этим списком."""
    db = await Database.open(tmp_path / "bot.db")
    try:
        app = await scanable_app(db, "1", "2")
        await db.mark_delivered(1, [("kwork", "1")])  # первый заказ человеку уже показывали
        app.run_scan = scan_returning(ScanStats())
        await app._scan_lock.acquire()
        try:
            press, answers = scan_button()
            await app.cmd_scan(press)
        finally:
            app._scan_lock.release()
        assert answers == [SCAN_RUNNING]
        assert app.run_scan.calls == 0
        _, text, _ = app.bot.messages[-1]
        assert "Заказ 1" in text and "Заказ 2" not in text
    finally:
        await db.close()


async def test_scan_button_while_a_round_is_running_shows_everything_to_a_paused_user(tmp_path):
    """На паузе дайджест не придёт — тому, кто на паузе, сразу всё открытое, и список об этом говорит."""
    db = await Database.open(tmp_path / "bot.db")
    try:
        app = await scanable_app(db, "1", "2")
        await db.kv_set("user_mode:1", "muted")
        app.run_scan = scan_returning(ScanStats())
        await app._scan_lock.acquire()
        try:
            press, answers = scan_button()
            await app.cmd_scan(press)
        finally:
            app._scan_lock.release()
        assert answers == [SCAN_PAUSED_RUNNING]
        _, text, _ = app.bot.messages[-1]
        assert "Заказ 1" in text and "Заказ 2" in text and PAUSED_NOTE in text
    finally:
        await db.close()


async def test_scan_button_leaves_new_orders_to_the_digest(tmp_path):
    """Что-то прошло отбор — оно приезжает дайджестом само, список открытых его не дублирует."""
    db = await Database.open(tmp_path / "bot.db")
    try:
        app = await scanable_app(db, "1")
        app.run_scan = scan_returning(ScanStats(new=3, passed=2, drafted=1))
        press, answers = scan_button()
        await app.cmd_scan(press)
        assert answers[-1] == "🔍 Готово: новых на биржах 3 · прошло отбор 2 · с черновиком 1."
        assert not [text for _, text, _ in app.bot.messages if "открыто сейчас" in text]
    finally:
        await db.close()


async def test_scan_button_says_plainly_when_nothing_is_open_either(tmp_path):
    db = await Database.open(tmp_path / "bot.db")
    try:
        app = await scanable_app(db)
        app.run_scan = scan_returning(ScanStats())
        press, answers = scan_button()
        await app.cmd_scan(press)
        assert answers[-1] == (
            "📚 Открытых заказов сейчас нет. Бот смотрит биржи каждые 1–2 минуты — новое приедет само."
        )
    finally:
        await db.close()


async def test_no_live_orders_is_said_plainly(tmp_path):
    db = await Database.open(tmp_path / "bot.db")
    try:
        app = make_app(db)
        app.bot, app.owner_id = Sender(), 1
        app.pipeline.seen_ok = {"kwork": datetime.now(UTC)}
        await keep(db, kwork("1", "Вчера закрылся"), datetime.now(UTC) - timedelta(hours=25))
        ask, shown = message(1)
        await app.cmd_orders(ask)
        assert "Открытых заказов сейчас нет" in shown[-1][0]
    finally:
        await db.close()


# --- дайджесты и карточки ---

async def test_digest_does_not_deliver_closed_orders(tmp_path):
    db = await Database.open(tmp_path / "bot.db")
    try:
        app = make_app(db)
        app.bot, app.owner_id = Sender(), 1
        app.pipeline.seen_ok = {"kwork": datetime.now(UTC)}
        now = datetime.now(UTC)
        await keep(db, kwork("1", "Ещё открыт"), now)
        await keep(db, kwork("2", "Уже закрыт"), now - timedelta(hours=3))
        assert await app.deliver() == 1
        assert "Ещё открыт" in app.bot.texts(1)[-1] and "Уже закрыт" not in app.bot.texts(1)[-1]
        assert await db.undelivered(1, 6) == []  # закрытый больше не ждёт своей очереди
    finally:
        await db.close()


async def test_closed_order_card_warns_and_refuses_a_new_reply(tmp_path):
    db = await Database.open(tmp_path / "bot.db")
    try:
        app = make_app(db)
        app.bot, app.owner_id = Sender(), 1
        app.pipeline.seen_ok = {"kwork": datetime.now(UTC)}
        order = kwork("1", "ТГ бот")
        order.description = "Нужен бот, который присылает прогноз погоды."
        await keep(db, order, datetime.now(UTC) - timedelta(hours=3))
        await db.save_proposal("kwork", "1", "Готовый отклик", persona_key="1")

        click = FakeCallback(1, "draft:kwork:1")
        await app.cb_draft(click)
        assert "закрыт" in click.answers[-1]  # модель не звали, отклик не пишется
        click = FakeCallback(1, "card:kwork:1")
        await app.cb_card(click)
        _, text, markup = app.bot.messages[-1]
        assert GONE_NOTE in text and "прогноз погоды" in text and "Готовый отклик" not in text
        pressed = [data for data in callbacks(markup) if data]
        assert "run:kwork:1" in pressed and "hide:kwork:1" in pressed  # работу ещё могут взять
        assert not any(data.startswith(("draft:", "send:", "text:", "redo:")) for data in pressed)
    finally:
        await db.close()


def test_closed_card_keeps_the_task_text_and_the_job_button():
    item = Processed(_order(title="Парсер"), Verdict(True), Assessment(can_execute=True, proposal="Черновик"))
    text = order_card(item, markup=True, gone=True)
    assert GONE_NOTE in text and "Нужен парсинг каталога" in text and "Черновик" not in text
    pressed = [
        data
        for data in callbacks(card_keyboard(item, drafted=True, can_send=True, gone=True))
        if data  # у кнопки-ссылки на заказ данных нет
    ]
    assert pressed == ["noop", "tz:kwork:1", "run:kwork:1", "hide:kwork:1"]
    # Правка ТЗ и файлы доступны и на закрытом заказе: по нему ещё могут работать.
    plain = card_keyboard(item, drafted=True, can_send=True, gone=True, edited=True)
    labels = [b.text for row in plain.inline_keyboard for b in row]
    assert "✏️ ТЗ и файлы ✓" in labels


def test_list_header_takes_its_own_title_and_note():
    item = Processed(_order(title="Парсер"), Verdict(True))
    text = digest_page([item], 0, 1, title="📚 <b>Заказы — открыты сейчас</b>", note=PAUSED_NOTE)
    assert "Заказы — открыты сейчас" in text and PAUSED_NOTE in text and "стр. 1/1" in text
    assert "📡" not in text
    assert "📡" in digest_page([item], 0, 1)  # обычный дайджест скана — как раньше


# --- Freelancer.com ---

FREELANCER_CARD = """
<div class="JobSearchCard-item "><div class="JobSearchCard-item-inner" data-project-card="true">
<a href="/projects/python/build-a-telegram-bot" class="JobSearchCard-primary-heading-link">
Build a Telegram bot </a>
<span class="JobSearchCard-primary-heading-days">7 days left</span>
<p class="JobSearchCard-primary-description">I need a bot that pings me daily about the weather.</p>
<div class="JobSearchCard-primary-price">$ 150 </div>
<div class="JobSearchCard-primary-footer-day">12 bids</div>
</div></div>
<div id="project-list-bottom"></div>
"""


def test_freelancer_days_left_is_not_mistaken_for_the_age_of_the_order():
    (order,) = parse_page(FREELANCER_CARD)
    assert order.title == "Build a Telegram bot" and order.budget_min == 150
    assert order.published_at is None  # «осталось 7 дней» — не «опубликовано 7 дней назад»
    assert order.raw == {"days_left": 7, "offers": 12}
    verdict = FilterEngine(load_config(SETTINGS_PATH).filters).check(order)
    assert "старше" not in verdict.reason  # по возрасту больше не отсекается


def test_freelancer_page_keeps_every_card():
    """Страница отдаёт пятьдесят карточек — заказов должно быть столько же. Сбитый отступ в цикле
    (53e313d, 2026-12-06) оставлял от страницы одну карточку, последнюю: бот шесть дней видел
    с биржи три заказа вместо ста пятидесяти."""
    card = FREELANCER_CARD.replace('<div id="project-list-bottom"></div>', "")
    given = (
        ("build-a-telegram-bot-40863014", "Build a Telegram bot", "$ 150 "),
        ("fix-a-parser-40863015", "Fix a parser", "$ 30 "),
        ("write-five-posts-40863016", "Write five posts", "$ 200 "),
    )
    page = (
        "".join(
            card.replace("build-a-telegram-bot", slug).replace("Build a Telegram bot", title).replace(
                "$ 150 ", price
            )
            for slug, title, price in given
        )
        + '<div id="project-list-bottom"></div>'
    )
    orders = parse_page(page)
    assert [(order.external_id, order.title, order.budget_min) for order in orders] == [
        (slug, title, float(price.strip("$ ")))
        for slug, title, price in given
    ]
    assert orders[1].url == "https://www.freelancer.com/projects/python/fix-a-parser-40863015"


# --- первые заказы ---

async def test_quick_orders_are_listed_first_with_a_flash(tmp_path):
    """«📚 Заказы»: быстрые — работы на пару часов — в начале списка, остальные за ними."""
    db = await Database.open(tmp_path / "bot.db")
    try:
        app = make_app(db)
        app.bot, app.owner_id = Sender(), 1
        app.pipeline.seen_ok = {"kwork": datetime.now(UTC)}
        now = datetime.now(UTC)
        assessed = Assessment(can_execute=True, hours=10)
        slow = Processed(kwork("1", "Медленный"), Verdict(True), assessed)
        quick = Processed(kwork("2", "Быстрый"), Verdict(True), Assessment(can_execute=True, hours=2))
        plain = Processed(kwork("3", "Без оценки"), Verdict(True))
        for item in (slow, quick, plain):
            await keep(db, item.order, now)
            await db.save_decision(
                item.order.platform, item.order.external_id, passed=True, decision=item.to_dict()
            )
        await app.cmd_orders(message(1)[0])
        text = app.bot.texts(1)[-1]
        assert text.index("Быстрый") < text.index("Медленный") < text.index("Без оценки")
        assert "⚡ ~2 ч — быстрый заказ" in text and "🕐 ~10 ч" in text
    finally:
        await db.close()
