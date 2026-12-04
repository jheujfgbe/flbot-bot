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
  (python -m flbot.login — её пользователь получает от бота файлом SETUP-PC.bat).
— На сервере окна нет: и проверка, и отправка отклика идут по файлу сессии.

Отправка отклика — два шага: заполнить форму и показать снимок, затем «✅ Подтвердить».
"""

from __future__ import annotations

import asyncio
import logging
import subprocess
import sys
import time
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from pathlib import Path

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
PROFILE, STATE = "profile", "state"  # источники входа: профиль компьютера, переносимый файл

# private_url открывается только вошедшим: без входа биржа перекидывает на login_url_part.
PLATFORMS: dict[str, dict] = {
    "kwork": {
        "title": "Kwork",
        "login_url": "https://kwork.ru/login",
        "private_url": "https://kwork.ru/settings",
        "login_url_part": "/login",
    },
    "flru": {
        "title": "FL.ru",
        "login_url": "https://www.fl.ru/account/login/",
        "private_url": "https://www.fl.ru/profile/",
        "login_url_part": "/account/login",
    },
    "workzilla": {
        "title": "Workzilla",
        "login_url": "https://workzilla.com/auth/login",
        "private_url": "https://workzilla.com/tasks",
        "login_url_part": "work-zilla.com",  # без входа редирект на другой домен-лендинг
    },
}


class SessionError(Exception):
    """Сессия не удалась; текст — для пользователя."""


HOWTO = (
    "войди с компьютера: «🌐 Биржи» → «💻 Установить на компьютер», запусти пришлёвший файл, "
    "введи свой ID и войди в окне браузера — полученный файл перетащи в чат с ботом"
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
NO_BROWSER = (
    "На этом компьютере не найден Edge, Chrome и встроенный Chromium. Установи один из "
    "браузеров: https://google.com/chrome — и попробуй снова."
)
SEND_NOTE = (
    "На карточке заказа появится «📤 Отправить отклик»: бот заполнит форму на бирже и пришлёт "
    "снимок — уйдёт отклик только после твоего «✅ Подтвердить»."
)


def logged_in(platform: str, final_url: str) -> bool | None:
    """True — вход есть, False — нет, None — не удалось понять (например, выпала капча)."""
    info = PLATFORMS[platform]
    if info["login_url_part"] in final_url:
        return False
    if platform == "workzilla":
        return "workzilla.com" in final_url  # лендинг — другой домен, tasks — рабочий
    if info["private_url"].rstrip("/") == final_url.rstrip("/"):
        return True
    return None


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


class OrderClosed(Exception):
    """Кнопки отклика на странице нет: заказ закрыт. Сессия тут ни при чём — другие источники не пробуем."""

    def __init__(self, screenshot: Path | None) -> None:
        super().__init__("заказ закрыт для откликов")
        self.screenshot = screenshot


# Кнопка отклика на странице заказа Kwork — div «Предложить услугу». Рядом лежит похожая
# кнопка «Оставить отзыв» (про заказчика, класс want-card__open-review) — её задевать нельзя.
OFFER_BUTTON = ".projects-offer-btn:not(.want-card__open-review)"
OFFER_FALLBACKS = (
    "button:has-text('Предложить услугу')",
    "a:has-text('Предложить услугу')",
    "button:has-text('Откликнуться')",
)
REVIEW_WORDS = ("отзыв", "жалоб")  # кнопки про заказчика, а не про заказ
# Так Kwork встречает того, кто не вошёл: окно регистрации вместо формы предложения.
AUTH_WALL = ("чтобы отправить свое предложение", "чтобы откликнуться", "необходимо авторизоватьс")
SUBMIT_BUTTONS = (
    "button:has-text('Предложить услугу')",
    "button:has-text('Отправить')",
    "button:has-text('Откликнуться')",
)
# Отправка подтверждается только адресом личного кабинета или видимой надписью биржи:
# слова «успешно» в тексте заказа недостаточно — иначе отметим неотправленное как отправленное.
SUCCESS_TEXT = "предложение отправлено"
SUCCESS_URL_PARTS = ("/manage-orders", "/offers", "sent=")
NO_OFFER_BUTTON = (
    "На странице заказа нет кнопки «Предложить услугу»: заказ закрыт, отклики уже не "
    "принимаются или страница изменилась."
)
AUTH_LOST = "Kwork просит войти"


def _open_offer_page(context, order_id: str):
    """Открывает страницу заказа. SessionError — биржа уводит на вход: сессия не сработала."""
    page = context.new_page()
    page.goto(f"https://kwork.ru/projects/{order_id}", wait_until="domcontentloaded", timeout=60_000)
    page.wait_for_timeout(3_000)
    if "/login" in page.url:
        raise SessionError(AUTH_LOST)
    return page


def _visible_text(page, phrase: str) -> bool:
    """Фраза видна на странице (а не просто лежит в её коде)."""
    try:
        return page.get_by_text(phrase, exact=False).first.is_visible()
    except Exception:  # noqa: BLE001 — элемент мог исчезнуть между поиском и проверкой
        return False


def _find_offer_button(page):
    """Кнопка «Предложить услугу»; None — её нет, заказ закрыт для откликов."""
    for selector in (OFFER_BUTTON, *OFFER_FALLBACKS):
        for locator in page.locator(selector).all()[:4]:
            try:
                text = (locator.inner_text(timeout=2_000) or "").lower()
            except Exception:  # noqa: BLE001 — элемент мог исчезнуть или быть скрытым
                continue
            if text and not any(word in text for word in REVIEW_WORDS):
                return locator
    return None


def _open_offer_form(page) -> None:
    """Нажимает кнопку отклика и убеждается, что биржа показала форму, а не окно входа."""
    button = _find_offer_button(page)
    if button is None:
        raise OrderClosed(_screenshot(page, "kwork-nobutton"))
    button.click()
    page.wait_for_timeout(2_500)
    asked_to_login = any(part in page.url for part in ("/login", "/register"))
    if asked_to_login or any(_visible_text(page, mark) for mark in AUTH_WALL):
        raise SessionError(AUTH_LOST)


def _fill_form(page, comment: str, price: float | None, days: int | None) -> str:
    """Заполняет форму предложения. Возвращает, что не удалось заполнить."""
    missing = []
    textareas = page.locator("textarea:visible")
    if textareas.count():
        textareas.first.fill(comment[:4000])
    else:
        missing.append("поле комментария")
    numbers = page.locator("input[type='number']:visible")
    if numbers.count():
        if price is not None:
            numbers.nth(0).fill(str(int(price)))
        if numbers.count() > 1 and days is not None:
            numbers.nth(1).fill(str(days))
    else:
        missing.append("поля цены/срока")
    if page.locator("select:visible").count():
        missing.append("выбор кворка (список на странице)")
    return "; ".join(missing)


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
) -> SendResult:
    """Один заход с сессией пользователя: открыть заказ, найти форму, заполнить; submit — нажать."""
    from playwright.sync_api import sync_playwright

    with sync_playwright() as playwright, ExitStack() as stack:
        try:
            opened = _open_logged_in(stack, playwright, sessions, platform, chat_id, order_id)
        except OrderClosed as closed:
            return SendResult(False, NO_OFFER_BUTTON, closed.screenshot)
        if isinstance(opened, str):
            return SendResult(False, opened)
        source, context, page = opened
        try:
            missing = _fill_form(page, comment, price, days)
            if missing:
                return SendResult(
                    False,
                    f"Форма открылась, но я не смог заполнить: {missing}. Прислал снимок — "
                    "заполни и отправь вручную, по снимку автомат подстроят.",
                    _screenshot(page, f"kwork-{order_id}-form"),
                )
            if not submit:
                return SendResult(
                    True,
                    "Форма заполнена, снимок в чате. Нажми «✅ Подтвердить» — отправлю.",
                    _screenshot(page, f"kwork-{order_id}-ready"),
                    needs_confirm=True,
                )
            submit_button = None
            for selector in SUBMIT_BUTTONS:
                locator = page.locator(selector).last
                if locator.count():
                    submit_button = locator
                    break
            if submit_button is None:
                return SendResult(
                    False,
                    "Не нашёл кнопку отправки в форме.",
                    _screenshot(page, "kwork-nosubmit"),
                )
            submit_button.click()
            page.wait_for_timeout(4_000)
            sent = any(part in page.url for part in SUCCESS_URL_PARTS) or _visible_text(page, SUCCESS_TEXT)
            if sent:
                sessions.remember(context, page, platform, chat_id, source)
                return SendResult(True, "✅ Отклик отправлен на Kwork")
            return SendResult(
                False,
                "Kwork не подтвердил отправку, и я ничего не отметил как отправленное. Снимок "
                "прилагаю — скорее всего, биржа требует выбрать кворк или заполнить цену.",
                _screenshot(page, f"kwork-{order_id}-after"),
            )
        except Exception as exc:  # noqa: BLE001 — наверх текстом и снимком
            return SendResult(
                False,
                f"Ошибка во время отправки: {exc.__class__.__name__}",
                _screenshot(page, "kwork-error"),
            )
        finally:
            stack.close()


async def prepare_offer(
    sessions: Sessions,
    platform: str,
    chat_id: int,
    order_id: str,
    comment: str,
    price: float | None,
    days: int | None,
) -> SendResult:
    """Шаг 1: открыть форму, заполнить и показать пользователю. Без отправки."""
    if platform != "kwork":
        return SendResult(False, f"Отправка на {platform} пока не подключена")
    args = (sessions, platform, chat_id, order_id, comment, price, days)
    return await asyncio.to_thread(_run_offer_page, *args, False)


async def submit_offer(
    sessions: Sessions,
    platform: str,
    chat_id: int,
    order_id: str,
    comment: str,
    price: float | None,
    days: int | None,
) -> SendResult:
    """Шаг 2: повторить заполнение и нажать отправку после подтверждения пользователя."""
    if platform != "kwork":
        return SendResult(False, f"Отправка на {platform} пока не подключена")
    args = (sessions, platform, chat_id, order_id, comment, price, days)
    return await asyncio.to_thread(_run_offer_page, *args, True)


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
