"""Заполнение формы создания кворка на Kwork входом самого пользователя — и публикация после подтверждения.

Форма — мастер на одной странице (kwork.ru/new): «Основное» → «Описание и файлы» → цена и срок →
«Готово». Пока человек не нажал «✅ Готово» в боте, бот ничего не публикует: он заполняет поля, снимки
уходят в чат, а Kwork по ходу дела сам сохраняет заполненное в «Черновики».
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path

from flbot.market import covers
from flbot.market.drafts import (
    BOT_TYPE,
    CATEGORY,
    CATEGORY_NAME,
    KIND,
    LANGUAGE_LABELS,
    PLATFORM_LIMIT,
    TYPE_PARENT,
)
from flbot.platforms.browser import (
    AUTH_LOST,
    HOWTO,
    SCREENSHOTS,
    SessionError,
    Sessions,
    _screenshot,
)

log = logging.getLogger(__name__)

NEW_URL = "https://kwork.ru/new"
TITLE_EDITOR = "div#editor-title.js-kwork-title-editor"
TITLE_FIELD = "#step1-name"
PARENT_SELECT = "select.js-category_parent"
PARENT_WRAPPER = ".js-category-parent-wrapper"
PARENT_NAME = "Разработка и IT"
CATEGORY_SELECT = "select[name=category_id]"
SUB_WRAPPER = ".js-category-sub-wrapper"
COVER_INPUT = "input.js-kwork-photo-input[name='first-kwork-photo[]']"
COVER_PREVIEW = ".js-first-photo-block img, .js-first-photo-block [style*=background-image]"
NEXT_BUTTON = ".js-next-step-btn:visible"
DONE_BUTTON = ".js-save-kwork:visible"
FORM_ERRORS = ".kwork-save-step__field-error:visible, .form-item__error:visible"
PRICE_CHOSEN = "#typicalPriceSelect_chosen"
DAYS_CHOSEN = "#step2_work_time_chosen"
VOLUME_EDITOR = "div#editor-service_size:visible"
EDITORS = "div.trumbowyg-editor:visible"
INSTRUCTION_MARK = "Чтобы выполнить"  # в заглушке редактора «От покупателя нужно»
FORM_VIEWPORT = {"width": 1280, "height": 1500}
STEP_TIMEOUT_MS = 40_000  # «Продолжить» сохраняет черновик — переход небыстрый
DONE_TIMEOUT_MS = 25_000
# Чем Kwork подтверждает создание кворка. Слово «модерация» на заполненной форме до нажатия не
# встречается — проверено на живой странице; «успешно» там есть только в скрытых подсказках.
SUCCESS_TEXT = re.compile(
    r"отправлен\w* на модераци|кворк[^.!?\n]{0,80}(?:успешно\s+)?(?:создан|добавлен|сохранен|сохранён)"
    r"|услуг\w*[^.!?\n]{0,80}(?:успешно\s+)?(?:создан|добавлен|опубликован)",
    re.I,
)
# Надпись, которой Kwork подтверждает создание, станет известна после первой настоящей публикации:
# её сообщает человек кнопкой «Да, стоит», и дальше бот узнаёт её сам.
_learned = {"phrase": ""}
_SUCCESS_PHRASE = re.compile(
    r"[^.!?\n]{0,60}(?:кворк|услуг\w*)[^.!?\n]{0,60}(?:создан\w*|добавлен\w*|сохран[её]н\w*|опубликован\w*)",
    re.I,
)


def learn_kwork_success(text: str) -> str:
    """Запомнить надпись, которой биржа подтвердила создание кворка. Что понял — текстом, иначе ''."""
    found = _SUCCESS_PHRASE.search(text or "")
    if not found:
        return ""
    _learned["phrase"] = re.sub(r"\s+", " ", found.group(0)).strip()[:120]
    return _learned["phrase"]


def restore_kwork_success(phrase: str) -> None:
    _learned["phrase"] = (phrase or "").strip()[:120]


# Наборы характеристик рубрики («Тип», «Вид», «Язык разработки», «Платформа»): поля с именами вида
# attribute[…]. Выбор одного набора открывает следующий; все они обязательные.
GROUPS_JS = """
() => {
  const visible = n => n && (n.offsetWidth || n.offsetHeight || n.getClientRects().length);
  const labelOf = input => (document.querySelector('label[for="' + input.id + '"]')?.innerText || '').trim();
  const groups = {};
  for (const block of
       document.querySelectorAll('.js-step .kwork-save-step__field-block[data-attribute-id]')) {
    const list = block.querySelector('.attribute-list');  // свой список блока: вложенные блоки не задеваем
    if (!list || !visible(block)) continue;
    const inputs = [...list.querySelectorAll('input[name^="attribute["]')];
    if (!inputs.length) continue;
    const title = block.querySelector('.kwork-save-step__field-label-name');
    groups[inputs[0].name] = {title: (title?.innerText || '').trim(), type: inputs[0].type,
                              max: Number(list.getAttribute('data-multiple-max-count')) || 0,
                              checked: [], options: []};
    for (const input of inputs) {
      if (input.checked) groups[inputs[0].name].checked.push(labelOf(input));
      groups[inputs[0].name].options.push({id: input.id, label: labelOf(input)});
    }
  }
  return groups;
}
"""

CLICK_JS = "(ids) => { for (const id of ids) document.getElementById(id).click(); }"

UNCHECK_JS = """
() => { let n = 0; for (const input of document.querySelectorAll('.js-step input[name^="attribute["]')) {
  if (input.checked) { input.click(); n++; } } return n; }
"""

SET_SELECT_JS = """
([selector, value]) => { const s = document.querySelector(selector); if (!s) return false;
  s.value = value; s.dispatchEvent(new Event('change', {bubbles: true})); return true; }
"""

ACTIVE_STEP_JS = """
() => [...document.querySelectorAll('.js-step')].find(s => {
  const b = s.querySelector('.js-next-step-btn'); return b && b.innerText.trim(); })?.dataset.step ?? null
"""

VALUE_JS = "(selector) => document.querySelector(selector)?.value ?? null"
HAS_OPTION_JS = """
([selector, value]) => !!document.querySelector(selector)?.querySelector('option[value="' + value + '"]')
"""
PARENT_OPTIONS_JS = r"""
(selector) => { const s = document.querySelector(selector); if (!s) return [];
  const list = [...s.options].filter(o => o.value);
  return list.map(o => ({value: o.value, text: o.text.replace(/\s+/g, ' ').trim()})); }
"""
OPTION_BY_TEXT_JS = r"""
([selector, text]) => { const s = document.querySelector(selector); if (!s) return null;
  const option = [...s.options].find(o => o.text.replace(/\s+/g, ' ').trim() === text);
  return option ? option.value : null; }
"""


@dataclass(frozen=True)
class PublishResult:
    ok: bool  # кворк поставлен
    text: str  # что случилось — для пользователя
    screenshot: Path | None = None
    extra_shots: tuple[Path, ...] = ()  # остальные снимки формы (описание, цена)
    needs_confirm: bool = False  # форма заполнена и ждёт «✅ Готово»
    unconfirmed: bool = False  # «Готово» нажали, а ответ биржи не распознан — решает человек
    after_text: str = ""  # текст страницы после нажатия — по нему учатся надписи биржи


def choose(groups: dict, draft) -> tuple[str, list[dict]] | None:
    """Первый незаполненный набор характеристик и что в нём выбрать; None — всё выбрано.

    «Тип» — ровно тот, что задуман в кворке. В остальных наборах ищем точные совпадения с кворком
    (вид, языки, платформы), затем вариант, который назван в самом тексте («WhatsApp», «Сайт»), затем
    принятый для этой рубрики («Написание и доработка», Python, Telegram), а если и их нет — первый.
    """
    text = f"{draft.title} {draft.description} {draft.instruction}".lower()
    native = getattr(draft, "category", CATEGORY_NAME) == CATEGORY_NAME  # родная рубрика — свои умолчания
    for name, group in groups.items():
        if group["checked"]:
            continue
        options = [o for o in group["options"] if "свой вариант" not in o["label"].lower()]
        if not options:
            continue
        if group.get("title") == "Тип":
            hit = [o for o in options if o["label"].strip() == draft.type]
            return name, hit or options[:1]
        limit = min(group["max"] or 3, PLATFORM_LIMIT) if group["type"] == "checkbox" else 1
        wanted: list[dict] = []
        names = [draft.kind, draft.language] if native else []
        if native:
            names += [label for language in draft.languages for label in LANGUAGE_LABELS.get(language, ())]
            if draft.type == BOT_TYPE:
                names += list(draft.platforms)
        for wanted_name in names:
            hit = [o for o in options if o["label"].strip() == wanted_name]
            if hit and hit[0] not in wanted:
                wanted.append(hit[0])
                if len(wanted) >= limit:
                    return name, wanted
        for option in options:
            if len(option["label"]) >= 3 and option["label"].lower() in text and option not in wanted:
                wanted.append(option)
                if len(wanted) >= limit:
                    return name, wanted
        if native:
            for word in (KIND, "Python", "Telegram"):
                hit = [o for o in options if o["label"].strip() == word and o not in wanted]
                if hit:
                    wanted.append(hit[0])
                    if len(wanted) >= limit:
                        break
        return name, wanted or options[:limit]
    return None


class FormProblem(Exception):
    """Форма не поддалась; текст — для человека, снимок прилагается."""

    def __init__(self, text: str, screenshot: Path | None = None) -> None:
        super().__init__(text)
        self.screenshot = screenshot


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", text.replace("\xa0", " ")).strip()


def _form_errors(page) -> str:
    try:
        found = page.locator(FORM_ERRORS)
        lines = list(dict.fromkeys(_norm(found.nth(i).inner_text()) for i in range(found.count())))
    except Exception:  # noqa: BLE001 — страница могла перестроиться
        return ""
    return "; ".join(line for line in lines if line)[:500]


def _click_next(page) -> None:
    button = page.locator(NEXT_BUTTON).filter(has_text="Продолжить")
    if not button.count():
        raise FormProblem(
            "На форме нет кнопки «Продолжить» — страница изменилась.", _screenshot(page, "kwork-new")
        )
    before = page.evaluate(ACTIVE_STEP_JS)
    button.first.click(timeout=15_000)
    deadline = time.monotonic() + STEP_TIMEOUT_MS / 1000
    while time.monotonic() < deadline:
        page.wait_for_timeout(1_500)
        if page.evaluate(ACTIVE_STEP_JS) != before:
            return
    problems = _form_errors(page)
    raise FormProblem(
        "Kwork не принял шаг формы" + (f": {problems}" if problems else "") + ".",
        _screenshot(page, "kwork-new-step"),
    )


def _set_category(
    page, wrapper: str, selector: str, text: str, value: str, name: str
) -> None:
    """Рубрика выбирается настоящим списком — тогда на снимке видно, что выбрано. Список не
    поддался — значением в самом поле: форму Kwork принимает и так."""
    if not page.evaluate(HAS_OPTION_JS, [selector, value]):
        raise FormProblem(
            f"В списке «{name}» нет рубрики «{text}» — страница изменилась.",
            _screenshot(page, "kwork-new"),
        )
    try:
        _pick_chosen(page, wrapper, rf"^\s*{re.escape(text)}\s*$", name)
    except Exception:  # noqa: BLE001 — запасной путь ниже
        log.warning("список «%s» не открылся, ставлю рубрику значением", name, exc_info=True)
    if page.evaluate(VALUE_JS, selector) != value:
        page.evaluate(SET_SELECT_JS, [selector, value])
    if page.evaluate(VALUE_JS, selector) != value:
        raise FormProblem(
            f"Рубрика «{text}» на Kwork не выбралась — страница изменилась.", _screenshot(page, "kwork-new")
        )


_rubric_parents: dict[str, tuple[str, str]] = {}  # подрубрика → (родительская рубрика, её значение)


def find_rubric(page, category: str) -> tuple[str, str, str]:
    """Где в форме лежит подрубрика: (родительская рубрика, её значение, значение подрубрики).

    Родная рубрика известна заранее. В другой подрубрики в списке нет, пока не выбрана
    родительская, — перебираем родительские, начиная с той, что подошла в прошлый раз.
    """
    if category == CATEGORY_NAME:
        return PARENT_NAME, TYPE_PARENT, CATEGORY
    parents = [_rubric_parents[category]] if category in _rubric_parents else []
    parents += [
        (item["text"], str(item["value"]))
        for item in page.evaluate(PARENT_OPTIONS_JS, PARENT_SELECT)
        if (item["text"], str(item["value"])) not in parents
    ]
    for parent_name, parent_value in parents:
        _set_category(page, PARENT_WRAPPER, PARENT_SELECT, parent_name, parent_value, "Рубрика")
        deadline = time.monotonic() + 8  # подрубрики появляются после выбора рубрики
        while time.monotonic() < deadline:
            value = page.evaluate(OPTION_BY_TEXT_JS, [CATEGORY_SELECT, category])
            if value:
                _rubric_parents[category] = (parent_name, parent_value)
                return parent_name, parent_value, str(value)
            page.wait_for_timeout(700)
    raise FormProblem(
        f"На Kwork не нашлась подрубрика «{category}» — возможно, биржа переименовала рубрики.",
        _screenshot(page, "kwork-new"),
    )


def _fill_basics(page, draft, cover: Path) -> None:
    """Шаг «Основное»: название, рубрика, характеристики, обложка."""
    page.locator(TITLE_EDITOR).first.click(timeout=15_000)
    page.keyboard.press("Control+A")
    page.keyboard.press("Delete")
    page.keyboard.type(draft.title, delay=15)
    if not page.locator(PARENT_SELECT).count():
        raise FormProblem(
            "На форме нет выбора рубрики — страница изменилась.", _screenshot(page, "kwork-new")
        )
    category = getattr(draft, "category", CATEGORY_NAME)
    parent_name, parent_value, category_value = find_rubric(page, category)
    _set_category(page, PARENT_WRAPPER, PARENT_SELECT, parent_name, parent_value, "Рубрика")
    deadline = time.monotonic() + 10  # подрубрики появляются после выбора рубрики
    while not page.evaluate(HAS_OPTION_JS, [CATEGORY_SELECT, category_value]) and time.monotonic() < deadline:
        page.wait_for_timeout(700)
    _set_category(page, SUB_WRAPPER, CATEGORY_SELECT, category, category_value, "Подрубрика")
    page.wait_for_timeout(3_000)
    if page.evaluate(UNCHECK_JS):  # от прошлого захода могло остаться отмеченным
        page.wait_for_timeout(2_000)
    for _ in range(10):
        pick = choose(page.evaluate(GROUPS_JS), draft)
        if pick is None:
            break
        page.evaluate(CLICK_JS, [option["id"] for option in pick[1]])
        page.wait_for_timeout(2_500)
    try:
        with page.expect_response(lambda r: "upload" in r.url, timeout=30_000) as waiting:
            page.locator(COVER_INPUT).first.set_input_files(str(cover))
        if not waiting.value.ok:
            raise FormProblem(
                "Kwork не принял обложку — снимок покажет почему.", _screenshot(page, "kwork-cover")
            )
    except FormProblem:
        raise
    except Exception as exc:  # noqa: BLE001 — не поймали ответа: дальше скажут подписи биржи
        log.warning("обложка: ответа о загрузке не дождались (%s)", exc.__class__.__name__)
    page.wait_for_timeout(2_500)


def _editor(page, instruction: bool):
    """Редактор описания или «От покупателя нужно»: их различает заглушка."""
    editors = page.locator(EDITORS)
    for index in range(editors.count()):
        placeholder = editors.nth(index).get_attribute("placeholder") or ""
        if (INSTRUCTION_MARK in placeholder) == instruction:
            return editors.nth(index)
    return None


def _type(page, locator, text: str, name: str) -> None:
    if locator is None:
        raise FormProblem(
            f"На форме нет поля «{name}» — страница изменилась.", _screenshot(page, "kwork-new")
        )
    locator.click()
    page.keyboard.press("Control+A")
    page.keyboard.press("Delete")
    page.keyboard.type(text, delay=4)
    page.wait_for_timeout(800)


def _plain_html(value: str) -> str:
    """Редактор хранит текст с разметкой (<p>, <br>) — сравниваем по словам, а не по тегам."""
    return _norm(re.sub(r"<[^>]+>", " ", value or ""))


def _fill_texts(page, draft) -> None:
    """Шаг «Описание и файлы». Если редактор записал не всё — это видно сразу, а не после «Готово»."""
    _type(page, _editor(page, instruction=False), draft.description, "Описание")
    _type(page, _editor(page, instruction=True), draft.instruction, "От покупателя нужно")
    for selector, text, name in (
        ("#step1-description", draft.description, "описание"),
        ("#step1-instruction", draft.instruction, "«что нужно от заказчика»"),
    ):
        if _plain_html(str(page.evaluate(VALUE_JS, selector))) != _norm(text):
            raise FormProblem(f"Kwork записал {name} не полностью.", _screenshot(page, "kwork-new-text"))


def _pick_chosen(page, container: str, pattern: str, name: str) -> str:
    """Обычный список chosen: открыть и выбрать вариант, текст которого начинается с pattern."""
    page.locator(f"{container} .chosen-single").first.click(timeout=10_000)
    page.wait_for_timeout(700)
    options = page.locator(f"{container} .chosen-results li")
    wanted = options.filter(has_text=re.compile(pattern))
    if not wanted.count():
        raise FormProblem(
            f"В списке «{name}» нет варианта {pattern!r}.", _screenshot(page, "kwork-new-price")
        )
    wanted.first.click(timeout=10_000)
    page.wait_for_timeout(1_000)
    return _norm(page.locator(f"{container} .chosen-single").first.inner_text())


def _fill_price(page, draft) -> None:
    """Объём, цена и срок — на той же странице, после «Продолжить» у описания."""
    editors = page.locator(VOLUME_EDITOR)
    _type(page, editors.first if editors.count() else None, draft.volume, "Объём услуг")
    seller = f"{draft.seller_price} ₽"
    shown = _pick_chosen(page, PRICE_CHOSEN, rf"^\s*{draft.seller_price}\D", "Стоимость 1 кворка")
    if shown != seller:
        raise FormProblem(f"Цена встала «{shown}» вместо «{seller}».", _screenshot(page, "kwork-new-price"))
    _pick_chosen(page, DAYS_CHOSEN, rf"^\s*{draft.days}\D", "Срок выполнения")


def _fill_form(page, draft, cover: Path) -> None:
    """Вся форма до кнопки «Готово»."""
    _fill_basics(page, draft, cover)
    _click_next(page)
    _fill_texts(page, draft)
    _click_next(page)
    page.wait_for_timeout(2_000)
    _fill_price(page, draft)


def _open_form(stack: ExitStack, playwright, sessions: Sessions, chat_id: int) -> tuple:
    """Страница создания кворка с входом пользователя.

    Удача — (пусто, источник, контекст, страница, None). Неудача — текст причины вместо источника
    и, если получилось снять, снимок страницы. Источники входа перебираются по очереди, пока Kwork
    не перестанет просить войти.
    """
    failure = f"нет входа на Kwork — {HOWTO}"
    for source in sessions.sources("kwork", chat_id):
        try:
            context = stack.enter_context(sessions.open_context(playwright, "kwork", chat_id, source))
            page = context.new_page()
            page.set_viewport_size(FORM_VIEWPORT)
            page.goto(NEW_URL, wait_until="domcontentloaded", timeout=60_000)
            page.wait_for_timeout(6_000)
            if "/login" in page.url or "/register" in page.url:
                raise SessionError(AUTH_LOST)
            if not page.locator(TITLE_EDITOR).count():
                raise FormProblem("Страница создания кворка не открылась.", _screenshot(page, "kwork-new"))
            return "", source, context, page, None
        except SessionError as exc:
            failure = f"{exc}: сессия не сработала — {HOWTO}" if exc.args[0] == AUTH_LOST else str(exc)
        except FormProblem as exc:
            return exc.args[0], None, None, None, exc.screenshot
        except Exception as exc:  # noqa: BLE001 — страница могла не открыться по многим причинам
            failure = f"Страница создания кворка не открылась: {exc.__class__.__name__}"
        stack.close()  # закрыть неудачный контекст и попробовать следующий источник
    return failure, None, None, None, None


def _shot_at(page, name: str, selector: str | None) -> Path | None:
    """Снимок видимой части окна, при желании — прокрутив к элементу формы."""
    try:
        if selector:
            found = page.locator(selector)
            if found.count():
                found.first.scroll_into_view_if_needed(timeout=5_000)
                page.wait_for_timeout(400)
        else:
            page.evaluate("window.scrollTo(0, 0)")
            page.wait_for_timeout(400)
    except Exception:  # noqa: BLE001 — снимок не критичен
        pass
    return _screenshot(page, name)


def _review_shots(page, tag: str) -> list[Path | None]:
    """Три кадра заполненной формы: название с обложкой, описание, цена со сроком."""
    return [
        _shot_at(page, f"kwork-{tag}-top", None),
        _shot_at(page, f"kwork-{tag}-text", EDITORS),
        _shot_at(page, f"kwork-{tag}-price", PRICE_CHOSEN),
    ]


def _kwork_created(page) -> bool:
    """Kwork подтвердил создание: ушёл со страницы формы или написал об этом."""
    if "/new" not in page.url and "/login" not in page.url:
        return True
    try:
        text = _norm(page.evaluate("() => document.body.innerText"))
    except Exception:  # noqa: BLE001 — страница могла уже уйти
        return False
    if SUCCESS_TEXT.search(text):
        return True
    return bool(_learned["phrase"] and _learned["phrase"].lower() in text.lower())


def run_kwork_page(
    sessions: Sessions, chat_id: int, draft, submit: bool, cover: Path | None = None
) -> PublishResult:
    """Один заход с входом пользователя: нарисовать обложку, заполнить форму; submit — нажать «Готово»."""
    from playwright.sync_api import sync_playwright

    with sync_playwright() as playwright, ExitStack() as stack:
        cover = cover or SCREENSHOTS / f"cover-{chat_id}-{int(time.time())}.png"
        artist = playwright.chromium.launch(headless=True)
        try:
            covers.render_cover(artist, draft, cover)
        except Exception as exc:  # noqa: BLE001 — без обложки форму не пройти
            return PublishResult(False, f"Не получилось нарисовать обложку: {exc.__class__.__name__}")
        finally:
            artist.close()
        failure, source, context, page, shot = _open_form(stack, playwright, sessions, chat_id)
        if page is None:
            return PublishResult(False, failure, shot)
        try:
            _fill_form(page, draft, cover)
            shots = _review_shots(page, f"draft-{chat_id}") if not submit else []
            if not submit:
                sessions.remember(context, page, "kwork", chat_id, source)
                return PublishResult(
                    False,
                    "Форма на Kwork заполнена — снимки в чате. Kwork уже хранит её в «Черновиках»: "
                    "нажми «✅ Готово», и кворк уйдёт на биржу.",
                    shots[0] if shots else None,
                    tuple(shot for shot in shots[1:] if shot),
                    needs_confirm=True,
                )
            done = page.locator(DONE_BUTTON)
            if not done.count():
                return PublishResult(
                    False, "На форме нет кнопки «Готово» — страница изменилась.", shots[0] if shots else None
                )
            done.first.click(timeout=15_000)
            deadline = time.monotonic() + DONE_TIMEOUT_MS / 1000
            while time.monotonic() < deadline:
                page.wait_for_timeout(1_500)
                if _kwork_created(page) or _form_errors(page):
                    break
            sessions.remember(context, page, "kwork", chat_id, source)
            if _kwork_created(page):
                return PublishResult(
                    True,
                    "✅ Кворк поставлен: теперь он проходит модерацию Kwork.",
                    _shot_at(page, "kwork-done", None),
                )
            problems = _form_errors(page)
            try:
                after = re.sub(r"\s+", " ", page.evaluate("() => document.body.innerText"))[:8000]
            except Exception:  # noqa: BLE001
                after = ""
            text = (
                "Kwork не подтвердил создание кворка — и я ничего не отметил как поставленное. "
                "Заполненное сохранено в «Черновиках»: загляни в «Мои кворки» на Kwork."
            )
            if problems:
                text += f"\nПодписи биржи: {problems}"
            return PublishResult(
                False,
                text,
                _shot_at(page, "kwork-after", None),
                unconfirmed=True,
                after_text=after,
            )
        except FormProblem as exc:
            return PublishResult(False, exc.args[0], exc.screenshot or _shot_at(page, "kwork-new", None))
        except Exception as exc:  # noqa: BLE001 — наверх текстом и снимком
            log.warning("форма кворка не заполнилась: %s", str(exc)[:300])
            return PublishResult(
                False,
                f"Форма заполнялась с ошибкой: {exc.__class__.__name__}",
                _shot_at(page, "kwork-error", None),
            )


async def prepare_kwork(sessions: Sessions, chat_id: int, draft) -> PublishResult:
    """Шаг 1: заполнить форму и показать снимки. Без публикации."""
    return await asyncio.to_thread(run_kwork_page, sessions, chat_id, draft, False)


async def publish_kwork(sessions: Sessions, chat_id: int, draft) -> PublishResult:
    """Шаг 2: повторить заполнение тем же кворком и нажать «Готово» после подтверждения человека."""
    return await asyncio.to_thread(run_kwork_page, sessions, chat_id, draft, True)
