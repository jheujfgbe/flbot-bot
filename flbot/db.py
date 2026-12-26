"""Хранилище на SQLite: заказы, решения по ним, доставка пользователям, работы, настройки."""

from __future__ import annotations

import json
from collections import Counter
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import aiosqlite

from flbot.models import Order

SCHEMA = """
CREATE TABLE IF NOT EXISTS orders (
    platform       TEXT NOT NULL,
    external_id    TEXT NOT NULL,
    url            TEXT NOT NULL DEFAULT '',
    title          TEXT NOT NULL,
    description    TEXT NOT NULL DEFAULT '',
    budget_min     REAL,
    budget_max     REAL,
    currency       TEXT,
    category       TEXT NOT NULL DEFAULT '',
    tags           TEXT NOT NULL DEFAULT '[]',
    client_name    TEXT NOT NULL DEFAULT '',
    published_at   TEXT,
    fetched_at     TEXT NOT NULL,
    seen_at        TEXT NOT NULL DEFAULT '',
    is_vacancy     INTEGER NOT NULL DEFAULT 0,
    free_to_reply  INTEGER,
    status         TEXT NOT NULL DEFAULT 'new',
    raw            TEXT NOT NULL DEFAULT '{}',
    PRIMARY KEY (platform, external_id)
);
CREATE INDEX IF NOT EXISTS idx_orders_status ON orders(status);

CREATE TABLE IF NOT EXISTS proposals (
    platform     TEXT NOT NULL,
    external_id  TEXT NOT NULL,
    persona_key  TEXT NOT NULL DEFAULT '',
    text         TEXT NOT NULL DEFAULT '',
    decision     TEXT NOT NULL DEFAULT '',  -- JSON: оценка модели, писавшей этот черновик
    created_at   TEXT NOT NULL,
    PRIMARY KEY (platform, external_id, persona_key)
);

CREATE TABLE IF NOT EXISTS jobs (
    platform     TEXT NOT NULL,
    external_id  TEXT NOT NULL,
    status       TEXT NOT NULL DEFAULT 'running',
    folder       TEXT NOT NULL DEFAULT '',
    report       TEXT NOT NULL DEFAULT '',
    review       TEXT NOT NULL DEFAULT '{}',
    rounds       INTEGER NOT NULL DEFAULT 0,
    started_at   TEXT NOT NULL DEFAULT '',
    updated_at   TEXT NOT NULL,
    PRIMARY KEY (platform, external_id)
);

CREATE TABLE IF NOT EXISTS deliveries (
    chat_id       INTEGER NOT NULL,
    platform       TEXT NOT NULL,
    external_id    TEXT NOT NULL,
    created_at     TEXT NOT NULL,
    PRIMARY KEY (chat_id, platform, external_id)
);

CREATE TABLE IF NOT EXISTS kv (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""

# Колонки, появившиеся после первой версии базы, — добавляются, если их нет.
MIGRATIONS: tuple[tuple[str, str, str], ...] = (
    # (таблица, колонка, описание колонки)
    ("orders", "decision", "TEXT NOT NULL DEFAULT ''"),  # JSON: оценка модели, причина отказа
    ("orders", "decided_at", "TEXT NOT NULL DEFAULT ''"),  # когда модель решила показывать
    ("orders", "taken_at", "TEXT NOT NULL DEFAULT ''"),  # заказ взят в работу
    ("orders", "seen_at", "TEXT NOT NULL DEFAULT ''"),  # когда биржа показывала заказ в последний раз
    ("proposals", "persona_key", "TEXT NOT NULL DEFAULT ''"),  # для чьей анкеты написан черновик
    ("jobs", "started_at", "TEXT NOT NULL DEFAULT ''"),
)

ORDER_COLUMNS = (
    "platform, external_id, url, title, description, budget_min, budget_max, currency, "
    "category, tags, client_name, published_at, fetched_at, seen_at, is_vacancy, free_to_reply, "
    "status, raw"
)

# Уже знакомый заказ обновляется свежими данными (категория, число откликов), но его статус
# остаётся прежним: решённое не решается повторно. fetched_at — первое знакомство — не меняется,
# seen_at — «биржа показывает заказ прямо сейчас» — обновляется каждым кругом.
UPSERT_ORDER = f"""
INSERT INTO orders ({ORDER_COLUMNS}) VALUES ({", ".join("?" * 18)})
ON CONFLICT(platform, external_id) DO UPDATE SET
    url = excluded.url,
    title = excluded.title,
    description = excluded.description,
    budget_min = excluded.budget_min,
    budget_max = excluded.budget_max,
    currency = excluded.currency,
    category = excluded.category,
    tags = excluded.tags,
    client_name = excluded.client_name,
    published_at = excluded.published_at,
    seen_at = excluded.seen_at,
    is_vacancy = excluded.is_vacancy,
    free_to_reply = excluded.free_to_reply,
    raw = excluded.raw
"""


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _decode_job(row: aiosqlite.Row) -> dict:
    job = dict(row)
    job["review"] = json.loads(job["review"] or "{}")
    return job


class Database:
    def __init__(self, conn: aiosqlite.Connection) -> None:
        self.conn = conn

    @classmethod
    async def open(cls, path: Path) -> Database:
        path.parent.mkdir(parents=True, exist_ok=True)
        conn = await aiosqlite.connect(path)
        conn.row_factory = aiosqlite.Row
        await conn.execute("PRAGMA journal_mode=WAL")
        await conn.executescript(SCHEMA)
        await cls._migrate(conn)
        await conn.commit()
        return cls(conn)

    @staticmethod
    async def _migrate(conn: aiosqlite.Connection) -> None:
        for table, column, definition in MIGRATIONS:
            info = await (await conn.execute(f"PRAGMA table_info({table})")).fetchall()
            if column not in {row["name"] for row in info}:
                await conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")
        # Заказы, заведённые до появления seen_at, видели в последний раз при первом знакомстве:
        # так закрытые сразу считаются пропавшими, а живые обновятся первым же кругом скана.
        await conn.execute("UPDATE orders SET seen_at = fetched_at WHERE seen_at = ''")
        await Database._split_proposals(conn)

    @staticmethod
    async def _split_proposals(conn: aiosqlite.Connection) -> None:
        """Черновики — по анкете каждого человека, а не один на заказ.

        В первой версии под заказом лежал один черновик (его писал владелец). Таблица
        пересобирается с ключом «заказ + анкета»; старые черновики остаются у владельца.
        """
        info = await (await conn.execute("PRAGMA table_info(proposals)")).fetchall()
        columns = {row["name"]: row["pk"] for row in info}
        if columns.get("persona_key", 0) and "decision" in columns:
            return
        await conn.executescript(
            "CREATE TABLE proposals_new (\n"
            "    platform TEXT NOT NULL, external_id TEXT NOT NULL,\n"
            "    persona_key TEXT NOT NULL DEFAULT '', text TEXT NOT NULL DEFAULT '',\n"
            "    decision TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL,\n"
            "    PRIMARY KEY (platform, external_id, persona_key));\n"
            "INSERT INTO proposals_new (platform, external_id, persona_key, text, created_at)\n"
            "    SELECT platform, external_id, persona_key, text, created_at FROM proposals;\n"
            "DROP TABLE proposals;\n"
            "ALTER TABLE proposals_new RENAME TO proposals;"
        )

    async def close(self) -> None:
        await self.conn.close()

    # --- заказы ---

    async def add_orders(self, orders: list[Order]) -> list[Order]:
        """Сохраняет заказы. Знакомые обновляет свежими данными, статус не трогает."""
        now = datetime.now(UTC)
        for order in orders:
            if order.fetched_at is None:
                order.fetched_at = now
            order.seen_at = now  # биржа показывает заказ прямо сейчас
            await self.conn.execute(UPSERT_ORDER, _order_row(order))
        await self.conn.commit()
        return orders

    async def add_own_order(self, order: Order, *, status: str) -> None:
        """Заказ не с биржи (стороннее ТЗ) — сразу с готовым статусом.

        Обычная запись вставляется со статусом «new», и скан между вставкой и сменой статуса успел бы
        принять задание за новый заказ биржи: оценить, показать людям карточкой.
        """
        row = list(_order_row(order))
        row[-2] = status
        await self.conn.execute(
            f"INSERT INTO orders ({ORDER_COLUMNS}) VALUES ({', '.join('?' * 18)}) "
            "ON CONFLICT(platform, external_id) DO UPDATE SET title = excluded.title, "
            "description = excluded.description, status = excluded.status",
            row,
        )
        await self.conn.commit()

    async def pending_orders(self, limit: int = 60) -> list[Order]:
        """Заказы, по которым ещё не принято решение: свежие вперёд, не больше limit у каждой биржи.

        Предел — на биржу, а не на всех сразу: иначе плодовитая биржа (Freelancer.com приносит
        полтораста заказов за обход) занимает весь список, и остальные не доходят до модели.
        Порядок между биржами выстраивает конвейер (fair_order).
        """
        cursor = await self.conn.execute(
            "SELECT * FROM orders WHERE status = 'new' "
            "ORDER BY COALESCE(published_at, fetched_at) DESC"
        )
        taken: Counter[str] = Counter()
        rows = []
        for row in await cursor.fetchall():
            if taken[row["platform"]] < limit:
                taken[row["platform"]] += 1
                rows.append(row)
        return [order_from_row(row) for row in rows]

    async def get_order(self, platform: str, external_id: str) -> Order | None:
        cursor = await self.conn.execute(
            "SELECT * FROM orders WHERE platform = ? AND external_id = ?",
            (platform, external_id),
        )
        row = await cursor.fetchone()
        return order_from_row(row) if row else None

    async def order_id_by_tail(self, platform: str, tail: str) -> str | None:
        """Полный id заказа по его последним знакам — кнопка с укороченным id (keyboards.fit_key).
        None — заказа нет или с таким концом несколько: тогда лучше не угадывать."""
        cursor = await self.conn.execute(
            "SELECT external_id FROM orders WHERE platform = ? AND substr(external_id, -?) = ?",
            (platform, len(tail), tail),
        )
        rows = await cursor.fetchall()
        return rows[0][0] if len(rows) == 1 else None

    async def get_order_full(self, platform: str, external_id: str) -> dict | None:
        """Сырая строка заказа, включая статус и решение модели."""
        cursor = await self.conn.execute(
            "SELECT * FROM orders WHERE platform = ? AND external_id = ?",
            (platform, external_id),
        )
        row = await cursor.fetchone()
        return dict(row) if row else None

    async def save_decision(
        self, platform: str, external_id: str, *, passed: bool, decision: dict | None = None
    ) -> None:
        """Результат оценки заказа: «passed» — показывать пользователям, «skipped» — нет."""
        await self.conn.execute(
            "UPDATE orders SET status = ?, decision = ?, decided_at = ? "
            "WHERE platform = ? AND external_id = ?",
            (
                "passed" if passed else "skipped",
                json.dumps(decision or {}, ensure_ascii=False),
                _now() if passed else "",
                platform,
                external_id,
            ),
        )
        await self.conn.commit()

    async def set_order_status(
        self, platform: str, external_id: str, status: str, *, taken: bool = False
    ) -> None:
        await self.conn.execute(
            "UPDATE orders SET status = ?, taken_at = ? WHERE platform = ? AND external_id = ?",
            (status, _now() if taken else "", platform, external_id),
        )
        await self.conn.commit()

    async def count_orders(self, status: str | None = None) -> int:
        if status is None:
            cursor = await self.conn.execute("SELECT COUNT(*) FROM orders")
        else:
            cursor = await self.conn.execute("SELECT COUNT(*) FROM orders WHERE status = ?", (status,))
        return int((await cursor.fetchone())[0])

    # --- доставка пользователям ---

    async def undelivered(self, chat_id: int, within_hours: float, limit: int = 40) -> list[dict]:
        """Отобранные заказы, которые этому пользователю ещё не показывали.

        «replied» тоже показываем: отклик ушёл с аккаунта одного пользователя, остальные
        отвечают со своих.
        """
        since = datetime.now(UTC) - timedelta(hours=within_hours)
        cursor = await self.conn.execute(
            "SELECT o.*, d.chat_id AS delivered_to FROM orders o "
            "LEFT JOIN deliveries d ON d.platform = o.platform AND d.external_id = o.external_id "
            "AND d.chat_id = ? "
            "WHERE o.status IN ('passed', 'replied') AND o.decided_at >= ? AND d.chat_id IS NULL "
            "ORDER BY o.decided_at DESC LIMIT ?",
            (chat_id, since.isoformat(timespec="seconds"), limit),
        )
        return [dict(row) for row in await cursor.fetchall()]

    async def mark_delivered(self, chat_id: int, orders: list[tuple[str, str]]) -> None:
        await self.conn.executemany(
            "INSERT OR IGNORE INTO deliveries (chat_id, platform, external_id, created_at) "
            "VALUES (?, ?, ?, ?)",
            [(chat_id, platform, external_id, _now()) for platform, external_id in orders],
        )
        await self.conn.commit()

    async def count_delivered(self, chat_id: int) -> int:
        cursor = await self.conn.execute("SELECT COUNT(*) FROM deliveries WHERE chat_id = ?", (chat_id,))
        return int((await cursor.fetchone())[0])

    async def last_delivered(self, chat_id: int) -> str | None:
        """Когда этому чату последний раз показывали заказ — подсказка, с каких пор он на паузе."""
        cursor = await self.conn.execute(
            "SELECT MAX(created_at) FROM deliveries WHERE chat_id = ?", (chat_id,)
        )
        return (await cursor.fetchone())[0]

    async def count_new_orders(self, since: str, until: str | None = None) -> int:
        """Сколько заказов впервые увидели за период — для сводки за сутки."""
        if until is None:
            cursor = await self.conn.execute("SELECT COUNT(*) FROM orders WHERE fetched_at >= ?", (since,))
        else:
            cursor = await self.conn.execute(
                "SELECT COUNT(*) FROM orders WHERE fetched_at >= ? AND fetched_at < ?", (since, until)
            )
        return int((await cursor.fetchone())[0])

    async def niche_orders(self, platform: str, since: str) -> list[dict]:
        """Заказы биржи, впервые увиденные с момента since, — ровно то, что нужно для разбора ниш:
        рубрика, бюджет, статус и карточные числа биржи («Предложений»)."""
        cursor = await self.conn.execute(
            "SELECT category, budget_min, fetched_at, status, raw FROM orders "
            "WHERE platform = ? AND fetched_at >= ? AND category != ''",
            (platform, since),
        )
        columns = [column[0] for column in cursor.description]
        return [dict(zip(columns, row, strict=True)) for row in await cursor.fetchall()]

    async def recent_titles(self, platform: str, category: str, limit: int = 10) -> list[str]:
        """Свежие названия заказов рубрики — по ним видно, что в ней заказывают."""
        cursor = await self.conn.execute(
            "SELECT title FROM orders WHERE platform = ? AND category = ? AND status != 'skipped' "
            "ORDER BY fetched_at DESC LIMIT ?",
            (platform, category, limit),
        )
        return [str(row[0]) for row in await cursor.fetchall()]

    async def current_orders(self, chat_id: int, limit: int = 200) -> list[dict]:
        """Отобранные за последние трое суток заказы — живые среди них отберёт бот по выдаче биржи.

        Вместе с заказом — пометка delivered: показывали ли его этому пользователю раньше.
        """
        since = datetime.now(UTC) - timedelta(hours=72)
        cursor = await self.conn.execute(
            "SELECT o.*, EXISTS(SELECT 1 FROM deliveries d WHERE d.platform = o.platform "
            "AND d.external_id = o.external_id AND d.chat_id = ?) AS delivered "
            "FROM orders o WHERE o.status IN ('passed', 'sent', 'replied') AND o.decided_at >= ? "
            "ORDER BY o.decided_at DESC LIMIT ?",
            (chat_id, since.isoformat(timespec="seconds"), limit),
        )
        return [dict(row) for row in await cursor.fetchall()]

    # --- черновики ---

    async def save_proposal(
        self,
        platform: str,
        external_id: str,
        text: str,
        persona_key: str = "",
        decision: dict | None = None,
    ) -> None:
        """Черновик отклика под одну анкету; decision — оценка модели, в которую он входил."""
        await self.conn.execute(
            "INSERT INTO proposals (platform, external_id, persona_key, text, decision, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(platform, external_id, persona_key) DO UPDATE SET text = excluded.text, "
            "decision = excluded.decision, created_at = excluded.created_at",
            (
                platform,
                external_id,
                persona_key,
                text,
                json.dumps(decision or {}, ensure_ascii=False),
                _now(),
            ),
        )
        await self.conn.commit()

    async def get_proposal(
        self, platform: str, external_id: str, persona_key: str = ""
    ) -> dict | None:
        """Черновик под анкету persona_key. Нет своего — старый, писанный без пометки: такие
        остались от времени одного черновика на заказ, их писал владелец."""
        for key in (persona_key, "") if persona_key else ("",):
            cursor = await self.conn.execute(
                "SELECT text, persona_key, decision FROM proposals "
                "WHERE platform = ? AND external_id = ? AND persona_key = ?",
                (platform, external_id, key),
            )
            row = await cursor.fetchone()
            if row:
                found = dict(row)
                found["decision"] = json.loads(found.get("decision") or "null")
                return found
        return None

    async def drafts_of(self, chat_id: int) -> set[tuple[str, str]]:
        """Заказы, под чью анкету уже написан черновик."""
        cursor = await self.conn.execute(
            "SELECT platform, external_id FROM proposals WHERE persona_key = ?",
            (str(chat_id),),
        )
        return {(row["platform"], row["external_id"]) for row in await cursor.fetchall()}

    async def recent_proposals(self, limit: int = 20, persona_key: str = "") -> list[str]:
        """Свежие черновики — для контроля двойников. С persona_key — только под эту анкету:
        письмо другого человека под той же задачей двойником не считается."""
        if persona_key:
            cursor = await self.conn.execute(
                "SELECT text FROM proposals WHERE persona_key = ? ORDER BY created_at DESC LIMIT ?",
                (persona_key, limit),
            )
        else:
            cursor = await self.conn.execute(
                "SELECT text FROM proposals ORDER BY created_at DESC LIMIT ?", (limit,)
            )
        return [row["text"] for row in await cursor.fetchall()]

    # --- работы (выполнение ТЗ) ---

    # --- отправленные отклики ---

    async def mark_replied(self, platform: str, external_id: str) -> None:
        await self.conn.execute(
            "UPDATE orders SET status = 'replied' WHERE platform = ? AND external_id = ?",
            (platform, external_id),
        )
        await self.conn.commit()

    async def replied_keys(self) -> set[str]:
        """Заказы, отклики по которым уже ушли на биржу — чтобы не отправить дважды."""
        cursor = await self.conn.execute("SELECT platform, external_id FROM orders WHERE status = 'replied'")
        return {f"{row['platform']}:{row['external_id']}" for row in await cursor.fetchall()}

    async def job_upsert(
        self,
        platform: str,
        external_id: str,
        *,
        status: str,
        folder: str = "",
        report: str = "",
        review: dict | None = None,
        rounds: int = 0,
    ) -> None:
        """Создаёт или обновляет запись о работе; пустые поля не затирают прежние."""
        await self.conn.execute(
            "INSERT INTO jobs (platform, external_id, status, folder, report, review, rounds, "
            "started_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(platform, external_id) DO UPDATE SET status = excluded.status, "
            "folder = CASE WHEN excluded.folder != '' THEN excluded.folder ELSE jobs.folder END, "
            "report = CASE WHEN excluded.report != '' THEN excluded.report ELSE jobs.report END, "
            "review = CASE WHEN excluded.review != '{}' THEN excluded.review ELSE jobs.review END, "
            "rounds = MAX(jobs.rounds, excluded.rounds), updated_at = excluded.updated_at",
            (
                platform,
                external_id,
                status,
                folder,
                report,
                json.dumps(review or {}, ensure_ascii=False),
                rounds,
                _now(),
                _now(),
            ),
        )
        await self.conn.commit()

    async def job_get(self, platform: str, external_id: str) -> dict | None:
        cursor = await self.conn.execute(
            "SELECT * FROM jobs WHERE platform = ? AND external_id = ?",
            (platform, external_id),
        )
        row = await cursor.fetchone()
        return _decode_job(row) if row is not None else None

    async def job_count(self, status: str) -> int:
        cursor = await self.conn.execute("SELECT COUNT(*) FROM jobs WHERE status = ?", (status,))
        return int((await cursor.fetchone())[0])

    async def jobs_with_status(self, status: str) -> list[dict]:
        """Работы в заданном состоянии — например, ждущие модель после перезапуска бота."""
        cursor = await self.conn.execute("SELECT * FROM jobs WHERE status = ?", (status,))
        return [_decode_job(row) for row in await cursor.fetchall()]

    async def jobs_recent(self, limit: int = 8) -> list[dict]:
        """Последние работы с названиями заказов — для списка «🛠 Работы»."""
        cursor = await self.conn.execute(
            "SELECT j.*, o.title AS title FROM jobs j "
            "LEFT JOIN orders o ON o.platform = j.platform AND o.external_id = j.external_id "
            "ORDER BY j.updated_at DESC LIMIT ?",
            (limit,),
        )
        return [_decode_job(row) for row in await cursor.fetchall()]

    # --- настройки ---

    async def kv_get(self, key: str, default: Any = None) -> Any:
        cursor = await self.conn.execute("SELECT value FROM kv WHERE key = ?", (key,))
        row = await cursor.fetchone()
        return json.loads(row["value"]) if row else default

    async def kv_set(self, key: str, value: Any) -> None:
        await self.conn.execute(
            "INSERT INTO kv (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, json.dumps(value, ensure_ascii=False)),
        )
        await self.conn.commit()

    async def kv_delete(self, key: str) -> None:
        await self.conn.execute("DELETE FROM kv WHERE key = ?", (key,))
        await self.conn.commit()

    async def kv_items(self, prefix: str) -> dict[str, Any]:
        """Записи, чьи ключи начинаются с prefix: ключ → значение (например, входы всех людей)."""
        pattern = prefix.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        cursor = await self.conn.execute(
            "SELECT key, value FROM kv WHERE key LIKE ? ESCAPE '\\'", (pattern,)
        )
        return {row["key"]: json.loads(row["value"]) for row in await cursor.fetchall()}


def _order_row(order: Order) -> tuple:
    return (
        order.platform,
        order.external_id,
        order.url,
        order.title,
        order.description,
        order.budget_min,
        order.budget_max,
        order.currency,
        order.category,
        json.dumps(order.tags, ensure_ascii=False),
        order.client_name,
        order.published_at.isoformat() if order.published_at else None,
        (order.fetched_at or datetime.now(UTC)).isoformat(timespec="seconds"),
        (order.seen_at or datetime.now(UTC)).isoformat(timespec="seconds"),
        int(order.is_vacancy),
        None if order.free_to_reply is None else int(order.free_to_reply),
        "new",
        json.dumps(order.raw, ensure_ascii=False, default=str),
    )


def order_from_row(row: aiosqlite.Row | dict) -> Order:
    """Строка базы → заказ."""
    return Order(
        platform=row["platform"],
        external_id=row["external_id"],
        url=row["url"],
        title=row["title"],
        description=row["description"],
        budget_min=row["budget_min"],
        budget_max=row["budget_max"],
        currency=row["currency"],
        category=row["category"],
        tags=json.loads(row["tags"] or "[]"),
        client_name=row["client_name"],
        published_at=datetime.fromisoformat(row["published_at"]) if row["published_at"] else None,
        fetched_at=datetime.fromisoformat(row["fetched_at"]) if row["fetched_at"] else None,
        seen_at=datetime.fromisoformat(row["seen_at"]) if row["seen_at"] else None,
        is_vacancy=bool(row["is_vacancy"]),
        free_to_reply=None if row["free_to_reply"] is None else bool(row["free_to_reply"]),
        raw=json.loads(row["raw"] or "{}"),
    )
