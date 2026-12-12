"""Вход на биржу с телефона: страницу открывает браузер на сервере, а человек видит её в Telegram.

Программе входа нужен компьютер с Windows — у подписчика платного бота может быть только телефон.
Поэтому бот сам открывает страницу входа — без окна, на сервере, — присылает снимок и кнопки:
в какое поле что вписать и что нажать. Написанное приходит сообщением, печатается в поле, и
сообщение удаляется из чата; в журнале его нет. Капчу бот не проходит — про неё говорит прямо.
Вошёл — сессия ложится тем же файлом, что и от программы входа, и проверяется тем же путём.
"""

from __future__ import annotations

import queue
import re
import threading
import time
from dataclasses import dataclass
from urllib.parse import urlsplit

from flbot.platforms.browser import PLATFORMS, SessionError
from flbot.platforms.browser_launch import VIEWPORT, launch_browser
from flbot.platforms.http_utils import BROWSER_UA

START_SEC = 60  # сколько ждать открытия страницы
SETTLE_MS = 1800  # сколько дать странице на ответ после нажатия
QUALITY = 62  # jpeg снимка: страницу надо разглядеть, а не напечатать
SCROLL_STEP = 640  # на сколько сдвигается страница кнопками «выше» и «ниже»
MAX_TEXT = 300  # столько знаков максимум вписывается в поле
AUTH_FLOW = re.compile(r"log.?in|auth|sign|verif|code|otp|2fa|captcha|confirm", re.I)


def in_auth_flow(url: str) -> bool:
    """Страница ещё в середине входа (код из письма, подтверждение): уходить с неё нельзя."""
    return bool(AUTH_FLOW.search(urlsplit(url).path))


def on_login_page(platform: str, url: str) -> bool:
    """Страница — в точности форма входа: нажали «Войти», а биржа вернула сюда."""
    page = urlsplit(url).path.rstrip("/")
    return page == urlsplit(PLATFORMS[platform]["login_url"]).path.rstrip("/")


# Что на странице можно вписать и нажать — по порядку; каждый элемент помечается атрибутом,
# чтобы найти его снова, когда человек нажмёт кнопку с номером. Нажимаемое — и ссылка без адреса:
# на Workzilla кнопка «Продолжить» — это <a class="wz-button">, адреса у неё нет.
CONTROLS_JS = """() => {
  const shown = (el) => {
    const box = el.getBoundingClientRect(), style = getComputedStyle(el);
    return box.width > 8 && box.height > 8 && style.visibility !== 'hidden'
      && style.display !== 'none' && style.opacity !== '0' && !el.disabled;
  };
  const words = (el) => (el.innerText || el.value || el.getAttribute('aria-label')
    || el.getAttribute('title') || '').replace(/\\s+/g, ' ').trim();
  document.querySelectorAll('[data-flbot-f],[data-flbot-p]').forEach((el) => {
    el.removeAttribute('data-flbot-f');
    el.removeAttribute('data-flbot-p');
  });
  const search = (el) => el.type === 'search'
    || /поиск|найти|search/i.test((el.placeholder || '') + ' ' + (el.name || ''));
  const fields = [...document.querySelectorAll(
    'input:not([type=hidden]):not([type=checkbox]):not([type=radio]):not([type=submit])'
    + ':not([type=button]):not([type=range]):not([type=file]), textarea')]
    .filter((el) => shown(el) && !search(el)).slice(0, 8)
    .map((el, number) => {
      el.setAttribute('data-flbot-f', String(number));
      const label = el.placeholder || (el.labels && el.labels[0] ? words(el.labels[0]) : '')
        || el.getAttribute('aria-label') || el.name || 'Поле';
      return {number, label: label.slice(0, 40), secret: el.type === 'password'};
    });
  const inForm = (el) => !!el.closest('form');
  const presses = [...document.querySelectorAll(
    'button, a, [role=button], input[type=submit], input[type=button]')]
    .filter((el) => shown(el) && words(el) && words(el).length <= 60)
    .sort((one, other) => inForm(other) - inForm(one))
    .slice(0, 10)
    .map((el, number) => {
      el.setAttribute('data-flbot-p', String(number));
      return {number, label: words(el).slice(0, 40)};
    });
  const captcha = [...document.querySelectorAll('iframe')].some((frame) =>
    /captcha|recaptcha|smartcaptcha|turnstile/i.test(frame.src || ''));
  const errors = [...document.querySelectorAll(
    '[role=alert], [class*=error], [class*=alert], [class*=invalid]')]
    .filter((el) => shown(el) && words(el) && words(el).length <= 200 && !el.querySelector('input'))
    .map(words).filter((text, index, all) => all.indexOf(text) === index).slice(0, 2);
  return {fields, presses, captcha, errors, url: location.href};
}"""


@dataclass(frozen=True)
class Control:
    """Одна кнопка на снимке: поле, куда вписать, или то, что нажать."""

    number: int
    label: str
    secret: bool = False  # поле пароля: написанное не должно остаться в чате


@dataclass(frozen=True)
class Screen:
    """Снимок страницы и что на ней можно сделать."""

    shot: bytes | None
    fields: list[Control]
    presses: list[Control]
    url: str
    captcha: bool
    errors: list[str]
    platform: str = ""  # биржа, к которой открыта страница


class PhoneLogin:
    """Страница входа одной биржи для одного человека.

    Синхронный Playwright живёт только в потоке, где запущен, — поэтому браузер открывается
    в своём потоке, а команды уходят туда через очередь и ждут ответа.
    """

    def __init__(self, platform: str) -> None:
        if platform not in PLATFORMS:
            raise SessionError(f"неизвестная биржа {platform}")
        self.platform = platform
        self.started = time.monotonic()
        self._queue: queue.Queue = queue.Queue()
        self._opened = threading.Event()
        self._closed = threading.Event()
        self._problem = ""
        self._thread = threading.Thread(
            target=self._serve,
            args=(PLATFORMS[platform]["login_url"],),
            name=f"phone-login-{platform}",
            daemon=True,
        )
        self._thread.start()
        if not self._opened.wait(START_SEC):
            self._problem = "страница не открылась за минуту"
            self.close()  # откроется позже — пусть сразу закроется
        if self._problem:
            raise SessionError(f"страница входа не открылась: {self._problem}")

    def _serve(self, url: str) -> None:
        from playwright.sync_api import sync_playwright

        browser = None
        try:
            with sync_playwright() as playwright:
                browser = launch_browser(playwright)
                context = browser.new_context(viewport=VIEWPORT, locale="ru-RU", user_agent=BROWSER_UA)
                page = context.new_page()
                page.goto(url, wait_until="domcontentloaded", timeout=45_000)
                page.wait_for_timeout(SETTLE_MS)
                self._opened.set()
                self._answer(page, context)
                context.close()
        except BaseException as exc:  # noqa: BLE001 — причина уходит человеку текстом
            if not self._opened.is_set():
                self._problem = _why(exc)
            self._opened.set()
            self._closed.set()
        finally:
            if browser is not None:
                try:
                    browser.close()
                except Exception:  # noqa: BLE001 — закрываем то, что уже не нужно
                    pass
            self._drain()  # тем, кто пришёл после закрытия, — отказ, а не вечное ожидание

    def _answer(self, page, context) -> None:
        while True:
            name, args, done, box = self._queue.get()
            if name == "close":
                self._closed.set()
                return
            try:
                box.append(self._do(page, context, name, args))
            except BaseException as exc:  # noqa: BLE001
                box.append(exc)
            done.set()

    def _drain(self) -> None:
        """Страница закрылась: каждый, кто пришёл после, получает отказ, а не вечное ожидание."""
        while True:
            if self._closed.is_set() and self._queue.empty():
                return
            name, _args, done, box = self._queue.get()
            done.set()
            if name == "close":
                self._closed.set()
            else:
                box.append(SessionError("страница входа уже закрыта"))

    def _do(self, page, context, name: str, args: tuple):
        if name == "screen":
            found = page.evaluate(CONTROLS_JS)
            return Screen(
                shot=page.screenshot(type="jpeg", quality=QUALITY),
                fields=[Control(**item) for item in found.get("fields", [])],
                presses=[Control(**item) for item in found.get("presses", [])],
                url=str(found.get("url") or page.url),
                captcha=bool(found.get("captcha")),
                errors=[str(text)[:200] for text in found.get("errors", [])],
                platform=self.platform,
            )
        if name == "fill":
            number, text = args
            text = text[:MAX_TEXT]
            field = page.locator(f'[data-flbot-f="{number}"]')
            field.scroll_into_view_if_needed(timeout=5000)
            field.click(timeout=5000)
            page.keyboard.press("Control+A")
            page.keyboard.press("Delete")
            page.keyboard.type(text, delay=25)
            page.wait_for_timeout(250)
            if field.input_value(timeout=3000) != text:
                raise SessionError("поле не приняло текст целиком — попробуй ещё раз")
            return True
        if name == "press":
            (number,) = args
            pressable = page.locator(f'[data-flbot-p="{number}"]')
            pressable.scroll_into_view_if_needed(timeout=5000)
            pressable.click(timeout=5000)
            try:
                page.wait_for_load_state("domcontentloaded", timeout=SETTLE_MS)
            except Exception:  # noqa: BLE001 — страница может ответить и без новой загрузки
                pass
            page.wait_for_timeout(SETTLE_MS)
            return page.url
        if name == "url":
            return page.url
        if name == "verify":
            # Биржа могла повести на главную: закрытая страница ответит точно — вошёл или нет.
            page.goto(PLATFORMS[self.platform]["private_url"], wait_until="domcontentloaded", timeout=45_000)
            page.wait_for_timeout(SETTLE_MS)
            return page.url
        if name == "scroll":
            (step,) = args
            page.mouse.move(VIEWPORT["width"] // 2, VIEWPORT["height"] // 2)
            page.mouse.wheel(0, step)
            page.wait_for_timeout(700)
            return True
        if name == "session":
            # Пользовательский агент запоминается вместе с сессией: потом страница открывается
            # тем же браузером, каким вошли.
            return context.storage_state(), page.evaluate("navigator.userAgent")
        raise SessionError(f"неизвестная команда {name}")

    def call(self, name: str, *args, timeout: float = 90.0):
        """Выполнить команду в потоке страницы и дождаться ответа; ошибка — SessionError."""
        if self._closed.is_set() and not self._thread.is_alive():
            raise SessionError("страница входа уже закрыта")
        done = threading.Event()
        box: list = []
        self._queue.put((name, args, done, box))
        if not done.wait(timeout):
            raise SessionError("страница не ответила — попробуй ещё раз")
        result = box[0]
        if isinstance(result, BaseException):
            raise SessionError(_why(result)) from result
        return result

    def close(self) -> None:
        """Закрыть страницу и браузер; безопасно звать повторно."""
        if not self._thread.is_alive():
            return
        try:
            self.call("close", timeout=20)
        except SessionError:
            pass
        self._closed.set()


def _why(exc: BaseException) -> str:
    """Причина словами — то, что можно показать человеку."""
    if isinstance(exc, SessionError):
        return str(exc)
    name = exc.__class__.__name__
    if "Timeout" in name:
        return "страница не ответила — попробуй ещё раз"
    if "Net" in name or "Navigation" in name or "Target" in name:
        return "сеть или биржа не ответила"
    return f"браузер не справился ({name})"
