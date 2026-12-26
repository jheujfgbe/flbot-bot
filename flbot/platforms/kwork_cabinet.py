"""Кабинет продавца на Kwork после отклика: судьба откликов, чаты с заказчиками, файлы проекта.

Kwork вкладывает всё нужное в сами страницы: «Мои отклики» (/offers) отдаёт по каждому отклику
статус и данные проекта (в том числе приложенные файлы), «Чат» (/inbox) — список переписок.
Читается только это; сообщение в чате набирается в поле и уходит кнопкой — и только когда
человек нажал «отправить».

Снято с живого кабинета 2026-12-09: чтение проверено на настоящих откликах, чатах и файлах.
Отправка сообщения проверена только по скриптам самой биржи (conversations-*.js): она уходит
запросом к /sendmessage и отвечает JSON, вложения грузятся сразу после выбора. Настоящей
переписки с заказчиком у владельца ещё не было — первый раз сообщение уходит со снимком
и после кнопки человека.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from contextlib import ExitStack
from dataclasses import dataclass, field
from html import unescape
from pathlib import Path
from typing import Any
from urllib.parse import quote, unquote

from flbot.core.tz import safe_name
from flbot.models import Order
from flbot.platforms.browser import (
    AUTH_LOST,
    CONNECTS_URL,
    HOWTO,
    Connects,
    SendResult,
    SessionError,
    Sessions,
    _screenshot,
    _type_text,
)
from flbot.platforms.browser import read_connects as _connects_on_page
from flbot.platforms.kwork import CATEGORY_TITLES, FILE_MAX_BYTES, _published

log = logging.getLogger(__name__)

OFFERS_URL = "https://kwork.ru/offers"
INBOX_URL = "https://kwork.ru/inbox"
CHAT_URL = "https://kwork.ru/inbox/{login}"
PROJECT_URL = "https://kwork.ru/projects/{want_id}"
# «Мои заказы» продавца: тот же запрос, что шлёт страница заказов (orders_*.js:
# url:function(){return this.isPayer?"/get_orders":"/get_manage_orders"}), и страница заказа оттуда же
# (orderUrl:function(){return "/track?id=".concat(this.order.id)}).
ORDERS_URL = "/get_manage_orders"
ORDERS_PAGE_URL = "https://kwork.ru/orders"
ORDER_PAGE_URL = "https://kwork.ru/track?id={order_id}"
ORDER_TABS = ("active", "completed", "cancelled")  # вкладки списка: в работе, выполненные, отменённые
ORDERS_LIMIT = 10  # первая страница списка — на ней самые свежие

# Судьба отклика — словами Kwork (его собственная логика статуса в offers_*.js):
SENT = "sent"  # «Ещё не просмотрено»
VIEWED = "viewed"  # «Просмотрено»
ORDERED = "ordered"  # «Заказ создан»: заказчик оформил заказ прямо из отклика — это одобрение
REJECTED = "rejected"  # «Отклонено»
STOPPED = "stopped"  # «Остановлено»
MODERATION = "moderation"  # «Отклонено модератором»
STATE_TITLES = {
    SENT: "Отправлен",
    VIEWED: "Просмотрено",
    ORDERED: "Заказ создан",
    REJECTED: "Отклонено",
    STOPPED: "Остановлено",
    MODERATION: "Отклонено модератором",
}

CHAT_EDITOR = ".kwork-conversation__footer .trumbowyg-editor[contenteditable=true]"
CHAT_FILE_INPUT = ".kwork-conversation__footer input[type=file]"
CHAT_SEND_BUTTON = "#conversation-send-message-button"
CHAT_TEXT_MAX = 4000  # столько знаков разрешает поле чата (счётчик «/ 4000»)
CHAT_FILE_MAX = 25 * 1024 * 1024  # архив больше не прикрепляем: лимит биржи неизвестен
DELIVER_FILE_MAX = 50 * 1024 * 1024  # больше Telegram документом не отдаёт


@dataclass(frozen=True)
class CabinetFile:
    name: str
    url: str
    size: int = 0


@dataclass(frozen=True)
class OfferState:
    """Один отклик этого продавца: что с ним стало и что за проект."""

    want_id: str
    state: str
    title: str
    status: str = ""
    read_status: int = 0
    price: float | None = None
    days: int | None = None
    comment: str = ""
    rejected: str = ""
    customer_id: str = ""
    customer_login: str = ""  # адрес чата с заказчиком — /inbox/<login>
    description: str = ""
    files: tuple[CabinetFile, ...] = ()
    budget: float | None = None
    category: str = ""
    published: str = ""
    want_status: str = ""
    seller_id: str = ""  # сам продавец — по нему отличаем свои сообщения в чатах

    @property
    def project_url(self) -> str:
        return PROJECT_URL.format(want_id=self.want_id)

    def to_order(self) -> Order:
        """Проект как заказ бота: по отклику, отправленному руками, тоже можно взять ТЗ в работу."""
        category_id = int(self.category) if self.category.isdigit() else 0
        files = [{"name": file.name, "url": file.url, "size": file.size} for file in self.files]
        return Order(
            platform="kwork",
            external_id=self.want_id,
            title=self.title or f"Заказ Kwork {self.want_id}",
            description=self.description,
            url=self.project_url,
            budget_min=self.budget,
            budget_max=self.budget,
            currency="RUB" if self.budget is not None else None,
            category=CATEGORY_TITLES.get(category_id, "Kwork"),
            client_name=self.customer_id,
            published_at=_published(self.published),
            free_to_reply=True,
            raw={"files": files},
        )


@dataclass(frozen=True)
class Conversation:
    """Переписка из списка чатов: кто, сколько непрочитанного и последнее сообщение."""

    user_id: str
    login: str
    unread: int = 0
    last_mid: str = ""
    last_time: int = 0
    last_from: str = ""
    last_text: str = ""
    has_order: bool = False
    is_support: bool = False
    is_moderator: bool = False

    @property
    def url(self) -> str:
        return CHAT_URL.format(login=quote(self.login, safe=""))


@dataclass(frozen=True)
class ChatMessage:
    mid: str
    sender: str
    text: str
    time: int = 0
    mine: bool = False
    files: tuple[CabinetFile, ...] = ()
    unread: bool = False
    order_id: str = ""


@dataclass(frozen=True)
class MyOrder:
    """Заказ продавца в «Моих заказах» Kwork — куплен через кворк или оформлен из отклика.
    Поля — те, что читает сама страница заказов в карточке заказа (components/order-list/order-item);
    каких-то может не быть — тогда пусто."""

    id: str
    title: str = ""
    status: str = ""  # статус биржи («check», «inprogress», …) — каким его прислал Kwork
    tab: str = "active"  # в каком списке найден: active / completed / cancelled
    in_work: bool = False  # продавец нажал «Приступаю к работе»
    data_provided: bool = False  # работа сдана
    price: float | None = None
    time_left: str = ""  # что биржа пишет про срок («Осталось 2 дня»)
    button: str = ""  # подпись главной кнопки заказа («Приступаю к работе», «Сдать работу»)
    button_inactive: str = ""
    is_custom: bool = False
    kwork_id: str = ""
    customer_login: str = ""  # адрес чата с заказчиком — /inbox/<login>
    time: float = 0  # когда создан, эпоха-секунды — если биржа дала числом

    @property
    def url(self) -> str:
        return ORDER_PAGE_URL.format(order_id=quote(self.id, safe=""))


@dataclass
class Cabinet:
    offers: list[OfferState] = field(default_factory=list)
    chats: list[Conversation] = field(default_factory=list)
    actor_id: str = ""  # сам продавец: его сообщения в чатах не «новые»
    active_orders: int = 0  # заказов в работе по счётчику Kwork
    orders: list[MyOrder] = field(default_factory=list)  # «Мои заказы» — активные
    orders_closed: dict[str, str] = field(default_factory=dict)  # номер заказа → completed / cancelled
    orders_error: str = ""  # список заказов не прочитался; кабинет в остальном прочитан
    error: str = ""  # пусто — кабинет прочитался


@dataclass
class ChatRead:
    messages: list[ChatMessage] = field(default_factory=list)
    error: str = ""


def _plain(value: Any) -> str:
    """Текст из того, что отдал Kwork: без тегов и сущностей, с нормальными переносами."""
    text = unescape(str(value or ""))
    text = re.sub(r"<br\s*/?>", "\n", text, flags=re.I)
    text = re.sub(r"</(p|div|li)>", "\n", text, flags=re.I)
    text = re.sub(r"<[^>]+>", "", text)
    return re.sub(r"[ \t\r\f\v]+", " ", text).strip()


def _int(value: Any) -> int:
    try:
        return int(float(str(value)))
    except (TypeError, ValueError):
        return 0


def _float(value: Any) -> float | None:
    try:
        return float(str(value))
    except (TypeError, ValueError):
        return None


def _flag(value: Any) -> bool:
    return str(value).strip().lower() in {"true", "1", "yes", "on"}


def _files(items: Any) -> tuple[CabinetFile, ...]:
    """Файлы из данных Kwork — форма может отличаться, берём первое непустое имя и адрес."""
    out: list[CabinetFile] = []
    for item in items or []:
        if not isinstance(item, dict):
            continue
        url = str(item.get("url") or item.get("src") or item.get("link") or item.get("href") or "")
        if not url:
            continue
        name = item.get("fname") or item.get("name") or item.get("filename") or item.get("title")
        name = _plain(name) or unquote(url.rsplit("/", 1)[-1]) or "файл"
        out.append(CabinetFile(name=name[:120], url=url, size=_int(item.get("size"))))
    return tuple(out)


def offer_state(status: str, read_status: int) -> str:
    """Статус отклика по правилам самого Kwork: «Заказ создан» — заказчик оформил заказ из отклика."""
    alive = status in ("active", "cancel")
    if (read_status == 2 and alive) or status == "done":
        return ORDERED
    if alive:
        return VIEWED if read_status == 1 else SENT
    if status == "delete":
        return REJECTED
    if status == "stop":
        return STOPPED
    if status == "reject":
        return MODERATION
    return status or "unknown"


def parse_offer(entry: dict) -> OfferState:
    """Отклик из данных страницы. entry.userId и entry.user — сам продавец, заказчик — в want.user."""
    want = entry.get("want") or {}
    order = entry.get("order") or {}
    customer = want.get("user") or {}
    status = str(entry.get("status") or "")
    read_status = _int(entry.get("readStatus"))
    duration = _int(order.get("duration"))
    return OfferState(
        want_id=str(entry.get("wantId") or want.get("id") or ""),
        state=offer_state(status, read_status),
        title=_plain(want.get("name")),
        status=status,
        read_status=read_status,
        price=_float(order.get("price")),
        days=duration // 86_400 if duration else None,
        comment=_plain(entry.get("comment")),
        rejected=_plain(entry.get("rejectedText")),
        customer_id=str(customer.get("USERID") or ""),
        customer_login=str(customer.get("username") or ""),  # чат с заказчиком — /inbox/<его имя>
        description=_plain(want.get("description")),
        files=_files(want.get("files")),
        budget=_float(want.get("priceLimit")),
        category=str(want.get("category_id") or ""),
        published=str(want.get("date_active") or want.get("date_create") or ""),
        want_status=str(want.get("status") or ""),
        seller_id=str(entry.get("userId") or ""),
    )


def parse_conversation(item: dict) -> Conversation:
    last = item.get("lastMessage") or {}
    return Conversation(
        user_id=str(item.get("USERID") or item.get("user_id") or ""),
        login=str(item.get("username") or ""),
        unread=_int(item.get("unread_count")),
        last_mid=str(item.get("MID") or last.get("MID") or ""),
        last_time=_int(item.get("time") or last.get("time")),
        last_from=str(item.get("MSGFROM") or last.get("MSGFROM") or ""),
        last_text=_plain(item.get("message") or last.get("message")),
        has_order=_flag(item.get("has_active_order")),
        is_support=_flag(item.get("is_support")),
        is_moderator=_flag(item.get("is_moderator")),
    )


def parse_messages(messages: list, actor_id: str) -> list[ChatMessage]:
    return [
        ChatMessage(
            mid=str(item.get("MID") or ""),
            sender=str(item.get("MSGFROM") or ""),
            text=_plain(item.get("message")),
            time=_int(item.get("time")),
            mine=str(item.get("MSGFROM") or "") == actor_id and bool(actor_id),
            files=_files(item.get("files")),
            unread=_int(item.get("unread")) > 0,
            order_id=str(item.get("created_order_id") or ""),
        )
        for item in messages or []
        if isinstance(item, dict) and (item.get("message") or item.get("files"))
    ]


# --- что читается из страниц ---

_OFFERS_JS = "() => ((window.stateData || {}).offers) || []"
_OFFERS_READY = "() => Array.isArray((window.stateData || {}).offers)"
_COUNTERS_JS = (
    "() => { const s = window.stateData || {}; return {lastPage: s.lastPage,"
    " orders: s.workerActiveOrdersCount, unread: s.unreadDialogCount}; }"
)
OFFERS_PAGES = 3  # сколько страниц «Моих откликов» читать: по 12 откликов на странице, свежие первыми
CABINET_TRIES = 3  # заходов на кабинет: моргнувшая сеть и защита биржи редко повторяются
CABINET_RETRY_SEC = (4, 12)  # паузы перед повторными заходами
NAV_MS = 60_000  # сколько ждать ответа биржи на заход в кабинете
DATA_MS = 25_000  # сколько ждать данные открывшейся страницы


def _counters(page) -> dict:
    try:
        return page.evaluate(_COUNTERS_JS) or {}
    except Exception:  # noqa: BLE001
        return {}


# Список переписок живёт в компонентах Vue: у каждой строки — объект переписки; там же ищем
# идентификатор самого продавца (actorId), чтобы отличать свои сообщения от чужих.
_INBOX_JS = """
() => {
  const items = [];
  let actor = '';
  for (const li of document.querySelectorAll('li.chat__list-item')) {
    const item = li.__vue__ && li.__vue__.$props && li.__vue__.$props.item;
    if (!item) continue;
    items.push(item);
    for (let vm = li.__vue__, level = 0; vm && level < 8 && !actor; vm = vm.$parent, level++) {
      if (vm.$data && vm.$data.actorId) actor = String(vm.$data.actorId);
    }
  }
  return {actor, items};
}
"""
_CONVERSATION_JS = """
() => {
  const el = document.querySelector('.kwork-conversation__list');
  const vm = el && el.__vue__;
  const props = vm && vm.$data && vm.$data.chatProps;
  if (!props) return null;
  return {userId: String(props.conversationUserId || ''), messages: props.messages || []};
}
"""
_CONVERSATION_READY = """
() => {
  const el = document.querySelector('.kwork-conversation__list');
  const vm = el && el.__vue__;
  return !!(vm && vm.$data && vm.$data.chatProps);
}
"""
_INBOX_READY = "() => !!(window.stateData && window.stateData.pageName === 'inbox')"


_OFFERS_LEN_JS = "() => (((window.stateData || {}).offers) || []).length"


def _settle(page) -> None:
    """Подождать, пока список откликов перестанет расти: Kwork наполняет его не одним махом —
    бывает, что в момент готовности данных на странице один отклик, а через мгновение все."""
    last = None
    for _ in range(6):
        try:
            length = page.evaluate(_OFFERS_LEN_JS)
        except Exception:  # noqa: BLE001 — страница перерисовывается
            length = None
        if length is not None and length == last:
            return
        last = length
        page.wait_for_timeout(300)


def _goto_data(page, url: str, ready: str) -> None:
    """Следующая страница кабинета в том же окне — как первый заход в _open_cabinet: ждать
    ответа биржи и самих данных, а не загрузки всей страницы. Кабинет тяжёлый: с сервера
    «domcontentloaded» иной раз не приходит и за минуту, хотя данные страницы давно на месте
    (26.12.2026 из-за этого не прочитались «Мои отклики» и «Чат»). Перезагрузка защиты биржи
    ожидание данных не обрывает — оно доживает до новой страницы."""
    page.goto(url, wait_until="commit", timeout=NAV_MS)
    try:
        page.wait_for_load_state("domcontentloaded", timeout=NAV_MS)
    except Exception:  # noqa: BLE001 — страница тяжёлая; данные ниже всё равно ждут
        pass
    page.wait_for_function(ready, timeout=DATA_MS)


def read_offers(page, deep: bool = True) -> list[OfferState]:
    """«Мои отклики» продавца, чей вход открыт в этом окне, — свежие первыми.

    Страница уже открыта тем, кто вызвал. deep — прочитать и следующие, до OFFERS_PAGES;
    в светлом круге хватает первой: на ней самые свежие отклики, с ними и происходят события.
    Дальняя страница — старые отклики: не открылась — остаются прочитанные, а она дождётся
    следующего полного круга. Первая страница обязана открыться — иначе ошибка."""
    page.wait_for_function(_OFFERS_READY, timeout=DATA_MS)
    _settle(page)
    offers = [parse_offer(entry) for entry in page.evaluate(_OFFERS_JS) if isinstance(entry, dict)]
    pages = min(_int(_counters(page).get("lastPage")), OFFERS_PAGES) if deep else 1
    for number in range(2, pages + 1):
        try:
            _goto_data(page, f"{OFFERS_URL}?page={number}", _OFFERS_READY)
            _settle(page)
        except Exception as exc:  # noqa: BLE001 — старые отклики дождутся следующего полного круга
            log.warning("страница %d «Моих откликов» не прочиталась: %s", number, _head(exc))
            break
        offers += [parse_offer(entry) for entry in page.evaluate(_OFFERS_JS) if isinstance(entry, dict)]
    return offers


def read_inbox(page) -> tuple[str, list[Conversation]]:
    """Список чатов: (идентификатор продавца, переписки). Чаты не открываются — ничего
    не помечается прочитанным."""
    _goto_data(page, INBOX_URL, _INBOX_READY)
    page.wait_for_timeout(2_500)  # список дорисовывается после загрузки страницы
    try:
        data = page.evaluate(_INBOX_JS) or {}
    except Exception:  # noqa: BLE001 — страница могла перерисоваться
        data = {}
    return str(data.get("actor") or ""), [parse_conversation(item) for item in data.get("items") or []]


def read_conversation(page, login: str) -> list[ChatMessage]:
    """Сообщения одной переписки. Открытие помечает её прочитанной у продавца — читать только
    тогда, когда новое сообщение сейчас же уйдёт человеку в Telegram."""
    _goto_data(page, CHAT_URL.format(login=quote(login, safe="")), _CONVERSATION_READY)
    page.wait_for_timeout(1_500)
    actor, _ = read_inbox_actor(page)
    data = page.evaluate(_CONVERSATION_JS) or {}
    return parse_messages(data.get("messages"), actor)


def read_inbox_actor(page) -> tuple[str, list[Conversation]]:
    """Кто я — из списка переписок, который лежит на странице чата слева."""
    try:
        data = page.evaluate(_INBOX_JS) or {}
    except Exception:  # noqa: BLE001
        data = {}
    return str(data.get("actor") or ""), [parse_conversation(item) for item in data.get("items") or []]


# «Мои заказы» — запрос с открытой страницы кабинета: те же куки и заголовки, что у страницы
# заказов. Ответ: {"success": true, "data": {"orderListData": [...], "ordersCount": N, ...}} —
# строение сверено 26.12.2026 на пустом списке входом владельца (только чтение).
_ORDERS_JS = """async (url) => {
  const headers = {'X-Requested-With': 'XMLHttpRequest', 'Accept': 'application/json'};
  const answer = await fetch(url, {headers: headers, credentials: 'include'});
  return JSON.stringify({status: answer.status, text: (await answer.text()).slice(0, 600000)});
}"""


def _money(value: Any) -> float | None:
    """Сумма из того, что отдал Kwork: число или «5 000 ₽»; пусто — суммы нет."""
    if isinstance(value, (int, float)):
        return float(value) or None
    found = re.findall(r"\d+", str(value or ""))
    return float("".join(found)) or None if found else None


def parse_my_order(entry: Any, tab: str = "active") -> MyOrder | None:
    """Карточка заказа из списка; None — это не карточка или у неё нет номера."""
    if not isinstance(entry, dict):
        return None
    order_id = str(entry.get("id") or "").strip()
    if not order_id.isdigit():
        return None
    user = entry.get("user") if isinstance(entry.get("user"), dict) else {}
    return MyOrder(
        id=order_id,
        title=_plain(entry.get("title")),
        status=str(entry.get("status") or ""),
        tab=tab,
        in_work=bool(entry.get("inWork")),
        data_provided=bool(entry.get("dataProvided")),
        price=_money(entry.get("displayPrice")),
        time_left=_plain(entry.get("timeLeftStr")),
        button=_plain(entry.get("orderButton")),
        button_inactive=_plain(entry.get("orderButtonInactive")),
        is_custom=bool(entry.get("isCustom")),
        kwork_id=str(entry.get("kworkId") or ""),
        customer_login=str(user.get("login") or ""),
        time=float(entry["time"]) if isinstance(entry.get("time"), (int, float)) else 0,
    )


def read_my_orders(page, tabs: tuple[str, ...] = (ORDER_TABS[0],)) -> list[MyOrder] | str:
    """«Мои заказы» продавца с открытой страницы кабинета — свежие первыми. Текст — не прочитались:
    заказы не повод считать кабинет непрочитанным, о них просто скажут отдельно."""
    orders: list[MyOrder] = []
    for tab in tabs:
        url = f"{ORDERS_URL}?s={tab}&a=&b=&page=1&limit={ORDERS_LIMIT}"
        got: dict = {}
        try:
            raw = page.evaluate(_ORDERS_JS, url)
            got = json.loads(raw) if isinstance(raw, str) else {}
            data = json.loads(got.get("text") or "{}")
        except Exception as exc:  # noqa: BLE001
            log.warning("«Мои заказы» Kwork не прочитались (вкладка %s): %s", tab, _head(exc))
            return f"«Мои заказы» Kwork не прочитались: {_why(exc)}"
        if got.get("status") != 200 or not isinstance(data, dict) or not data.get("success"):
            return "«Мои заказы» Kwork не отдал список заказов"
        items = (data.get("data") or {}).get("orderListData") or []
        orders += [order for item in items if (order := parse_my_order(item, tab))]
    return orders


def download(context, url: str, limit: int = FILE_MAX_BYTES) -> bytes | None:
    """Файл по ссылке из данных биржи. None — не скачался, это не файл или он слишком велик.

    context — контекст браузера с входом или просто клиент без входа: у них разный доступ к запросам.
    """
    try:
        response = getattr(context, "request", context).get(url, timeout=40_000)
        if response.status != 200:
            return None
        body = response.body()
        kind = (response.headers.get("content-type") or "").lower()
    except Exception:  # noqa: BLE001 — ссылка могла протухнуть, сеть — моргнуть
        return None
    if not body or "text/html" in kind or len(body) > limit:
        return None
    return body


# --- работа с входом конкретного человека ---


def _head(exc: Exception) -> str:
    """Первая строка ошибки браузера — без внутренних вызовов, а адреса страниц только путём:
    журнал сервера публичный, имена заказчиков и параметры адресов ему не нужны."""
    head = re.sub(r"\s+", " ", str(exc) or "").strip().split("Call log")[0].strip()
    head = re.sub(r"https?://[^/\s]+(/[^?\s]*)?(?:\?\S*)?", r"\1", head)
    return re.sub(r"(inbox/)[^\s\"']+", r"\1<u>", head)[:240]


def _why(exc: Exception) -> str:
    """Чем не открылась страница — коротко и по-человечески: этот текст читают в Telegram."""
    head = _head(exc)
    lowered = head.lower()
    if "interrupted by another navigation" in lowered:
        return "биржа перекинула на другую страницу"
    found = re.search(r"net::(ERR_[A-Z_]+)", head)
    if found:
        return f"сеть: {found.group(1)}"
    found = re.search(r"Timeout (\d+)ms exceeded", head)
    if found:
        return f"не дождался за {int(found.group(1)) // 1000} с"
    if "failed to launch" in lowered or "browser has been closed" in lowered:
        return "браузер не запустился"
    return head[:120] or exc.__class__.__name__


def _open_cabinet(stack: ExitStack, playwright, sessions: Sessions, chat_id: int, url: str):
    """Страница кабинета с входом этого человека: (источник, контекст, страница) или текст неудачи."""
    failure = f"нет входа на Kwork — {HOWTO}"
    for source in sessions.sources("kwork", chat_id):
        try:
            context = stack.enter_context(sessions.open_context(playwright, "kwork", chat_id, source))
            page = context.new_page()
            # Ждём только ответа биржи, а не всей страницы: кабинет тяжёлый, и его данные читает
            # тот, кто вызвал. Так перезагрузка защиты биржи уже не обрывает ожидание.
            page.goto(url, wait_until="commit", timeout=60_000)
            try:
                page.wait_for_load_state("domcontentloaded", timeout=30_000)
            except Exception:  # noqa: BLE001 — страница перезагружается; данные ниже всё равно ждут
                pass
            if any(part in page.url for part in ("/login", "/register", "/signin")):
                raise SessionError(f"{AUTH_LOST}: сохранённая сессия не сработала")
            return source, context, page
        except SessionError as exc:
            failure = str(exc)
        except Exception as exc:  # noqa: BLE001 — страница могла не открыться по многим причинам
            log.warning("кабинет Kwork не открылся (чат %s): %s", chat_id, _head(exc))
            failure = f"Кабинет Kwork не открылся: {_why(exc)}"
        stack.close()  # закрыть неудачный контекст и попробовать следующий источник
    return failure


def _cabinet_once(sessions: Sessions, chat_id: int, deep: bool = False) -> Cabinet:
    """Кабинет одним заходом. Светлый круг (deep=False) — первая страница «Моих откликов», а
    чаты — только если биржа говорит, что есть непрочитанные: аккаунт без нужды не дёргаем.
    Полный круг — все страницы откликов и список чатов."""

    from playwright.sync_api import sync_playwright

    cabinet = Cabinet()
    with sync_playwright() as playwright, ExitStack() as stack:
        opened = _open_cabinet(stack, playwright, sessions, chat_id, OFFERS_URL)
        if isinstance(opened, str):
            cabinet.error = opened
            return cabinet
        source, context, page = opened
        quiet = False
        try:
            cabinet.offers = read_offers(page, deep)
            counters = _counters(page)
            cabinet.active_orders = _int(counters.get("orders"))
            quiet = not deep and counters.get("unread") == 0  # счётчик известен и равен нулю
            # «Мои заказы» — тем же открытым окном, один лёгкий запрос; завершённые — в полном круге
            orders = read_my_orders(page, ORDER_TABS if deep else ORDER_TABS[:1])
            if isinstance(orders, str):
                cabinet.orders_error = orders
            else:
                active = ORDER_TABS[0]
                cabinet.orders_closed = {order.id: order.tab for order in orders if order.tab != active}
                cabinet.orders = [order for order in orders if order.tab == active]
        except Exception as exc:  # noqa: BLE001
            log.warning("«Мои отклики» не прочитались (чат %s): %s", chat_id, _head(exc))
            cabinet.error = f"«Мои отклики» не прочитались: {_why(exc)}"
        if not quiet:
            try:
                cabinet.actor_id, cabinet.chats = read_inbox(page)
            except Exception as exc:  # noqa: BLE001
                log.warning("чаты Kwork не прочитались (чат %s): %s", chat_id, _head(exc))
                cabinet.error = cabinet.error or f"Чаты Kwork не прочитались: {_why(exc)}"
        if not cabinet.error:
            # Биржа может продлевать сессию при заходе — обновлённую сохраняем, как после отправки
            # отклика. С ошибкой не сохраняем: вдруг вход уже потерян, файл с хорошей сессией не трогаем.
            sessions.remember(context, page, "kwork", chat_id, source)
    if not cabinet.actor_id:  # чатов нет — продавец всё равно известен из откликов
        cabinet.actor_id = next((offer.seller_id for offer in cabinet.offers if offer.seller_id), "")
    return cabinet


def _richer(candidate: Cabinet, kept: Cabinet) -> bool:
    """Какое чтение полезнее: без ошибки, а из неудачных — где отклики всё же прочитались."""
    return not candidate.error or (bool(candidate.offers) and not kept.offers)


def _read_cabinet(sessions: Sessions, chat_id: int, deep: bool = False) -> Cabinet:
    """Кабинет; не открылся — зайти ещё раз с паузой: у моргнувшей сети и защиты биржи не выходит
    повторяться трижды подряд. Потерянный вход повторять нечем — его передают заново."""
    kept = _cabinet_once(sessions, chat_id, deep)
    for attempt in range(2, CABINET_TRIES + 1):
        if not kept.error or AUTH_LOST in kept.error:
            return kept
        log.info("кабинет Kwork (чат %s) не прочитался, попытка %d: %s", chat_id, attempt - 1, kept.error)
        time.sleep(CABINET_RETRY_SEC[attempt - 2])
        again = _cabinet_once(sessions, chat_id, deep)
        if _richer(again, kept):
            kept = again
    return kept


def _read_chat(sessions: Sessions, chat_id: int, login: str) -> ChatRead:
    from playwright.sync_api import sync_playwright

    with sync_playwright() as playwright, ExitStack() as stack:
        login_url = CHAT_URL.format(login=quote(login, safe=""))
        opened = _open_cabinet(stack, playwright, sessions, chat_id, login_url)
        if isinstance(opened, str):
            return ChatRead(error=opened)
        _source, _context, page = opened
        try:
            return ChatRead(messages=read_conversation(page, login))
        except Exception as exc:  # noqa: BLE001
            log.warning("чат Kwork не прочитался (чат %s): %s", chat_id, _head(exc))
            return ChatRead(error=f"Чат Kwork не прочитался: {_why(exc)}")


def _read_closed_orders(sessions: Sessions, chat_id: int) -> dict[str, str]:
    """Выполненные и отменённые заказы — каким списком завершился каждый. Пусто — не прочитались:
    заказ, ушедший из активных, просто останется ждать следующего полного круга."""
    from playwright.sync_api import sync_playwright

    with sync_playwright() as playwright, ExitStack() as stack:
        opened = _open_cabinet(stack, playwright, sessions, chat_id, ORDERS_PAGE_URL)
        if isinstance(opened, str):
            return {}
        _source, _context, page = opened
        try:
            orders = read_my_orders(page, ORDER_TABS[1:])
        except Exception as exc:  # noqa: BLE001
            log.warning("завершённые заказы Kwork не прочитались (чат %s): %s", chat_id, _head(exc))
            return {}
        return {} if isinstance(orders, str) else {order.id: order.tab for order in orders}


async def read_closed_orders(sessions: Sessions, chat_id: int) -> dict[str, str]:
    """Каким завершился заказ, ушедший из активных: номер → completed / cancelled."""
    return await asyncio.to_thread(_read_closed_orders, sessions, chat_id)


def _download_all(
    context,
    items: list[dict],
    limit: int,
    fetched: list[tuple[str, bytes]],
    budget: int | None = None,
) -> list[dict]:
    """Скачать файлы списком; возвращает те, что не скачались. Имя — безопасное для папки.

    budget — сколько места все файлы могут занять вместе: не влезающее считается неполученным.
    """
    missing: list[dict] = []
    used = sum(len(body) for _, body in fetched)
    for item in items:
        body = download(context, str(item.get("url")), limit)
        if body is not None and budget is not None and used + len(body) > budget:
            body = None
        if body is None:
            missing.append(item)
        else:
            used += len(body)
            fetched.append((safe_name(str(item.get("name") or "файл")), body))
        time.sleep(0.3)
    return missing


def _fetch_files(
    sessions: Sessions | None,
    chat_id: int | None,
    files: list[dict],
    limit: int = FILE_MAX_BYTES,
    budget: int | None = None,
) -> list[tuple[str, bytes]]:
    """Скачать файлы заказчика с заказа. Kwork отдаёт их только входящему — берём входом этого
    человека; то, что входом не взять (или входа нет), пробуем как есть: вдруг ссылка публичная.

    limit — больше одного файла не брать, budget — больше столько всеми файлами вместе.
"""
    from playwright.sync_api import sync_playwright

    items = files[:30]
    fetched: list[tuple[str, bytes]] = []
    if not items:
        return fetched
    with sync_playwright() as playwright:
        missing = items
        if sessions is not None and chat_id is not None:
            for source in sessions.sources("kwork", chat_id):
                try:
                    with sessions.open_context(playwright, "kwork", chat_id, source) as context:
                        left = _download_all(context, missing, limit, fetched, budget)
                except Exception:  # noqa: BLE001 — этот источник не сработал, пробуем следующий
                    continue
                missing = left
                if fetched:
                    break  # вход работает; что и так не взялось — попробуем без входа
        if missing:
            public = playwright.request.new_context()
            try:
                _download_all(public, missing, limit, fetched, budget)
            finally:
                public.dispose()
    return fetched


# Что страница знает о набранном и прикреплённом (из скриптов самого Kwork, conversations-*.js):
# текст перед отправкой лежит в скрытом поле message_body — редактор переносит его туда сам;
# файлы грузятся на биржу сразу после выбора и попадают в window.appFiles.files, где у принятого
# есть file_id, а у отвергнутого — result "error".
_FILES_STATE_JS = """
() => {
  const files = ((window.appFiles || {}).files) || [];
  if (!files.length) return 'none';
  const failed = files.filter((file) => file.result === 'error');
  if (failed.length) {
    return 'error:' + failed.map((file) => (file.file_name || 'файл') + ' — ' + (file.error || ''))
      .join('; ');
  }
  return files.every((file) => file.file_id && file.result !== 'loading') ? 'ok' : 'loading';
}
"""
_BODY_JS = (
    "() => { const field = document.querySelector('.kwork-conversation__footer "
    "textarea[name=message_body]'); return field ? String(field.value || '') : ''; }"
)
# Почему у переписки нет поля для сообщения — таблица самой страницы (chatPrivateMessageStatuses)
CHAT_LOCKED = {
    105: "это чат со службой поддержки Kwork",
    107: "заказчик временно заблокирован",
    108: "заказчик заблокирован на бирже",
    109: "заказчик закрыл для себя личные сообщения",
    110: "ты закрыл сообщения от этого заказчика",
    111: "переписка закрыта с обеих сторон",
    112: "Kwork ограничил эту переписку как рассылку",
    114: "аккаунт заказчика удалён",
    118: "твой аккаунт заблокирован на бирже",
    121: "Kwork просит сначала завершить настройку профиля продавца",
}
_FORM_STATUS_JS = """
() => {
  const el = document.querySelector('.kwork-conversation__list');
  const vm = el && el.__vue__;
  const props = vm && vm.$data && vm.$data.chatProps;
  const status = props && props.chatPrivateMessageStatusProps;
  return status ? Number(status.privateMessageStatus) || 0 : 0;
}
"""
_FORM_ERROR_JS = (
    "() => { const el = document.querySelector('.kwork-conversation__footer "
    ".message-form-control__error'); return el && el.offsetParent ? el.innerText.trim() : ''; }"
)
_BUTTON_LIVE_JS = (
    "() => { const button = document.querySelector('#conversation-send-message-button');"
    " return !!button && !button.disabled && !button.classList.contains('disabled'); }"
)


def _squash(text: str) -> str:
    return re.sub(r"\s+", "", text)


def _body_has(page, text: str) -> bool:
    """Текст дошёл до скрытого поля, которое Kwork и отправляет на биржу.

    Поле хранит разметку редактора (абзацы в <div>), сравниваем без тегов.
    """
    wanted = _squash(text)
    typed = _squash(re.sub(r"<[^>]+>", " ", page.evaluate(_BODY_JS)))
    return not wanted or (typed.startswith(wanted[:20]) and wanted[-20:] in typed)


def _attach(page, path: str) -> str:
    """Прикрепить файл и дождаться, пока биржа его примет. Пустая строка — готово."""
    name = path.replace("\\", "/").rsplit("/", 1)[-1]
    try:
        size = Path(path).stat().st_size
        page.locator(CHAT_FILE_INPUT).first.set_input_files(path, timeout=10_000)
    except Exception:  # noqa: BLE001
        return f"файл «{name}» не прикрепился"
    # Крупный файл грузится дольше: на каждые 150 КБ — своя секунда к ожиданию.
    deadline = time.monotonic() + 20 + min(120, size / 150_000)
    while time.monotonic() < deadline:
        try:
            state = page.evaluate(_FILES_STATE_JS)
        except Exception:  # noqa: BLE001 — страница перерисовалась
            state = "loading"
        if state == "ok":
            page.wait_for_timeout(500)
            return ""
        if state.startswith("error"):
            return f"файл «{name}» биржа не приняла ({state[6:].strip() or 'без объяснения'})"
        page.wait_for_timeout(500)
    return f"файл «{name}» не загрузился на биржу за отведённое время"


def _compose(page, text: str, paths: list[str]) -> str:
    """Набрать сообщение и прикрепить файлы. Пустая строка — готово к отправке."""
    if text:
        text = text[:CHAT_TEXT_MAX]
        if not _type_text(page, CHAT_EDITOR, text, wait_ms=10_000):
            return "поле сообщения не принял текст"
        if not _body_has(page, text):
            # Редактор принял текст, а в поле, которое уходит на биржу, не перенёс — подтолкнуть.
            page.keyboard.press("Space")
            page.keyboard.press("Backspace")
            page.wait_for_timeout(400)
            if not _body_has(page, text):
                return "текст не дошёл до поля, которое биржа отправляет"
    for path in paths:
        problem = _attach(page, path)
        if problem:
            return problem
    return ""


def _press_send(page) -> tuple[bool, str, bool]:
    """Нажать отправку и прочесть ответ биржи: (отправлено, чем не приняла, ответа не было).

    Kwork шлёт сообщение запросом к /sendmessage и отвечает JSON: с номером сообщения, если
    принял, либо с текстом отказа — лимит первых сообщений, стоп-слова, нет доступа.
    """
    try:
        page.wait_for_function(_BUTTON_LIVE_JS, timeout=6_000)
    except Exception:  # noqa: BLE001 — кнопка погашена: нечего отправлять или переписка закрыта
        return False, "кнопка отправки неактивна", False
    try:
        with page.expect_response(lambda response: "/sendmessage" in response.url, timeout=25_000) as waited:
            page.locator(CHAT_SEND_BUTTON).first.click(timeout=10_000)
    except Exception:  # noqa: BLE001 — запроса не было
        try:
            shown = page.evaluate(_FORM_ERROR_JS)
        except Exception:  # noqa: BLE001
            shown = ""
        return False, shown, not shown
    response = waited.value
    try:
        data = response.json()
    except Exception:  # noqa: BLE001
        data = {}
    if response.status == 200 and isinstance(data, dict) and (data.get("MID") or data.get("alreadySent")):
        return True, "", False
    problem = ""
    if isinstance(data, dict):
        parts = [str(data.get("response") or data.get("error") or "")]
        errors = data.get("errors")
        if isinstance(errors, dict):
            parts += [str(item.get("text") or "") for item in errors.values() if isinstance(item, dict)]
        problem = " ".join(part for part in parts if part)
        if data.get("notAuthorized"):
            problem = problem or "Kwork просит войти заново"
    return False, problem, False


def _run_chat_message(
    sessions: Sessions, chat_id: int, login: str, text: str, paths: list[str], submit: bool
) -> SendResult:
    """Один заход: открыть чат с заказчиком, набрать сообщение; submit — нажать отправку."""
    from playwright.sync_api import sync_playwright

    url = CHAT_URL.format(login=quote(login, safe=""))
    with sync_playwright() as playwright, ExitStack() as stack:
        opened = _open_cabinet(stack, playwright, sessions, chat_id, url)
        if isinstance(opened, str):
            return SendResult(False, opened)
        source, context, page = opened
        try:
            editor = page.locator(CHAT_EDITOR).first
            try:
                editor.wait_for(state="visible", timeout=12_000)
            except Exception:  # noqa: BLE001 — поля нет: с этим собеседником переписка недоступна
                try:
                    status = int(page.evaluate(_FORM_STATUS_JS) or 0)
                except Exception:  # noqa: BLE001
                    status = 0
                why = CHAT_LOCKED.get(status, f"статус переписки у Kwork — {status}" if status else "")
                return SendResult(
                    False,
                    "У этого собеседника нет поля для сообщения: Kwork не открывает переписку"
                    + (f" — {why}" if why else "")
                    + ". Снимок в чате.",
                    _screenshot(page, "kwork-chat-noform"),
                )
            problem = _compose(page, text, paths)
            if problem:
                return SendResult(
                    False,
                    f"Сообщение не получилось набрать: {problem}. Снимок в чате.",
                    _screenshot(page, "kwork-chat"),
                )
            if not submit:
                return SendResult(  # ничего ещё не отправлено — только набрано
                    False,
                    "Сообщение набрано в чате, снимок в чате. Нажми «✅ Подтвердить» — отправлю.",
                    _screenshot(page, "kwork-chat-ready"),
                    needs_confirm=True,
                )
            sent, problem, silent = _press_send(page)
            if sent:
                sessions.remember(context, page, "kwork", chat_id, source)
                return SendResult(True, "✅ Сообщение отправлено заказчику на Kwork")
            if silent:
                return SendResult(
                    False,
                    "Нажал отправку, но Kwork не ответил, и я ничего не отметил как отправленное. "
                    "Загляни в чат на Kwork — вдруг сообщение всё же ушло.",
                    _screenshot(page, "kwork-chat-after"),
                    unconfirmed=True,
                )
            return SendResult(
                False,
                "Kwork не принял сообщение"
                + (f": {problem}" if problem else " — чем именно, не написал")
                + ". Снимок в чате.",
                _screenshot(page, "kwork-chat-after"),
            )
        except Exception as exc:  # noqa: BLE001 — наверх текстом и снимком
            return SendResult(
                False,
                f"Ошибка во время отправки сообщения: {_why(exc)}",
                _screenshot(page, "kwork-chat-error"),
            )
        finally:
            stack.close()


async def read_cabinet(sessions: Sessions, chat_id: int, deep: bool = False) -> Cabinet:
    return await asyncio.to_thread(_read_cabinet, sessions, chat_id, deep)


async def read_chat(sessions: Sessions, chat_id: int, login: str) -> ChatRead:
    return await asyncio.to_thread(_read_chat, sessions, chat_id, login)


def _read_connects(sessions: Sessions, chat_id: int) -> Connects | str:
    """Счётчик коннектов аккаунта этого человека: сколько предложений ещё можно отправить и когда
    биржа пополнит норму. Не прочитался — текст причины."""
    from playwright.sync_api import sync_playwright

    with sync_playwright() as playwright, ExitStack() as stack:
        opened = _open_cabinet(stack, playwright, sessions, chat_id, CONNECTS_URL)
        if isinstance(opened, str):
            return opened
        source, context, page = opened
        try:
            info = _connects_on_page(page)
        except Exception as exc:  # noqa: BLE001
            return f"Счётчик коннектов Kwork не прочитался: {_why(exc)}"
        if info is None:
            return "на странице биржи Kwork нет счётчика коннектов"
        sessions.remember(context, page, "kwork", chat_id, source)
        return info


async def read_connects(sessions: Sessions, chat_id: int) -> Connects | str:
    """Коннекты аккаунта на Kwork — месячный запас откликов; текст — почему не прочитались."""
    return await asyncio.to_thread(_read_connects, sessions, chat_id)


async def fetch_files(
    sessions: Sessions | None,
    chat_id: int | None,
    files: list[dict],
    limit: int = FILE_MAX_BYTES,
    budget: int | None = None,
) -> list[tuple[str, bytes]]:
    return await asyncio.to_thread(_fetch_files, sessions, chat_id, files, limit, budget)


async def prepare_chat_message(
    sessions: Sessions, chat_id: int, login: str, text: str, paths: list[str] | None = None
) -> SendResult:
    return await asyncio.to_thread(_run_chat_message, sessions, chat_id, login, text, paths or [], False)


async def send_chat_message(
    sessions: Sessions, chat_id: int, login: str, text: str, paths: list[str] | None = None
) -> SendResult:
    return await asyncio.to_thread(_run_chat_message, sessions, chat_id, login, text, paths or [], True)


__all__ = [
    "Cabinet",
    "CabinetFile",
    "CHAT_FILE_MAX",
    "ChatMessage",
    "ChatRead",
    "Connects",
    "Conversation",
    "DELIVER_FILE_MAX",
    "MODERATION",
    "ORDERED",
    "ORDER_PAGE_URL",
    "ORDER_TABS",
    "MyOrder",
    "OfferState",
    "REJECTED",
    "SENT",
    "STATE_TITLES",
    "STOPPED",
    "VIEWED",
    "fetch_files",
    "offer_state",
    "parse_conversation",
    "parse_messages",
    "parse_my_order",
    "parse_offer",
    "prepare_chat_message",
    "read_cabinet",
    "read_chat",
    "read_closed_orders",
    "read_connects",
    "read_my_orders",
    "send_chat_message",
]
