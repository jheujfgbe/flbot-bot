"""Заполнение формы создания кворка на Kwork входом самого пользователя — и публикация после подтверждения.

Форма — мастер на одной странице (kwork.ru/new): «Основное» → «Описание и файлы» → цена и срок →
«Готово». Пока человек не нажал «✅ Готово» в боте, бот ничего не публикует: он заполняет поля, снимки
уходят в чат, а Kwork по ходу дела сам сохраняет заполненное в «Черновики».
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from contextlib import ExitStack
from dataclasses import dataclass, replace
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
    localized_title,
    russian_option_text,
    title_needs_russian,
)
from flbot.market.seller import GROUPS_JS as CABINET_GROUPS_JS
from flbot.market.seller import MANAGE_URL, parse_groups, title_key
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
# Сколько ждать ответа на «Готово». Уходить со страницы раньше, чем Kwork ответит, нельзя — запрос
# сохранения оборвётся; 27 декабря 2026 с сервера ответ пришёл с подписью об ошибке меньше чем за
# две секунды, и какая она была, в журнале не осталось: теперь подписи и ответ читаются целиком.
DONE_TIMEOUT_MS = 60_000
SAVE_WATCH = "save_kwork"  # запрос, которым форма отдаёт кворк бирже
FOOTER_ERROR = ".kwork-save-step__footer-error-wrapper:visible"  # общая ошибка — рядом с «Готово»
BUTTON_WORDS = frozenset({"Готово", "Сохранение", "Продолжить", "Далее"})
CABINET_DATA_SEC = 20  # сколько ждать список услуг в кабинете продавца
# Клик по кнопке может не дойти до страницы (сервер, 27.12.2026: не открывались списки и окна).
# «Продолжить»: шаг не сменился — нажать ещё раз событием. «Готово»: событием — только если запрос
# сохранения вообще не ушёл; ушёл — ждать ответа, второй запрос мог бы создать кворк дважды.
CLICK_ELEMENT_JS = "element => element.click()"
STEP_AGAIN_SEC = 12
DONE_AGAIN_SEC = 10
ANSWER_GRACE_SEC = 4  # после ответа биржи без подписей — столько времени показать результат на странице
# Ожидание одного действия на форме. 25 декабря 2026 первый настоящий заход с сервера оборвался на
# «Форма заполнялась с ошибкой: TimeoutError», и одиннадцать кворков владельца остались ждать: с
# сервера за пределами России Kwork отвечает медленнее, чем с домашнего компьютера, где форма
# проверялась, — а на шагах стояли ожидания в 5–15 секунд.
ACTION_TIMEOUT_MS = 45_000
PAGE_READY_MS = 30_000  # сколько ждать, пока форма появится на странице после перехода
# Клик по варианту открытого списка chosen: вариант уже найден, ждать долго смысла нет — не вышел,
# выбираем событием (25 декабря 2026: с сервера «2800 ₽» в списке стоимости не нажался за 10 секунд).
OPTION_CLICK_MS = 12_000
DROP_OPEN_JS = "(container) => !!document.querySelector(container)?.classList.contains('chosen-with-drop')"
MOUSEUP_JS = (
    "element => element.dispatchEvent(new MouseEvent('mouseup', {bubbles: true, cancelable: true, "
    "view: window}))"
)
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
  return [...s.querySelectorAll('.js-next-step-btn')].some(b =>
    b.getClientRects().length && getComputedStyle(b).visibility === 'visible' &&
    b.innerText.includes('Продолжить')); })?.dataset.step ?? null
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
# Подрубрика и отмеченные характеристики — по ним биржа решает, положены ли кворку пакеты
RUBRIC_JS = """
() => [document.querySelector('select[name=category_id]')?.value ?? '',
       ...[...document.querySelectorAll('.js-step input[name^="attribute["]:checked')].map(n => n.id)]
  .join('|')
"""
# Рубрики, которым биржа отказала в пакетах уже после «Готово»: в этой работе бота таким кворкам
# форма не предлагается с тремя пакетами — заход с ними оставлял бы черновик и минуту ожидания.
_rubrics_without_packages: set[str] = set()


def _rubric_of(page) -> str:
    """Какая подрубрика и характеристики стоят на форме; пусто — страница перестроилась."""
    try:
        return str(page.evaluate(RUBRIC_JS))
    except Exception:  # noqa: BLE001 — рубрику не опознать: решит сама биржа
        return ""


@dataclass(frozen=True)
class PublishResult:
    ok: bool  # кворк поставлен
    text: str  # что случилось — для пользователя
    screenshot: Path | None = None
    extra_shots: tuple[Path, ...] = ()  # остальные снимки формы (описание, цена)
    needs_confirm: bool = False  # форма заполнена и ждёт «✅ Готово»
    unconfirmed: bool = False  # «Готово» нажали, а ответ биржи не распознан — решает человек
    after_text: str = ""  # текст страницы после нажатия — по нему учатся надписи биржи
    note: str = ""  # чем биржа ответила на сохранение — для журнала, словами самой биржи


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
        if not native and draft.category == "Создание сайта":
            subject = f"{draft.title} {draft.description}".casefold()
            cms = "Wordpress" if "wordpress" in subject else "Tilda" if "tilda" in subject else "HTML"
            field = " ".join(group.get("title", "").split()).casefold()
            php = cms == "Wordpress" or re.search(r"\bphp\b", subject)
            labels = {
                "тип": "Новый сайт",
                "вид": "Визитка" if "визитк" in subject else "Лендинг",
                "cms": cms,
                "язык разработки": "PHP" if php else "JavaScript",
                "интерфейс на javascript": "Да",
                "фреймворк php": "Без фреймворка",
                "фреймворк javascript": "Без фреймворка",
                "используется css": "Да",
                "фреймворк css": "Без фреймворка",
                "база данных": "Предусмотрена" if cms == "Wordpress" else "Не предусмотрена",
                "тип бд": "MySQL",
            }
            if field in labels:
                hit = [o for o in options if o["label"].strip().casefold() == labels[field].casefold()]
                if hit:
                    return name, hit[:1]
                if field == "язык разработки" and cms != "Wordpress":
                    php = [o for o in options if o["label"].strip() == "PHP"]
                    if php and "форм" in subject and cms == "HTML":
                        return name, php[:1]
                raise FormProblem(f"Не найден вариант «{labels[field]}» для поля «{field}».")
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


class FormStep(Exception):
    """Шаг формы не дождался ответа Kwork (таймаут, страница ушла): (какой шаг, сама ошибка).

    Отличается от FormProblem: там форма изменилась или биржа не принимает текст — повторять
    бессмысленно, а здесь повтор с чистой страницы обычно проходит.
    """

    def __init__(self, step: str, error: BaseException, screenshot: Path | None = None) -> None:
        super().__init__(step)
        self.step = step
        self.error = error
        self.screenshot = screenshot


class PackagesRefused(FormStep):
    """Kwork уже после «Готово» отказал самим пакетам: этой рубрике они не положены. Кворка нет
    (кабинет сверен) — второй заход ставит его одним пакетом, как и при любом отказе пакетов.
    rubric — подрубрика с характеристиками: следующему кворку этой рубрики пакеты не предлагаются."""

    def __init__(
        self, step: str, error: BaseException, screenshot: Path | None = None, rubric: str = ""
    ) -> None:
        super().__init__(step, error, screenshot)
        self.rubric = rubric


def _step(page, name: str, action, /, *args):
    """Один шаг формы — с именем: что именно не дождалось, видно в сообщении и в журнале."""
    started = time.monotonic()
    try:
        return action(page, *args)
    except FormProblem:
        raise
    except Exception as exc:  # noqa: BLE001 — таймаут или страница ушла: повтор с новой страницы
        log.warning(
            "форма кворка: шаг «%s» не выполнился за %.0f с: %s",
            name,
            time.monotonic() - started,
            str(exc),  # целиком: Playwright пишет после первой строки, какой элемент ждали и почему не дошёл
        )
        raise FormStep(name, exc, _screenshot(page, "kwork-step")) from exc
    finally:
        log.info("форма кворка: шаг «%s» — %.0f с", name, time.monotonic() - started)


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", text.replace("\xa0", " ")).strip()


def _form_errors(page) -> str:
    try:
        found = page.locator(FORM_ERRORS)
        lines = list(dict.fromkeys(_norm(found.nth(i).inner_text()) for i in range(found.count())))
    except Exception:  # noqa: BLE001 — страница могла перестроиться
        return ""
    return "; ".join(line for line in lines if line)[:500]


def _footer_error(page) -> str:
    """Ошибка сохранения, которую Kwork пишет не у поля, а рядом с кнопкой «Готово»."""
    try:
        found = page.locator(FOOTER_ERROR)
        lines = [
            _norm(line)
            for i in range(found.count())
            for line in found.nth(i).inner_text().splitlines()
        ]
    except Exception:  # noqa: BLE001 — страница могла перестроиться
        return ""
    return "; ".join(line for line in dict.fromkeys(lines) if line and line not in BUTTON_WORDS)[:300]


def _response_note(response) -> str:
    """Чем Kwork ответил на сохранение: статус, тип тела и слова об ошибке — без идентификаторов
    и без данных кворка (в журнале они ни к чему)."""
    try:
        kind = (response.headers.get("content-type") or "").split(";")[0].strip().lower()
        note = f"HTTP {response.status}, {kind or 'без типа'}"
        if "json" in kind:
            note += _json_note(response.text()[:6000])
        elif "html" in kind:
            title = re.search(r"<title[^>]*>(.*?)</title>", response.text()[:5000], re.I | re.S)
            note += "; заголовок страницы: " + (_norm(title.group(1))[:80] if title else "нет")
    except Exception as exc:  # noqa: BLE001 — тело могло не дойти
        note += f"; тело не прочиталось ({exc.__class__.__name__})"
    return note


def _json_note(body: str) -> str:
    """Из ответа биржи — только «успех/не успех» и слова об ошибке из обычных ключей."""
    try:
        data = json.loads(body)
    except ValueError:
        return "; не JSON: " + re.sub(r"\d{7,}", "<n>", _norm(body))[:200]
    if not isinstance(data, dict):
        return ""
    if data.get("success"):
        return "; success: true"
    said = [f"success: {data['success']}"] if "success" in data else []
    return "; " + " | ".join(dict.fromkeys(said + _json_errors(data)))[:500]


def _json_errors(data: dict) -> list[str]:
    """Слова об ошибке из обычных ключей ответа биржи — без идентификаторов, без повторов."""
    said: list[str] = []

    def walk(value) -> None:
        if isinstance(value, dict):
            for item in value.values():
                walk(item)
        elif isinstance(value, list):
            for item in value[:8]:
                walk(item)
        elif value is not None and not isinstance(value, bool):
            said.append(re.sub(r"\d{7,}", "<n>", str(value))[:160])

    for key in ("errors", "error", "message", "error_text", "msg"):
        if key in data:
            walk(data[key])
    return list(dict.fromkeys(said))


PACKAGES_REFUSED = re.compile(r"пакет\w*\s+недоступн", re.I)


def _refused_packages(answers) -> str:
    """Kwork после «Готово» отказал из-за самих пакетов: «Пакеты недоступны для выбранной рубрики и
    классификаций» — сколько ни заполняй, ответ тот же, а одним пакетом кворк проходит. Слова биржи
    или пусто (биржа такого не говорила)."""
    for answer in reversed(answers[-2:]):
        try:
            if "json" not in (answer.headers.get("content-type") or "").lower():
                continue
            data = json.loads(answer.text()[:6000])
        except Exception:  # noqa: BLE001 — тело могло не дойти
            continue
        if isinstance(data, dict) and not data.get("success"):
            for line in _json_errors(data):
                if PACKAGES_REFUSED.search(line):
                    return line
    return ""


def _placed_in_cabinet(page, title: str):
    """Стоит ли кворк с таким названием среди услуг продавца — сверка в кабинете после «Готово».

    Биржа не подтвердила создание понятными словами — заглянем в список услуг: кворк там есть,
    значит поставлен, и спрашивать человека не о чем. Кабинет не открылся — None: решает человек,
    как и раньше."""
    wanted = title_key(title)
    if not wanted:
        return None
    raw, deadline = None, time.monotonic() + CABINET_DATA_SEC
    try:
        page.goto(MANAGE_URL, wait_until="domcontentloaded", timeout=60_000)
        while raw in (None, "null") and time.monotonic() < deadline:
            raw = page.evaluate(CABINET_GROUPS_JS)
            if raw in (None, "null"):
                page.wait_for_timeout(1_000)
    except Exception as exc:  # noqa: BLE001 — кабинет не открылся: вопрос остаётся человеку
        log.warning("кабинет продавца после «Готово» не прочитался: %s", str(exc)[:200])
        return None
    if raw in (None, "null"):
        return None
    return next((made for made in parse_groups(raw) if title_key(made.title) == wanted), None)


def _click_next(page) -> None:
    button = page.locator(NEXT_BUTTON).filter(has_text="Продолжить")
    if not button.count():
        raise FormProblem(
            "На форме нет кнопки «Продолжить» — страница изменилась.", _screenshot(page, "kwork-new")
        )
    before = page.evaluate(ACTIVE_STEP_JS)
    pressed = time.monotonic()
    button.first.click(timeout=ACTION_TIMEOUT_MS)
    deadline = pressed + STEP_TIMEOUT_MS / 1000
    again = False
    while time.monotonic() < deadline:
        page.wait_for_timeout(1_500)
        current = page.evaluate(ACTIVE_STEP_JS)
        if current and current != before:
            return
        if not current and page.locator(DONE_BUTTON).count():
            return
        if not current:
            continue
        if not again and time.monotonic() - pressed >= STEP_AGAIN_SEC:
            again = True  # шаг стоит на месте — клик, похоже, не дошёл до страницы
            log.warning("форма кворка: после «Продолжить» шаг не сменился — нажимаю событием")
            try:
                button.first.evaluate(CLICK_ELEMENT_JS)
            except Exception:  # noqa: BLE001 — страница перестроилась: дальше скажут подписи
                pass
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
    Кворки, придуманные до рубрик (декабрь 2026, пустое поле), встают в родную: иначе очередь
    авто-постановки останавливается на первом таком и не доходит до остальных.
    """
    if not category.strip() or category == CATEGORY_NAME:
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
    if title_needs_russian(draft.title):
        raise FormProblem("Измените название кворка. Kwork требует минимум 35% русского текста.")
    editor = page.locator(TITLE_EDITOR).first
    editor.click(timeout=ACTION_TIMEOUT_MS)
    page.keyboard.press("Control+A")
    page.keyboard.press("Delete")
    page.keyboard.insert_text(draft.title)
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
    # WordPress раскрывает ещё одно обязательное поле после выбора базы.
    previous = None
    for _ in range(20):
        pick = choose(page.evaluate(GROUPS_JS), draft)
        if pick is None:
            break
        if pick == previous:
            raise FormProblem(f"Не удалось выбрать поле «{pick[0]}».")
        previous = pick
        page.evaluate(CLICK_JS, [option["id"] for option in pick[1]])
        page.wait_for_timeout(2_500)
    else:
        raise FormProblem("Проверьте обязательные поля рубрики на Kwork.")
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
    # При обновлении рубрики редактор иногда перерисовывается.
    if title_key(editor.inner_text()) != title_key(draft.title):
        editor.fill(draft.title, timeout=ACTION_TIMEOUT_MS)
        editor.blur()
        if title_key(editor.inner_text()) != title_key(draft.title):
            raise FormProblem("Kwork не сохранил полное название кворка. Проверьте черновик.")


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


_MARKUP_TAGS = re.compile(  # пометки внутри слова: проверка правописания биржи, ссылки, выделение
    r"</?(?:word-error|span|a|b|strong|i|em|u|s|strike|code|sup|sub|font|mark)(?:\s[^>]*)?>", re.I
)


def _plain_html(value: str) -> str:
    """Редактор хранит текст с разметкой (<p>, <br>) — сравниваем по словам, а не по тегам.

    Пометки внутри текста убираются нацело, а не пробелом: проверка правописания биржи обёртывает
    «незнакомое» слово в <word-error>, и 27 декабря 2026 «фотохостингов» получило пробел перед
    точкой — бот решил, что описание записалось не полностью, и кворк трижды не ставился."""
    text = _MARKUP_TAGS.sub("", value or "")
    return _norm(re.sub(r"<[^>]+>", " ", text))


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
    """Обычный список chosen: открыть и выбрать вариант, текст которого начинается с pattern.

    Клик по варианту может не выполниться, хотя список открыт и вариант найден: 25 декабря 2026 с
    сервера оба захода владельца остановились на «2800 ₽» в списке стоимости — Locator.click не прошёл
    за 10 секунд. Поэтому клик по варианту ждёт недолго и, не выйдя, заменяется событием mouseup прямо
    в вариант: chosen выбирает вариант именно по нему. Результат проверяют вызывающие — по тому, что
    встало в поле списка.
    """
    page.locator(f"{container} .chosen-single").first.click(timeout=ACTION_TIMEOUT_MS)
    page.wait_for_timeout(700)
    options = page.locator(f"{container} .chosen-results li")
    wanted = options.filter(has_text=re.compile(pattern))
    if not wanted.count():
        raise FormProblem(
            f"В списке «{name}» нет варианта {pattern!r}.", _screenshot(page, "kwork-new-price")
        )
    try:
        wanted.first.click(timeout=OPTION_CLICK_MS)
    except Exception as exc:  # noqa: BLE001 — вариант есть, клик не прошёл: выбрать событием
        # ошибка целиком: Playwright пишет после первой строки, чего именно не дождался клик
        log.warning("список «%s»: клик по варианту не прошёл — выбираю событием: %s", name, str(exc))
        page.wait_for_timeout(500)
        if not page.evaluate(DROP_OPEN_JS, container):  # список мог закрыться, пока клик пытались
            page.locator(f"{container} .chosen-single").first.click(timeout=ACTION_TIMEOUT_MS)
            page.wait_for_timeout(700)
            wanted = page.locator(f"{container} .chosen-results li").filter(has_text=re.compile(pattern))
        wanted.first.evaluate(MOUSEUP_JS)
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
    shown = _pick_chosen(page, DAYS_CHOSEN, rf"^\s*{draft.days}\D", "Срок выполнения")
    if not re.match(rf"\s*{draft.days}\D", shown):
        raise FormProblem(
            f"Срок встал «{shown}» вместо {draft.days} дн.", _screenshot(page, "kwork-new-price")
        )


# Три пакета кворка: «Эконом», «Стандарт», «Бизнес». Ключи и заглавные — как в самой форме: описания и
# сроки по ключу, в id цен ключ с заглавной буквы. Своих опций биржа даёт не больше трёх.
BUNDLE_SWITCH = "bundle-switch"  # checkbox «1 пакет / 3 пакета»; его подпись невидима — щёлкаем поле
BUNDLE_EDITOR = "#editor-bundle-{key}-description"
BUNDLE_STORED = "#bundle-{key}-description"
BUNDLE_DAYS = "#bundle-{key}-days"
BUNDLE_PRICE = "#price{Key}Select"
BUNDLE_PRICE_CHOSEN = "#price{Key}Select_chosen"
BUNDLE_TABLE = "div.js-kwork-save-bundle"
BUNDLE_ERRORS = ".js-bundle-errors .kwork-save-step__field-value_error:visible"
OPTION_ADD = ".js-bundle-item__field_add-custom"
OPTION_MODAL = ".add-package-extra-modal"
OPTION_NAME = 'input[placeholder="Введите название опции"]'
OPTION_HINT = 'input[placeholder="Введите подсказку для покупателя"]'
OPTION_SAVE = "button.kw-button--green"
OPTION_SAVE_ACTIVE_JS = """
() => { const button = document.querySelector('.add-package-extra-modal button.kw-button--green');
  return !!button && !button.classList.contains('kw-button--inactive'); }
"""
OPEN_MODAL_MS = 10_000  # сколько ждать окно опции после клика, прежде чем открыть его событием
BUNDLE_KEY = {"standard": "Standard", "medium": "Medium", "premium": "Premium"}

CHECKED_JS = "(selector) => document.querySelector(selector)?.checked ?? null"
DISABLED_JS = "(selector) => !!document.querySelector(selector)?.disabled"
OPTION_NAMES_JS = (
    "() => [...document.querySelectorAll('.js-add-bundle-extra-fields "
    "input[name^=\"bundle_custom_extra_name\"]')].map((input) => input.value)"
)
TICK_OPTIONS_JS = """
(levels) => {
  // levels — по строке своих опций: [в «Эконом», в «Стандарт», в «Бизнес»]; возвращаем, что стоит
  const out = [];
  const rows = [...document.querySelectorAll('.js-bundle-extras tr.js-bundle-parent')];
  rows.forEach((row, index) => {
    ['standard', 'medium', 'premium'].forEach((key, column) => {
      const box = row.querySelector('.js-bundle-' + key + ' input[type=checkbox]');
      if (!box) { out.push([index, key, null]); return; }
      const wanted = index < levels.length && !!levels[index][column];
      if (box.checked !== wanted) box.click();
      out.push([index, key, box.checked]);
    });
  });
  return out;
}
"""


def _bundle_errors(page) -> str:
    try:
        found = page.locator(BUNDLE_ERRORS)
        lines = list(dict.fromkeys(_norm(found.nth(i).inner_text()) for i in range(found.count())))
    except Exception:  # noqa: BLE001 — страница могла перестроиться
        return ""
    return "; ".join(line for line in lines if line)[:500]


def _typed(locator) -> str:
    """Что сейчас в поле; прочесть не вышло — значение, которое ни с чем не совпадёт."""
    try:
        return _norm(locator.input_value())
    except Exception:  # noqa: BLE001
        return "\x00"


def _add_option(page, name: str, hint: str) -> None:
    """Своя опция пакетов через окно «Добавление опции»: название, вид «Галка», подсказка, «Добавить».

    Биржа проверяет текст опции у себя (плохие слова, опечатки) и при замечании окно не закрывает:
    тогда пробуем без подсказки, не приняла и так — говорим, что именно она пишет."""
    add = page.locator(OPTION_ADD)
    add.first.scroll_into_view_if_needed(timeout=ACTION_TIMEOUT_MS)
    add.first.click(timeout=ACTION_TIMEOUT_MS)
    modal = page.locator(OPTION_MODAL)
    content = modal.locator(".k-modal-content").first
    try:
        content.wait_for(state="visible", timeout=OPEN_MODAL_MS)
    except Exception:  # noqa: BLE001 — клик не дошёл: окно открывается и событием
        log.warning("окно «Добавление опции» после клика не открылось — открываю событием")
        add.first.evaluate(CLICK_ELEMENT_JS)
        content.wait_for(state="visible", timeout=ACTION_TIMEOUT_MS)
    name_field = modal.locator(OPTION_NAME)
    name_field.click(timeout=ACTION_TIMEOUT_MS)
    page.keyboard.type(name, delay=25)
    if _typed(name_field) != name.strip():
        log.warning("окно опции: название не записалось через клавиатуру — ввожу в само поле")
        name_field.fill(name)
    for attempt_hint in (hint, ""):
        field = modal.locator(OPTION_HINT)
        field.click(timeout=ACTION_TIMEOUT_MS)
        page.keyboard.press("Control+A")
        page.keyboard.press("Delete")
        if attempt_hint:
            page.keyboard.type(attempt_hint, delay=12)
        if _typed(field) != attempt_hint.strip():
            field.fill(attempt_hint)
        page.wait_for_timeout(600)
        # «Добавить» активна, только когда биржа увидела текст в полях; с сервера 27.12.2026 кнопка
        # так и осталась серой — клик по ней ждал 45 секунд и обрывал шаг пакетов
        try:
            page.wait_for_function(OPTION_SAVE_ACTIVE_JS, timeout=ACTION_TIMEOUT_MS)
        except Exception as exc:  # noqa: BLE001 — поля не заполнились или биржа молчит
            raise FormProblem(
                "Kwork не включает кнопку «Добавить» в окне опции пакетов"
                + (f": {_norm(modal.inner_text())[-200:]}" if modal.count() else "")
                + ".",
                _screenshot(page, "kwork-option"),
            ) from exc
        modal.locator(OPTION_SAVE).first.click(timeout=ACTION_TIMEOUT_MS)
        try:
            # биржа проверяет текст опции у себя и только потом закрывает окно — с сервера это долго
            modal.locator(".k-modal-content").first.wait_for(state="hidden", timeout=ACTION_TIMEOUT_MS)
            page.wait_for_timeout(800)
            return
        except Exception:  # noqa: BLE001 — окно открыто: читаем, что пишет биржа
            if not attempt_hint:
                break
    try:
        said = _norm(modal.inner_text())[:300]
        modal.locator(".k-modal-content__header-close").first.click(timeout=ACTION_TIMEOUT_MS)
    except Exception:  # noqa: BLE001
        said = ""
    raise FormProblem(
        f"Kwork не принял опцию пакетов «{name}»" + (f": {said}" if said else "") + ".",
        _screenshot(page, "kwork-option"),
    )


def _fill_packages(page, draft) -> bool:
    """Три пакета: описания, сроки, цены и свои опции. False — рубрика держит кворк в одном пакете
    (переключатель закрыт), и это не ошибка. Пакеты не встали — FormProblem со снимком."""
    if not page.locator(f"#{BUNDLE_SWITCH}").count() or page.evaluate(DISABLED_JS, f"#{BUNDLE_SWITCH}"):
        return False
    page.evaluate(CLICK_JS, [BUNDLE_SWITCH])
    page.wait_for_timeout(2_500)
    if not page.evaluate(CHECKED_JS, f"#{BUNDLE_SWITCH}"):
        return False
    for package in draft.packages:
        editor = page.locator(BUNDLE_EDITOR.format(key=package.key))
        _type(page, editor, package.text, f"пакет «{package.title}»")
        stored = str(page.evaluate(VALUE_JS, BUNDLE_STORED.format(key=package.key)))
        if _plain_html(stored) != _norm(package.text):
            raise FormProblem(
                f"Kwork записал описание пакета «{package.title}» не полностью.",
                _shot_at(page, "kwork-packages", BUNDLE_TABLE),
            )
        page.evaluate(SET_SELECT_JS, [BUNDLE_DAYS.format(key=package.key), str(package.days)])
    page.wait_for_timeout(1_500)
    for package in draft.packages:
        key = BUNDLE_KEY[package.key]
        _pick_chosen(
            page,
            BUNDLE_PRICE_CHOSEN.format(Key=key),
            rf"^\s*{package.seller_price}(?!\d)",
            f"цена пакета «{package.title}»",
        )
        if str(page.evaluate(VALUE_JS, BUNDLE_PRICE.format(Key=key))) != str(package.price):
            raise FormProblem(
                f"Цена пакета «{package.title}» не встала.", _shot_at(page, "kwork-packages", BUNDLE_TABLE)
            )
    for option in draft.options:
        _add_option(page, option.name, option.hint)
    page.wait_for_timeout(1_500)
    names = page.evaluate(OPTION_NAMES_JS)
    wanted = [list(option.levels) for option in draft.options]
    if [name.strip() for name in names] != [option.name for option in draft.options]:
        raise FormProblem(
            "Kwork записал свои опции пакетов не так: " + "; ".join(str(name) for name in names[:4]),
            _shot_at(page, "kwork-packages", BUNDLE_TABLE),
        )
    ticks = page.evaluate(TICK_OPTIONS_JS, wanted)
    page.wait_for_timeout(2_000)
    columns = ["standard", "medium", "premium"]
    wrong = [tick for tick in ticks if tick[2] is not wanted[tick[0]][columns.index(tick[1])]]
    errors = _bundle_errors(page)
    if wrong or errors:
        raise FormProblem(
            "Kwork не принимает пакеты кворка"
            + (f": {errors}" if errors else "")
            + (f"; опций отмечено не так: {len(wrong)}" if wrong else "")
            + ".",
            _shot_at(page, "kwork-packages", BUNDLE_TABLE),
        )
    return True


PACKAGES_STEP = "три пакета"
ONE_BUNDLE_STEP = "один пакет «Эконом»"
# Рубрика пакетного оформления («Создание сайта»): полей объёма, цены и срока нет — кворк оформляется
# пакетом даже в одном варианте, всё лежит в колонке «Эконом» (27.12.2026 бот останавливался здесь
# с «На форме нет поля «Объём услуг»», и пять кворков владельца не ставились)
BUNDLE_ONLY_JS = """
() => { const shown = n => !!n && !!(n.offsetWidth || n.offsetHeight);
  const single = document.getElementById('typicalPriceSelect')?.closest('.kwork-save-step__field-block');
  return !shown(single) && shown(document.getElementById('editor-bundle-standard-description')); }
"""
# Готовые опции рубрики в колонке «Эконом»: отмечаются те, о которых говорит сам кворк (по основе
# слова — 4 буквы, чтобы «форму» находила «Форма»; короткие латинские вроде CMS — целиком), ни про
# одну не сказал — первая: биржа ждёт в пакете хотя бы одну опцию. Вернутся подписи отмеченных.
# Проверяется настоящим движком (tests/test_form_js_syntax.py): 27.12.2026 опечатка в скобках прошла
# фальшивую страницу тестов и упала на настоящей форме.
READY_OPTIONS_JS = """
(text) => { const lower = s => (s || '').toLowerCase();
  const stems = t => [...new Set((lower(t).match(/[а-яёa-z]{4,}/g)) || [])].map(w => w.slice(0, 4));
  const shorts = t => [...new Set((lower(t).match(/\\b[a-z]{2,3}\\b/g)) || [])];
  const known = new Set(stems(text)); const said = lower(text); const ticked = [];
  for (const row of document.querySelectorAll('.js-bundle-extras tr')) {
    const label = row.querySelector('.bundle-item__field_header label');
    const box = row.querySelector('td.js-bundle-standard input[type=checkbox]');
    if (!label || !box || box.checked || box.disabled) continue;
    const words = stems(label.innerText);
    const brief = shorts(label.innerText);
    const speaks = words.length + brief.length > 0 && words.every(w => known.has(w))
                   && brief.every(w => said.includes(w));
    if (speaks) { box.click(); ticked.push(label.innerText.trim()); }
  }
  if (!ticked.length) {
    const first = document.querySelector('.js-bundle-extras tr td.js-bundle-standard input[type=checkbox]');
    if (first && !first.checked && !first.disabled) { first.click(); ticked.push('первая по списку'); }
  }
  return ticked; }
"""


def _bundle_only(page) -> bool:
    """Рубрика пакетного оформления: один кворк здесь тоже оформляется как пакет «Эконом»."""
    try:
        return bool(page.evaluate(BUNDLE_ONLY_JS))
    except Exception:  # noqa: BLE001 — страница перестроилась: дальше решат шаги обычной формы
        return False


def _fill_one_bundle(page, draft) -> bool:
    """Один пакет в рубрике пакетного оформления: описание, срок и цена — в колонке «Эконом», из
    готовых опций рубрики отмечены те, о которых говорит сам кворк. Всегда False: кворк — одним пакетом."""
    package = draft.packages[0] if draft.packages else None
    text = russian_option_text(
        package.text if package else draft.description, 120, "1 сайт"
    )
    days = package.days if package else draft.days
    price = package.price if package else draft.price
    seller = package.seller_price if package else draft.seller_price
    key = "standard"
    _type(page, page.locator(BUNDLE_EDITOR.format(key=key)), text, "пакет «Эконом»")
    stored = str(page.evaluate(VALUE_JS, BUNDLE_STORED.format(key=key)))
    if _plain_html(stored) != _norm(text):
        raise FormProblem(
            "Kwork записал описание пакета «Эконом» не полностью.",
            _shot_at(page, "kwork-packages", BUNDLE_TABLE),
        )
    page.evaluate(SET_SELECT_JS, [BUNDLE_DAYS.format(key=key), str(days)])
    page.wait_for_timeout(1_500)
    _pick_chosen(
        page,
        BUNDLE_PRICE_CHOSEN.format(Key=BUNDLE_KEY[key]),
        rf"^\s*{seller}(?!\d)",
        "стоимость кворка",
    )
    if str(page.evaluate(VALUE_JS, BUNDLE_PRICE.format(Key=BUNDLE_KEY[key]))) != str(price):
        raise FormProblem("Цена кворка не встала.", _shot_at(page, "kwork-packages", BUNDLE_TABLE))
    ticked = page.evaluate(READY_OPTIONS_JS, f"{draft.title} {draft.description}")
    log.info("рубрика пакетного оформления: готовых опций в «Эконом» отмечено %d", len(ticked))
    page.wait_for_timeout(1_500)
    errors = _bundle_errors(page)
    if errors:
        raise FormProblem(
            f"Kwork не принимает пакет кворка: {errors}.", _shot_at(page, "kwork-packages", BUNDLE_TABLE)
        )
    return False


def _fill_form(page, draft, cover: Path, packages: bool = True) -> bool:
    """Вся форма до кнопки «Готово»; True — кворк стоит тремя пакетами, False — одним.

    packages=False — шаг пакетов пропущен: так форму ставят вторым заходом, когда с пакетами Kwork
    не дождался. Каждый шаг назван по имени — какое ожидание сорвалось, видно в сообщении.
    Не дождался — FormStep: это повторимо с чистой страницы.
    """
    _step(page, "название, рубрика и обложка", _fill_basics, draft, cover)
    _step(page, "переход к описанию", _click_next)
    _step(page, "описание", _fill_texts, draft)
    _step(page, "переход к цене", _click_next)
    page.wait_for_timeout(2_000)
    if _bundle_only(page):
        return _step(page, ONE_BUNDLE_STEP, _fill_one_bundle, draft)
    _step(page, "объём, цена и срок", _fill_price, draft)
    if not packages or _rubric_of(page) in _rubrics_without_packages:
        return False  # этой рубрике биржа в пакетах уже отказала — сразу одним
    try:
        return _step(page, PACKAGES_STEP, _fill_packages, draft)
    except FormProblem as refused:
        # Пакеты биржа не приняла (забраковала опцию, сроки не сошлись) — кворк на бирже важнее трёх
        # пакетов: второй заход поставит его одним пакетом и скажет об этом, а не оставит ждать.
        raise FormStep(PACKAGES_STEP, refused, refused.screenshot) from refused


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
            page.set_default_timeout(ACTION_TIMEOUT_MS)
            page.set_default_navigation_timeout(90_000)
            page.goto(NEW_URL, wait_until="domcontentloaded", timeout=90_000)
            page.wait_for_timeout(6_000)
            if "/login" in page.url or "/register" in page.url:
                raise SessionError(AUTH_LOST)
            try:  # форма собирается скриптами после загрузки — с сервера это не секунда
                page.locator(TITLE_EDITOR).first.wait_for(state="attached", timeout=PAGE_READY_MS)
            except Exception:  # noqa: BLE001 — так и не появилась: снимок скажет, что там
                log.warning("форма кворка не появилась на странице за %d с", PAGE_READY_MS // 1000)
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


def _review_shots(page, tag: str, packed: bool = False) -> list[Path | None]:
    """Кадры заполненной формы: название с обложкой, описание, цена со сроком, пакеты с опциями."""
    shots = [
        _shot_at(page, f"kwork-{tag}-top", None),
        _shot_at(page, f"kwork-{tag}-text", EDITORS),
        _shot_at(page, f"kwork-{tag}-price", PRICE_CHOSEN),
    ]
    if packed:
        shots.append(_shot_at(page, f"kwork-{tag}-packages", BUNDLE_TABLE))
    return shots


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
    """Один заход с входом пользователя: нарисовать обложку, заполнить форму; submit — нажать «Готово».

    Форма не дождалась ответа Kwork — второй заход тем же кворком с чистой страницы и одним пакетом:
    кворк на бирже важнее трёх пакетов, а шаг с пакетами самый долгий (окна опций ждут, пока биржа
    проверит текст). Не дождался и он — сказано, на каких шагах остановились оба захода.
    """
    from playwright.sync_api import sync_playwright

    with sync_playwright() as playwright:
        cover = cover or SCREENSHOTS / f"cover-{chat_id}-{int(time.time())}.png"
        artist = playwright.chromium.launch(headless=True)
        try:
            covers.render_cover(artist, draft, cover)
        except Exception as exc:  # noqa: BLE001 — без обложки форму не пройти
            return PublishResult(False, f"Не получилось нарисовать обложку: {exc.__class__.__name__}")
        finally:
            artist.close()
        first = ""  # на каком шаге остановился первый заход — скажем, если и второй не выйдет
        why = ONE_PACKAGE_NOTE  # чем объяснить владельцу один пакет вместо трёх
        for packages in (True, False):
            with ExitStack() as stack:  # неудачный заход закрывает свою страницу, второй — с новой
                failure, source, context, page, shot = _open_form(stack, playwright, sessions, chat_id)
                try:
                    if page is None and failure.startswith(AUTH_LOST):
                        return PublishResult(False, failure, shot)
                    if page is None:
                        raise FormStep(OPEN_STEP, RuntimeError(failure), shot)
                    done = _complete_form(
                        page, context, source, sessions, chat_id, draft, cover, submit, packages=packages
                    )
                    if not first:
                        return done
                    return replace(done, text=done.text + why.format(step=first))
                except FormProblem as exc:
                    shot = exc.screenshot or _shot_at(page, "kwork-new", None)
                    return PublishResult(False, exc.args[0], shot)
                except FormStep as stuck:
                    if not packages:
                        return PublishResult(
                            False,
                            SLOW_FORM.format(
                                first=first, second=stuck.step, error=_first_line(stuck.error)
                            ),
                            stuck.screenshot or shot,
                        )
                    first = stuck.step
                    if isinstance(stuck, PackagesRefused):
                        why = RUBRIC_ONE_PACKAGE
                        if stuck.rubric:
                            _rubrics_without_packages.add(stuck.rubric)
                    log.warning(
                        "форма кворка: с тремя пакетами не дождались (шаг «%s») — захожу заново, одним "
                        "пакетом: %s",
                        first,
                        str(stuck.error),
                    )
                except Exception as exc:  # noqa: BLE001 — после заполнения: наверх текстом и снимком
                    log.warning("форма кворка: после заполнения не получилось: %s", str(exc)[:300])
                    return PublishResult(
                        False,
                        AFTER_FILL.format(error=exc.__class__.__name__),
                        _shot_at(page, "kwork-error", None),
                    )
    raise AssertionError("цикл двух заходов не может кончиться без результата")  # noqa: TRY003, EM101


ONE_PACKAGE_NOTE = (
    " Ставлю одним пакетом: тремя не вышло — на шаге «{step}» Kwork пакеты не принял или не дождался "
    "их. Пакеты можно добавить потом в кабинете Kwork."
)
RUBRIC_ONE_PACKAGE = " Ставлю одним пакетом: Kwork пишет, что для этой рубрики пакеты недоступны."
SLOW_FORM = (
    "Форма не заполнилась: Kwork отвечает медленно. Первый заход остановился на шаге «{first}», "
    "второй, одним пакетом, — на шаге «{second}» ({error}). Нажми ещё раз через несколько минут — или "
    "поставь этот кворк руками в кабинете Kwork."
)
OPEN_STEP = "открытие страницы"


def _first_line(error: BaseException) -> str:
    """Первая строка ошибки — Playwright пишет после неё длинный журнал вызова."""
    return (str(error).strip().splitlines() or [error.__class__.__name__])[0][:120]
AFTER_FILL = (
    "Форма заполнилась, но последнее действие не удалось ({error}) — Kwork отвечал медленно. "
    "Заполненное лежит в «Черновиках» на Kwork: загляни в «Мои кворки»."
)


def _attach_site_examples(page, folder: Path) -> None:
    """Портфолио внутри конкретного кворка. Не трогаем заполненные вручную подборки."""
    from flbot.market import portfolio as pf

    examples = [
        ("sever", "Туры по Карелии"),
        ("forma", "Гончарная студия"),
        ("pulse", "Беговой клуб"),
        ("orbits", "Афиша планетария"),
        ("buro", "Бюро архитектуры"),
    ]
    counter = page.get_by_text(re.compile(r"Загружено работ\s*:")).first
    if not counter.is_visible():
        return

    def count():
        found = re.search(r"(\d+)\s*/\s*5\b", counter.inner_text())
        return int(found[1]) if found else None

    if count() != 0:
        return
    if not all((folder / (name + ".png")).is_file() for name, _ in examples):
        raise FormProblem("Для портфолио нужны все пять снимков учебных сайтов.")
    for n, (name, label) in enumerate(examples, 1):
        page.get_by_text("Добавить работу", exact=True).first.click(timeout=12000)
        title = page.locator(pf.TITLE_FIELD).first
        title.wait_for(state="visible", timeout=15000)
        title.fill("Учебный пример — " + label)
        pf._upload(page, (folder / (name + ".png")).resolve())
        ready = page.locator(pf.SAVE_BUTTON + ":not(.kw-button--inactive):not(.kw-button--waiting)").first
        for _ in range(50):
            page.wait_for_timeout(500)
            error = pf._errors(page)
            if error:
                raise FormProblem(f"Портфолио: {error}")
            if ready.is_visible() and page.locator(pf.MEDIA_CARDS).count():
                break
        else:
            raise FormProblem("Не готова обложка учебного примера «" + label + "».")
        pf._press_save(page)
        if page.evaluate(pf.MODAL_OPEN_JS):
            raise FormProblem("Не удалось сохранить пример: " + (pf._errors(page) or label))
        for _ in range(20):
            if n == 5 and page.get_by_text("Отлично! Можете добавить еще!", exact=True).first.is_visible():
                break
            if counter.is_visible() and count() == n:
                break
            page.wait_for_timeout(500)
        else:
            raise FormProblem("Kwork не подтвердил сохранение примера «" + label + "».")
        log.info("Кворк: прикреплено учебных примеров %d/5", n)


def _advance_to_done(page, site_examples=None) -> None:
    """После цены могут оставаться портфолио и ответы на вопросы."""
    seen = set()
    for _ in range(3):
        if page.locator(DONE_BUTTON).count():
            return
        step = page.evaluate(ACTIVE_STEP_JS)
        if not step or step in seen:
            return
        seen.add(step)
        if step == "4":
            if site_examples:
                _attach_site_examples(page, site_examples)
            counter = page.get_by_text(re.compile(r"Загружено работ\s*:")).first
            if counter.is_visible() and re.search(r"\b[0-4]\s*/\s*5\b", counter.inner_text()):
                raise FormProblem(
                    "Откройте черновик на Kwork, добавьте свои работы на шаге «Портфолио» "
                    "и нажмите «Готово». Нужно 5 примеров. Сейчас " + counter.inner_text()
                )
        _click_next(page)


def _complete_form(
    page,
    context,
    source: str,
    sessions: Sessions,
    chat_id: int,
    draft,
    cover: Path,
    submit: bool,
    *,
    packages: bool,
) -> PublishResult:
    """Форма уже открыта: заполнить и показать снимки (submit=False) или нажать «Готово» (submit=True).
    Не дождался — FormStep: вызывающий заходит заново."""
    folder = None
    if getattr(draft, "category", "") == "Создание сайта" and chat_id == getattr(
        sessions, "site_examples_owner", None
    ):
        folder = getattr(sessions, "site_examples", None)
        if folder and (folder / "tilda").is_dir():
            # Для этих двух согласованных услуг подготовлены разные подборки.
            if draft.title == "Создам лендинг на Tilda для вашего проекта":
                folder = folder / "tilda"
                if "php" not in draft.description.lower():
                    draft = replace(
                        draft, description=draft.description + " Добавлю обработку заявок из формы на PHP."
                    )
            elif draft.title == "Сделаю одностраничный сайт на WordPress с шаблоном":
                folder = folder / "wordpress"
            else:
                folder = None
    title = localized_title(draft.title)
    if title != draft.title:
        draft = replace(draft, title=title)
    packed = _fill_form(page, draft, cover, packages)
    shots = _review_shots(page, f"draft-{chat_id}", packed) if not submit else []
    if not submit:
        sessions.remember(context, page, "kwork", chat_id, source)
        return PublishResult(
            False,
            "Форма на Kwork заполнена — снимки в чате"
            + ("; кворк стоит тремя пакетами: «Эконом / Стандарт / Бизнес»." if packed else ".")
            + " Kwork уже хранит её в «Черновиках»: нажми «✅ Готово», и кворк уйдёт на биржу.",
            shots[0] if shots else None,
            tuple(shot for shot in shots[1:] if shot),
            needs_confirm=True,
        )
    _step(page, "переход к кнопке «Готово»", _advance_to_done, folder)
    done = page.locator(DONE_BUTTON)
    if not done.count():
        return PublishResult(
            False, "На форме нет кнопки «Готово» — страница изменилась.", _shot_at(page, "kwork-form", None)
        )
    answers: list = []
    answered_at: list[float] = []
    asked: list = []

    def _asked(request) -> None:
        if SAVE_WATCH in request.url:
            asked.append(request)

    def _answered(response) -> None:
        if SAVE_WATCH in response.url:
            answers.append(response)
            answered_at.append(time.monotonic())

    page.on("request", _asked)
    page.on("response", _answered)
    done.first.click(timeout=ACTION_TIMEOUT_MS)
    pressed = time.monotonic()
    deadline = pressed + DONE_TIMEOUT_MS / 1000
    again = False
    while time.monotonic() < deadline:
        page.wait_for_timeout(1_500)
        if _kwork_created(page):
            break
        if not asked and not again and time.monotonic() - pressed >= DONE_AGAIN_SEC:
            # ни запроса, ни ухода со страницы — клик не дошёл; запрос ушёл бы сразу
            again = True
            log.warning("форма кворка: после «Готово» запроса сохранения не было — нажимаю событием")
            try:
                done.first.evaluate(CLICK_ELEMENT_JS)
            except Exception:  # noqa: BLE001 — страница перестроилась: дальше решит кабинет
                pass
            continue
        # Ждём ответа на сохранение, а не первой подписи: со страницы после клика уходить нельзя,
        # пока запрос в пути, — он оборвётся. Ответ пришёл с подписью — читаем, что написано; без
        # подписей — даём странице время показать результат и идём сверяться с кабинетом.
        if answers and (
            _form_errors(page) or _footer_error(page) or time.monotonic() - answered_at[0] >= ANSWER_GRACE_SEC
        ):
            break
    page.remove_listener("request", _asked)
    page.remove_listener("response", _answered)
    sessions.remember(context, page, "kwork", chat_id, source)
    if _kwork_created(page):  # дальше страница уйдёт в кабинет — сверять можно только до этого
        return PublishResult(
            True,
            "✅ Кворк поставлен: теперь он проходит модерацию Kwork.",
            _shot_at(page, "kwork-done", None),
        )
    try:
        after = re.sub(r"\s+", " ", page.evaluate("() => document.body.innerText"))[:8000]
    except Exception:  # noqa: BLE001
        after = ""
    said = "; ".join(part for part in (_form_errors(page), _footer_error(page)) if part)[:600]
    shot = _shot_at(page, "kwork-after", FOOTER_ERROR if _footer_error(page) else None)
    note = "; ".join(_response_note(answer) for answer in answers[-2:]) or "ответа на сохранение не было"
    log.warning(  # журнал публичный: длинные числа — идентификаторы биржи — не пишем
        "форма кворка: после «Готово» создания не видно — %s%s",
        note,
        f"; подписи: {re.sub(r'\d{7,}', '<n>', said)}" if said else "",
    )
    # Рубрика и слова отказа читаются, пока открыта та же страница: после ухода в кабинет тело
    # ответа браузер уже не отдаст (27.12.2026 из-за этого отказ пакетов не узнавался — кворк
    # оставался ждать, хотя одним пакетом прошёл бы).
    rubric = _rubric_of(page) if packed else ""
    refused = _refused_packages(answers) if packed else ""
    placed = _placed_in_cabinet(page, draft.title)
    if placed is not None:
        log.info("кворк нашёлся в кабинете продавца (группа «%s») — считаю поставленным", placed.group)
        return PublishResult(True, "✅ Кворк поставлен: теперь он проходит модерацию Kwork.")
    if refused:
        # Пакеты отклонила уже биржа, после «Готово»: сколько ни заполняй — ответ тот же, а одним
        # пакетом кворк проходит. Кворка нет (кабинет сверен) — вторым заходом он встанет одним.
        raise PackagesRefused(
            PACKAGES_STEP, FormProblem(f"Kwork ответил на сохранение: {refused}", shot), shot, rubric
        )
    text = (
        "Kwork не подтвердил создание кворка — и я ничего не отметил как поставленное. "
        "Заполненное сохранено в «Черновиках»: загляни в «Мои кворки» на Kwork."
    )
    if said:
        text += f"\nПодписи биржи: {said}"
    return PublishResult(
        False,
        text,
        shot,
        unconfirmed=True,
        after_text=after,
        note=note,
    )


async def prepare_kwork(sessions: Sessions, chat_id: int, draft) -> PublishResult:
    """Шаг 1: заполнить форму и показать снимки. Без публикации."""
    return await asyncio.to_thread(run_kwork_page, sessions, chat_id, draft, False)


async def publish_kwork(sessions: Sessions, chat_id: int, draft) -> PublishResult:
    """Шаг 2: повторить заполнение тем же кворком и нажать «Готово» после подтверждения человека."""
    return await asyncio.to_thread(run_kwork_page, sessions, chat_id, draft, True)
