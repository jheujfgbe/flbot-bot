"""Три раздела бота: «🧑‍💻 Заказы в работе», «💬 Чат с заказчиком» и «📄 Стороннее ТЗ».

26 декабря 2026 владелец попросил: «сделай разделы: заказы в работе, чат с заказчиком, стороннее
тз». До этого оформленный заказ был одноразовым сообщением, переписки — только входящими, а задание
не с биржи взять в работу было негде: конвейер работ (исполнитель, проверяющий, доработка, архив)
умел только заказы с бирж.
"""

from __future__ import annotations

import html
import logging
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta, timezone
from secrets import token_hex
from urllib.parse import quote

from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from flbot.core.tz import TEXT_MAX, TzFull, plural_files
from flbot.models import Order
from flbot.platforms.kwork_cabinet import CHAT_URL, INBOX_URL, ORDER_PAGE_URL, ORDERED
from flbot.telegram.cabinet import CHATS_KV, KORDERS_KV, OFFERS_KV, _ago, _plural
from flbot.telegram.cabinet import LOGIN as LOGIN_RULE
from flbot.telegram.keyboards import (
    BTN_CANCEL,
    chat_keyboard,
    job_keyboard,
    side_keyboard,
    side_start_keyboard,
    waiting_keyboard,
)

log = logging.getLogger(__name__)
esc = html.escape
MSK = timezone(timedelta(hours=3))  # время в карточках — московское, как в сводках

SIDE = "side"  # «биржа» стороннего задания: самого заказа на бирже нет
SIDE_KV = "side"  # side:<id> → {"chat": кто принёс задание, "at": когда}
SIDE_DRAFT_KV = "side_draft"  # side_draft:<чат> → черновик стороннего ТЗ: переживает перезапуск
SIDE_STATUS = "side"  # статус строки заказа: в списках заказов биржи его нет
SIDE_TTL_SEC = 3 * 3600  # черновик стороннего ТЗ гаснет, если человек пропал на три часа
SIDE_TITLE_MAX = 60
SIDE_MIN_CHARS = 10  # короче — это не задание, а случайное сообщение
KORDER = "korder"  # заказ из «Моих заказов» Kwork — куплен через кворк, а не оформлен из отклика

INWORK_EMPTY = (
    "🧑‍💻 <b>Заказов в работе сейчас нет</b>.\n\n"
    "Здесь появится каждый твой заказ на Kwork — оформленный из отклика или купленный через кворк, — "
    "и каждое твоё задание из «📄 Стороннее ТЗ»: стадия работы и кнопки следующего шага."
)
CHATS_NO_LOGIN = (
    "💬 <b>Чат с заказчиком</b>\n\n"
    "Входа на Kwork у бота нет — передай его в «🌐 Биржи», и переписки с заказчиками появятся здесь: "
    "сообщения приходят сами, ответить можно отсюда."
)
CHATS_EMPTY = (
    "💬 <b>Чатов с заказчиками пока нет</b>.\n\n"
    "Заказчик напишет — сообщение придёт сюда само и появится в этом разделе. Когда заказчик "
    "оформит заказ, он тоже появится здесь — можно написать первым."
)
SIDE_INTRO = (
    "📄 <b>Стороннее ТЗ</b> — работа не с биржи: клиент из Telegram, знакомый, свой проект.\n\n"
    "Пришли задание — бот выполнит его как работу по ТЗ: исполнитель сделает, проверяющий проверит, "
    "архив придёт сюда. На бирже сдавать нечего — файлы передаёшь заказчику сам.\n\n"
    "«➕ Новое задание» — и присылай текст (можно по частям) и файлы."
)
STAGES = {
    "": "🛠 Работа не начата",
    "running": "⏳ Исполнитель работает — результат придёт архивом",
    "waiting": "⏸ Ждёт модель — продолжится сама",
    "ready": "✅ Работа готова — проверь архив и передай заказчику",
    "review": "⚠️ Работа с замечаниями проверяющего — прочитай их: доработать или сдавать",
    "failed": "❌ Работа не удалась — запусти заново кнопкой «🔧 Доработать»",
}
SIDE_HANDOVER = "\n".join(
    [
        "📦 <b>Как передать стороннюю работу</b> — «{title}»",
        "Работа: {state}.",
        "",
        "1. <b>Проверь работу</b>",
        "Скачай архив — «📁 Архив работы», — открой файлы, запусти или прочитай. Что-то не так — "
        "«🔧 Доработать»: напиши правки своими словами. Бот поправит готовую работу, прежняя версия "
        "останется у тебя в чате.",
        "",
        "2. <b>Передай заказчику</b>",
        "Архив тот же: Telegram, почта, облако — как договорились. Этот заказ не с биржи, на Kwork "
        "сдавать нечего.",
        "",
        "3. <b>Отметь в боте</b>",
        "«✅ Сдано заказчику» под работой — бот отметит задание сданным и предложит записать его "
        "в анкету как выполненную работу. Заказчик попросит правки — «🔧 Доработать».",
    ]
)
SIDE_FOOTER = (
    "\n\n📁 Файлы — в архиве ниже. Проверь их и передай заказчику так, как договорились (архив тот же "
    "— «📁 Архив работы»), затем нажми «✅ Сдано заказчику». Что-то не так — «🔧 Доработать»: "
    "напишешь правки своими словами."
)


def side_title(text: str) -> str:
    """Название стороннего задания — первая строка его текста, без значков списка, до 60 знаков."""
    for line in text.splitlines():
        line = line.strip().lstrip("#*>•–—- ").strip()
        if line:
            cut = line[:SIDE_TITLE_MAX].rstrip()
            return cut + ("…" if len(line) > SIDE_TITLE_MAX else "")
    return "Стороннее ТЗ"


def _day(stamp: float) -> str:
    return datetime.fromtimestamp(stamp, MSK).strftime("%d.%m") if stamp else ""


@dataclass
class InWork:
    """Заказ в работе: оформленный заказчик на Kwork или стороннее задание."""

    platform: str
    external_id: str
    title: str
    since: float = 0  # когда заказчик оформил заказ / когда принесли задание
    login: str = ""  # заказчик на Kwork
    price: float | None = None
    days: int | None = None

    @property
    def key(self) -> str:
        return f"{self.platform}:{self.external_id}"


class SectionsMixin:
    """Методы бота для трёх разделов. Остальное берёт у BotApp — как CabinetMixin."""

    def init_sections(self) -> None:
        self._side: dict[int, dict] = {}  # чат → черновик стороннего ТЗ: texts, files, at
        self._side_panel: dict[int, object] = {}  # чат → сообщение панели, которое заменяется на новое
        self._side_expired: set[int] = set()  # чаты, чей черновик только что погас — стереть сохранение

    # --- 🧑‍💻 заказы в работе ---

    async def job_listed(self, job: dict, chat_id: int) -> bool:
        """Работа в списке «🛠 Работы» для этого человека. Стороннее задание — личное: его видят
        тот, кто принёс, и владелец бота (ему уходят и отчёты о всех работах). Остальные работы —
        как прежде, всем."""
        if job["platform"] != SIDE:
            return True
        note = await self.db.kv_get(f"{SIDE_KV}:{job['external_id']}", {})
        return chat_id == self.owner_id or (isinstance(note, dict) and note.get("chat") == chat_id)

    async def inwork_items(self, chat_id: int) -> list[InWork]:
        """Заказы в работе этого человека: оформленные заказчики на Kwork и его сторонние задания,
        свежие первыми. Сторонние — только его: в платном боте чужое задание не показывается."""
        items: list[InWork] = []
        for want_id, record in (await self.offer_records(chat_id)).items():
            if not isinstance(record, dict) or record.get("state") != ORDERED or record.get("closed"):
                continue
            price, days = record.get("price"), record.get("days")
            items.append(
                InWork(
                    "kwork",
                    want_id,
                    str(record.get("title") or f"Заказ Kwork {want_id}"),
                    float(record.get("since") or 0),
                    login=str(record.get("login") or ""),
                    price=float(price) if price else None,
                    days=int(days) if days else None,
                )
            )
        for key, note in (await self.db.kv_items(f"{SIDE_KV}:")).items():
            if not isinstance(note, dict) or note.get("chat") != chat_id:
                continue
            external_id = key.split(":", 1)[1]
            row = await self.db.get_order_full(SIDE, external_id)
            if row is None or row["status"] == "done":
                continue
            items.append(InWork(SIDE, external_id, str(row["title"]), float(note.get("at") or 0)))
        # Заказы из «Моих заказов» Kwork, не оформленные из отклика: куплены через кворк. ТЗ по ним
        # бот не получал — карточка ведёт на сам заказ и в чат с заказчиком. Заказ из отклика уже
        # стоит строкой выше (запись `want` — связь с его откликом).
        mine = await self.db.kv_get(f"{KORDERS_KV}:{chat_id}", {})
        for order_id, note in (mine if isinstance(mine, dict) else {}).items():
            if not isinstance(note, dict) or note.get("tab") != "active" or note.get("closed"):
                continue
            if note.get("want") in {item.external_id for item in items}:
                continue
            price = note.get("price")
            items.append(
                InWork(
                    KORDER,
                    str(order_id),
                    str(note.get("title") or f"Заказ Kwork {order_id}"),
                    float(note.get("since") or 0),
                    login=str(note.get("login") or ""),
                    price=float(price) if price else None,
                )
            )
        return sorted(items, key=lambda item: item.since, reverse=True)

    async def inwork_card(self, chat_id: int, item: InWork) -> tuple[str, InlineKeyboardMarkup]:
        """Заказ одним сообщением: что за заказ, на какой стадии работа и что нажать дальше."""
        job = await self.db.job_get(item.platform, item.external_id)
        status = job["status"] if job else ""
        if item.platform == SIDE:
            head = f"📄 <b>{esc(item.title)}</b>\nСтороннее ТЗ"
            if item.since:
                head += f" · принесено {_day(item.since)}"
            stage = STAGES.get(status, STAGES[""])
        elif item.platform == KORDER:
            mine = await self.db.kv_get(f"{KORDERS_KV}:{chat_id}", {})
            note = (mine if isinstance(mine, dict) else {}).get(item.external_id) or {}
            note = note if isinstance(note, dict) else {}
            facts = []
            if item.price:
                facts.append(f"💰 {item.price:,.0f} ₽".replace(",", " "))
            if item.since:
                facts.append(f"заказан {_day(item.since)}")
            head = f"🛒 <b>{esc(item.title)}</b>\n" + " · ".join(facts)
            if item.login:
                head += f"\n👤 {esc(item.login)}"
            if note.get("data_provided"):
                stage = "📦 Работа сдана — заказчик проверяет её на Kwork"
            elif note.get("in_work"):
                stage = "🛠 Заказ в работе на Kwork"
            else:
                stage = "✋ Ждёт: на Kwork нажми «Приступаю к работе» в заказе"
        else:
            facts = []
            if item.price:
                facts.append(f"💰 {item.price:,.0f} ₽".replace(",", " "))
            if item.days:
                facts.append(f"🕐 {item.days} {_plural(item.days, 'день', 'дня', 'дней')}")
            if item.since:
                facts.append(f"оформлен {_day(item.since)}")
            head = f"🛒 <b>{esc(item.title)}</b>"
            if facts:
                head += "\n" + " · ".join(facts)
            if item.login:
                head += f"\n👤 {esc(item.login)}"
            stage = (
                "📦 Работа сдана — ждёт, когда заказчик примет её на Kwork"
                if status == "done"
                else STAGES.get(status, STAGES[""])
            )
        rows: list[list[InlineKeyboardButton]] = []
        if item.platform != SIDE:
            if LOGIN_RULE.match(item.login or ""):
                rows.append(
                    [
                        InlineKeyboardButton(
                            text="💬 Чат с заказчиком", callback_data=f"sec:talk:{item.login}"
                        )
                    ]
                )
        if item.platform == KORDER:  # ТЗ по этому заказу бот не получал — ведём на сам заказ
            rows.append(
                [
                    InlineKeyboardButton(
                        text="🔗 Заказ на Kwork",
                        url=ORDER_PAGE_URL.format(order_id=quote(item.external_id, safe="")),
                    )
                ]
            )
        elif job is None:
            rows.append(
                [InlineKeyboardButton(text="🛠 Выполнить ТЗ", callback_data=f"run:{item.key}")]
            )
        elif status not in ("running", "waiting"):  # идущая работа кнопок пока не даёт
            board = job_keyboard(
                item.key, finished=status == "done", deliver=await self.deliverable(chat_id, item.key)
            )
            rows += [list(row) for row in board.inline_keyboard]
        if item.platform != SIDE:
            rows.append(
                [
                    InlineKeyboardButton(
                        text="✅ Заказ завершён", callback_data=f"sec:close:{item.key}"
                    )
                ]
            )
        return f"{head}\n{stage}", InlineKeyboardMarkup(inline_keyboard=rows)

    async def show_inwork(self, chat_id: int, answer) -> None:
        items = await self.inwork_items(chat_id)
        if not items:
            await answer(INWORK_EMPTY)
            return
        for number, item in enumerate(items):
            text, markup = await self.inwork_card(chat_id, item)
            if number == 0:
                await answer(text, reply_markup=markup)  # первым — в то же сообщение, откуда нажали
            else:
                await self.say(chat_id, text, reply_markup=markup)

    # --- 💬 чат с заказчиком ---

    async def chat_logins(self, chat_id: int) -> list[str]:
        """С кем переписка: ждущие ответа — первыми (дольше всех — раньше), затем остальные."""
        waiting = await self.waiting_of(chat_id)
        known = await self.db.kv_get(f"{CHATS_KV}:{chat_id}", {})
        logins = {str(login) for login in (known if isinstance(known, dict) else {})}
        for record in (await self.offer_records(chat_id)).values():
            if not isinstance(record, dict) or record.get("state") != ORDERED:
                continue
            login = record.get("login")
            if isinstance(login, str) and login:
                logins.add(login)  # заказчик оформил заказ — написать первым можно и без переписки
        mine = await self.db.kv_get(f"{KORDERS_KV}:{chat_id}", {})
        for note in (mine if isinstance(mine, dict) else {}).values():
            if isinstance(note, dict) and note.get("tab") == "active" and isinstance(note.get("login"), str):
                logins.add(note["login"])  # заказчик из «Моих заказов» — в том числе купивший кворк
        logins = {login for login in logins if LOGIN_RULE.match(login)}
        return sorted(
            logins,
            key=lambda login: (0, waiting[login].get("at", 0)) if login in waiting else (1, login),
        )

    async def chat_card(
        self, chat_id: int, login: str, waiting: dict | None = None
    ) -> tuple[str, InlineKeyboardMarkup]:
        """Один заказчик: ждёт ли ответа (и как долго) и кнопки — написать ответ, свои слова, чат."""
        if waiting is None:
            waiting = await self.waiting_of(chat_id)
        url = CHAT_URL.format(login=quote(login, safe=""))
        offer = await self.offer_for_customer(chat_id, "-", login)  # «-» не бывает id заказчика
        head = f"👤 <b>{esc(login)}</b>"
        if offer is not None and offer.title:
            head += f" · «{esc(offer.title[:60])}»"
        note = waiting.get(login)
        if note is not None:
            state = "⏳ <b>Ждёт ответа</b> — уже " + _ago(time.time() - note.get("at", time.time()))
            return f"{head}\n{state}", waiting_keyboard(login, url)
        known = await self.db.kv_get(f"{CHATS_KV}:{chat_id}", {})
        has_chat = login in (known if isinstance(known, dict) else {})
        state = (
            "💬 Переписка есть — его последнее сообщение ответа не ждёт."
            if has_chat
            else "💬 Переписки ещё не было — можно написать первым."
        )
        board = chat_keyboard(login, drafted=(chat_id, login) in self._chat_drafts, url=url)
        return f"{head}\n{state}", board

    async def show_chats(self, chat_id: int, answer) -> None:
        if not await self.can_send("kwork", chat_id):
            await answer(CHATS_NO_LOGIN)
            return
        logins = await self.chat_logins(chat_id)
        if not logins:
            await answer(
                CHATS_EMPTY,
                reply_markup=InlineKeyboardMarkup(
                    inline_keyboard=[[InlineKeyboardButton(text="🔗 Открыть чаты на Kwork", url=INBOX_URL)]]
                ),
            )
            return
        waiting = await self.waiting_of(chat_id)
        head = (
            f"💬 <b>Чат с заказчиком</b> — {len(logins)} "
            f"{_plural(len(logins), 'переписка', 'переписки', 'переписок')}"
        )
        if waiting:
            head += f", ждут ответа: {len(waiting)}"
        await answer(head)
        for login in logins:
            text, board = await self.chat_card(chat_id, login, waiting)
            await self.say(chat_id, text, reply_markup=board)

    async def show_talk(self, chat_id: int, login: str) -> bool:
        """Карточка переписки с одним заказчиком — из «Заказов в работе»."""
        text, board = await self.chat_card(chat_id, login)
        return await self.say(chat_id, text, reply_markup=board)

    # --- 📄 стороннее ТЗ ---

    def side_active(self, chat_id: int) -> dict | None:
        """Черновик стороннего ТЗ, который человек собирает сейчас; None — нет или погас."""
        draft = self._side.get(chat_id)
        if draft is None:
            return None
        if time.time() - draft["at"] > SIDE_TTL_SEC:
            self._forget_side(chat_id)
            self._side_expired.add(chat_id)
            return None
        return draft

    async def side_live(self, chat_id: int) -> dict | None:
        """Тот же черновик, но сначала — из сохранения: бот перезапускается каждые несколько часов,
        и текст, который человек собирал к этому моменту, не должен пропасть."""
        if chat_id not in self._side:
            saved = await self.db.kv_get(f"{SIDE_DRAFT_KV}:{chat_id}")
            if isinstance(saved, dict) and saved.get("texts"):
                names = [str(name) for name in saved.get("files") or []]
                self._side[chat_id] = {
                    "texts": [str(text) for text in saved["texts"]],
                    "files": [(path, name) for path, name in self.tz.held(chat_id) if name in names],
                    "at": float(saved.get("at") or 0),
                }
        draft = self.side_active(chat_id)
        if chat_id in self._side_expired:
            self._side_expired.discard(chat_id)
            await self.db.kv_delete(f"{SIDE_DRAFT_KV}:{chat_id}")  # погас — сохранение тоже
        return draft

    async def _side_save(self, chat_id: int) -> None:
        """Черновик — в сохранение: текст и имена файлов (сами файлы лежат в ожидании и уходят
        в состояние бота вместе с остальными файлами заказов)."""
        draft = self._side.get(chat_id)
        if draft is None:
            await self.db.kv_delete(f"{SIDE_DRAFT_KV}:{chat_id}")
        else:
            await self.db.kv_set(
                f"{SIDE_DRAFT_KV}:{chat_id}",
                {
                    "texts": draft["texts"],
                    "files": [name for _path, name in draft["files"]],
                    "at": draft["at"],
                },
            )

    def _forget_side(self, chat_id: int, *, files: bool = True) -> dict | None:
        """Убрать черновик из памяти; files — стереть и его ждущие файлы."""
        draft = self._side.pop(chat_id, None)
        self._side_panel.pop(chat_id, None)
        if draft and files:
            for path, _name in draft["files"]:
                self.tz.drop_held(path)
            draft["files"] = []
        return draft

    async def end_side(self, chat_id: int, *, files: bool = True) -> dict | None:
        """Закрыть черновик: панель убрать, ждущие файлы стереть (после запуска они уже при заказе)."""
        old = self._side_panel.get(chat_id)
        if old is not None:
            try:
                await old.delete()
            except Exception:  # noqa: BLE001 — панель могли удалить руками
                log.debug("панель стороннего ТЗ не удалилась", exc_info=True)
        self._side_expired.discard(chat_id)
        draft = self._forget_side(chat_id, files=files)
        await self._side_save(chat_id)
        return draft

    def leave_text_modes(self, chat_id: int) -> None:
        """Текст дальше идёт в стороннее ТЗ, а не в анкету, правки, чат заказчика или ассистента."""
        self.wizard.pop(chat_id, None)
        self._rework.pop(chat_id, None)
        self._tz_mode.pop(chat_id, None)
        self._chat_own.pop(chat_id, None)
        self._story.pop(chat_id, None)
        self._story_draft.pop(chat_id, None)
        self._naming.pop(chat_id, None)
        self._market_edit.pop(chat_id, None)
        self._market_hint.pop(chat_id, None)
        self._assistant_chat.discard(chat_id)
        if self._filter_edit and self._filter_edit[0] == chat_id:
            self._filter_edit = None

    @staticmethod
    def side_text(draft: dict) -> str:
        return "\n\n".join(draft["texts"]).strip()

    def side_panel_text(self, draft: dict, note: str = "") -> str:
        text = self.side_text(draft)
        lines = ["📄 <b>Стороннее ТЗ</b> — собираю задание", ""]
        lines.append(
            f"✍️ Сообщений: {len(draft['texts'])} · знаков: {len(text)}"
            if draft["texts"]
            else "✍️ Задания ещё нет."
        )
        if len(text) > TEXT_MAX:
            lines.append(
                f"⚠️ Длиннее {TEXT_MAX} знаков — исполнитель прочтёт только начало. "
                "Остальное пришли файлом."
            )
        names = [name for _path, name in draft["files"]]
        if names:
            shown = ", ".join(esc(name[:40]) for name in names[:10]) + ("…" if len(names) > 10 else "")
            lines.append(f"📎 {plural_files(len(names))}: {shown}")
        else:
            lines.append("📎 Файлов нет.")
        if note:
            lines.append(note)
        lines += [
            "",
            "Пришли задание — одним сообщением или по частям, по порядку: соберу в один текст. Файлы — "
            "документами: таблицы, PDF, архивы, фото.",
            "Всё на месте — «▶️ Выполнить». Слово «стоп» — отменить.",
        ]
        return "\n".join(lines)

    async def show_side_draft(self, chat_id: int, answer=None, *, note: str = "") -> None:
        """Панель черновика: прежняя убирается, новая встаёт под последним сообщением человека."""
        draft = self._side.get(chat_id)
        if draft is None:
            return
        text = self.side_panel_text(draft, note)
        markup = side_keyboard()
        old = self._side_panel.pop(chat_id, None)
        if old is not None:
            try:
                await old.delete()
            except Exception:  # noqa: BLE001 — панель могли удалить руками
                log.debug("прежняя панель стороннего ТЗ не удалилась", exc_info=True)
        if answer is not None:
            sent = await answer(text, reply_markup=markup)
        else:
            sent = await self.bot.send_message(chat_id, text, reply_markup=markup)
        if sent is not None and hasattr(sent, "delete"):
            self._side_panel[chat_id] = sent

    async def take_side_text(self, message: Message) -> None:
        """Сообщение человека — часть стороннего ТЗ: части собираются в один текст по порядку."""
        chat_id = message.chat.id
        text = (message.text or "").strip()
        if text == "/cancel" or text.lower() == BTN_CANCEL:
            await self.end_side(chat_id)
            await message.answer("Отменил — задание и файлы не сохранены.", reply_markup=self.menu(chat_id))
            return
        draft = self.side_active(chat_id)
        if draft is None:
            await message.answer(
                "Стороннее ТЗ уже не ждёт — начни заново: «📄 Стороннее ТЗ» → «➕ Новое задание».",
                reply_markup=self.menu(chat_id),
            )
            return
        draft["texts"].append(text)
        draft["at"] = time.time()
        await self._side_save(chat_id)
        await self.show_side_draft(chat_id, message.answer)

    async def side_add_file(self, message: Message, name: str, data: bytes, warning: str = "") -> bool:
        """Файл в черновик стороннего ТЗ. False — черновика нет, файл пойдёт общим порядком."""
        chat_id = message.from_user.id
        draft = await self.side_live(chat_id)
        if draft is None:
            return False
        try:
            path = self.tz.hold(chat_id, name, data)
        except TzFull as exc:
            await message.answer(
                f"❌ К стороннему ТЗ файл не добавился: {esc(str(exc))}\n"
                "К одному заданию — до 10 файлов и 15 МБ: лишнее убери «🗑 Очистить» или пришли архивом."
            )
            return True
        draft["files"].append((path, path.name))
        draft["at"] = time.time()
        await self._side_save(chat_id)
        await self.show_side_draft(chat_id, message.answer, note=warning or f"📎 Добавил: {esc(path.name)}")
        return True

    async def start_side_job(self, chat_id: int, draft: dict) -> Order:
        """Черновик — заказ и работа: текст ТЗ, файлы — к заказу (исполнитель получит их в input/)."""
        text = self.side_text(draft)
        now = datetime.now(UTC)
        order = Order(
            platform=SIDE,
            external_id=token_hex(4),
            title=side_title(text),
            description=text[:TEXT_MAX],
            category="Стороннее ТЗ",
            fetched_at=now,
            seen_at=now,
        )
        # Сразу с готовым статусом: между вставкой и сменой статуса скан успел бы принять задание
        # за новый заказ биржи и показать его людям.
        await self.db.add_own_order(order, status=SIDE_STATUS)
        for path, name in draft["files"]:
            try:
                await self.tz.add_file(chat_id, SIDE, order.external_id, name, path.read_bytes())
            except TzFull as exc:
                log.warning("файл стороннего ТЗ не пристал к заказу: %r", exc)
            self.tz.drop_held(path)
        draft["files"] = []
        await self.db.kv_set(f"{SIDE_KV}:{order.external_id}", {"chat": chat_id, "at": time.time()})
        await self.end_side(chat_id, files=False)
        await self.start_job(order, requester=chat_id)
        return order

    async def show_side(self, chat_id: int, answer) -> None:
        if await self.side_live(chat_id) is not None:
            await self.show_side_draft(chat_id, answer)
            return
        items = [item for item in await self.inwork_items(chat_id) if item.platform == SIDE]
        text = SIDE_INTRO
        if items:
            text += f"\n\nТвоих заданий в работе: {len(items)} — карточки ниже."
        await answer(text, reply_markup=side_start_keyboard())
        for item in items:
            card, markup = await self.inwork_card(chat_id, item)
            await self.say(chat_id, card, reply_markup=markup)

    # --- кнопки разделов ---

    async def cb_section(self, callback: CallbackQuery) -> None:
        """Кнопки разделов: карточка чата с заказчиком, «Заказ завершён», кнопки стороннего ТЗ."""
        _, action, *rest = (callback.data or "").split(":")
        chat_id = callback.from_user.id
        if action == "talk":
            login = rest[0] if rest else ""
            if not LOGIN_RULE.match(login):
                await callback.answer("Не понял, с кем открыть чат", show_alert=True)
                return
            if not await self.can_send("kwork", chat_id):
                await callback.answer("Сначала передай вход на Kwork — панель «🌐 Биржи»", show_alert=True)
                return
            await callback.answer()
            await self.show_talk(chat_id, login)
            return
        if action == "close":
            platform, external_id = (rest + ["", ""])[:2]
            records = await self.offer_records(chat_id)
            record = records.get(external_id)
            if platform == "kwork" and isinstance(record, dict) and record.get("state") == ORDERED:
                record["closed"] = True
                await self.db.kv_set(f"{OFFERS_KV}:{chat_id}", records)
            elif platform == KORDER:
                mine = await self.db.kv_get(f"{KORDERS_KV}:{chat_id}", {})
                note = (mine if isinstance(mine, dict) else {}).get(external_id)
                if isinstance(note, dict):
                    note["closed"] = True  # заказ активен на Kwork, но из списка человек его убрал
                    await self.db.kv_set(f"{KORDERS_KV}:{chat_id}", mine)
            await callback.answer("Убрал из списка — на Kwork заказ остаётся на своём месте")
            await self.show_inwork(chat_id, self.answer_to(chat_id, callback.message))
            return
        if action == "side":
            await self._side_action(callback, rest[0] if rest else "", chat_id)
            return
        await callback.answer()

    async def _side_action(self, callback: CallbackQuery, action: str, chat_id: int) -> None:
        """«➕ Новое задание», «▶️ Выполнить», «🗑 Очистить», «❌ Отмена» на панели стороннего ТЗ."""
        draft = await self.side_live(chat_id)
        if action == "new":
            await self.end_side(chat_id)
            self.leave_text_modes(chat_id)
            self._side[chat_id] = {"texts": [], "files": [], "at": time.time()}
            await self._side_save(chat_id)
            await callback.answer()
            await self.show_side_draft(chat_id, self.answer_to(chat_id, callback.message))
            return
        if action == "run":
            if draft is None or not draft["texts"]:
                await callback.answer("Сначала пришли задание текстом — хотя бы пару строк", show_alert=True)
                return
            if len(self.side_text(draft)) < SIDE_MIN_CHARS:
                await callback.answer("Задание слишком короткое — допиши, что нужно сделать", show_alert=True)
                return
            if await self.db.job_count("running") >= self.config.auto.max_jobs:
                await callback.answer(
                    f"Заняты все слоты работ ({self.config.auto.max_jobs}) — дождитесь окончания",
                    show_alert=True,
                )
                return
            await callback.answer("Беру задание в работу…")
            await self.start_side_job(chat_id, draft)
            return
        if action == "clear":
            if draft is None:
                await callback.answer("Черновика уже нет — начни с «➕ Новое задание»", show_alert=True)
                return
            for path, _name in draft["files"]:
                self.tz.drop_held(path)
            draft["files"], draft["texts"] = [], []
            await self._side_save(chat_id)
            await callback.answer("Очистил — можно начать заново")
            await self.show_side_draft(chat_id, self.answer_to(chat_id, callback.message))
            return
        if action == "cancel":
            if draft is None:
                await callback.answer("Черновика уже нет")
                return
            await self.end_side(chat_id)
            await callback.answer("Отменил — ничего не запущено")
            await self.answer_to(chat_id, callback.message)(
                "📄 Стороннее ТЗ отменил — задание и файлы не сохранены."
            )
            return
        await callback.answer()
