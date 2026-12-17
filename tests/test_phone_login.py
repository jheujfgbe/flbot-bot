"""Вход на биржу с телефона: страница открыта на сервере, а человек ведёт её кнопками в Telegram."""

from __future__ import annotations

import time

import pytest

from flbot.config import ROOT, Env, load_config
from flbot.core.filters import FilterEngine
from flbot.core.pipeline import Pipeline
from flbot.db import Database
from flbot.engine.chain import Chain
from flbot.platforms import phone_login, session_store, vault
from flbot.platforms.browser import LOGIN_ON_MAC, LOGIN_ON_PC, PLATFORMS, SessionError
from flbot.telegram import bot as bot_module
from flbot.telegram.bot import BotApp
from tests.test_tz_files import Click, FakeBot, Note, callbacks

TOKEN = "123456789:ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijk"  # вид настоящего токена: aiogram проверяет формат
JPEG = b"\xff\xd8\xff\xe0" + "снимок страницы".encode() + b"\xff\xd9"
LOGIN_URL = PLATFORMS["kwork"]["login_url"]
PRIVATE_URL = PLATFORMS["kwork"]["private_url"]
MAIL, PASSWORD = "ivan@example.com", "s3cret-пароль"


def screen(*, url: str = LOGIN_URL, captcha: bool = False, errors: list[str] | None = None):
    return phone_login.Screen(
        shot=JPEG,
        fields=[
            phone_login.Control(0, "Электронная почта или логин"),
            phone_login.Control(1, "Пароль", secret=True),
        ],
        presses=[
            phone_login.Control(0, "Войти"),
            phone_login.Control(1, "Забыли пароль?"),
        ],
        url=url,
        captcha=captcha,
        errors=errors or [],
        platform="kwork",
    )


class ErasingBot(FakeBot):
    """Телеграм без сети, который умеет удалять сообщения — или не умеет, если так велели."""

    def __init__(self, *, can_erase: bool = True) -> None:
        super().__init__()
        self.deleted: list[tuple[int, int]] = []
        self.can_erase = can_erase

    async def delete_message(self, chat_id: int, message_id: int) -> None:
        if not self.can_erase:
            raise RuntimeError("message can't be deleted")
        self.deleted.append((chat_id, message_id))


class Typed(Note):
    """Сообщение человека с номером — такое можно удалить из чата."""

    def __init__(self, chat_id: int, text: str, bot, *, message_id: int = 7) -> None:
        super().__init__(chat_id, text)
        self.message_id = message_id
        self.bot = bot


class FakePhone:
    """Страница входа без браузера: помнит команды. Нажатие и проверка переводят страницу к
    следующему заготовленному состоянию (последнее — дальше всё время)."""

    def __init__(self, platform: str, screens: list[phone_login.Screen], *, problem: str = "") -> None:
        self.platform, self.screens, self.problem = platform, list(screens), problem
        self.shown = self.screens[0]
        self.calls: list[tuple] = []
        self.closed = False
        self.started = time.monotonic()

    def call(self, name: str, *args, timeout: float = 90.0):
        self.calls.append((name, *args))
        if self.closed:
            raise SessionError("страница входа уже закрыта")
        if name == "screen":
            return self.shown
        if name in {"press", "verify"}:
            if len(self.screens) > 1:  # текущее состояние отыграно — дальше следующее
                self.screens.pop(0)
            self.shown = self.screens[0]
            return self.shown.url
        if name == "url":
            return self.shown.url
        if name == "session":
            if self.problem == "session":
                raise SessionError("страница входа уже закрыта")
            if self.problem == "broken":  # кука без домена: файл не пройдёт проверку при чтении
                return {"cookies": [{"name": "kwork_session", "value": "x"}], "origins": []}, "Mozilla/5.0"
            return (
                {
                    "cookies": [
                        {
                            "name": "kwork_session",
                            "value": "secret-cookie",
                            "domain": ".kwork.ru",
                            "path": "/",
                            "expires": -1,
                            "httpOnly": True,
                            "secure": True,
                            "sameSite": "Lax",
                        }
                    ],
                    "origins": [],
                },
                "Mozilla/5.0 (Edge)",
            )
        if name in {"fill", "scroll"}:
            return True
        if name == "close":
            self.closed = True
            return True
        raise AssertionError(f"не ждали команду {name}")

    def close(self) -> None:
        self.closed = True


async def phone_app(tmp_path, monkeypatch, screens, *, problem: str = "", can_erase: bool = True):
    """Бот как на сервере: страница входа подменена заготовкой, проверка входа — заглушкой."""
    monkeypatch.setattr(bot_module, "ROOT", tmp_path)
    monkeypatch.setattr(session_store, "SESSION_DIR", tmp_path / "sessions")
    # Файл сессии шифруется открытым ключом бота из кода: в проверке — пара проверочного токена.
    monkeypatch.setattr(session_store, "PUBLIC_KEY", vault.session_keys(TOKEN)[1])
    monkeypatch.setattr(bot_module, "ON_WINDOWS", False)
    db = await Database.open(tmp_path / "bot.db")
    chain = Chain(Env(llm_api_key=""), timeout_sec=5)
    config = load_config(ROOT / "config" / "settings.yaml")
    app = BotApp(Env(telegram_bot_token=TOKEN), config, db, Pipeline(db, FilterEngine(config.filters), chain))
    app.bot = ErasingBot(can_erase=can_erase)
    app.owner_id = 1
    opened: list[FakePhone] = []

    def open_page(platform: str) -> FakePhone:
        if problem == "open":
            raise SessionError("страница входа не открылась: сеть или биржа не ответила")
        opened.append(FakePhone(platform, screens, problem=problem))
        return opened[-1]

    monkeypatch.setattr(bot_module, "PhoneLogin", open_page)
    checked: list[str] = []

    async def check(platform: str, chat_id: int | None = None) -> tuple[bool, str]:
        checked.append(platform)
        return True, f"вход на {PLATFORMS[platform]['title']} подтверждён (файл сессии)"

    monkeypatch.setattr(app.sessions, "check", check)
    app.phone_checked, app.phones = checked, opened
    return app


def said(app) -> str:
    """Всё, что бот показал человеку: сообщения и подписи к снимкам."""
    return "\n".join([*app.bot.sent, *app.bot.photos])


MAIN_URL = "https://kwork.ru/"  # куда Kwork ведёт после входа — не закрытая страница
CODE_URL = "https://kwork.ru/login/code"  # код из письма: вход ещё идёт


async def test_login_by_phone_leads_the_page_by_buttons_and_saves_the_session(tmp_path, monkeypatch):
    # после «Войти» биржа ведёт на главную: вход виден только на закрытой странице
    app = await phone_app(tmp_path, monkeypatch, [screen(), screen(url=MAIN_URL), screen(url=PRIVATE_URL)])
    await app.start_phone_login(1, "kwork")
    phone = app.phones[0]
    assert "Открываю страницу входа на Kwork" in app.bot.sent[0]
    assert "Страница входа на Kwork" in app.bot.photos[-1] and "10 минут" in app.bot.photos[-1]
    assert "на твой риск" in app.bot.photos[-1]
    data = callbacks(app.bot.markups[-1])
    assert data[0] == "ses:ph:f:1:0" and "ses:ph:p:1:0" in data and data[-1] == "ses:ph:no:1"
    assert "ses:ph:down:1" in data and "ses:ph:up:1" in data and "ses:ph:shot:1" in data

    await app.cb_phone(Click(1, "ses:ph:f:1:0"))  # логин
    assert "Напиши «Электронная почта или логин»" in app.bot.sent[-1]
    await app.on_text(Typed(1, MAIL, app.bot, message_id=11))
    assert ("fill", 0, MAIL) in phone.calls and app.bot.deleted == [(1, 11)]
    assert "Вписал: Электронная почта или логин" in app.bot.photos[-1]

    await app.cb_phone(Click(1, "ses:ph:f:2:1"))  # пароль
    assert "удалю сообщение из чата" in app.bot.sent[-1]
    await app.on_text(Typed(1, PASSWORD, app.bot, message_id=12))
    assert ("fill", 1, PASSWORD) in phone.calls and app.bot.deleted[-1] == (1, 12)
    assert PASSWORD not in said(app) and MAIL not in said(app)  # бот не повторяет написанное

    await app.cb_phone(Click(1, "ses:ph:p:3:0"))  # «Войти»
    pressed, looked, verified = (phone.calls.index(item) for item in (("press", 0), ("url",), ("verify",)))
    assert pressed < looked < verified  # главная страница ни о чём не говорит — проверил закрытой
    saved = session_store.read("kwork", 1, app.sessions.token)
    assert saved is not None and saved["state"]["cookies"][0]["name"] == "kwork_session"
    assert saved["user_agent"] == "Mozilla/5.0 (Edge)"
    assert phone.closed and 1 not in app._phone and 1 not in app._phone_wait
    assert app.phone_checked == ["kwork"]
    assert (await app.db.kv_get("sessions:1", {}))["kwork"] is True
    assert "вход на Kwork подтверждён (файл сессии)" in app.bot.sent[-1]


async def test_wrong_password_keeps_the_page_and_quotes_the_exchange(tmp_path, monkeypatch):
    app = await phone_app(
        tmp_path, monkeypatch, [screen(), screen(errors=["Неверный логин или пароль"])]
    )
    await app.start_phone_login(1, "kwork")
    await app.cb_phone(Click(1, "ses:ph:p:1:0"))
    caption = app.bot.photos[-1]
    assert "Нажал «Войти», а биржа осталась на странице входа: Неверный логин или пароль" in caption
    assert callbacks(app.bot.markups[-1])[-1] == "ses:ph:no:2"  # поля и кнопки — снова перед человеком
    assert not app.phones[0].closed and 1 in app._phone
    assert ("verify",) not in app.phones[0].calls  # и так ясно, что входа нет


async def test_code_from_a_letter_and_a_direct_landing(tmp_path, monkeypatch):
    # биржа просит код из письма: уходить с этой страницы нельзя
    app = await phone_app(tmp_path, monkeypatch, [screen(), screen(url=CODE_URL)])
    await app.start_phone_login(1, "kwork")
    await app.cb_phone(Click(1, "ses:ph:p:1:0"))
    assert "Биржа просит ещё кое-что" in app.bot.photos[-1] and ("verify",) not in app.phones[0].calls
    # а если повела прямо на закрытую страницу — проверять нечего
    app = await phone_app(tmp_path, monkeypatch, [screen(), screen(url=PRIVATE_URL)])
    await app.start_phone_login(1, "kwork")
    await app.cb_phone(Click(1, "ses:ph:p:1:0"))
    assert ("verify",) not in app.phones[0].calls and app.phone_checked == ["kwork"]


async def test_captcha_is_named_and_leads_to_the_computer(tmp_path, monkeypatch):
    app = await phone_app(tmp_path, monkeypatch, [screen(captcha=True)])
    await app.start_phone_login(1, "kwork")
    assert "Биржа показывает капчу" in app.bot.photos[-1]
    # и путь к компьютеру — тут же, под обе системы
    assert {"ses:pc:kwork", "ses:mac:kwork"} <= set(callbacks(app.bot.markups[-1]))


async def test_a_page_without_a_form_and_a_shot_that_did_not_go(tmp_path, monkeypatch):
    """С сервера биржа может показать страницу-защиту вместо формы, а снимок может не дойти: человек
    не должен остаться один перед непонятной картинкой или в тишине."""
    empty = phone_login.Screen(
        shot=JPEG, fields=[], presses=[], url="https://kwork.ru/challenge",
        captcha=False, errors=[], platform="kwork",
    )
    app = await phone_app(tmp_path, monkeypatch, [empty])
    await app.start_phone_login(1, "kwork")
    assert "не форму входа" in app.bot.photos[-1]
    assert "ses:pc:kwork" in callbacks(app.bot.markups[-1])
    assert "ses:mac:kwork" in callbacks(app.bot.markups[-1])

    async def no_photo(*args, **kwargs):
        raise RuntimeError("сеть Telegram не ответила")

    app = await phone_app(tmp_path, monkeypatch, [screen()])
    app.bot.send_photo = no_photo
    await app.start_phone_login(1, "kwork")
    assert "Страница входа на Kwork" in app.bot.sent[-1]
    assert "ses:ph:f:1:0" in callbacks(app.bot.markups[-1])  # кнопки пришли текстом


async def test_buttons_of_an_old_shot_cancel_timeout_and_limit(tmp_path, monkeypatch):
    app = await phone_app(tmp_path, monkeypatch, [screen()])
    await app.start_phone_login(1, "kwork")
    phone = app.phones[0]
    old = Click(1, "ses:ph:f:99:0")
    await app.cb_phone(old)  # кнопка с прошлых поколений снимка
    assert "Страница изменилась" in old.answers[0] and not app._phone_wait
    await app.cb_phone(Click(1, "ses:ph:f:1:0"))
    await app.on_text(Typed(1, "стоп", app.bot))  # передумал писать — страница закрывается
    assert phone.closed and "закрыта" in app.bot.sent[-1].lower()
    assert not app.bot.deleted  # «стоп» — не тайна, удалять нечего

    await app.start_phone_login(1, "kwork")
    phone = app.phones[1]
    phone.started -= 1000  # страница ждёт человека десять минут, не дольше
    await app.sweep_phone_logins()
    assert phone.closed and "вышли" in app.bot.sent[-1]
    await app.start_phone_login(1, "kwork")
    assert len(app._phone) == 1  # одна страница одному человеку
    for chat in (2, 3, 4):
        await app.start_phone_login(chat, "kwork")
    assert len(app._phone) == 3
    await app.start_phone_login(5, "kwork")
    assert "Сейчас входят другие" in app.bot.sent[-1] and len(app._phone) == 3
    before = len(app.bot.sent)
    await app.close_phone_login(1)  # молча, без сообщения
    assert 1 not in app._phone and len(app.bot.sent) == before
    gone = Click(1, "ses:ph:shot:1")
    await app.cb_phone(gone)  # страница этого человека уже закрыта
    assert "уже закрыта" in gone.answers[0]
    foreign = Click(2, "ses:ph:shot:99")  # у второго своя страница и свой номер снимка
    await app.cb_phone(foreign)
    assert "изменилась" in foreign.answers[0] and 2 in app._phone  # закрытие первого его не тронуло


async def test_page_that_did_not_open_or_fell_apart_says_why(tmp_path, monkeypatch):
    app = await phone_app(tmp_path, monkeypatch, [], problem="open")
    await app.start_phone_login(1, "kwork")
    assert "Страница входа не открылась: сеть или биржа не ответила" in app.bot.sent[-1]
    assert callbacks(app.bot.markups[-1]) == ["ses:phone:kwork", "ses:pc:kwork", "ses:mac:kwork"]
    assert not app._phone

    app = await phone_app(tmp_path, monkeypatch, [screen()])
    await app.start_phone_login(1, "kwork")
    phone = app.phones[0]
    phone.problem = "session"
    phone.close()
    await app.cb_phone(Click(1, "ses:ph:shot:1"))  # страница пропала между нажатиями
    assert "Страница входа пропала" in app.bot.sent[-1] and 1 not in app._phone


async def test_saved_session_failure_and_undeleted_message_are_spoken_about(tmp_path, monkeypatch):
    app = await phone_app(
        tmp_path, monkeypatch, [screen(url=PRIVATE_URL)], problem="session", can_erase=False
    )
    await app.start_phone_login(1, "kwork")
    assert "Вход получился, но сессию сохранить не вышло" in app.bot.sent[-1]
    assert app.phones[0].closed and app.phone_checked == []

    app = await phone_app(tmp_path, monkeypatch, [screen(url=PRIVATE_URL)], problem="broken")
    await app.start_phone_login(1, "kwork")
    assert "Вход получился, но сессию сохранить не вышло" in app.bot.sent[-1]  # файл не читается
    assert app.phone_checked == []

    app = await phone_app(tmp_path, monkeypatch, [screen()], can_erase=False)
    await app.start_phone_login(1, "kwork")
    await app.cb_phone(Click(1, "ses:ph:f:1:1"))
    await app.on_text(Typed(1, PASSWORD, app.bot))
    assert ("fill", 1, PASSWORD) in app.phones[0].calls
    assert "Вписал: Пароль" in app.bot.photos[-1] and "удали его сам" in app.bot.photos[-1]


async def test_login_button_on_the_server_offers_phone_or_computer(tmp_path, monkeypatch):
    app = await phone_app(tmp_path, monkeypatch, [screen()])
    await app.cb_session(Click(1, "ses:login:kwork"))
    assert "Вход на Kwork" in app.bot.sent[-1] and "откуда?" in app.bot.sent[-1]
    assert "Открыл окно" not in app.bot.sent[-1] and not app.bot.documents
    assert callbacks(app.bot.markups[-1]) == ["ses:phone:kwork", "ses:pc:kwork", "ses:mac:kwork"]
    await app.cb_session(Click(1, "ses:pc:kwork"))
    assert LOGIN_ON_PC in app.bot.sent[-1] and len(app.bot.documents) == 1
    await app.cb_session(Click(1, "ses:mac:kwork"))  # у Mac — своя инструкция и свой файл
    assert LOGIN_ON_MAC in app.bot.sent[-1] and len(app.bot.documents) == 2
    assert "macOS" in app.bot.documents[1] and "Установщик" in app.bot.documents[1]  # файл для Mac
    assert "Терминал" in app.bot.documents[1] and LOGIN_ON_PC not in app.bot.sent[-1]
    await app.cb_session(Click(1, "ses:phone:kwork"))
    assert "Страница входа на Kwork" in app.bot.photos[-1]
    panel = await app.sessions_text(1)
    assert "с телефона" in panel.lower()


LOGIN_PAGE = """<!doctype html><html><head><title>Вход</title></head><body>
<header><input type="search" placeholder="Поиск услуг"></header>
<form onsubmit="location.hash = 'private'; return false">
  <input id="login" placeholder="Логин или e-mail" autocomplete="username">
  <input id="pass" type="password" placeholder="Пароль" autocomplete="current-password">
  <label><input type="checkbox" name="remember"> Запомнить</label>
  <button type="submit">Войти</button>
  <a href="#restore">Забыли пароль?</a>
  <div class="form-error" style="display:none"></div>
</form>
<a class="wz-button disable" onclick="location.hash = 'next'">Продолжить</a>
<a href="/price">Цены</a>
</body></html>"""


def test_phone_login_drives_a_real_page_and_closes_cleanly(tmp_path, monkeypatch):
    page = tmp_path / "login.html"
    page.write_text(LOGIN_PAGE, encoding="utf-8")
    monkeypatch.setattr(phone_login, "PLATFORMS", {"demo": {"login_url": page.as_uri()}})
    login = phone_login.PhoneLogin("demo")
    try:
        shot = login.call("screen")
        assert [field.label for field in shot.fields] == ["Логин или e-mail", "Пароль"]  # поиск — не поле
        assert shot.fields[1].secret and not shot.captcha and shot.errors == []
        assert shot.shot is not None and shot.shot[:2] == b"\xff\xd8"
        # кнопки формы раньше остальной страницы; ссылка без адреса — тоже нажимаемая (Workzilla)
        assert [press.label for press in shot.presses] == [
            "Войти",
            "Забыли пароль?",
            "Продолжить",
            "Цены",
        ]
        assert login.call("fill", 0, MAIL) is True
        assert login.call("fill", 1, PASSWORD) is True
        assert login.call("scroll", 500) is True
        assert login.call("press", 2).endswith("#next")  # ссылка без адреса нажимается
        assert login.call("press", 0).endswith("#private")
        state, agent = login.call("session")
        assert state["cookies"] == [] and "HeadlessChrome" not in agent and "Mozilla/5.0" in agent
    finally:
        login.close()
    login.close()  # повторно — без жалоб
    with pytest.raises(SessionError, match="уже закрыта"):
        login.call("screen")


def test_phone_login_says_when_the_page_did_not_open(tmp_path, monkeypatch):
    monkeypatch.setattr(
        phone_login, "PLATFORMS", {"demo": {"login_url": (tmp_path / "no-such.html").as_uri()}}
    )
    with pytest.raises(SessionError, match="страница входа не открылась"):
        phone_login.PhoneLogin("demo")
