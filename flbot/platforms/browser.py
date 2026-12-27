"""Браузерные сессии бирж: вход руками один раз, сессия — в зашифрованном файле.

Как это работает:
— «🔓 Войти» на компьютере открывает обычное окно браузера с отдельным профилем биржи
  (workspace/profiles/<биржа>-<id>). Человек логинится сам — SMS и капча проходят как
  всегда, пароли бот не хранит.
— «✅ Проверить» закрывает окно, открывает тот же профиль без окна и заходит на закрытую
  страницу. Без входа биржа перекидывает на форму входа — это и есть признак.
— Раз вход подтверждён, браузер отдаёт сессию (cookies + localStorage), и её шифруют
  открытым ключом бота в data/sessions/<биржа>-<id>.flbot. Файл работает на любой машине,
  на сервере тоже: туда его присылают файлом в Telegram из программы входа
  (python -m flbot.login — её пользователь получает от бота файлом: SETUP-PC.bat для
  Windows, SETUP-MAC.command для macOS).
— На сервере окна нет: и проверка, и отправка отклика идут по файлу сессии.

Отправка отклика — два шага: заполнить форму и показать снимок, затем «✅ Подтвердить».
"""

from __future__ import annotations

import asyncio
import logging
import re
import subprocess
import sys
import time
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from flbot.config import ROOT
from flbot.platforms import session_store
from flbot.platforms.browser_launch import (
    browser_path,
    bundled_chromium_path,
    launch_profile_viewport,
    session_window,
)

log = logging.getLogger(__name__)

PROFILES = ROOT / "workspace" / "profiles"
SCREENSHOTS = ROOT / "workspace" / "screenshots"
ON_WINDOWS = sys.platform == "win32"
ON_MAC = sys.platform == "darwin"  # программа входа (flbot.login) работает и на Mac
PROFILE, STATE = "profile", "state"  # источники входа: профиль компьютера, переносимый файл

# private_url открывается только вошедшим: без входа биржа перекидывает на login_url_part.
# signed_in_parts — начала путей, на которые биржа сама перекидывает закрытую страницу уже
# вошедшего (FL.ru так открывает страницу его профиля, MQL5 — его сообщения). note — что даёт
# вход и что биржа требует от аккаунта перед формой отклика (прочитано 2026-12-12 на страницах
# заказов под входом владельца: без этого биржа форму не показывает), для панели бирж.
# Адреса каждой биржи проверены без входа: закрытая страница уводит на форму входа.
PLATFORMS: dict[str, dict] = {
    "kwork": {
        "title": "Kwork",
        "login_url": "https://kwork.ru/login",
        "private_url": "https://kwork.ru/settings",
        "login_url_part": "/login",
        "note": "отклики по кнопке 📤",
    },
    "flru": {
        "title": "FL.ru",
        "login_url": "https://www.fl.ru/account/login/",
        "private_url": "https://www.fl.ru/profile/",
        "login_url_part": "/account/login",
        "signed_in_parts": ("/users/",),  # /profile/ вошедшего уводит на /users/<логин>/portfolio/
        "note": (
            "заказы читаются; отклик — вручную: биржа открывает форму отклика только "
            "верифицированным (Сбер ID, Альфа ID, самозанятый или подтверждение данных), "
            "и бесплатно — лишь на заказы «для всех»"
        ),
    },
    "workzilla": {
        "title": "Workzilla",
        # Кабинет исполнителя — на поддомене client: адрес на workzilla.com уводит на рекламную
        # главную, где формы входа нет.
        "login_url": "https://client.work-zilla.com/account/login",
        "private_url": "https://client.work-zilla.com/settings/notifications",
        "login_url_part": "/account/login",
        "note": "задания видны только с входом, а отклик и чат — только по платной подписке биржи",
    },
    "mql5": {
        "title": "MQL5",
        "login_url": "https://www.mql5.com/ru/auth_login",
        "private_url": "https://www.mql5.com/ru/messages",
        "login_url_part": "/auth_login",
        "signed_in_parts": ("/ru/users/", "/en/users/"),  # /messages вошедшего уводит на его страницу
        "note": (
            "заказы читаются; отклик — вручную: заявку на заказ подают только продавцы — "
            "нужно зарегистрироваться продавцом на MQL5"
        ),
    },
    "freelancercom": {
        "title": "Freelancer.com",
        "login_url": "https://www.freelancer.com/login",
        "private_url": "https://www.freelancer.com/dashboard",
        "login_url_part": "/login",
        "note": (
            "заказы читаются; отклик — вручную: биржа пускает к ставкам после заполнения профиля "
            "(навыки, подтвердить почту, профиль), а часть заказов — только при балансе от $20; "
            "на бесплатном аккаунте — всего 6 ставок в месяц"
        ),
    },
}


# Ключ входа и ключ заказов одной биржи везде одинаковы, кроме Freelancer.com: вход лежит
# под «freelancercom», а заказы этой биржи в базе — «freelancer». Из одного ключа в другой
# переходят только этими двумя функциями — иначе вход, подтверждённый в «🌐 Биржи», не найдётся.
LOGIN_FOR = {"freelancer": "freelancercom"}
ORDER_FOR = {login: orders for orders, login in LOGIN_FOR.items()}


def login_platform(orders: str) -> str:
    """Ключ входа на биржу по ключу её заказов."""
    return LOGIN_FOR.get(orders, orders)


def order_platform(login: str) -> str:
    """Ключ заказов биржи по ключу её входа."""
    return ORDER_FOR.get(login, login)


class SessionError(Exception):
    """Сессия не удалась; текст — для пользователя."""


HOWTO = (
    "войди с компьютера: «🌐 Биржи» → установщик под твою систему (Windows или Mac), запусти "
    "его, введи свой ID и войди в окне браузера — полученный файл перетащи в чат с ботом"
)
SESSION_MISSING = f"нет файла сессии — {HOWTO}"
LOGIN_ON_PC = (
    "🖥 Вход — с твоего компьютера: на сервере окно браузера открыть нельзя.\n\n"
    "Пришлю файл установки: запусти его двойным кликом, он сам всё поставит и откроет окно "
    "входа. Войди как обычно, а когда откроется папка с файлом (.flbot) — перетащи его "
    "в этот чат.\n\n"
    "После этого я смогу откликаться от твоего имени, где бы ни работал. "
    "Пароль в чат не пиши — его знает только биржа."
)
# Mac не запускает двойным кликом файлы, скачанные из интернета: у них нет права
# исполнения, а неподписанные ещё и блокирует Gatekeeper. Поэтому установка на Mac —
# одной строкой в «Терминале»: она находит сохранённый файл и запускает его через bash.
# Строка годится и для zsh (Терминал Mac открывается в нём), и для bash.
MAC_COMMAND = (
    'f="$(find ~/Downloads ~/Desktop -name SETUP-MAC.command 2>/dev/null | head -1)"; '
    '[ -n "$f" ] && bash "$f" || echo "Не нашёл файл: сохрани его в Загрузки и повтори"'
)
LOGIN_ON_MAC = (
    "🖥 Вход — с твоего Mac: на сервере окно браузера открыть нельзя.\n\n"
    "Пришлю файл установки для macOS и строку к нему. Дальше три шага:\n"
    "1. Открой «Терминал»: ⌘ и пробел, набери «Терминал», нажми Enter.\n"
    "2. Скопируй строку из следующего сообщения, вставь в Терминал (⌘V) и нажми Enter. "
    "Если Mac спросит про доступ к «Загрузкам» — разреши. Всё поставится само и откроется "
    "окно входа. Войди как обычно.\n"
    "3. Когда Finder покажет файл (.flbot) — перетащи его в этот чат.\n\n"
    "После этого я смогу откликаться от твоего имени, где бы ни работал. "
    "Пароль в чат не пиши — его знает только биржа."
)
NO_BROWSER = (
    "На этом компьютере не найден Edge, Chrome и встроенный Chromium. Установи один из "
    "браузеров: https://google.com/chrome — и попробуй снова."
)
SEND_NOTE = (
    "На карточке заказа появится «📤 Отправить отклик»: бот заполнит форму на бирже и пришлёт "
    "снимок — уйдёт отклик только после твоего «✅ Подтвердить»."
)


def _place(url: str) -> tuple[str, str]:
    """Где открылась страница: (хост, путь) — запрос и якорь не в счёт."""
    parts = urlsplit(url)
    return parts.netloc.lower(), parts.path.rstrip("/")


def logged_in(platform: str, final_url: str) -> bool | None:
    """True — вход есть, False — нет, None — не удалось понять (например, выпала капча).

    Вход виден по адресу, на котором оказалась закрытая страница: без входа биржа уводит на
    форму входа, а вошедшего оставляет на ней же или перекидывает на его личную страницу.
    """
    info = PLATFORMS[platform]
    if info["login_url_part"] in final_url:
        return False
    host, path = _place(final_url)
    own_host, own_path = _place(info["private_url"])
    if host == own_host and path.startswith(info.get("signed_in_parts", ())):
        return True
    return True if (host, path) == (own_host, own_path) else None


def _verdict(platform: str, final_url: str, via: str) -> tuple[bool, str]:
    """Слова для пользователя по адресу, на котором оказалась закрытая страница."""
    info = PLATFORMS[platform]
    verdict = logged_in(platform, final_url)
    if verdict is True:
        return True, f"вход на {info['title']} подтверждён ({'файл сессии' if via == STATE else 'профиль'})"
    if verdict is False:
        if via == STATE:
            return False, (
                f"{info['title']}: сохранённая сессия не сработала — биржа перекидывает на "
                f"форму входа. Сессия истекла или биржа не пускает с этой машины: {HOWTO}"
            )
        return False, f"{info['title']}: входа нет — биржа перекидывает на форму входа"
    return False, (
        f"{info['title']}: не удалось понять, есть ли вход (открылась {final_url[:80]}). "
        "Возможна капча — попробуй ещё раз."
    )


class Sessions:
    """Вход, проверка и открытие сессий бирж. Сессия своя у каждого пользователя."""

    def __init__(self, token: str = "") -> None:
        self.site_examples_owner: int | None = None
        self.site_examples: Path | None = None
        self.token = token  # им шифуются файлы сессий
        self._windows: dict[str, subprocess.Popen] = {}
        self._source: dict[str, str] = {}  # какой источник входа последний сработал

    def profile_dir(self, platform: str, chat_id: int | None = None) -> Path:
        """Папка профиля. Без chat_id — общая (для чтения биржи владельцем)."""
        name = platform if chat_id is None else f"{platform}-{chat_id}"
        path = PROFILES / name
        path.mkdir(parents=True, exist_ok=True)
        return path

    def state_file(self, platform: str, chat_id: int) -> Path:
        return session_store.state_path(platform, chat_id)

    def is_open(self, platform: str, chat_id: int | None = None) -> bool:
        proc = self._windows.get(self._key(platform, chat_id))
        return proc is not None and proc.poll() is None

    @staticmethod
    def _key(platform: str, chat_id: int | None) -> str:
        return platform if chat_id is None else f"{platform}:{chat_id}"

    def open_login(self, platform: str, chat_id: int | None = None) -> str:
        """Открывает окно входа; возвращает текст для пользователя."""
        if platform not in PLATFORMS:
            raise SessionError(f"неизвестная биржа {platform}")
        if not ON_WINDOWS:
            raise SessionError(LOGIN_ON_PC)
        executable = browser_path() or bundled_chromium_path()
        if executable is None:
            raise SessionError(NO_BROWSER)
        self.close_window(platform, chat_id)
        key = self._key(platform, chat_id)
        window = subprocess.Popen(
            [
                executable,
                f"--user-data-dir={self.profile_dir(platform, chat_id)}",
                "--no-first-run",
                "--no-default-browser-check",
                "--new-window",
                PLATFORMS[platform]["login_url"],
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        self._windows[key] = window
        title = PLATFORMS[platform]["title"]
        return (
            f"🖥 Открыл окно входа на {title}.\n"
            "Войди как обычно (SMS и капча — сами). Когда войдёшь, нажми «✅ Проверить»: окно "
            "закроется, я запомню сессию и сложу её в файл для сервера."
        )

    def close_window(self, platform: str, chat_id: int | None = None) -> None:
        """Закрывает окно входа вместе со всеми дочерними процессами браузера этого профиля."""
        window = self._windows.pop(self._key(platform, chat_id), None)
        if window is None or window.poll() is not None:
            return
        if sys.platform == "win32":
            # terminate() убивает только запускающий процесс, браузерные дети выживают
            # и держат профиль залоченным — прибиваем всё дерево.
            subprocess.run(
                ["taskkill", "/T", "/F", "/PID", str(window.pid)],
                capture_output=True,
                timeout=15,
            )
        else:
            window.terminate()
        try:
            window.wait(timeout=10)
        except subprocess.TimeoutExpired:
            window.kill()
        time.sleep(2)  # браузер дочитывает профиль после закрытия окна

    async def check(self, platform: str, chat_id: int | None = None) -> tuple[bool, str]:
        """Проверка входа: закрывает окно, открывает сессию без окна и идёт на закрытую страницу."""
        if platform not in PLATFORMS:
            return False, f"неизвестная биржа {platform}"
        await asyncio.to_thread(self.close_window, platform, chat_id)
        return await asyncio.to_thread(self._check_sync, platform, chat_id)

    def _check_sync(self, platform: str, chat_id: int | None = None) -> tuple[bool, str]:
        if session_store.read(platform, chat_id, self.token) is None:
            if ON_WINDOWS:
                return self._check_profile(platform, chat_id)
            raise SessionError(SESSION_MISSING)
        if ON_WINDOWS:
            # На компьютере профиль свежее файла: вошёл — берём его и обновляем файл.
            try:
                ok, _ = self._check_profile(platform, chat_id)
            except SessionError as exc:
                log.info("профиль не открылся (%s) — проверяю файлом сессии", exc)
                ok = False
            if ok:
                return True, f"вход на {PLATFORMS[platform]['title']} подтверждён (профиль)"
        return self._check_state(platform, chat_id)

    def _check_profile(self, platform: str, chat_id: int | None = None) -> tuple[bool, str]:
        from playwright.sync_api import sync_playwright

        try:
            with sync_playwright() as playwright:
                context = launch_profile_viewport(playwright, self.profile_dir(platform, chat_id))
                page = context.new_page()
                try:
                    page.goto(
                        PLATFORMS[platform]["private_url"], wait_until="domcontentloaded", timeout=30_000
                    )
                    page.wait_for_timeout(3_000)
                    ok, text = _verdict(platform, page.url, PROFILE)
                    if ok:
                        self.remember(context, page, platform, chat_id, PROFILE)
                finally:
                    context.close()
        except Exception as exc:  # noqa: BLE001 — причина уходит пользователю текстом
            raise SessionError(f"браузер не открылся: {exc.__class__.__name__}") from exc
        return ok, text

    def _check_state(self, platform: str, chat_id: int | None = None) -> tuple[bool, str]:
        from playwright.sync_api import sync_playwright

        session = session_store.read(platform, chat_id, self.token)
        if session is None:
            raise SessionError(SESSION_MISSING)
        try:
            with sync_playwright() as playwright:
                with session_window(playwright, session) as context:
                    page = context.new_page()
                    page.goto(
                        PLATFORMS[platform]["private_url"], wait_until="domcontentloaded", timeout=30_000
                    )
                    page.wait_for_timeout(3_000)
                    ok, text = _verdict(platform, page.url, STATE)
                    if ok:
                        self.remember(context, page, platform, chat_id, STATE)
        except Exception as exc:  # noqa: BLE001
            raise SessionError(f"браузер не открылся: {exc.__class__.__name__}") from exc
        return ok, text

    def remember(self, context, page, platform: str, chat_id: int | None, source: str) -> None:
        """Сессия, которую отдал браузер, — в зашифрованный файл; он же переносится на сервер."""
        if chat_id is None:
            return
        self._source[self._key(platform, chat_id)] = source
        try:
            user_agent = page.evaluate("navigator.userAgent")
            session_store.save(platform, chat_id, context.storage_state(), user_agent)
        except Exception:  # noqa: BLE001 — файл удобен, но проверку входа он не решает
            log.warning("не сохранился файл сессии %s", platform, exc_info=True)

    def sources(self, platform: str, chat_id: int) -> list[str]:
        """Где брать вход для отправки: сначала тот, что сработал в последней проверке."""
        order = [PROFILE, STATE] if ON_WINDOWS else [STATE]
        last = self._source.get(self._key(platform, chat_id))
        if last in order:
            return [last] + [source for source in order if source != last]
        return order

    @contextmanager
    def open_context(self, playwright, platform: str, chat_id: int, source: str):
        """Браузерный контекст с входом пользователя из указанного источника."""
        if source == PROFILE:
            context = launch_profile_viewport(playwright, self.profile_dir(platform, chat_id))
            try:
                yield context
            finally:
                context.close()
            return
        session = session_store.read(platform, chat_id, self.token)
        if session is None:
            raise SessionError(SESSION_MISSING)
        with session_window(playwright, session) as context:
            yield context


# --- отправка отклика ---


@dataclass(frozen=True)
class SendResult:
    sent: bool  # биржа подтвердила отправку
    text: str  # что случилось — для пользователя
    screenshot: Path | None = None  # снимок страницы: до подтверждения и при любой неудаче
    needs_confirm: bool = False  # форма заполнена и ждёт «✅ Подтвердить»
    unconfirmed: bool = False  # кнопку нажали, а ответ биржи не распознан — решает человек
    closed: bool = False  # кнопки отклика на странице нет: заказ закрыт — биржа тут ни при чём
    no_connects: bool = False  # у аккаунта исчерпаны коннекты: месячная норма откликов Kwork
    # Текст страницы после нажатия: если человек скажет «отклик ушёл», бот выучит по нему надпись,
    # которой Kwork подтверждает отправку.
    after_text: str = ""


class OrderClosed(Exception):
    """Кнопки отклика на странице нет: заказ закрыт. Сессия тут ни при чём — другие источники не пробуем."""

    def __init__(self, screenshot: Path | None) -> None:
        super().__init__("заказ закрыт для откликов")
        self.screenshot = screenshot


@dataclass(frozen=True)
class Connects:
    """Месячный запас откликов аккаунта Kwork: каждое предложение заказчику стоит один коннект."""

    left: int  # сколько ещё можно отправить
    total: int  # месячная норма — зависит от уровня продавца
    refill: str  # когда норма восстановится — «22 декабря», как пишет биржа


# Счётчик коннектов на странице биржи для вошедшего (снят 2026-12-16): «Коннекты Осталось 0 из 30
# Дата пополнения 22 декабря». Коннекты нельзя купить — месячная норма возобновляется каждые 30 дней.
CONNECTS_URL = "https://kwork.ru/projects"
CONNECTS_BLOCK = ".connects-points"
_CONNECTS_LEFT = re.compile(r"Осталось\s+(\d+)\s+из\s+(\d+)")
_CONNECTS_REFILL = re.compile(r"Дата пополнения\s+(.+?)\s*(?:Настройка|$)")
# Подсказка серой кнопки «Предложить услугу», когда коннекты кончились (видна при наведении).
CONNECTS_EXHAUSTED = "Лимит коннектов исчерпан"


def parse_connects(text: str) -> Connects | None:
    """Остаток и дата пополнения из текста счётчика; None — счётчика в тексте нет."""
    left = _CONNECTS_LEFT.search(text)
    if not left:
        return None
    refill = _CONNECTS_REFILL.search(text)
    return Connects(int(left.group(1)), int(left.group(2)), refill.group(1).strip() if refill else "")


def read_connects(page) -> Connects | None:
    """Счётчик коннектов с открытой страницы биржи Kwork; None — счётчика на странице нет."""
    block = page.locator(CONNECTS_BLOCK).first
    try:
        block.wait_for(state="attached", timeout=12_000)
        text = block.inner_text(timeout=5_000)
    except Exception:  # noqa: BLE001 — не дождались счётчика: скажем, что не прочитался
        return None
    return parse_connects(re.sub(r"\s+", " ", text or ""))


class OfferBlocked(Exception):
    """Кнопка «Предложить услугу» на странице заказа серая: биржа не принимает отклик с этого аккаунта.
    Текст — её подсказка, почему. Другой источник входа тут не поможет."""


class ConnectsExhausted(OfferBlocked):
    """Месячная норма коннектов аккаунта исчерпана: отклик с него не уйдёт ни кнопкой, ни сам."""


# Кнопка отклика на странице заказа Kwork — «Предложить услугу» (класс projects-offer-btn). Рядом
# лежит похожая «Оставить отзыв» (про заказчика, класс want-card__open-review) — её задевать нельзя.
OFFER_BUTTON = ".projects-offer-btn:not(.want-card__open-review)"
OFFER_FALLBACKS = ("button:has-text('Предложить услугу')", "a:has-text('Предложить услугу')")
REVIEW_WORDS = ("отзыв", "жалоб")  # кнопки про заказчика, а не про заказ
# Кнопкой отклика считается только та, что зовёт предложить услугу. 26.12.2026 заказ закрылся раньше
# автоотправки: на его месте Kwork показывает ту же по стилю кнопку заказчика «Опубликовать похожий
# проект» (/new_project?id=…) — бот нажал её, попал в форму заказчика «Создание проекта» и написал
# человеку, что «форма не заполнилась», хотя откликов на странице просто не было.
OFFER_WORDS = ("предложи", "откликн")
PROJECT_COPY_PART = "/new_project"  # форма заказчика «Создание проекта» — не форма отклика
# Так Kwork встречает того, кто не вошёл: окно регистрации вместо формы предложения.
AUTH_WALL = ("чтобы отправить свое предложение", "чтобы откликнуться", "необходимо авторизоватьс")

# Форма отклика для вошедшего — отдельная страница /new_offer?project=<id> (снята с настоящей
# 2026-12-06): описание в текстовом редакторе, цена, срок из списка, название заказа, «Предложить».
FORM_URL_PART = "/new_offer"
DESCRIPTION_EDITOR = '.trumbowyg-editor[placeholder^="Напишите, как вы будете"]'  # на странице их пять
TITLE_EDITOR = '.trumbowyg-editor[placeholder="Введите название заказа"]'  # появляется после срока
PRICE_FIELD = "#offer-custom-price"
DEADLINE_SELECT = ".duration-select"  # список срока; открытые варианты живут отдельным слоем
DEADLINE_TOGGLE = ".duration-select .vs__dropdown-toggle"
DEADLINE_OPEN = ".duration-select.vs--open"  # список срока в открытом виде
DEADLINE_OPTION = ".vs__dropdown-option"
DEADLINE_CHOSEN = ".duration-select__selected-option"  # поле, где Kwork показывает выбранный срок
DESCRIPTION_MAX = 2000  # знаков описания — столько разрешает Kwork
TITLE_MAX = 70  # знаков названия заказа
# Сроки, которые предлагает Kwork, — только эти; нужное число дней округляется вверх до ближайшего.
DEADLINES = {
    1: "1 день",
    2: "2 дня",
    3: "3 дня",
    4: "4 дня",
    5: "5 дней",
    6: "6 дней",
    7: "7 дней",
    10: "10 дней",
    14: "2 недели",
    21: "3 недели",
    30: "1 месяц",
    60: "2 месяца",
}
DEADLINE_DEFAULT = 3  # когда срок не указан
# Дорогой заказ: Kwork спрашивает «Желаемый порядок оплаты», и без выбора «Предложить» не отправляет.
# Всегда «Целиком, когда заказ выполнен» — оплата после всего заказа, без разбивки на задачи.
PAYMENT_BLOCK = ".offer-payment-type"
PAYMENT_BLOCK_SHOWN = PAYMENT_BLOCK + ":visible"  # блок есть в разметке, но спрятан — вопроса нет
PAYMENT_OPTION = ".offer-payment-type__item"
PAY_IN_FULL = re.compile(  # «Целиком, когда заказ выполнен» и близкие подписи
    r"^\s*(Целиком|Полностью|Вся сумма|После выполн|По готовности)", re.IGNORECASE
)
# вариант с оплатой по частям — не наш, каким бы словом он ни назывался
PAY_BY_STAGES = re.compile(r"^\s*(По мере|Частями|По частям|Поэтапн|Этапами)", re.IGNORECASE)
SUBMIT_BUTTON = re.compile(r"^\s*Предложить\s*$")  # «Предложить услугу» — заголовок и кнопка на заказе
FORM_ERRORS = ".form-item__error:visible, .offer-individual__error:visible"  # красные подписи Kwork
PRICE_RANGE = re.compile(r"(\d[\d\s\u00a0]*?)\s*[-–]\s*(\d[\d\s\u00a0]*)")  # «2 000 - 30 000» в поле цены
FORM_VIEWPORT = {"width": 1280, "height": 2100}  # форма целиком влезает в один снимок
# Отправка подтверждается только адресом личного кабинета или видимой надписью биржи:
# слова «успешно» в тексте заказа недостаточно — иначе отметим неотправленное как отправленное.
SUCCESS_TEXT = "предложение отправлено"
SUCCESS_URL_PARTS = ("/manage-orders", "/offers", "sent=")
# Надпись, которой Kwork подтверждает отправку, известна только после первой настоящей
# отправки: её сообщает владелец кнопкой «Да, ушло», и дальше бот узнаёт её сам.
_learned = {"phrase": ""}
_SUCCESS_PHRASE = re.compile(r"[^.!?\n]{0,40}(?:предложени\w*|отклик\w*)[^.!?\n]{0,40}отправлен\w*")


def learn_success(text: str) -> str:
    """Запомнить надпись, которой биржа подтвердила отправку. Что понял — текстом, иначе ''.

    Если после нажатия страница ушла с формы, распознавание и так работает — учиться нечему.
    """
    found = _SUCCESS_PHRASE.search(text or "")
    if not found:
        return ""
    _learned["phrase"] = re.sub(r"\s+", " ", found.group(0)).strip()[:120]
    return _learned["phrase"]


def learned_success() -> str:
    return _learned["phrase"]


def restore_success(phrase: str) -> None:
    _learned["phrase"] = (phrase or "").strip()[:120]


NO_OFFER_BUTTON = (
    "Kwork не открыл страницу заказа: скорее всего, заказ уже закрыт или снят, отклики не "
    "принимаются. Снимок прилагаю."
)
AUTH_LOST = "Kwork просит войти"
NO_CONNECTS = (
    "У аккаунта Kwork исчерпан лимит коннектов: каждое предложение заказчику стоит один коннект, "
    "а месячная норма у новичка — 30, и докупить их нельзя. Отклик не отправлялся."
)
OFFER_DISABLED = "кнопка «Предложить услугу» недоступна"
TOOLTIP = ".tooltip-inner"


def _open_offer_page(context, order_id: str):
    """Открывает страницу заказа. SessionError — биржа уводит на вход; OrderClosed — заказа нет:
    закрытый или снятый заказ Kwork молча перекидывает на общий список."""
    page = context.new_page()
    page.goto(f"https://kwork.ru/projects/{order_id}", wait_until="domcontentloaded", timeout=60_000)
    page.wait_for_timeout(3_000)
    if "/login" in page.url:
        raise SessionError(AUTH_LOST)
    if f"/projects/{order_id}" not in page.url:
        raise OrderClosed(_screenshot(page, "kwork-closed"))
    return page


def _visible_text(page, phrase: str) -> bool:
    """Фраза видна на странице (а не просто лежит в её коде)."""
    try:
        return page.get_by_text(phrase, exact=False).first.is_visible()
    except Exception:  # noqa: BLE001 — элемент мог исчезнуть между поиском и проверкой
        return False


def _find_offer_button(page):
    """Видимая кнопка «Предложить услугу»; None — её нет, заказ закрыт для откликов.

    В карточках общего списка лежит такая же, но спрятанная (она видна только на телефоне).
    """
    for selector in (OFFER_BUTTON, *OFFER_FALLBACKS):
        for locator in page.locator(selector).all()[:6]:
            try:
                if not locator.is_visible():
                    continue
                text = (locator.inner_text(timeout=2_000) or "").lower()
            except Exception:  # noqa: BLE001 — элемент мог исчезнуть или быть скрытым
                continue
            if (
                text
                and any(word in text for word in OFFER_WORDS)
                and not any(word in text for word in REVIEW_WORDS)
            ):
                return locator
    return None


def _offer_blocked(page, button) -> str:
    """Почему кнопка «Предложить услугу» серая — подсказка биржи при наведении; '' — кнопка работает.

    Так Kwork закрывает отклик с аккаунта, не закрывая заказ: с исчерпанными коннектами кнопка
    остаётся на месте, но нажатие ничего не делает (снято 2026-12-16).
    """
    try:
        if "disabled" not in (button.get_attribute("class") or "").split():
            return ""
        button.hover()
        page.wait_for_timeout(600)
        for tip in page.locator(TOOLTIP).all()[:6]:
            try:
                text = re.sub(r"\s+", " ", tip.inner_text(timeout=2_000) or "").strip()
            except Exception:  # noqa: BLE001 — подсказка могла исчезнуть
                continue
            if tip.is_visible() and text and text.lower() != "null":
                return text[:300]
    except Exception:  # noqa: BLE001 — подсказку добыть не вышло, но кнопка серая — это главное
        pass
    return OFFER_DISABLED


def _open_offer_form(page) -> None:
    """Нажимает кнопку отклика и убеждается, что биржа показала форму, а не окно входа.

    Серая кнопка — не поломка формы и не закрытый заказ: OfferBlocked с подсказкой биржи, почему.
    """
    try:  # страница достраивается: кнопка появляется позже события загрузки
        page.locator(OFFER_BUTTON).first.wait_for(state="attached", timeout=12_000)
    except Exception:  # noqa: BLE001 — не появилась: ниже скажем, что заказа нет
        pass
    button = _find_offer_button(page)
    if button is None:
        raise OrderClosed(_screenshot(page, "kwork-nobutton"))
    blocked = _offer_blocked(page, button)
    if blocked:
        raise (ConnectsExhausted if CONNECTS_EXHAUSTED in blocked else OfferBlocked)(blocked)
    button.click()
    try:
        page.wait_for_url(f"**{FORM_URL_PART}*", wait_until="domcontentloaded", timeout=10_000)
    except Exception:  # noqa: BLE001 — не дождались страницы формы: разберёмся ниже по полям
        pass
    page.wait_for_timeout(2_500)
    if PROJECT_COPY_PART in page.url:
        # Открылась форма заказчика, а не отклика: кнопка была не та (заказ для откликов закрыт).
        raise OrderClosed(_screenshot(page, "kwork-closed"))
    asked_to_login = any(part in page.url for part in ("/login", "/register"))
    if asked_to_login or any(_visible_text(page, mark) for mark in AUTH_WALL):
        raise SessionError(AUTH_LOST)


def _squash(text: str) -> str:
    return re.sub(r"\s+", "", text)


def _type_text(page, selector: str, text: str, wait_ms: int = 5_000) -> bool:
    """Вписывает текст в редактор Kwork (у него своя рамка, обычного поля там нет) — взамен тому,
    что там было: биржа хранит черновик формы и подставляет его при новом открытии."""
    editor = page.locator(selector).first
    try:
        editor.wait_for(state="visible", timeout=wait_ms)
        editor.click()
        page.keyboard.press("Control+A")
        page.keyboard.press("Delete")
        page.wait_for_timeout(300)
        editor.click()  # после очистки редактор перерисовывается и выпускает фокус — вернуть
        page.keyboard.insert_text(text)
        page.wait_for_timeout(300)
        typed = _squash(editor.inner_text(timeout=2_000))
    except Exception:  # noqa: BLE001 — редактора нет или он не принял клик
        return False
    wanted = _squash(text)
    # Текст должен стоять целиком (иначе поле пустое) и без остатков прежнего черновика.
    return typed.startswith(wanted[:20]) and wanted[-20:] in typed and len(typed) < len(wanted) + 40


def _number(digits: str) -> int:
    return int(re.sub(r"\D", "", digits))


def _price_limits(page) -> tuple[int | None, int | None]:
    """Минимум и максимум цены для этого заказа: Kwork пишет их в подсказке поля — «2 000 - 30 000»."""
    try:
        hint = (page.locator(PRICE_FIELD).first.get_attribute("placeholder") or "").replace("\u00a0", " ")
    except Exception:  # noqa: BLE001
        return None, None
    found = PRICE_RANGE.search(hint)
    return (_number(found.group(1)), _number(found.group(2))) if found else (None, None)


def _deadline(days: int | None) -> tuple[int, str]:
    """Срок из списка Kwork, ближайший не меньший нужному; не влезает — самый длинный."""
    wanted = DEADLINE_DEFAULT if not days or days < 1 else int(days)
    for value in sorted(DEADLINES):
        if value >= wanted:
            return value, DEADLINES[value]
    longest = max(DEADLINES)
    return longest, DEADLINES[longest]


def _pick_deadline(page, days: int | None) -> str:
    """Выбирает срок в выпадающем списке. Возвращает подпись выбранного срока или '' — не вышло.

    Список может уже быть открыт до нас: на заказах подороже Tab из поля цены переносит курсор
    прямо в него, и тогда клик по списку его закрывает, а не открывает. Поэтому список сначала
    приводится к закрытому виду, а выбор проверяется по полю, куда Kwork кладёт результат.
    """
    _, label = _deadline(days)
    try:
        for _ in range(3):
            toggle = page.locator(DEADLINE_TOGGLE).first
            if page.locator(DEADLINE_OPEN).count():
                toggle.click(timeout=5_000)  # закрыть: клик по открытому списку не открывает его
            toggle.click(timeout=5_000)
            try:
                page.locator(f"{DEADLINE_OPTION}:visible").first.wait_for(state="visible", timeout=3_000)
            except Exception:  # noqa: BLE001 — не открылся: попробуем ещё раз
                continue
            wanted = page.locator(DEADLINE_OPTION).filter(
                has_text=re.compile(rf"^\s*{re.escape(label)}\s*$")
            )
            wanted.first.click(timeout=5_000)
            page.wait_for_timeout(600)
            chosen = page.locator(f"{DEADLINE_SELECT} {DEADLINE_CHOSEN}:visible").first
            if _same_deadline(label, chosen.input_value(timeout=3_000)):
                return label
    except Exception:  # noqa: BLE001 — списка нет на странице или он не отвечает
        return ""
    return ""


def _days(text: str) -> int | None:
    """Срок в днях из надписи Kwork: «2 недели» → 14, «14 дней» → 14, «1 месяц» → 30."""
    found = re.match(r"\s*(\d+)\s*(дн|недел|месяц)", text.lower())
    if not found:
        return None
    return int(found.group(1)) * {"дн": 1, "недел": 7, "месяц": 30}[found.group(2)]


def _same_deadline(label: str, chosen: str) -> bool:
    """Выбран тот срок, что нужен: в списке написано «2 недели», а в поле Kwork кладёт «14 дней»."""
    return label.strip() == chosen.strip() or _days(label) == _days(chosen)


def _pay_in_full(page) -> bool:
    """Дорогой заказ: Kwork спрашивает порядок оплаты — всегда «Целиком, когда заказ выполнен».

    Пока порядок не выбран, биржа не показывает «Название заказа» и не отправляет отклик.
    Возвращает True, если выбора не требовалось или «Целиком» стоит выбранным.
    """
    try:
        if not page.locator(PAYMENT_BLOCK_SHOWN).count():
            return True  # недорогой заказ — вопроса на странице нет
        options = page.locator(PAYMENT_OPTION)
        # Выбираем только тот пункт, в котором узнаём оплату после выполнения; подпись изменилась
        # до неузнаваемости — не отправляем: это лучше, чем молча выбрать оплату по частям.
        full = options.filter(has_text=PAY_IN_FULL).filter(has_not_text=PAY_BY_STAGES)
        if not full.count():
            return False

        def chosen() -> bool:
            return "active" in (full.first.get_attribute("class", timeout=5_000) or "").split()

        if not chosen():
            full.first.click(timeout=5_000)
            page.wait_for_timeout(500)
        return chosen()
    except Exception:  # noqa: BLE001 — блок есть, а выбрать не вышло: так и скажем
        return False


def _title_field(page, wait_ms: int = 2_000) -> bool:
    """Есть ли в этом оформлении формы поле «Название заказа»: появляется после выбора срока
    (а на дорогих заказах — ещё и после выбора порядка оплаты)."""
    try:
        page.locator(TITLE_EDITOR).first.wait_for(state="visible", timeout=wait_ms)
    except Exception:  # noqa: BLE001 — поля нет: оно необязательное
        return False
    return True


def _fill_form(page, comment: str, price: float | None, days: int | None, title: str = "") -> tuple[str, str]:
    """Заполняет форму предложения. Возвращает (что заполнить не удалось, что пришлось поправить)."""
    missing, notes = [], []
    if not _type_text(page, DESCRIPTION_EDITOR, comment[:DESCRIPTION_MAX]):
        missing.append("поле описания")
    low, high = _price_limits(page)
    wanted = int(price) if price is not None else low
    if wanted is None:
        missing.append("поле цены (у заказа не указан бюджет)")
    else:
        corrected = max(low or wanted, min(high or wanted, wanted))
        if corrected != int(price or 0):
            notes.append(f"цену поставил {corrected} ₽ — так требуют лимиты заказа")
        try:
            field = page.locator(PRICE_FIELD).first
            field.fill(str(corrected), timeout=8_000)
            field.press("Tab")
        except Exception:  # noqa: BLE001
            missing.append("поле цены")
    if not _pick_deadline(page, days):
        missing.append("срок выполнения (список на странице)")
    if not _pay_in_full(page):
        missing.append("порядок оплаты (целиком или по частям)")
    if _title_field(page) and not _type_text(page, TITLE_EDITOR, title[:TITLE_MAX]):
        missing.append("название заказа")
    return "; ".join(missing), "; ".join(notes)


def _form_errors(page) -> str:
    """Что Kwork подписал под полями формы — его пояснения, по ним видно, что не понравилось."""
    try:
        texts = [text.strip() for text in page.locator(FORM_ERRORS).all_inner_texts() if text.strip()]
    except Exception:  # noqa: BLE001
        return ""
    return "; ".join(dict.fromkeys(texts))[:400]


def _sent(page) -> bool:
    """Kwork подтвердил отправку: ушёл с формы в личный кабинет или написал об этом прямо."""
    if any(part in page.url for part in SUCCESS_URL_PARTS) or _visible_text(page, SUCCESS_TEXT):
        return True
    if _learned["phrase"] and _visible_text(page, _learned["phrase"]):
        return True
    left_form = FORM_URL_PART not in page.url and page.locator(PRICE_FIELD).count() == 0
    return left_form and not any(part in page.url for part in ("/login", "/register"))


_clock = time.monotonic  # часы ожидания; тесты подменяют, не трогая системное время


def _wait_for_sent(page, timeout_ms: int = 12_000) -> bool:
    """Ждёт реакции на «Предложить»: уход с формы может занять несколько секунд."""
    deadline = _clock() + timeout_ms / 1000
    while True:
        if _sent(page):
            return True
        if _clock() >= deadline:
            return False
        page.wait_for_timeout(500)


def _form_screenshot(page, name: str) -> Path | None:
    """Снимок формы целиком: окно на время растягивается по высоте, чтобы всё вошло в один кадр."""
    try:
        page.set_viewport_size(FORM_VIEWPORT)
        page.evaluate("window.scrollTo(0, 0)")
        page.wait_for_timeout(500)
    except Exception:  # noqa: BLE001 — не вышло — снимем как есть
        pass
    return _screenshot(page, name)


def _open_logged_in(
    stack: ExitStack, playwright, sessions: Sessions, platform: str, chat_id: int, order_id: str
):
    """Страница заказа с открытой формой: (источник, контекст, страница) или текст неудачи.

    Источники входа перебираются по очереди, пока биржа не перестанет просить войти.
    """
    failure = f"нет входа на {PLATFORMS[platform]['title']} — {HOWTO}"
    for source in sessions.sources(platform, chat_id):
        try:
            context = stack.enter_context(sessions.open_context(playwright, platform, chat_id, source))
            page = _open_offer_page(context, order_id)
            _open_offer_form(page)
            return source, context, page
        except OrderClosed:
            raise  # снимок уже внутри исключения; заказ закрыт — другой источник не поможет
        except OfferBlocked:
            raise  # серая кнопка — от входа не зависит: коннекты у аккаунта, а не у сессии
        except SessionError as exc:
            failure = f"{exc}: сессия не сработала — {HOWTO}" if exc.args[0] == AUTH_LOST else str(exc)
        except Exception as exc:  # noqa: BLE001 — страница могла не открыться по многим причинам
            failure = f"Страница заказа не открылась: {exc.__class__.__name__}"
        stack.close()  # закрыть неудачный контекст и попробовать следующий источник
    return failure


def _run_offer_page(
    sessions: Sessions,
    platform: str,
    chat_id: int,
    order_id: str,
    comment: str,
    price: float | None,
    days: int | None,
    submit: bool,
    title: str = "",
) -> SendResult:
    """Один заход с сессией пользователя: открыть заказ, найти форму, заполнить; submit — нажать."""
    from playwright.sync_api import sync_playwright

    with sync_playwright() as playwright, ExitStack() as stack:
        try:
            opened = _open_logged_in(stack, playwright, sessions, platform, chat_id, order_id)
        except OrderClosed as closed:
            return SendResult(False, NO_OFFER_BUTTON, closed.screenshot, closed=True)
        except ConnectsExhausted:
            return SendResult(False, NO_CONNECTS, no_connects=True)
        except OfferBlocked as blocked:
            return SendResult(False, f"Kwork не принимает отклик на этот заказ: {blocked.args[0]}")
        if isinstance(opened, str):
            return SendResult(False, opened)
        source, context, page = opened
        submit_attempted = False
        try:
            missing, note = _fill_form(page, comment, price, days, title)
            if missing:
                return SendResult(
                    False,
                    f"Форма открылась, но заполнить не вышло: {missing}. Прислал снимок — заполни "
                    "и отправь руками, а снимок покажет, что подправить.",
                    _form_screenshot(page, f"kwork-{order_id}-form"),
                )
            ready = "Форма заполнена, снимок в чате"
            if note:
                ready += f" ({note})"
            if not submit:
                return SendResult(  # ничего ещё не отправлено — только форма готова
                    False,
                    ready + ". Нажми «✅ Подтвердить» — отправлю.",
                    _form_screenshot(page, f"kwork-{order_id}-ready"),
                    needs_confirm=True,
                )
            submit_attempted = True  # ошибка самой кнопки тоже не гарантирует, что отклик не ушёл
            page.locator("button").filter(has_text=SUBMIT_BUTTON).last.click(timeout=10_000)
            if _wait_for_sent(page):
                sessions.remember(context, page, platform, chat_id, source)
                return SendResult(True, f"✅ Отклик отправлен на {PLATFORMS[platform]['title']}")
            text = (
                "Kwork не подтвердил отправку, и я ничего не отметил как отправленное. Снимок "
                "прилагаю. Перед повтором загляни в «Мои отклики» на Kwork — вдруг отклик всё же ушёл."
            )
            problems = _form_errors(page)
            if problems:
                text += f"\nПодписи биржи под полями: {problems}"
            try:
                after = re.sub(r"\s+", " ", page.evaluate("() => document.body.innerText"))
            except Exception:  # noqa: BLE001 — страница могла уже уйти
                after = ""
            return SendResult(
                False,
                text,
                _form_screenshot(page, f"kwork-{order_id}-after"),
                unconfirmed=True,
                after_text=after[:8000],
            )
        except Exception as exc:  # noqa: BLE001 — наверх текстом и снимком
            text = f"Ошибка во время отправки: {exc.__class__.__name__}"
            if submit_attempted:
                text += ". Проверь «Мои отклики» на Kwork: кнопка могла уже сработать."
            return SendResult(
                False, text, _form_screenshot(page, "kwork-error"), unconfirmed=submit_attempted
            )
        finally:
            try:
                stack.close()
            except Exception:  # noqa: BLE001 — закрытие окна не отменяет результат кнопки
                log.warning("не удалось закрыть браузер отклика", exc_info=True)


async def prepare_offer(
    sessions: Sessions,
    platform: str,
    chat_id: int,
    order_id: str,
    comment: str,
    price: float | None,
    days: int | None,
    title: str = "",
) -> SendResult:
    """Шаг 1: открыть форму, заполнить и показать пользователю. Без отправки."""
    if platform != "kwork":
        return SendResult(False, f"Отправка на {platform} пока не подключена")
    args = (sessions, platform, chat_id, order_id, comment, price, days)
    return await asyncio.to_thread(_run_offer_page, *args, False, title)


async def submit_offer(
    sessions: Sessions,
    platform: str,
    chat_id: int,
    order_id: str,
    comment: str,
    price: float | None,
    days: int | None,
    title: str = "",
) -> SendResult:
    """Шаг 2: повторить заполнение и нажать отправку после подтверждения пользователя."""
    if platform != "kwork":
        return SendResult(False, f"Отправка на {platform} пока не подключена")
    args = (sessions, platform, chat_id, order_id, comment, price, days)
    return await asyncio.to_thread(_run_offer_page, *args, True, title)


def _screenshot(page, name: str) -> Path | None:
    """Снимок видимой части окна в workspace/screenshots; None — не получился (не критично).

    Только видимая часть: длинный снимок всей страницы Telegram не принимает как фото.
    """
    try:
        SCREENSHOTS.mkdir(parents=True, exist_ok=True)
        path = SCREENSHOTS / f"{name}-{int(time.time())}.png"
        page.screenshot(path=str(path))
    except Exception:  # noqa: BLE001 — снимок не критичен
        return None
    return path
