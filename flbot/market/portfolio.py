"""Пример работы в портфолио Kwork входом самого пользователя — и сохранение после подтверждения.

Окно «Презентуйте свои услуги» на kwork.ru/portfolio: название, рубрика двумя списками, поле
подрубрики, картинки. Обложку биржа вырезает из кадра, выбранного в ленте под окном кадрирования,
— бот выбирает первый. Пока человек не нажал в боте «✅ Сохранить», бот ничего не публикует:
он заполняет окно и присылает снимки.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from contextlib import ExitStack
from pathlib import Path

from flbot.market import art
from flbot.market.publisher import FormProblem, PublishResult
from flbot.market.samples import TITLE_MAX, SampleWork
from flbot.platforms.browser import AUTH_LOST, HOWTO, SCREENSHOTS, SessionError, Sessions, _screenshot

log = logging.getLogger(__name__)

PORTFOLIO_URL = "https://kwork.ru/portfolio"
ROOT = "#app-portfolio-modal-edit"
OPEN_BUTTON = "button.page-portfolio-add"
TITLE_FIELD = f"{ROOT} #portfolio-title"
CATEGORY_SELECTS = f"{ROOT} .selects-categories .v-select"
MEDIA_TILE = f"{ROOT} .sortable-card-list[data-type=media] button.upload"
MEDIA_CARDS = f"{ROOT} .sortable-card-list[data-type=media] .draggable-block.item"
SAVE_BUTTON = f"{ROOT} .k-modal-content__footer button.kw-button--green"
MODAL_ERRORS = f"{ROOT} .form-item__error, {ROOT} .portfolio-error"
CROPPER = f"{ROOT} .cropper-container"  # обложка вырезается из выбранного кадра
COVER_SLIDES = f"{ROOT} .form-item--portfolio-cover .cover-upload-mini .preview"  # кадры под обложку
MODAL_TIMEOUT_MS = 20_000
UPLOAD_TIMEOUT_SEC = 40
SAVE_TIMEOUT_MS = 20_000
CHOOSER_MS = 15_000  # сколько ждать окно выбора файла после щелчка по плитке
SAVE_AGAIN_SEC = 8  # «Сохранить» нажата, а окно стоит без запроса и подписей — нажать событием
CLICK_ELEMENT_JS = "element => element.click()"
HARMLESS_POSTS = frozenset({"/user_online", "/store_frontend_error"})  # служебные, не сохранение

OPTIONS_JS = """
(index) => [...document.querySelectorAll('#app-portfolio-modal-edit .selects-categories .v-select')[index]
  .querySelectorAll('ul[role=listbox] li')].map(n => ({id: n.id, text: (n.innerText || '').trim()}))
"""
SELECTS_JS = "#app-portfolio-modal-edit .selects-categories .v-select"
# Варианты появляются в списке только когда он открыт, и не в тот же миг. Открытый список узнаётся
# по классу «vs--open», выбранное — по надписи в самом поле.
OPENED_JS = f"(index) => !!document.querySelectorAll('{SELECTS_JS}')[index]?.classList.contains('vs--open')"
SELECTED_JS = f"""
(index) => [...document.querySelectorAll('{SELECTS_JS}')[index]?.querySelectorAll('.vs__selected') || []]
  .map(n => (n.innerText || '').trim()).join(' ')
"""
# Клик по рамке списка может не пройти, а открыть его можно и событием — прямо в рамку: список
# открывается по mousedown (проверено на живой странице 27.12.2026).
MOUSEDOWN_JS = f"""
(index) => {{ const frame = document.querySelectorAll('{SELECTS_JS}')[index]
  ?.querySelector('.vs__dropdown-toggle');
  if (!frame) return false; frame.dispatchEvent(new MouseEvent('mousedown', {{bubbles: true, cancelable: true,
  view: window}})); return true; }}
"""
OPTION_JS = """
(id) => { const option = document.getElementById(id); if (option) option.click(); return !!option; }
"""
OPTION_WAIT_MS = 15_000  # сколько всего ждать варианты списка: с сервера окно отвечает не сразу
POLL_MS = 300  # пауза между проверками списка и поля
CHOICE_WAIT_SEC = 5  # сколько ждать, что выбранный вариант встанет в поле

ATTRIBUTES_JS = """
() => [...document.querySelectorAll('#app-portfolio-modal-edit .portfolio-upload-modal__attributes')]
  .map(g => [...g.querySelectorAll('input')].map(i => ({id: i.id, checked: i.checked,
    label: (document.querySelector('label[for="' + i.id + '"]')?.innerText || '').trim()})))
"""

CLICK_JS = "(id) => document.getElementById(id).click()"
MODAL_OPEN_JS = (
    "() => { const m = document.querySelector('#app-portfolio-modal-edit .portfolio-upload-modal');"
    " return !!m && m.offsetWidth > 0 }"
)
WORKS_JS = "() => [...document.querySelectorAll('.portfolio-card-collage[data-id]')].map(n => n.dataset.id)"


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", text.replace("\xa0", " ")).strip()


def _errors(page) -> str:
    try:
        found = page.locator(MODAL_ERRORS)
        lines = [_norm(found.nth(i).inner_text()) for i in range(found.count())]
    except Exception:  # noqa: BLE001 — страница могла перестроиться
        return ""
    return "; ".join(dict.fromkeys(line for line in lines if line))[:400]


def _wait_options(page, index: int, ms: int) -> list[dict]:
    """Варианты списка — как появятся, иначе пусто по истечении ms."""
    deadline = time.monotonic() + ms / 1000
    while True:
        try:
            options = page.evaluate(OPTIONS_JS, index)
        except Exception:  # noqa: BLE001 — окно могло перестроиться
            options = []
        if options or time.monotonic() >= deadline:
            return options
        page.wait_for_timeout(POLL_MS)


def _open_list(page, index: int, name: str) -> list[dict]:
    """Открыть список рубрик и дождаться вариантов.

    Сначала — как человек, кликом по рамке; список так и не открылся — событием прямо в рамку,
    затем стрелкой. 27 декабря 2026 с сервера через секунду после клика список оказался пуст, и бот
    решил, что биржа переименовала рубрики: примеры тогда не ставились ни у кого. Пустой список —
    не «нет рубрики», а «не дождался»: об этом и сказано, и авто-постановка повторит позже."""
    try:
        page.locator(SELECTS_JS).nth(index).locator(".vs__dropdown-toggle").click(timeout=10_000)
    except Exception as exc:  # noqa: BLE001 — клик не прошёл: открываем событием
        log.warning("список «%s»: клик по рамке не прошёл — открываю событием: %s", name, str(exc)[:200])
    options = _wait_options(page, index, OPTION_WAIT_MS // 3)
    if not options:
        page.evaluate(MOUSEDOWN_JS, index)
        options = _wait_options(page, index, OPTION_WAIT_MS // 3)
    if not options:
        try:
            page.locator(SELECTS_JS).nth(index).locator(".vs__open-indicator").first.click(timeout=5_000)
        except Exception as exc:  # noqa: BLE001 — и стрелка не вышла: скажем, что список не открылся
            log.warning("список «%s»: стрелка не нажалась: %s", name, str(exc)[:200])
        options = _wait_options(page, index, OPTION_WAIT_MS // 3)
    if not options:
        raise FormProblem(
            f"Список «{name}» на Kwork не открылся — окно примера отвечает медленно. Попробую ещё раз.",
            _screenshot(page, "portfolio"),
        )
    return options


def _choose(page, index: int, option: dict, wanted: str) -> bool:
    """Выбрать вариант и убедиться, что он встал в поле: кликом, не вышло — событием в вариант."""
    for step in ("click", "event"):
        if step == "click":
            try:
                page.locator(f"#{option['id']}").first.click(timeout=10_000)
            except Exception as exc:  # noqa: BLE001 — клик не прошёл: выбираем событием
                log.warning("вариант «%s»: клик не прошёл — выбираю событием: %s", wanted, str(exc)[:200])
                continue
        else:
            page.evaluate(OPTION_JS, option["id"])
        deadline = time.monotonic() + CHOICE_WAIT_SEC
        while time.monotonic() < deadline:
            page.wait_for_timeout(POLL_MS)
            try:
                shown = _norm(page.evaluate(SELECTED_JS, index))
            except Exception:  # noqa: BLE001 — окно могло перестроиться
                shown = ""
            if shown == _norm(option["text"]):
                return True
    return False


def _pick(page, index: int, wanted: str, name: str) -> str:
    """Выбрать в списке (родительская рубрика — 0, подрубрика — 1) вариант с таким названием —
    и проверить, что выбор встал в поле."""
    if page.locator(CATEGORY_SELECTS).count() <= index:
        raise FormProblem(
            f"На Kwork не открылся список «{name}» — страница изменилась.", _screenshot(page, "portfolio")
        )
    options = _open_list(page, index, name)
    exact = [o for o in options if o["text"] == wanted]
    choice = (exact or [o for o in options if wanted.lower() in o["text"].lower()] or [None])[0]
    if choice is None:
        raise FormProblem(
            f"На Kwork нет рубрики «{wanted}» — возможно, биржа переименовала рубрики.",
            _screenshot(page, "portfolio"),
        )
    if not _choose(page, index, choice, wanted):
        raise FormProblem(
            f"Рубрика «{wanted}» в списке не выбирается — Kwork отвечает медленно. Попробую ещё раз.",
            _screenshot(page, "portfolio"),
        )
    page.wait_for_timeout(1_000)
    return choice["text"]


def _fill_attributes(page, wanted: str) -> None:
    """Поля подрубрики («Тип», «Платформа»): задуманное значение, нет его здесь — первый вариант."""
    for group in page.evaluate(ATTRIBUTES_JS):
        if any(item["checked"] for item in group):
            continue
        choice = next((item for item in group if item["label"] == wanted), group[0] if group else None)
        if choice:
            page.evaluate(CLICK_JS, choice["id"])
            page.wait_for_timeout(500)


def _upload(page, path: Path) -> None:
    """Отдать картинку через плитку «Загрузить изображения или видео» — как человеку: окно выбора
    файла открывается щелчком по плитке; щелчок до страницы не дошёл (сервер, 27.12.2026: клики по
    спискам и окнам Kwork там не всегда доходят) — тем же кликом событием."""
    before = page.locator(MEDIA_CARDS).count()
    tile = page.locator(MEDIA_TILE).first
    try:
        with page.expect_file_chooser(timeout=CHOOSER_MS) as waiting:
            tile.click(timeout=10_000)
    except Exception:  # noqa: BLE001 — окна выбора нет: клик не дошёл
        log.warning("плитка загрузки примера: окно выбора файла после клика не открылось — клик событием")
        with page.expect_file_chooser(timeout=CHOOSER_MS) as waiting:
            tile.evaluate(CLICK_ELEMENT_JS)
    waiting.value.set_files(str(path))
    deadline = time.monotonic() + UPLOAD_TIMEOUT_SEC
    while time.monotonic() < deadline:
        page.wait_for_timeout(1_000)
        if page.locator(MEDIA_CARDS).count() > before:
            return
    raise FormProblem(
        "Kwork не принял картинку примера — снимок покажет почему.", _screenshot(page, "portfolio-upload")
    )


def _fill_modal(page, work: SampleWork, images: list[Path]) -> None:
    """Всё окно до кнопки «Сохранить»: название, рубрика, поле подрубрики, картинки."""
    if not page.locator(TITLE_FIELD).count():
        raise FormProblem(
            "Окно «Загрузить работу» на Kwork не открылось — страница изменилась.",
            _screenshot(page, "portfolio"),
        )
    page.locator(TITLE_FIELD).first.click(timeout=10_000)
    page.keyboard.press("Control+A")
    page.keyboard.press("Delete")
    if work.title:
        page.keyboard.type(work.title[:TITLE_MAX], delay=25)
    _pick(page, 0, work.category, "Рубрика")
    _pick(page, 1, work.section, "Подрубрика")
    page.wait_for_timeout(1_000)
    _fill_attributes(page, work.attribute)
    for image in images:
        _upload(page, image)
    page.wait_for_timeout(1_500)
    if len(images) > 1:  # биржа выбирает под обложку последнюю загрузку — вернём первый кадр
        slides = page.locator(COVER_SLIDES)
        try:
            if slides.count() > 1 and "selected" not in (slides.first.get_attribute("class") or ""):
                slides.first.click(timeout=5_000)
                page.wait_for_timeout(1_500)
            if "selected" not in (slides.first.get_attribute("class") or ""):
                log.warning("обложкой примера остался не первый кадр")
        except Exception:  # noqa: BLE001 — обложкой станет другой кадр, не страшно
            log.warning("не получилось выбрать первый кадр под обложку", exc_info=True)
    if _errors(page):
        raise FormProblem(f"Kwork не принял пример: {_errors(page)}.", _screenshot(page, "portfolio"))
    state = page.locator(SAVE_BUTTON).first.get_attribute("class") or ""
    if "kw-button--inactive" in state:
        raise FormProblem(
            "Кнопка «Сохранить» на Kwork осталась недоступной — в форме чего-то не хватает.",
            _screenshot(page, "portfolio"),
        )


def _open_portfolio(stack: ExitStack, playwright, sessions: Sessions, chat_id: int) -> tuple:
    """Страница портфолио с входом пользователя: (пусто, источник, контекст, страница, None) либо
    (текст неудачи, None, None, None, снимок). Источники входа перебираются по очереди."""
    failure = f"нет входа на Kwork — {HOWTO}"
    for source in sessions.sources("kwork", chat_id):
        try:
            context = stack.enter_context(sessions.open_context(playwright, "kwork", chat_id, source))
            page = context.new_page()
            page.set_viewport_size(art.SIZE)
            page.goto(PORTFOLIO_URL, wait_until="domcontentloaded", timeout=60_000)
            page.wait_for_timeout(6_000)
            if "/login" in page.url or "/register" in page.url:
                raise SessionError(AUTH_LOST)
            if not page.locator(OPEN_BUTTON).count():
                raise FormProblem(
                    "Страница портфолио на Kwork не открылась — страница изменилась.",
                    _screenshot(page, "portfolio"),
                )
            return "", source, context, page, None
        except SessionError as exc:
            failure = f"{exc}: сессия не сработала — {HOWTO}" if exc.args[0] == AUTH_LOST else str(exc)
        except FormProblem as exc:
            return exc.args[0], None, None, None, exc.screenshot
        except Exception as exc:  # noqa: BLE001 — страница могла не открыться по многим причинам
            failure = f"Страница портфолио не открылась: {exc.__class__.__name__}"
        stack.close()  # закрыть неудачный контекст и попробовать следующий источник
    return failure, None, None, None, None


def _shot_at(page, name: str, selector: str | None) -> Path | None:
    """Снимок видимой части окна, при желании — прокрутив к элементу формы."""
    try:
        if selector:
            found = page.locator(selector)
            if found.count():
                found.first.scroll_into_view_if_needed(timeout=5_000)
        else:
            page.evaluate("window.scrollTo(0, 0)")
        page.wait_for_timeout(400)
    except Exception:  # noqa: BLE001 — снимок не критичен
        pass
    return _screenshot(page, name)


def _review_shots(page, chat_id: int) -> tuple[Path | None, tuple[Path, ...]]:
    shots = [
        _shot_at(page, f"portfolio-{chat_id}-top", None),
        _shot_at(page, f"portfolio-{chat_id}-media", MEDIA_TILE),
        _shot_at(page, f"portfolio-{chat_id}-cover", CROPPER),
    ]
    return shots[0], tuple(shot for shot in shots[1:] if shot)


def _press_save(page) -> None:
    """Нажать «Сохранить» и ждать, пока окно закроется или биржа напишет, что не так.

    Клик по кнопке мог не дойти до страницы: тогда окно стоит без единого запроса записи и без
    подписей — кнопка нажимается событием. Запрос ушёл — второго нажатия не будет: оно могло бы
    сохранить пример дважды. Служебные запросы страницы (маячки защиты, «онлайн») записи не считаются."""
    sent: list[str] = []

    def _sent(request) -> None:
        path = re.sub(r"\?.*$", "", request.url.split("kwork.ru", 1)[-1] or request.url).lstrip("/")
        if request.method == "POST" and not path.startswith("%2F") and f"/{path}" not in HARMLESS_POSTS:
            sent.append(path[:60])

    page.on("request", _sent)
    save = page.locator(SAVE_BUTTON).first
    try:
        save.click(timeout=15_000)
        pressed = time.monotonic()
        deadline = pressed + SAVE_TIMEOUT_MS / 1000
        again = False
        while time.monotonic() < deadline:
            page.wait_for_timeout(1_500)
            if not page.evaluate(MODAL_OPEN_JS) or _errors(page):
                return
            if not sent and not again and time.monotonic() - pressed >= SAVE_AGAIN_SEC:
                again = True
                log.warning("окно примера: после «Сохранить» окно стоит без запроса — нажимаю событием")
                try:
                    save.evaluate(CLICK_ELEMENT_JS)
                except Exception:  # noqa: BLE001 — окно перестроилось: дальше решат подписи
                    pass
    finally:
        page.remove_listener("request", _sent)


def run_portfolio_page(
    sessions: Sessions, chat_id: int, work: SampleWork, submit: bool, images: list[Path] | None = None
) -> PublishResult:
    """Один заход с входом пользователя: нарисовать кадры, открыть окно, заполнить; submit — «Сохранить»."""
    from playwright.sync_api import sync_playwright

    with sync_playwright() as playwright, ExitStack() as stack:
        images = list(images or [])
        if not images:
            artist = playwright.chromium.launch(headless=True)
            try:
                images = art.render_work(artist, work, SCREENSHOTS / f"sample-{chat_id}-{int(time.time())}")
            except Exception as exc:  # noqa: BLE001 — без картинок окно не заполнить
                return PublishResult(False, f"Не получилось нарисовать пример: {exc.__class__.__name__}")
            finally:
                artist.close()
        failure, source, context, page, shot = _open_portfolio(stack, playwright, sessions, chat_id)
        if page is None:
            return PublishResult(False, failure, shot)
        try:
            before = set(page.evaluate(WORKS_JS))
            page.locator(OPEN_BUTTON).first.click(timeout=15_000)
            deadline = time.monotonic() + MODAL_TIMEOUT_MS / 1000
            while not page.locator(TITLE_FIELD).count() and time.monotonic() < deadline:
                page.wait_for_timeout(1_000)
            _fill_modal(page, work, images)
            if not submit:
                first, extra = _review_shots(page, chat_id)
                sessions.remember(context, page, "kwork", chat_id, source)
                return PublishResult(
                    False,
                    "Форма примера на Kwork заполнена — снимки в чате. Нажми «✅ Сохранить», и пример "
                    "уйдёт в портфолио: Kwork готовит его к показу несколько часов.",
                    first,
                    extra,
                    needs_confirm=True,
                )
            _press_save(page)
            sessions.remember(context, page, "kwork", chat_id, source)
            if not page.evaluate(MODAL_OPEN_JS):
                page.goto(PORTFOLIO_URL, wait_until="domcontentloaded", timeout=60_000)
                page.wait_for_timeout(6_000)
                fresh = set(page.evaluate(WORKS_JS)) - before
                if fresh:
                    return PublishResult(
                        True, "✅ Пример сохранён в портфолио.", _shot_at(page, "portfolio-done", None)
                    )
                return PublishResult(
                    True,
                    "Kwork закрыл окно сохранения без ошибок — похоже, пример принят. Проверь в "
                    "«Портфолио»: новой работы может не быть видно несколько часов.",
                    _shot_at(page, "portfolio-after", None),
                )
            text = (
                "Kwork не закрыл окно примера — и я ничего не отметил как сохранённое. Снимок прилагаю: "
                "возможно, биржа просит что-то ещё (например, картинку)."
            )
            if _errors(page):
                text += f"\nПодписи биржи: {_errors(page)}"
            return PublishResult(
                False,
                text,
                _shot_at(page, "portfolio-after", None),
                unconfirmed=True,
            )
        except FormProblem as exc:
            return PublishResult(False, exc.args[0], exc.screenshot or _shot_at(page, "portfolio", None))
        except Exception as exc:  # noqa: BLE001 — наверх текстом и снимком
            log.warning("окно примера не заполнилось: %s", str(exc)[:300])
            return PublishResult(
                False,
                f"Форма примера заполнялась с ошибкой: {exc.__class__.__name__}",
                _shot_at(page, "portfolio-error", None),
            )


async def prepare_sample(
    sessions: Sessions, chat_id: int, work: SampleWork, images: list[Path] | None = None
) -> PublishResult:
    """Шаг 1: заполнить окно примера и показать снимки. Без сохранения."""
    return await asyncio.to_thread(run_portfolio_page, sessions, chat_id, work, False, images)


async def save_sample(
    sessions: Sessions, chat_id: int, work: SampleWork, images: list[Path] | None = None
) -> PublishResult:
    """Шаг 2: повторить заполнение тем же примером и нажать «Сохранить» после подтверждения человека."""
    return await asyncio.to_thread(run_portfolio_page, sessions, chat_id, work, True, images)
