"""Сессии бирж, зашифрованное состояние, раздача установщика, карточки владельца, самообновление."""

from __future__ import annotations

import io
import os
import re
import shutil
import subprocess
import types
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from flbot import login, statestore, updates
from flbot.config import ROOT, Env, load_config
from flbot.core.filters import FilterEngine
from flbot.core.persona import save_persona
from flbot.core.pipeline import Pipeline
from flbot.db import Database
from flbot.engine.chain import Chain
from flbot.platforms import session_store, vault
from flbot.platforms.browser import ON_WINDOWS, SESSION_MISSING, SessionError, Sessions
from flbot.platforms.registry import PlatformStatus
from flbot.telegram import bot as bot_module
from flbot.telegram import keyboards
from flbot.telegram.bot import BotApp, setup_repo_url
from tests.test_bot_parts import GOOD_PARTS, GOOD_REPLY, PERSONA, StubEngine, _order

TOKEN = "123456789:ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijk"  # вид настоящего токена: aiogram проверяет формат
SETTINGS_PATH = ROOT / "config" / "settings.yaml"


class FakeSender:
    """Бот без сети: запоминает, что должно было уйти в Telegram."""

    def __init__(self) -> None:
        self.sent: list[str] = []
        self.documents: list = []
        self.photos: list = []

    async def send_message(self, chat_id: int, text: str, reply_markup=None) -> None:
        self.sent.append(text)

    async def send_document(self, chat_id: int, document, caption: str | None = None) -> None:
        self.documents.append((document, caption))

    async def send_photo(self, chat_id: int, photo) -> None:
        self.photos.append(photo)


class FakeMessage:
    """Сообщение с документом от пользователя."""

    def __init__(self, chat_id: int, blob: bytes, name: str = "kwork-7.flbot", size: int = 100) -> None:
        self.from_user = types.SimpleNamespace(id=chat_id)
        self.document = types.SimpleNamespace(file_name=name, file_id="file-1", file_size=size)
        self.bot = types.SimpleNamespace(get_file=self._get_file, download_file=self._download)
        self._blob = blob
        self.answers: list[str] = []

    async def _get_file(self, file_id: str):
        return types.SimpleNamespace(file_path="sessions/file")

    async def _download(self, path: str):
        return io.BytesIO(self._blob)

    async def answer(self, text: str, **kwargs) -> None:
        self.answers.append(text)


class FakeCallback:
    def __init__(self, chat_id: int, data: str) -> None:
        self.from_user = types.SimpleNamespace(id=chat_id)
        self.data = data
        self.message = None
        self.answers: list = []

    async def answer(self, text: str | None = None, show_alert: bool = False) -> None:
        self.answers.append(text)


def make_app(db: Database, chain=None, token: str = TOKEN) -> BotApp:
    config = load_config(SETTINGS_PATH)
    pipeline = Pipeline(db, FilterEngine(config.filters), chain or object())
    app = BotApp(Env(telegram_bot_token=token), config, db, pipeline)
    app.bot = FakeSender()
    return app


def callbacks(markup) -> list[str]:
    return [button.callback_data for row in markup.inline_keyboard for button in row]


def drafted_item():
    from flbot.core.filters import Verdict
    from flbot.core.pipeline import Processed
    from flbot.engine.proposal import Assessment

    return Processed(_order(), Verdict(True), Assessment(can_execute=True, proposal="Готовый отклик"))


def git(folder, *args: str) -> None:
    subprocess.run(
        ["git", "-C", str(folder), "-c", "user.name=t", "-c", "user.email=t@t", *args],
        check=True,
        capture_output=True,
    )


def out(folder, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(folder), *args], check=True, capture_output=True, text=True
    ).stdout.strip()


def use_test_key(monkeypatch) -> None:
    """Файлы сессий шифруются открытым ключом, закрытая половина которого выводится из TOKEN."""
    monkeypatch.setattr(session_store, "PUBLIC_KEY", vault.session_keys(TOKEN)[1])


# --- шифрование ---


def test_x25519_matches_rfc_7748_vectors():
    alice = bytes.fromhex("77076d0a7318a57d3c16c17251b26645df4c2f87ebc0992ab177fba51db92c2a")
    bob = bytes.fromhex("5dab087e624a8a4b79e17f8b83800ee66f3bb1292618b6fd1c2f8b27ff88e0eb")
    alice_public, bob_public = vault.x25519(alice, vault.BASE_POINT), vault.x25519(bob, vault.BASE_POINT)
    assert alice_public.hex() == "8520f0098930a754748b7ddcb43ef75a0dbf3a0d26381af4eba4a98eaa9b4e6a"
    assert bob_public.hex() == "de9edb7d7b7dc1b4d35b61c2ece435373f8343c85b78674dadfc7e146f882b4f"
    shared = bytes.fromhex("4a5d9d5ba4ce2de1728e3bf480350f25e07e21c947d19e3376f09b3c1e161742")
    assert vault.x25519(alice, bob_public) == vault.x25519(bob, alice_public) == shared
    # два прогона скаляра из п. 5.2
    assert vault.x25519(
        bytes.fromhex("a546e36bf0527c9d3b16154b82465edd62144c0ac1fc5a18506a2244ba449ac4"),
        bytes.fromhex("e6db6867583030db3594c1a424b15f7c726624ec26b3353b10a903a6d0ab1c4c"),
    ).hex() == "c3da55379de9c6908e94ea4df28d084f32eccf03491c71f754b4075577a28552"
    assert vault.x25519(
        bytes.fromhex("4b66e9d4d1b4673c5ad22691957d6af5c11b6421e0ea01d42ca4169e7918ba0d"),
        bytes.fromhex("e5210f12786811d3f4b7959d0538ae2c31dbe7106fc03c3efc4cd549c715a493"),
    ).hex() == "95cbde9476e8907d7aade45cb4b873f88b595a68799fa152e6f8f7647aac7957"


def test_symmetric_seal_roundtrip_and_rejects_foreign_or_broken_files():
    data = "состояние бота".encode() * 500
    blob = vault.seal(data, TOKEN)
    assert blob.startswith(b"FLB1") and vault.unseal(blob, TOKEN) == data
    assert vault.seal(data, TOKEN) != blob  # новый nonce: одинаковые данные дают разные файлы
    assert vault.unseal(blob, "другой-токен") is None
    assert vault.unseal(blob[:-1] + bytes([blob[-1] ^ 1]), TOKEN) is None
    assert vault.unseal(blob[:-1], TOKEN) is None and vault.unseal(b"", TOKEN) is None
    assert vault.unseal(vault.seal(b"", TOKEN), TOKEN) == b""
    assert vault.unseal(blob, "") is None


def test_asymmetric_seal_anyone_can_write_only_bot_reads():
    """Пользователь шифрует открытым ключом из кода — токен бота ему не нужен."""
    private, public = vault.session_keys(TOKEN)
    blob = vault.seal_for("сессия".encode(), public)
    assert blob.startswith(b"FLB2") and vault.seal_for("сессия".encode(), public) != blob
    assert vault.unseal_with(blob, private) == "сессия".encode()
    assert vault.unseal_with(blob, bytes(32)) is None  # чужой закрытый ключ не читает
    assert vault.unseal_with(blob[:-1] + b"\x00", private) is None
    again = vault.seal_for("сессия".encode(), public)
    assert vault.unseal_with(again, private) == "сессия".encode()
    with_null = vault.seal_for(b"", public)
    assert vault.unseal_with(with_null, private) == b""
    # симметричный файл не принимается за асимметричный и наоборот
    assert vault.unseal_with(vault.seal(b"x", TOKEN), private) is None
    assert vault.unseal(blob, TOKEN) is None
    try:
        vault.x25519(b"short", vault.BASE_POINT)
    except ValueError:
        pass
    else:
        raise AssertionError("ожидался ValueError")


# --- файл сессии ---


def test_session_file_is_encrypted_and_read_only_by_bot(tmp_path, monkeypatch):
    use_test_key(monkeypatch)
    monkeypatch.setattr(session_store, "SESSION_DIR", tmp_path / "sessions")
    state = {
        "cookies": [{"name": "session", "value": "secret-cookie-value", "domain": ".kwork.ru", "path": "/"}],
        "origins": [{"origin": "https://kwork.ru", "localStorage": []}],
    }
    path = session_store.save("kwork", 7, state, "Mozilla/Edg")  # токен не нужен: шифрует пользователь
    raw = path.read_bytes()
    assert raw.startswith(b"FLB2") and b"secret-cookie-value" not in raw and b"kwork" not in raw
    session = session_store.read("kwork", 7, TOKEN)
    assert session["state"] == state and session["user_agent"] == "Mozilla/Edg" and session["chat_id"] == 7
    assert session_store.read("kwork", 8, TOKEN) is None  # чужого файла нет
    assert session_store.read("kwork", 7, "") is None  # без токена файлы не открываются
    assert session_store.read("kwork", 7, "123456789:ZOjHqA0CvWnQwP2mLrXyKJuTtIbGfEeDd") is None  # чужой бот
    assert not list(path.parent.glob("*.tmp"))  # временный файл заменяет цельный, не остаётся


def test_session_parser_rejects_incomplete_payloads(tmp_path, monkeypatch):
    use_test_key(monkeypatch)
    monkeypatch.setattr(session_store, "SESSION_DIR", tmp_path / "sessions")
    good = {"cookies": [], "origins": []}
    assert session_store.parse(session_store.encode(session_store.build("kwork", 7, good, "")), TOKEN)
    for broken in (
        {"v": 1, "platform": "kwork", "chat_id": 7, "state": good},
        {"v": 2, "platform": "kwork", "chat_id": True, "state": good},
        {"v": 2, "platform": "kwork", "chat_id": 0, "state": good},
        {"v": 2, "platform": "kwork", "chat_id": 7, "state": {"cookies": []}},
        {"v": 2, "platform": "kwork", "chat_id": 7, "state": {"cookies": [{"name": 1}], "origins": []}},
    ):
        assert session_store.parse(session_store.encode(broken), TOKEN) is None, broken
    assert session_store.parse(b"FLB2" + b"\x00" * 200, TOKEN) is None
    assert session_store.parse(b"x" * 1024, TOKEN) is None
    assert session_store.parse(b"", TOKEN) is None


def test_latest_session_feeds_shared_reading(tmp_path, monkeypatch):
    use_test_key(monkeypatch)
    monkeypatch.setattr(session_store, "SESSION_DIR", tmp_path / "sessions")
    assert session_store.latest("workzilla", TOKEN) is None
    session_store.save("workzilla", 5, {"cookies": [], "origins": []}, "")
    session_store.save("flru", 5, {"cookies": [], "origins": []}, "")
    import time

    time.sleep(0.05)  # файлы различаются по времени изменения
    fresh = session_store.build("workzilla", 9, {"cookies": [], "origins": []}, "newest")
    session_store.write_raw(session_store.encode(fresh), "workzilla", 9)
    assert session_store.latest("workzilla", TOKEN)["user_agent"] == "newest"
    session_store.remove("workzilla", 9)
    assert session_store.latest("workzilla", TOKEN)["chat_id"] == 5


def test_shared_feed_is_read_with_the_owners_session_only(tmp_path, monkeypatch):
    """Лента Workzilla общая — читать её можно только входом владельца: вход пользователя бот
    открывает лишь для его собственных дел (отклик, чаты, кабинет), а не для всех подряд."""
    from contextlib import contextmanager

    import pytest

    from flbot.platforms import workzilla
    from flbot.platforms.base import PlatformError
    from flbot.platforms.http_utils import HttpClient
    from flbot.platforms.registry import Registry

    use_test_key(monkeypatch)
    monkeypatch.setattr(session_store, "SESSION_DIR", tmp_path / "sessions")
    session_store.save("workzilla", 5, {"cookies": [], "origins": []}, "user")
    session_store.save("workzilla", 1, {"cookies": [], "origins": []}, "owner")
    seen: list[str] = []

    @contextmanager
    def window(playwright, session):
        seen.append(session["user_agent"])
        yield object()

    monkeypatch.setattr(workzilla, "session_window", window)
    monkeypatch.setattr(workzilla, "ON_WINDOWS", False)
    registry = Registry(HttpClient(), workzilla_profile=tmp_path / "profile", workzilla_token=TOKEN)
    adapter = registry.statuses["workzilla"].adapter
    with pytest.raises(PlatformError):  # владелец ещё не известен — ничьим входом не читаем
        with adapter._context(None):
            pass
    registry.set_owner(1)
    with adapter._context(None):
        pass
    assert seen == ["owner"]  # вход пользователя свежее, но лента для всех — не его дело


# --- состояние: зашифрованный архив на ветке ---


def make_repo(tmp_path):
    origin = tmp_path / "origin.git"
    subprocess.run(["git", "init", "--bare", str(origin)], check=True, capture_output=True)
    root = tmp_path / "bot"
    subprocess.run(["git", "clone", "-q", str(origin), str(root)], check=True, capture_output=True)
    git(root, "checkout", "-q", "-b", "main")
    (root / "flbot.py").write_text("print('код')", encoding="utf-8")
    git(root, "add", "flbot.py")
    git(root, "commit", "-q", "-m", "code")
    git(root, "push", "-q", "origin", "HEAD:main")
    return origin, root


def seed_state(root) -> None:
    (root / "data" / "sessions").mkdir(parents=True)
    (root / "data" / "flbot.db").write_bytes(b"SQLite format 3\x00" + bytes(64))
    (root / "data" / "flbot.db-wal").write_bytes(b"wal")
    (root / "data" / "flbot.db-shm").write_bytes(b"shm")  # индекс WAL база построит заново
    (root / "data" / "sessions" / "kwork-7.flbot").write_bytes(b"FLB2session")
    (root / "data" / "sessions" / "kwork-7.flbot.tmp").write_bytes(b"leftover")
    jobs = root / "workspace" / "jobs" / "kwork-1"
    (jobs / "src" / "__pycache__").mkdir(parents=True)
    (jobs / "src" / "bot.py").write_text("print(1)", encoding="utf-8")
    (jobs / "src" / "__pycache__" / "bot.cpython-312.pyc").write_bytes(b"cache")
    (jobs / "node_modules" / "left-pad").mkdir(parents=True)
    (jobs / "node_modules" / "left-pad" / "index.js").write_text("// junk", encoding="utf-8")


def test_state_roundtrips_through_encrypted_branch(tmp_path):
    origin, root = make_repo(tmp_path)
    assert statestore.restore(root, TOKEN) == 0  # ветки ещё нет — честное пустое состояние
    seed_state(root)

    assert statestore.store(root, TOKEN) == 0
    listing = out(origin, "ls-tree", "--name-only", "state")
    assert listing == "state.bin"
    blob = subprocess.run(
        ["git", "-C", str(origin), "show", "state:state.bin"], capture_output=True, check=True
    ).stdout
    assert blob.startswith(b"FLB1") and b"SQLite" not in blob and b"FLB2session" not in blob
    assert vault.unseal(blob, TOKEN) is not None and vault.unseal(blob, "не тот токен") is None
    assert out(origin, "rev-list", "--count", "state") == "1"

    import shutil

    for path in (root / "data", root / "workspace"):
        shutil.rmtree(path)
    assert statestore.restore(root, TOKEN) == 0
    assert (root / "data" / "flbot.db").read_bytes().startswith(b"SQLite format 3")
    assert (root / "data" / "flbot.db-wal").exists()
    assert (root / "data" / "sessions" / "kwork-7.flbot").exists()
    assert (root / "workspace" / "jobs" / "kwork-1" / "src" / "bot.py").exists()
    assert not (root / "data" / "flbot.db-shm").exists()
    assert not (root / "data" / "sessions" / "kwork-7.flbot.tmp").exists()
    assert not (root / "workspace" / "jobs" / "kwork-1" / "src" / "__pycache__").exists()
    assert not (root / "workspace" / "jobs" / "kwork-1" / "node_modules").exists()
    assert (root / "flbot.py").exists()  # код на месте

    (root / "data" / "flbot.db").write_bytes(b"new")
    assert statestore.store(root, TOKEN) == 0
    assert out(origin, "rev-list", "--count", "state") == "1"  # история не растёт
    assert out(root, "ls-files") == "flbot.py"  # рабочая ветка кода не задета


def test_state_restore_refuses_what_it_cannot_read(tmp_path, monkeypatch):
    origin, root = make_repo(tmp_path)
    seed_state(root)
    assert statestore.store(root, TOKEN) == 0
    try:
        statestore.restore(root, "другой-токен")
    except statestore.StateError as exc:
        assert "не расшифровывается" in str(exc)
    else:
        raise AssertionError("ожидалась StateError")
    sha = out(origin, "rev-parse", "state")
    tampered = subprocess.run(
        ["git", "-C", str(origin), "show", "state:state.bin"], capture_output=True, check=True
    ).stdout
    tampered = tampered[:-1] + bytes([tampered[-1] ^ 1])
    blob = subprocess.run(
        ["git", "-C", str(origin), "hash-object", "-w", "--stdin"],
        input=tampered,
        capture_output=True,
        check=True,
    ).stdout.decode().strip()
    tree = subprocess.run(
        ["git", "-C", str(origin), "mktree"],
        input=f"100644 blob {blob}\tstate.bin\n".encode(),
        capture_output=True,
        check=True,
    ).stdout.decode().strip()
    commit = out(origin, "-c", "user.name=x", "-c", "user.email=x@x", "commit-tree", tree, "-m", "bad")
    git(origin, "update-ref", "refs/heads/state", commit)
    try:
        statestore.restore(root, TOKEN)
    except statestore.StateError:
        pass
    else:
        raise AssertionError("битый файл не должен читаться")
    assert sha  # ветка на месте


def test_state_unpack_ignores_paths_outside_state(tmp_path):
    buffer = io.BytesIO()
    import tarfile

    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        for name, content in (
            ("data/flbot.db", b"ok"),
            ("../escape.txt", b"x"),
            ("/etc/passwd", b"x"),
            ("flbot/evil.py", b"x"),
            ("data\\back.txt", b"x"),
        ):
            info = tarfile.TarInfo(name)
            info.size = len(content)
            archive.addfile(info, io.BytesIO(content))
        link = tarfile.TarInfo("data/link")
        link.type = tarfile.SYMTYPE
        link.linkname = "C:/Windows"
        archive.addfile(link)
    root = tmp_path / "unpack-here"
    root.mkdir()
    assert statestore.unpack(buffer.getvalue(), root) == 1
    assert (root / "data" / "flbot.db").read_bytes() == b"ok"
    assert not (tmp_path / "escape.txt").exists()
    assert not (root / "flbot").exists() and not (root / "data" / "link").exists()


def test_statestore_cli_needs_token(monkeypatch):
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    assert statestore.main(["statestore", "restore"]) == 1
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", TOKEN)
    assert statestore.main(["statestore", "nonsense"]) == 2


# --- бот: карточки, отправка, приём файла, раздача установщика ---


async def test_owner_and_users_get_cards_and_send_button_follows_own_login(tmp_path):
    db = await Database.open(tmp_path / "bot.db")
    try:
        app = make_app(db)
        app.owner_id = 1
        item = drafted_item()
        # раньше здесь падала ошибка: владелец не видел ни одной карточки с откликом
        data = callbacks(await app.card_buttons(item, 1))
        assert "text:kwork:1" in data and "send:kwork:1" not in data
        await db.kv_set("sessions:1", {"kwork": True})
        assert callbacks(await app.card_buttons(item, 1))[0] == "send:kwork:1"
        # пользователь отправляет со своего входа, а не с владельца
        assert "send:kwork:1" not in callbacks(await app.card_buttons(item, 2))
        await db.kv_set("sessions:2", {"kwork": True})
        assert callbacks(await app.card_buttons(item, 2))[0] == "send:kwork:1"
        # отклик с одного аккаунта не закрывает заказ другому аккаунту
        await db.kv_set("replied:2", [["kwork", "1"]])
        assert callbacks(await app.card_buttons(item, 2))[0] == "noop"
        assert callbacks(await app.card_buttons(item, 1))[0] == "send:kwork:1"
        assert not await app.can_send("flru", 2)  # отправка для биржи не подключена
    finally:
        await db.close()


async def test_send_uses_only_the_draft_written_for_this_user(tmp_path):
    db = await Database.open(tmp_path / "bot.db")
    try:
        engine = StubEngine(GOOD_PARTS)
        chain = Chain(Env(llm_api_key=""), timeout_sec=5)
        chain.engines = [engine]
        app = make_app(db, chain)
        app.owner_id = 1
        await db.add_orders([_order()])
        await db.save_proposal("kwork", "1", "Старый текст без владельца", persona_key="")
        await save_persona(db, 2, PERSONA)

        stored, problem = await app.draft_for_send(_order(), 1)
        assert problem is None and stored["text"] == "Старый текст без владельца" and engine.calls == 0

        stored, problem = await app.draft_for_send(_order(), 2)
        assert problem is None and engine.calls == 1
        assert stored["persona_key"] == "2" and stored["text"] == GOOD_REPLY
    finally:
        await db.close()


async def test_draft_written_with_another_offer_price_is_repriced_before_it_goes(tmp_path):
    """Черновик писался, когда цена для отклика считалась иначе. Перед отправкой сумма в письме —
    та, что уйдёт в форму: заказчик не должен увидеть две разные. Цена зависит от уровня, который
    человек выбрал кнопкой (25 декабря 2026 по умолчанию середина бюджета, а не минимум)."""
    db = await Database.open(tmp_path / "bot.db")
    try:
        app = make_app(db)
        app.owner_id = 1
        order = _order(budget_min=3000, budget_max=9000, currency="RUB")
        await db.add_orders([order])
        old = "Сделаю тестирование сервиса за пять дней. Цена — 3 800 ₽.\n\nКакой тип сервера?"
        await db.save_proposal("kwork", "1", old, persona_key="")
        stored, problem = await app.draft_for_send(order, 1)
        assert problem is None and stored["text"] == old.replace("3 800", "6 000")  # середина
        assert (await db.get_proposal("kwork", "1", ""))["text"] == stored["text"]  # и в базе тоже
        # человек переключил уровень — готовый черновик переклеится на новую цену
        app.config.auto.price_level = "top"
        stored, _ = await app.draft_for_send(order, 1)
        assert stored["text"] == old.replace("3 800", "9 000")
        fresh = old.replace("3 800", "9 000")
        await db.save_proposal("kwork", "1", fresh, persona_key="")
        stored, problem = await app.draft_for_send(order, 1)
        assert stored["text"] == fresh  # письмо со своей ценой не трогают
    finally:
        await db.close()


async def test_session_file_from_chat_is_installed_and_checked(tmp_path, monkeypatch):
    use_test_key(monkeypatch)
    monkeypatch.setattr(session_store, "SESSION_DIR", tmp_path / "sessions")
    monkeypatch.setattr(bot_module, "ROOT", tmp_path)  # файлы заказов — во временную папку
    db = await Database.open(tmp_path / "bot.db")
    try:
        app = make_app(db)
        checked: list[tuple[int, list[str]]] = []

        async def fake_panel(user_id: int, targets: list[str], message) -> None:
            checked.append((user_id, targets))

        monkeypatch.setattr(app, "send_sessions_panel", fake_panel)
        session = session_store.build("kwork", 7, {"cookies": [], "origins": []}, "UA/1.0")
        blob = session_store.encode(session)

        await app.on_document(FakeMessage(7, blob))
        assert checked == [(7, ["kwork"])]
        assert session_store.read("kwork", 7, TOKEN)["user_agent"] == "UA/1.0"

        # файл другого пользователя, битый и посторонний не ставятся
        checked.clear()
        await app.on_document(FakeMessage(8, blob))
        assert not checked and app.bot.sent[-1].startswith("❌ Файл сделан для Telegram ID 7")
        await app.on_document(FakeMessage(7, blob[:-3] + b"AAA"))
        assert not checked and "не читается" in app.bot.sent[-1]
        # посторонний файл — не сессия: он ждёт, пока выберут заказ
        stranger = FakeMessage(7, b"hello", name="photo.jpg")

        async def fetched(file_id: str) -> bytes:
            return b"hello"

        monkeypatch.setattr(app, "fetch_file", fetched)
        await app.on_document(stranger)
        assert not checked and "убрал в ожидание" in stranger.answers[0]
        assert session_store.read("kwork", 8, TOKEN) is None
        await app.on_document(FakeMessage(7, blob, size=session_store.MAX_BYTES + 1))
        assert not checked and "не получилось скачать" in app.bot.sent[-1].lower()
    finally:
        await db.close()


async def test_exchange_panel_explains_how_to_hand_over_the_session(tmp_path, monkeypatch):
    db = await Database.open(tmp_path / "bot.db")
    try:
        app = make_app(db)
        text = await app.sessions_text(12345)
        assert "🔓 Войти" in text and "Установить —" not in text  # на компьютере — окно
        monkeypatch.setattr("flbot.telegram.bot.ON_WINDOWS", False)
        text = await app.sessions_text(12345)  # на сервере — установщик под каждую систему
        assert "Установить — Windows" in text and "Установить — Mac" in text and ".flbot" in text
        assert "<code>12345</code>" in text
        assert "Kwork" in text and "FL.ru" in text and "Workzilla" in text
        # человек знает, на что идёт: правила Kwork запрещают автоматизацию — это сказано прямо
        assert "Правила Kwork запрещают программы-автоматизаторы" in text and "заблокировать аккаунт" in text
    finally:
        await db.close()


async def test_bot_hands_out_the_setup_file(tmp_path, monkeypatch):
    from flbot.platforms.browser import PLATFORMS

    db = await Database.open(tmp_path / "bot.db")
    try:
        app = make_app(db)
        data = callbacks(keyboards.sessions_keyboard(PLATFORMS, set()))
        assert "ses:setup" in data and "ses:macsetup" in data
        assert data[-3] == "ses:check:all" and data[-1] == "nb:start"

        def no_window(platform: str, chat_id: int) -> str:
            raise SessionError("🖥 Вход — с твоего компьютера: на сервере окно не открыть")

        monkeypatch.setattr(app.sessions, "open_login", no_window)
        monkeypatch.setattr("flbot.telegram.bot.ON_WINDOWS", False)
        # «🔓 Войти» на сервере: сначала выбор — с телефона или с компьютера; файла ещё нет
        callback = FakeCallback(5, "ses:login:kwork")
        await app.cb_session(callback)
        assert "откуда?" in app.bot.sent[-1] and not app.bot.documents
        assert callbacks(keyboards.login_ways_keyboard("kwork")) == [
            "ses:phone:kwork",
            "ses:pc:kwork",
            "ses:mac:kwork",
        ]
        # «🪟 С компьютера — Windows»: инструкция и следом файл установки
        callback = FakeCallback(5, "ses:pc:kwork")
        await app.cb_session(callback)
        assert len(app.bot.documents) == 1 and "Установщик" in app.bot.documents[0][1]
        assert "Вход — с твоего компьютера" in app.bot.sent[-1]
        assert app.bot.documents[0][0].filename == "SETUP-PC.bat"
        assert "Windows" in app.bot.documents[0][1]
        # «🍎 С компьютера — Mac»: своя инструкция (через Терминал) и свой файл
        callback = FakeCallback(5, "ses:mac:kwork")
        await app.cb_session(callback)
        assert len(app.bot.documents) == 2 and callback.answers == [None]
        assert "Вход — с твоего Mac" in app.bot.sent[-1] and "двойным кликом" not in app.bot.sent[-1]
        document, caption = app.bot.documents[1]
        assert document.filename == "SETUP-MAC.command" and "macOS" in caption
        assert "<code>" in caption and "&amp;&amp;" in caption and "SETUP-MAC.command" in caption
        assert len(caption) <= 1024  # предел Telegram на подпись к файлу
        # отдельные кнопки в панели: «💻 Установить — Windows» и «💻 Установить — Mac»
        callback = FakeCallback(5, "ses:setup")
        await app.cb_session(callback)
        assert len(app.bot.documents) == 3 and callback.answers == [None]
        callback = FakeCallback(5, "ses:macsetup")
        await app.cb_session(callback)
        assert len(app.bot.documents) == 4 and app.bot.documents[3][0].filename == "SETUP-MAC.command"
    finally:
        await db.close()


def test_setup_files_are_ready_to_hand_out(monkeypatch):
    bat = (ROOT / "SETUP-PC.bat").read_bytes()
    assert all(byte < 128 for byte in bat)  # cmd читает кириллицу в чужой кодировке — только ASCII
    assert b"\n" not in bat.replace(b"\r\n", b"")  # переносы CRLF: на LF метки goto работают нестабильно
    assert bat.count(b"jheujfgbe/flbot-bot") == 2
    ps1 = (ROOT / "SETUP-PC.ps1").read_bytes()
    assert ps1.startswith(b"\xef\xbb\xbf")  # BOM: иначе PowerShell читает русский текст неверно
    assert "Скачиваю проект".encode() in ps1 and b"\n" not in ps1.replace(b"\r\n", b"")
    # Скачанная раньше копия обновляется при каждом запуске установщика — иначе правки бота
    # не доезжают до компьютера, где вход уже делали; сам проект (с .git) он не трогает.
    assert b'(Join-Path $Target ".git")' in ps1 and "обновляется при каждом запуске".encode() in ps1
    assert b'[string]$Repo = "jheujfgbe/flbot-bot"' in ps1  # и у старой копии есть откуда качать
    monkeypatch.delenv("GITHUB_REPOSITORY", raising=False)
    assert setup_repo_url() == "https://github.com/jheujfgbe/flbot-bot"
    monkeypatch.setenv("GITHUB_REPOSITORY", "someone/other")
    assert setup_repo_url() == "https://github.com/someone/other"


def test_mac_setup_file_is_ready_for_terminal():
    """Установщик для Mac Терминал читает как есть: начало файла «#!/bin/sh» без BOM и на LF
    (с CRLF он не находит интерпретатор), текст — в UTF-8, а написан он для /bin/sh, каким бы
    тот ни был (в macOS это bash 3.2) — без массивов и прочих новшеств bash 4."""
    mac = (ROOT / "SETUP-MAC.command").read_bytes()
    assert mac.startswith(b"#!/bin/sh\n") and b"\r" not in mac
    text = mac.decode("utf-8")
    assert text.count("jheujfgbe/flbot-bot") == 1  # архив проекта — из репозитория бота
    assert "-m flbot.login" in text and text.count("playwright install chromium") == 2
    # Скачанной копии хватает браузера без «безголовой» копии (минус 130 МБ), а в папке самого
    # проекта ставится целиком — оттуда может работать и сам бот; и всегда есть запасной запуск.
    assert 'BROWSER="--no-shell"' in text and "playwright install chromium $BROWSER ||" in text
    assert "playwright install chromium || fail" in text and '[ -d "$HERE/.git" ]' in text
    assert "обновляется при каждом запуске" in text and '[ -d "$HERE/.git" ]' in text
    assert not re.search(r"declare -A|mapfile|readarray|\|&|&>>|\$\x27", text)
    shell = shutil.which("sh") or shutil.which("bash")
    if shell:  # где оболочки нет (Windows без Git), остаётся проверка содержимого
        checked = subprocess.run([shell, "-n", str(ROOT / "SETUP-MAC.command")], capture_output=True)
        assert checked.returncode == 0, checked.stderr


def test_mac_terminal_line_finds_the_saved_installer(tmp_path):
    """Строка, которую бот даёт для Терминала Mac: сама находит сохранённый файл (и в папке
    Telegram внутри «Загрузок»), запускает его через bash без права исполнения, а файла нет —
    говорит об этом словами, а не «No such file»."""
    from flbot.platforms.browser import MAC_COMMAND

    shell = shutil.which("bash") or shutil.which("sh")
    if not shell:
        pytest.skip("оболочки sh здесь нет — строку для Терминала не проверить")
    downloads = tmp_path / "Downloads"
    (downloads / "Telegram Desktop").mkdir(parents=True)
    script = downloads / "Telegram Desktop" / "SETUP-MAC.command"
    script.write_text('#!/bin/sh\necho "запущен: $0"\n', encoding="utf-8")
    env = {**os.environ, "HOME": str(tmp_path), "USERPROFILE": str(tmp_path)}

    def run() -> subprocess.CompletedProcess:
        return subprocess.run(
            [shell, "-c", MAC_COMMAND], capture_output=True, text=True, encoding="utf-8", env=env
        )

    found = run()
    assert found.returncode == 0 and "запущен" in found.stdout, found.stderr
    assert "Не нашёл файл" not in found.stdout and "Telegram Desktop" in found.stdout
    script.unlink()
    missing = run()
    assert "Не нашёл файл" in missing.stdout and "запущен" not in missing.stdout


async def test_new_platform_error_reaches_owner_with_screenshot(tmp_path, monkeypatch):
    """Биржа не разобралась — владелец видит ошибку и снимок страницы, без повторов."""
    db = await Database.open(tmp_path / "bot.db")
    try:
        app = make_app(db)
        app.owner_id = 1
        shots = tmp_path / "shots"
        shots.mkdir()
        (shots / "workzilla-unparsed-1.png").write_bytes(b"\x89PNG")
        monkeypatch.setattr("flbot.telegram.bot.SCREENSHOTS", shots)
        status = types.SimpleNamespace(
            error=None, refused=None, adapter=types.SimpleNamespace(title="Workzilla")
        )
        app.registry = types.SimpleNamespace(statuses={"workzilla": status})

        status.error = "лента загрузилась, но карточки не узнаны (снимок: workzilla-unparsed-1.png)"
        await app.report_platform_problems()
        assert len(app.bot.sent) == 1 and "<b>Workzilla</b>" in app.bot.sent[0]
        assert len(app.bot.photos) == 1
        await app.report_platform_problems()
        assert len(app.bot.sent) == 1  # та же ошибка — не спамим

        status.error = None
        await app.report_platform_problems()
        status.error = "страница не открылась (TimeoutError)"
        await app.report_platform_problems()
        assert len(app.bot.sent) == 2 and "TimeoutError" in app.bot.sent[1]
        assert len(app.bot.photos) == 1  # у этой ошибки снимка нет
    finally:
        await db.close()


async def test_short_exchange_refusal_does_not_alarm_owner(tmp_path):
    """Биржа отказала раз или два — владелец не получает сырой код: бот перечитывает сам. Третий
    отказ подряд — одно спокойное сообщение: сколько длится и когда следующая попытка, без
    адреса ленты и без имени исключения."""
    db = await Database.open(tmp_path / "bot.db")
    try:
        app = make_app(db)
        app.owner_id = 1
        status = PlatformStatus(
            types.SimpleNamespace(title="FL.ru"),
            error="FetchError HTTP 403 — https://example.test/rss?key=секрет",
            refused="403",
            failures=1,
        )
        app.registry = types.SimpleNamespace(statuses={"flru": status})

        await app.report_platform_problems()
        status.failures = 2
        await app.report_platform_problems()
        assert app.bot.sent == [] and app.bot.photos == []

        status.failures = 3
        now = datetime.now(UTC)
        status.failing_since = now - timedelta(minutes=15)
        status.retry_at = now + timedelta(minutes=20)
        await app.report_platform_problems()
        assert len(app.bot.sent) == 1 and app.bot.photos == []
        words = "<b>FL.ru</b>: биржа не отдаёт заказы (HTTP 403) уже 15 мин — попробую ещё раз через 20 мин"
        assert words in app.bot.sent[0]
        assert "FetchError" not in app.bot.sent[0] and "example.test" not in app.bot.sent[0]
        await app.report_platform_problems()
        assert len(app.bot.sent) == 1  # та же ошибка — не спамим

        status.error = None
        status.refused = None
        await app.report_platform_problems()
        status.error = "лента загрузилась, но карточки не узнаны"
        await app.report_platform_problems()
        assert len(app.bot.sent) == 2 and "карточки не узнаны" in app.bot.sent[1]
    finally:
        await db.close()


async def test_replied_orders_stay_visible_to_other_accounts(tmp_path):
    db = await Database.open(tmp_path / "bot.db")
    try:
        await db.add_orders([_order()])
        await db.save_decision("kwork", "1", passed=True)
        await db.mark_replied("kwork", "1")
        assert [row["external_id"] for row in await db.undelivered(2, 6)] == ["1"]
        await db.mark_delivered(2, [("kwork", "1")])
        assert [row["external_id"] for row in await db.current_orders(2)] == ["1"]
        assert await db.undelivered(2, 6) == []
    finally:
        await db.close()


# --- сессии и программа входа ---


def test_sending_prefers_the_source_that_passed_the_check():
    sessions = Sessions("")
    assert sessions.sources("kwork", 5) == (["profile", "state"] if ON_WINDOWS else ["state"])
    sessions.remember(None, None, "kwork", 5, "state")
    order = sessions.sources("kwork", 5)
    assert order[0] == "state" and set(order) == ({"state", "profile"} if ON_WINDOWS else {"state"})
    # файла сессии нет — честный отказ без запуска браузера
    try:
        sessions._check_state("kwork", 5)
    except SessionError as exc:
        assert str(exc) == SESSION_MISSING
    else:
        raise AssertionError("ожидалась SessionError")


def test_login_probe_reads_shared_cookies_without_a_tab():
    class FakeContext:
        def __init__(self, final_url: str, pages: int = 1) -> None:
            self.pages = [object()] * pages
            self.request = self
            self.url = final_url

        def get(self, url: str, timeout: int):
            return types.SimpleNamespace(url=self.url)

    assert login.probe(FakeContext("https://kwork.ru/settings"), "kwork") is True
    assert login.probe(FakeContext("https://kwork.ru/login?next=/settings"), "kwork") is False
    assert login.probe(FakeContext("https://work-zilla.com/"), "workzilla") is False
    assert login.probe(FakeContext("https://kwork.ru/captcha"), "kwork") is False  # непонятно — ждём дальше
    assert login.probe(FakeContext("https://kwork.ru/settings", pages=0), "kwork") is None
    # вход на FL.ru виден и тогда, когда биржа открыла страницу профиля владельца
    assert login.probe(FakeContext("https://www.fl.ru/users/vasya/portfolio/"), "flru") is True
    assert login.probe(FakeContext("https://client.work-zilla.com/settings/notifications"), "workzilla")


def test_login_tool_waits_till_the_exchange_confirms_the_login(monkeypatch):
    """Программа входа сама замечает вход — закрытая страница перестала уводить на форму
    входа, — и объясняет, почему не подтвердила, если этого не случилось."""

    class Window:
        def __init__(self, urls: list[str]) -> None:
            self.urls = iter(urls)
            self.pages = [object()]
            self.request = self

        def get(self, url: str, timeout: int):
            return types.SimpleNamespace(url=next(self.urls))

    now = [0.0]

    def sleep(seconds: float) -> None:
        now[0] += seconds

    monkeypatch.setattr(login, "clock", lambda: now[0])
    monkeypatch.setattr(login, "sleep", sleep)
    monkeypatch.setattr(login, "enter_pressed", lambda: False)

    form = "https://www.fl.ru/account/login/?return=%2F"
    profile = "https://www.fl.ru/users/vasya/portfolio/"
    outcome, last = login.wait_login(Window([form, form, profile]), "flru")
    assert (outcome, last) == (login.IN, profile)
    assert now[0] == 3 * login.STEP_SEC + 2  # вход заметен на третьей проверке

    window = Window([])  # окно закрыли
    window.pages = []
    assert login.wait_login(window, "flru") == (login.CLOSED, "")

    now[0] = 0.0
    outcome, last = login.wait_login(Window([form] * 50), "flru", minutes=1)
    assert (outcome, last) == (login.TIMEOUT, form) and now[0] == 60
    assert "биржа всё это время показывала" in login._timeout_text("flru", form)
    unknown = login._timeout_text("flru", "https://www.fl.ru/check/captcha/")
    assert "captcha" in unknown and "нажми Enter" in unknown

    monkeypatch.setattr(login, "enter_pressed", lambda: True)
    now[0] = 0.0
    assert login.wait_login(Window([form]), "flru") == (login.FORCED, form)  # человек подтвердил сам


def test_login_tool_asks_for_telegram_id_and_exchange(monkeypatch):
    answers = iter(["abc", "", "42"])
    monkeypatch.setattr("builtins.input", lambda prompt="": next(answers))
    assert login.ask_chat_id(7) == 7  # мусор отброшен, пустая строка = владелец
    assert login.ask_chat_id(None) == 42
    answers = iter(["99", "2"])
    assert login.ask_platforms() == ["flru"]
    answers = iter(["0"])
    assert login.ask_platforms() == list(login.PLATFORMS)


def test_login_tool_works_in_a_mac_terminal_too(monkeypatch):
    """Программа входа на Mac: Enter в Терминале замечается без ожидания (окно входа живёт в этом
    же потоке), файл показывает Finder, а на системе без окна (сервер) она сразу говорит, что
    вход делается с компьютера."""
    import sys

    monkeypatch.setattr(login, "ON_WINDOWS", False)
    monkeypatch.setattr(login, "ON_MAC", True)

    class Terminal(io.StringIO):
        def isatty(self) -> bool:
            return True

        def fileno(self) -> int:
            return 0

    monkeypatch.setattr(sys, "stdin", Terminal())
    ready: list = []
    typed: list = []

    def select(rlist, _wlist, _xlist, _timeout):
        return ([rlist[0]] if ready else []), [], []

    def read(_fd, _size):
        ready.clear()
        return typed.pop(0)

    # подменяем только то, что видит программа входа, — не сами модули системы
    monkeypatch.setattr(login, "select", types.SimpleNamespace(select=select))
    monkeypatch.setattr(login, "os", types.SimpleNamespace(read=read))
    assert login.enter_pressed() is False  # ничего не набрано
    typed.append(b"abc\n")
    assert login.enter_pressed() is False  # терминал ещё не отдал строку
    ready.append(1)
    assert login.enter_pressed() is True  # строка целиком — Enter в её конце
    ready.append(1)
    typed.append(b"\r")
    assert login.enter_pressed() is True  # Enter в Терминале приходит и так
    monkeypatch.setattr(sys, "stdin", io.StringIO())
    assert login.enter_pressed() is False  # ввод не с терминала — нажатий нет

    shown: list = []

    def run(argv, check=False):
        shown.append(argv)

    monkeypatch.setattr(login, "subprocess", types.SimpleNamespace(run=run))
    file = Path("data") / "sessions" / "kwork-1.flbot"
    login.show_in_folder([file])
    assert shown == [["open", "-R", str(file)]]  # Finder выделяет файл
    monkeypatch.setattr(login, "ON_MAC", False)
    login.show_in_folder([file])
    assert shown[-1] == ["explorer", f"/select,{file}"]

    monkeypatch.setattr(sys, "argv", ["login", "kwork"])
    with pytest.raises(SystemExit) as stopped:  # сервер: окна браузера здесь не открыть
        login.main()
    assert "Windows или macOS" in str(stopped.value)


def test_server_without_session_file_explains_how_to_get_one(monkeypatch):
    """Путь сервера: профиля нет, файла нет — инструкция без запуска браузера."""
    import flbot.platforms.browser as browser_module

    monkeypatch.setattr(browser_module, "ON_WINDOWS", False)
    sessions = Sessions(TOKEN)
    assert sessions.sources("kwork", 5) == ["state"]
    try:
        sessions._check_sync("kwork", 5)
    except SessionError as exc:
        assert str(exc) == SESSION_MISSING and "Windows или Mac" in str(exc)
    else:
        raise AssertionError("ожидалась SessionError")


def test_server_workflow_restarts_itself_by_its_real_name():
    """Однажды шаг перезапуска просил «flbot.yml» при файле bot.yml — бот простоял ночь,
    а запуск выглядел успешным. Теперь имя берётся у GitHub, неудача видна."""
    import yaml

    data = yaml.safe_load((ROOT / ".github" / "workflows" / "bot.yml").read_text(encoding="utf-8"))
    steps = data["jobs"]["run"]["steps"]
    by_name = {step.get("name", ""): step for step in steps}
    restart = next(step for name, step in by_name.items() if name.startswith("Перезапустить"))
    assert "flbot.yml" not in restart["run"]
    assert restart["env"]["WORKFLOW_NAME"] == "${{ github.workflow }}"
    assert "github.workflow_ref" in restart["env"]["WORKFLOW_REF"]
    assert restart["run"].rstrip().endswith("exit 1")
    restore = next(step for step in steps if (step.get("run") or "").endswith("statestore restore"))
    save = next(step for step in steps if (step.get("run") or "").endswith("statestore save"))
    assert restore["id"] == "restore" and "TELEGRAM_BOT_TOKEN" in restore["env"]
    assert save["if"] == "always() && steps.restore.outcome == 'success'"
    assert steps.index(restore) < steps.index(save)


# --- самообновление сервера ---


def test_update_is_noticed_only_when_the_remote_has_a_new_commit(tmp_path, monkeypatch):
    origin = tmp_path / "origin.git"
    subprocess.run(["git", "init", "--bare", str(origin)], check=True, capture_output=True)
    local = tmp_path / "local"
    subprocess.run(["git", "clone", "-q", str(origin), str(local)], check=True, capture_output=True)
    git(local, "checkout", "-b", "main")
    git(local, "commit", "--allow-empty", "-m", "first")
    git(local, "push", "-q", "origin", "HEAD:main")
    monkeypatch.chdir(local)

    assert not updates.enabled() and not updates.pending()  # не сервер — не следим
    assert updates.max_uptime_sec() == float("inf")
    monkeypatch.setenv("GH_TOKEN", "x-access-token:test")
    monkeypatch.setenv("GITHUB_REPOSITORY", "someone/flbot")
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    assert updates.enabled() and not updates.pending()
    assert updates.max_uptime_sec() == updates.MAX_UPTIME_SEC

    other = tmp_path / "other"
    subprocess.run(["git", "clone", "-q", str(origin), str(other)], check=True, capture_output=True)
    git(other, "checkout", "-q", "main")
    git(other, "commit", "--allow-empty", "-m", "new version")
    git(other, "push", "-q", "origin", "HEAD:main")
    assert updates.pending()

    git(local, "pull", "-q", "--ff-only", "origin", "main")
    assert not updates.pending()


def test_update_check_survives_a_broken_repository(tmp_path, monkeypatch):
    monkeypatch.setenv("GH_TOKEN", "x-access-token:test")
    monkeypatch.setenv("GITHUB_REPOSITORY", "someone/flbot")
    monkeypatch.chdir(tmp_path)  # не git-репозиторий
    assert not updates.pending()
    monkeypatch.setenv("GH_TOKEN", "")  # токен кончился — бот просто перестаёт следить
    assert not updates.enabled()
