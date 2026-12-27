"""Форма кворка не дождалась ответа Kwork (25 декабря 2026: с сервера «Форма заполнялась с ошибкой:
TimeoutError», и одиннадцать кворков владельца остались ждать). Теперь шаг назван по имени, ожидания
длиннее, а второй заход ставит кворк одним пакетом: кворк на бирже важнее трёх пакетов."""

from __future__ import annotations

import json
import logging
from types import SimpleNamespace

import pytest

from flbot.market import publisher as pub
from flbot.market.drafts import KworkDraft

HOW = {"n": 0}
NO_SESSIONS = SimpleNamespace(remember=lambda *args: None)  # файл сессии в тесте не нужен
REAL_FILL_FORM = pub._fill_form  # до заглушек: тест про отказ пакетов гоняет настоящую форму


class Page:
    """Страница формы: «Готово» на ней есть, после нажатия Kwork уходит со страницы создания."""

    url = "https://kwork.ru/new"

    def __init__(self) -> None:
        self.shots: list[str] = []
        page = self

        class Locator:
            def __init__(self, selector: str) -> None:
                self.selector = selector

            def count(self) -> int:
                return 1 if self.selector == pub.DONE_BUTTON else 0

            @property
            def first(self):
                return self

            def click(self, timeout=None) -> None:
                assert timeout == pub.ACTION_TIMEOUT_MS
                page.url = "https://kwork.ru/sell/kworks"  # Kwork закрыл форму — кворк создан

        self.locator = lambda selector: Locator(selector)

    def wait_for_timeout(self, ms: int) -> None:
        pass

    def on(self, event: str, handler) -> None:  # слушатель ответа на сохранение — настоящей страницы нет
        pass

    def remove_listener(self, event: str, handler) -> None:
        pass

    def evaluate(self, *args):
        return ""

    def screenshot(self, path=None) -> None:
        self.shots.append(path)


class Browser:
    """Вместо Playwright: браузер «запускается» и закрывается, ничего не делая."""

    def __init__(self) -> None:
        self.chromium = SimpleNamespace(launch=lambda headless: SimpleNamespace(close=lambda: None))

    def __enter__(self):
        return self

    def __exit__(self, *exc) -> bool:
        return False


@pytest.fixture
def form(monkeypatch):
    """Форма открывается столько раз, сколько сказано; шаги — заглушки, которые знает тест."""
    HOW["n"] = 0
    pub._rubrics_without_packages.clear()
    calls: list[tuple[bool]] = []
    opened: list[int] = []
    monkeypatch.setattr("playwright.sync_api.sync_playwright", lambda: Browser())
    monkeypatch.setattr(pub.covers, "render_cover", lambda artist, draft, cover: None)
    for name in ("_fill_basics", "_click_next", "_fill_texts", "_fill_price"):
        monkeypatch.setattr(pub, name, lambda page, *args: None)

    def open_form(stack, playwright, sessions, chat_id):
        opened.append(len(opened) + 1)
        if HOW["n"] and len(opened) <= HOW["n"]:
            return "Страница создания кворка не открылась: TimeoutError", None, None, None, None
        return "", "state", object(), Page(), None

    def fill_form(page, draft, cover, packages=True):
        calls.append((packages,))
        if packages:
            raise pub.FormStep(pub.PACKAGES_STEP, TimeoutError("Locator.click: Timeout 45000ms exceeded"))
        return False

    monkeypatch.setattr(pub, "_open_form", open_form)
    monkeypatch.setattr(pub, "_fill_form", fill_form)
    return SimpleNamespace(calls=calls, opened=opened)


def test_second_attempt_places_the_kwork_as_one_package_and_says_so(form):
    result = pub.run_kwork_page(NO_SESSIONS, 1, KworkDraft(title="Бот для консультаций"), submit=True)
    assert result.ok and result.text.startswith("✅ Кворк поставлен")
    assert "одним пакетом" in result.text and "«три пакета»" in result.text
    assert form.calls == [(True,), (False,)] and form.opened == [1, 2]


def test_review_form_falls_back_to_one_package_too(form):
    result = pub.run_kwork_page(NO_SESSIONS, 1, KworkDraft(title="Бот для консультаций"), submit=False)
    assert result.needs_confirm and not result.ok
    assert "снимки в чате." in result.text and "одним пакетом" in result.text
    assert form.calls == [(True,), (False,)]


def test_packages_refused_by_the_exchange_still_place_the_kwork_as_one_package(monkeypatch, form):
    """Биржа забраковала пакеты (опцию, сроки) — раньше кворк так и оставался ждать: теперь второй
    заход ставит его одним пакетом и говорит об этом: кворк на бирже важнее трёх пакетов."""
    monkeypatch.setattr(pub, "_fill_form", REAL_FILL_FORM)  # fixture подменил её своей заглушкой

    def refused(page, draft):
        raise pub.FormProblem("Kwork не принял опцию пакетов «Инструкция»: опечатка.")

    monkeypatch.setattr(pub, "_fill_packages", refused)
    result = pub.run_kwork_page(NO_SESSIONS, 1, KworkDraft(title="Бот для консультаций"), submit=True)
    assert result.ok and "одним пакетом" in result.text and "Kwork пакеты не принял" in result.text
    assert "«три пакета»" in result.text and form.opened == [1, 2]


def test_when_both_attempts_time_out_the_message_names_both_steps(monkeypatch, form):
    def stuck(page, draft, cover, packages=True):
        raise pub.FormStep("название, рубрика и обложка", TimeoutError("Locator.click: Timeout"))

    monkeypatch.setattr(pub, "_fill_form", stuck)
    result = pub.run_kwork_page(NO_SESSIONS, 1, KworkDraft(title="Бот для консультаций"), submit=True)
    assert not result.ok and "Kwork отвечает медленно" in result.text
    assert result.text.count("«название, рубрика и обложка»") == 2
    assert "Locator.click: Timeout" in result.text and "руками в кабинете Kwork" in result.text


def test_form_problem_is_returned_at_once_without_a_second_attempt(monkeypatch, form):
    def changed(page, draft, cover, packages=True):
        raise pub.FormProblem("Рубрика «Разработка и IT» на Kwork не выбралась — страница изменилась.")

    monkeypatch.setattr(pub, "_fill_form", changed)
    result = pub.run_kwork_page(NO_SESSIONS, 1, KworkDraft(title="Бот для консультаций"), submit=True)
    assert not result.ok and result.text.startswith("Рубрика") and form.opened == [1]


def test_page_that_did_not_open_is_tried_again_and_then_explained(form):
    HOW["n"] = 2  # страница не открылась ни в первый, ни во второй заход
    result = pub.run_kwork_page(NO_SESSIONS, 1, KworkDraft(title="Бот для консультаций"), submit=True)
    assert not result.ok and form.opened == [1, 2] and form.calls == []
    assert result.text.count(f"«{pub.OPEN_STEP}»") == 2  # оба захода — ещё на открытии страницы
    assert "Страница создания кворка не открылась: TimeoutError" in result.text


def test_step_names_the_wait_that_broke(monkeypatch):
    """Шаг формы оборвался таймаутом — в журнале и в исключении имя шага, а не только «TimeoutError»."""
    def slow(page):
        raise TimeoutError("Locator.click: Timeout 45000ms exceeded")

    monkeypatch.setattr(pub, "_screenshot", lambda page, name: None)
    with pytest.raises(pub.FormStep) as caught:
        pub._step(Page(), "три пакета", slow)
    assert caught.value.step == "три пакета" and isinstance(caught.value.error, TimeoutError)

    def refused(page):
        raise pub.FormProblem("Kwork записал описание не полностью.")

    with pytest.raises(pub.FormProblem):  # форма изменилась — это не «не дождались»
        pub._step(Page(), "описание", refused)
    assert pub._step(Page(), "цена", lambda page: 7) == 7


def test_every_step_of_the_form_has_a_name(monkeypatch):
    names: list[str] = []
    monkeypatch.setattr(pub, "_fill_basics", lambda page, *args: names.append("основное"))
    monkeypatch.setattr(pub, "_click_next", lambda page: names.append("дальше"))
    monkeypatch.setattr(pub, "_fill_texts", lambda page, draft: names.append("тексты"))
    monkeypatch.setattr(pub, "_fill_price", lambda page, draft: names.append("цена"))
    monkeypatch.setattr(pub, "_fill_packages", lambda page, draft: True)
    page = SimpleNamespace(wait_for_timeout=lambda ms: None)
    assert pub._fill_form(page, None, None) is True
    assert names == ["основное", "дальше", "тексты", "дальше", "цена"]
    assert pub._fill_form(page, None, None, packages=False) is False  # вторым заходом — без пакетов


# --- список chosen: клик по варианту не прошёл (журнал прогона #170, 25.12.2026, 19:44 и 19:53 МСК) ---


class ListPage:
    """Страница с открытым списком: клик по варианту в нём не выполняется — как на сервере."""

    def __init__(self, *, stays_open=True) -> None:
        self.open = stays_open
        self.log: list[tuple] = []

    def locator(self, selector: str):
        return ListBox(self, selector)

    def wait_for_timeout(self, ms: int) -> None:
        pass

    def evaluate(self, js: str, arg=None):
        self.log.append(("evaluate", js[:14], arg))
        if js == pub.DROP_OPEN_JS:
            return self.open
        raise AssertionError(f"не ждали такого скрипта: {js[:40]}")


class ListBox:
    def __init__(self, page: ListPage, selector: str) -> None:
        self.page, self.selector = page, selector

    @property
    def first(self):
        return self

    def filter(self, has_text=None):
        return self

    def count(self) -> int:
        return 1

    def click(self, timeout=None) -> None:
        self.page.log.append(("click", self.selector))
        if "chosen-results" in self.selector:  # вариант найден, а клик по нему не проходит
            assert timeout == pub.OPTION_CLICK_MS
            raise TimeoutError("Locator.click: Timeout 12000ms exceeded.")

    def inner_text(self) -> str:
        return "2800 ₽"

    def evaluate(self, js: str) -> None:
        assert js == pub.MOUSEUP_JS
        self.page.log.append(("mouseup", self.selector))


def test_a_word_flagged_by_the_spellcheck_is_still_part_of_the_text():
    """27.12.2026, сервер: кворк «Напишу скрипт для скачивания фото с фотохостинга» трижды не ставился
    с «Kwork записал описание не полностью» — проверка правописания биржи обёртывает «незнакомое»
    слово в <word-error>, а сверка превращала пометку в пробел перед точкой."""
    stored = (
        "<p>Сделаю Python-скрипт для скачивания изображений с популярных "
        "<word-error>фотохостингов</word-error>. Скрипт запускается.</p>"
    )
    assert pub._plain_html(stored) == (
        "Сделаю Python-скрипт для скачивания изображений с популярных фотохостингов. Скрипт запускается."
    )
    assert pub._plain_html("<p>Первая строка<br>вторая</p><p>Третья</p>") == "Первая строка вторая Третья"
    link = '<p>Ссылка: <a href="/x">сайт</a> и <b>жирное</b>.</p>'
    assert pub._plain_html(link) == "Ссылка: сайт и жирное."


def test_chosen_option_is_chosen_by_event_when_the_click_does_not_go_through():
    page = ListPage()
    shown = pub._pick_chosen(page, "#typicalPriceSelect_chosen", r"^\s*2800\D", "Стоимость 1 кворк")
    assert shown == "2800 ₽"
    assert ("mouseup", "#typicalPriceSelect_chosen .chosen-results li") in page.log
    # список оставался открытым — открывать его заново перед событием не нужно
    assert [entry for entry in page.log if entry[0] == "click"] == [
        ("click", "#typicalPriceSelect_chosen .chosen-single"),
        ("click", "#typicalPriceSelect_chosen .chosen-results li"),
    ]


def test_chosen_list_is_reopened_before_the_event_if_it_closed():
    page = ListPage(stays_open=False)
    assert pub._pick_chosen(page, "#step2_work_time_chosen", r"^\s*3\D", "Срок выполнения") == "2800 ₽"
    clicks = [entry[1] for entry in page.log if entry[0] == "click"]
    assert clicks == [
        "#step2_work_time_chosen .chosen-single",
        "#step2_work_time_chosen .chosen-results li",
        "#step2_work_time_chosen .chosen-single",  # закрылся, пока пытались кликнуть, — открыли снова
    ]
    assert page.log[-1][0] == "mouseup"


def test_kwork_invented_before_rubrics_goes_into_the_native_one():
    """Кворки от 12 декабря с пустой рубрикой: иначе на первом таком очередь останавливается —
    «не нашлась подрубрика «»» — и до остальных не доходит."""
    native = (pub.PARENT_NAME, pub.TYPE_PARENT, pub.CATEGORY)
    assert pub.find_rubric(None, "") == native and pub.find_rubric(None, "  ") == native
    assert pub.find_rubric(None, pub.CATEGORY_NAME) == native
    nowhere = SimpleNamespace(evaluate=lambda *_args: [], wait_for_timeout=lambda *_ms: None)
    with pytest.raises(pub.FormProblem, match="не нашлась подрубрика «Пение»"):
        pub.find_rubric(nowhere, "Пение")


# --- после «Готово»: что ответила биржа и что написала на форме (прогон #189, 27.12.2026, 02:13 МСК) ---


class Answer:
    """Ответ Kwork на сохранение кворка. Как в настоящем браузере: тело ответа читается, только
    пока открыта та же страница — после ухода с неё браузер его уже не отдаёт."""

    def __init__(self, status=200, kind="application/json", body: str = "") -> None:
        self.status = status
        self.headers = {"content-type": kind}
        self.url = "https://kwork.ru/save_kwork"
        self.body = body or '{"success":false,"errors":{"description":"Заполните описание"}}'
        self.gone = False

    def text(self) -> str:
        if self.gone:
            raise RuntimeError("Protocol error (Network.getResponseBody): No resource with given identifier")
        return self.body


class AfterPage(Page):
    """Страница после «Готово»: биржа ответила отказом и написала почему, со страницы не ушла.
    late — через сколько пауз страницы приходит ответ (0 — сразу по клику); silent — клик по кнопке
    не дошёл до страницы, откликается только событие. По запросу читается кабинет продавца: в нём
    есть (или нет) кворк с тем же названием."""

    def __init__(
        self,
        *,
        answer: Answer | None,
        captions: str = "Заполните описание",
        footer: str = "",
        on_exchange: bool = False,
        late: int = 0,
        silent: bool = False,
    ) -> None:
        # не через Page.__init__: он подменяет locator своей страницей, закрывающей форму
        self.shots: list[str] = []
        self.answer, self.captions, self.footer = answer, captions, footer
        self.on_exchange, self.late, self.silent = on_exchange, late, silent
        self.listeners: dict[str, list] = {"request": [], "response": []}
        self.visited: list[str] = []
        self.paused = 0
        self.event_clicks = 0

    def on(self, event: str, handler) -> None:
        assert event in self.listeners
        self.listeners[event].append(handler)

    def remove_listener(self, event: str, handler) -> None:
        self.listeners[event].remove(handler)

    def _send(self) -> None:
        for handler in list(self.listeners["request"]):
            handler(SimpleNamespace(url="https://kwork.ru/save_kwork"))
        if self.answer is not None and not self.late:
            self._answer()

    def _answer(self) -> None:
        for handler in list(self.listeners["response"]):
            handler(self.answer)

    def goto(self, url: str, **_kwargs) -> None:
        self.visited.append(url)
        if self.answer is not None:
            self.answer.gone = True  # страница ушла — тело прежнего ответа больше не прочитать

    def wait_for_timeout(self, ms: int) -> None:
        self.paused += 1
        if self.answer is not None and self.late and self.paused == self.late:
            self._answer()

    def locator(self, selector: str):
        page = self

        class Locator:
            @property
            def first(self):
                return self

            def nth(self, _index):
                return self

            def count(self) -> int:
                if selector == pub.FORM_ERRORS:
                    return int(bool(page.captions))
                if selector == pub.FOOTER_ERROR:
                    return int(bool(page.footer))
                return int(selector == pub.DONE_BUTTON)

            def inner_text(self) -> str:
                return page.captions if selector == pub.FORM_ERRORS else page.footer

            def click(self, timeout=None) -> None:
                assert selector == pub.DONE_BUTTON
                if not page.silent:
                    page._send()

            def evaluate(self, js: str, arg=None) -> None:
                assert selector == pub.DONE_BUTTON and js == pub.CLICK_ELEMENT_JS
                page.event_clicks += 1
                page._send()

        return Locator()

    def evaluate(self, js: str, arg=None):
        if js == pub.CABINET_GROUPS_JS:
            assert self.visited == [pub.MANAGE_URL], "кабинет читается только после перехода в него"
            title = "Бот для консультаций" if self.on_exchange else "Другая услуга"
            return json.dumps({"active": {"posts": [{"gtitle": title, "url": "/kwork/1"}]}})
        return ""


def test_refused_save_is_told_with_the_words_of_the_exchange(monkeypatch, form, caplog):
    """27.12.2026: в журнале осталось «Kwork не подтвердил создание кворка» — подписи самой биржи
    обрезались, и причину было не найти. Теперь отказ читается: подписи у полей и рядом с кнопкой —
    человеку, ответ биржи (статус, тип, слова об ошибке, без идентификаторов) — в журнал."""
    caplog.set_level(logging.INFO, logger="flbot.market.publisher")
    monkeypatch.setattr(pub, "_screenshot", lambda page, name: None)
    answer = Answer(
        status=200,
        body='{"success":false,"errors":{"title":["Не более 12345678 знаков"]},"kwork":{"id":9876543}}',
    )
    page = AfterPage(answer=answer, captions="Не более 12345678 знаков", footer="Попробуйте ещё раз")
    monkeypatch.setattr(pub, "_open_form", lambda *args: ("", "state", object(), page, None))
    monkeypatch.setattr(pub, "_fill_form", lambda *args, **kwargs: False)
    result = pub.run_kwork_page(NO_SESSIONS, 1, KworkDraft(title="Бот для консультаций"), submit=True)
    assert not result.ok and result.unconfirmed
    # человеку — как есть
    assert "\nПодписи биржи: Не более 12345678 знаков; Попробуйте ещё раз" in result.text
    assert result.note.startswith("HTTP 200, application/json") and "success: False" in result.note
    assert "Не более <n> знаков" in result.note and "12345678" not in result.note and "9876543" not in (
        result.note
    )
    assert page.visited == [pub.MANAGE_URL]  # сверился с кабинетом
    assert page.listeners == {"request": [], "response": []}  # слушатели сняты
    words = " | ".join(record.getMessage() for record in caplog.records)
    assert "подписи: Не более <n> знаков" in words and "12345678" not in words  # журнал публичный


def test_blocked_save_is_recognised_by_the_answer_of_the_exchange(monkeypatch):
    """Биржа (или её защита) ответила не JSON, а страницей — в журнале её заголовок."""
    note = pub._response_note(
        Answer(
            status=403,
            kind="text/html; charset=utf-8",
            body="<html><head><title>Доступ ограничен</title></head><body>…</body></html>",
        )
    )
    assert note.startswith("HTTP 403, text/html") and "заголовок страницы: Доступ ограничен" in note
    broken = Answer(body="not json at all 12345678")
    assert pub._response_note(broken).endswith("не JSON: not json at all <n>")
    created = Answer(body='{"success":true,"kwork":{"id":12345678}}')
    assert pub._response_note(created).endswith("success: true")


def test_the_page_is_not_left_while_the_save_is_in_flight(monkeypatch, form):
    """Подписи на форме появились сразу, а ответ биржи — нет: со страницы уходить нельзя, запрос
    сохранения оборвётся. Ждём ответа, и только потом сверяемся с кабинетом."""
    monkeypatch.setattr(pub, "_screenshot", lambda page, name: None)
    page = AfterPage(answer=Answer(), late=3)
    monkeypatch.setattr(pub, "_open_form", lambda *args: ("", "state", object(), page, None))
    monkeypatch.setattr(pub, "_fill_form", lambda *args, **kwargs: False)
    result = pub.run_kwork_page(NO_SESSIONS, 1, KworkDraft(title="Бот для консультаций"), submit=True)
    assert page.paused >= 3 and page.visited == [pub.MANAGE_URL]
    assert result.note.startswith("HTTP 200") and "Заполните описание" in result.text


def test_kwork_found_in_the_seller_cabinet_counts_as_placed(monkeypatch, form):
    """Биржа не написала «создан» понятными словами, а в кабинете услуга уже стоит — поставлен,
    и спрашивать человека не о чем."""
    monkeypatch.setattr(pub, "_screenshot", lambda page, name: None)
    monkeypatch.setattr(pub, "ANSWER_GRACE_SEC", 0)  # ответ без подписей — сразу к кабинету
    page = AfterPage(answer=Answer(), captions="", on_exchange=True)
    monkeypatch.setattr(pub, "_open_form", lambda *args: ("", "state", object(), page, None))
    monkeypatch.setattr(pub, "_fill_form", lambda *args, **kwargs: False)
    result = pub.run_kwork_page(NO_SESSIONS, 1, KworkDraft(title="Бот для консультаций"), submit=True)
    assert result.ok and result.text.startswith("✅ Кворк поставлен") and page.visited == [pub.MANAGE_URL]


def test_packages_the_exchange_refuses_for_this_rubric_lead_to_one_package(monkeypatch, caplog):
    """27.12.2026, сервер: форму с тремя пакетами Kwork заполнить дал, а на «Готово» ответил
    «Пакеты недоступны для выбранной рубрики и классификаций» — и второй кворк владельца остался
    ждать, хотя одним пакетом прошёл бы. Такой ответ — второй заход одним пакетом; другой отказ
    после «Готово» (не про пакеты) вопросом остаётся за человеком, без второго захода."""
    caplog.set_level(logging.INFO, logger="flbot.market.publisher")
    monkeypatch.setattr(pub, "_screenshot", lambda page, name: None)
    monkeypatch.setattr(pub, "ANSWER_GRACE_SEC", 0)
    refused = Answer(body='{"error":"Пакеты недоступны для выбранной рубрики и классификаций"}')
    first = AfterPage(answer=refused, captions="")
    pages = iter([first, Page()])  # вторым заходом Kwork закрывает форму — кворк создан
    packed: list[bool] = []

    def fill_form(page, draft, cover, packages=True):
        packed.append(packages)
        return packages

    monkeypatch.setattr(pub, "_open_form", lambda *args: ("", "state", object(), next(pages), None))
    monkeypatch.setattr(pub, "_fill_form", fill_form)
    result = pub.run_kwork_page(NO_SESSIONS, 1, KworkDraft(title="Бот для консультаций"), submit=True)
    assert result.ok and result.text.startswith("✅ Кворк поставлен")
    assert "одним пакетом" in result.text and "для этой рубрики пакеты недоступны" in result.text
    assert "можно добавить потом" not in result.text  # этой рубрике пакеты не положены
    assert packed == [True, False] and first.visited == [pub.MANAGE_URL]  # кворка в кабинете нет
    words = " | ".join(record.getMessage() for record in caplog.records)
    assert "захожу заново, одним пакетом: Kwork ответил на сохранение: Пакеты недоступны" in words

    other = AfterPage(answer=Answer(), captions="Заполните описание")  # отказ не про пакеты
    monkeypatch.setattr(pub, "_open_form", lambda *args: ("", "state", object(), other, None))
    packed.clear()
    result = pub.run_kwork_page(NO_SESSIONS, 1, KworkDraft(title="Бот для консультаций"), submit=True)
    assert result.unconfirmed and not result.ok and "Заполните описание" in result.text
    assert packed == [True]  # второго захода нет


def test_only_the_words_about_packages_count_as_the_refusal_of_packages():
    assert pub._refused_packages([Answer()]) == ""  # «Заполните описание» — не про пакеты
    assert pub._refused_packages([Answer(body='{"success":true}')]) == ""
    blocked = Answer(kind="text/html", body="<html><body>Пакеты недоступны</body></html>")
    assert pub._refused_packages([blocked]) == ""  # страница, а не ответ биржи
    assert pub._refused_packages([]) == ""
    assert pub._refused_packages([Answer(body="{broken")]) == ""


def test_a_rubric_the_exchange_refused_packages_to_is_not_offered_them_again(monkeypatch, form):
    """27.12.2026, сервер: рубрике «Скрипты» биржа пакеты запретила уже после «Готово». Следующий
    кворк той же рубрики не должен снова терять минуту и черновик на три пакета — он идёт сразу
    одним. Рубрика опознана по подрубрике и характеристикам; не опознана — пакеты предлагаются как
    прежде, решает биржа."""
    monkeypatch.setattr(pub, "_screenshot", lambda page, name: None)
    monkeypatch.setattr(pub, "ANSWER_GRACE_SEC", 0)
    monkeypatch.setattr(pub, "_fill_form", REAL_FILL_FORM)  # решение принимает настоящая форма

    class RubricPage(Page):
        """Страница с подрубрикой 41 и отмеченной характеристикой a1 — после «Готово» кворк создан."""

        def evaluate(self, js, arg=None):
            return "41|a1" if js == pub.RUBRIC_JS else ""

    class RefusedPage(AfterPage):
        def evaluate(self, js, arg=None):
            return "41|a1" if js == pub.RUBRIC_JS else super().evaluate(js, arg)

    refused = Answer(body='{"error":"Пакеты недоступны для выбранной рубрики и классификаций"}')
    pages = iter([RefusedPage(answer=refused, captions=""), RubricPage(), RubricPage()])
    monkeypatch.setattr(pub, "_open_form", lambda *args: ("", "state", object(), next(pages), None))
    offered: list[int] = []

    def packages(page, draft):  # три пакета заполняются всегда — отказ приходит лишь на «Готово»
        offered.append(1)
        return True

    monkeypatch.setattr(pub, "_fill_packages", packages)
    first = pub.run_kwork_page(NO_SESSIONS, 1, KworkDraft(title="Скрипт учёта"), submit=True)
    assert first.ok and "для этой рубрики пакеты недоступны" in first.text
    assert offered == [1] and pub._rubrics_without_packages == {"41|a1"}

    second = pub.run_kwork_page(NO_SESSIONS, 1, KworkDraft(title="Скрипт отчёта"), submit=True)
    assert second.ok and second.text.startswith("✅ Кворк поставлен")
    assert offered == [1]  # второй кворк той же рубрики — без захода с тремя пакетами, сразу одним
    assert next(pages, None) is None  # второй кворк обошёлся одним заходом


def test_no_answer_at_all_is_waited_for_and_then_the_cabinet_is_checked(monkeypatch, form):
    """Ответа на «Готово» нет совсем — ждём до срока, затем кабинет; вопрос остаётся человеком."""
    monkeypatch.setattr(pub, "_screenshot", lambda page, name: None)
    monkeypatch.setattr(pub, "DONE_TIMEOUT_MS", 300)
    page = AfterPage(answer=None, captions="")
    monkeypatch.setattr(pub, "_open_form", lambda *args: ("", "state", object(), page, None))
    monkeypatch.setattr(pub, "_fill_form", lambda *args, **kwargs: False)
    result = pub.run_kwork_page(NO_SESSIONS, 1, KworkDraft(title="Бот для консультаций"), submit=True)
    assert result.unconfirmed and result.note == "ответа на сохранение не было"
    assert page.paused >= 2 and page.visited == [pub.MANAGE_URL]
    assert page.event_clicks == 0  # запрос ушёл — второго нажатия быть не должно


def test_done_that_did_not_reach_the_page_is_pressed_again_by_event(monkeypatch, form):
    """Клик по «Готово» не дошёл — ни запроса, ни подписей: нажать событием, ответ читается как обычно."""
    monkeypatch.setattr(pub, "_screenshot", lambda page, name: None)
    monkeypatch.setattr(pub, "DONE_AGAIN_SEC", 0)
    page = AfterPage(answer=Answer(), silent=True)
    monkeypatch.setattr(pub, "_open_form", lambda *args: ("", "state", object(), page, None))
    monkeypatch.setattr(pub, "_fill_form", lambda *args, **kwargs: False)
    result = pub.run_kwork_page(NO_SESSIONS, 1, KworkDraft(title="Бот для консультаций"), submit=True)
    assert page.event_clicks == 1 and result.unconfirmed
    assert result.note.startswith("HTTP 200") and "Заполните описание" in result.text


def test_a_save_that_was_sent_is_never_pressed_again(monkeypatch, form):
    """Запрос ушёл, ответа долго нет — второго нажатия быть не должно: второй запрос создал бы
    кворк дважды."""
    monkeypatch.setattr(pub, "_screenshot", lambda page, name: None)
    monkeypatch.setattr(pub, "DONE_AGAIN_SEC", 0)
    page = AfterPage(answer=Answer(), late=6)
    monkeypatch.setattr(pub, "_open_form", lambda *args: ("", "state", object(), page, None))
    monkeypatch.setattr(pub, "_fill_form", lambda *args, **kwargs: False)
    result = pub.run_kwork_page(NO_SESSIONS, 1, KworkDraft(title="Бот для консультаций"), submit=True)
    assert page.event_clicks == 0 and page.paused >= 6 and result.note.startswith("HTTP 200")


class StepPage:
    """Форма на шаге «Продолжить»: щелчок по кнопке до страницы не доходит, событие — переводит
    на шаг дальше (event_works=False — и событие не помогает)."""

    def __init__(self, *, event_works: bool = True) -> None:
        self.event_works = event_works
        self.step, self.event_clicks = "1", 0

    def locator(self, selector: str):
        return StepBox(self, selector)

    def evaluate(self, js: str, arg=None):
        return self.step

    def wait_for_timeout(self, ms: int) -> None:
        pass


class StepBox:
    def __init__(self, page: StepPage, selector: str) -> None:
        self.page, self.selector = page, selector

    @property
    def first(self):
        return self

    def filter(self, has_text=None):
        return self

    def count(self) -> int:
        return 1

    def click(self, timeout=None) -> None:
        pass  # не дошёл

    def evaluate(self, js: str, arg=None) -> None:
        assert js == pub.CLICK_ELEMENT_JS
        self.page.event_clicks += 1
        if self.page.event_works:
            self.page.step = "2"


def test_next_step_that_did_not_reach_the_page_is_pressed_again_by_event(monkeypatch):
    monkeypatch.setattr(pub, "STEP_AGAIN_SEC", 0)
    page = StepPage()
    pub._click_next(page)
    assert page.event_clicks == 1


def test_next_step_that_never_works_is_a_form_problem(monkeypatch):
    monkeypatch.setattr(pub, "STEP_AGAIN_SEC", 0)
    monkeypatch.setattr(pub, "STEP_TIMEOUT_MS", 200)
    monkeypatch.setattr(pub, "_screenshot", lambda page, name: None)
    page = StepPage(event_works=False)
    with pytest.raises(pub.FormProblem, match="Kwork не принял шаг формы"):
        pub._click_next(page)
    assert page.event_clicks == 1


@pytest.mark.parametrize("steps", [("3", "4", "5", None), ("3", "4", "3"), (None,)])
def test_advance_to_done_stops_at_save_or_repeated_step(steps):
    class Page:
        index = 0

        def evaluate(self, js):
            assert js == pub.ACTIVE_STEP_JS
            return steps[self.index]

        def locator(self, selector):
            self.selector = selector
            return self

        def count(self):
            return int((self.selector == pub.DONE_BUTTON) == (steps[self.index] is None))

        def filter(self, has_text):
            assert has_text == "Продолжить"
            return self

        @property
        def first(self):
            return self

        def click(self, timeout):
            assert self.selector == pub.NEXT_BUTTON
            self.index += 1

        def wait_for_timeout(self, ms):
            pass

    page = Page()
    pub._advance_to_done(page)
    assert page.index == len(steps) - 1


def test_step_four_attaches_only_configured_examples(monkeypatch, tmp_path):
    steps = iter(["3", "4", "5"])
    calls = []

    class Page:
        def locator(self, selector):
            assert selector == pub.DONE_BUTTON
            return self

        def count(self):
            return 0

        def evaluate(self, js):
            return next(steps)

    monkeypatch.setattr(pub, "_click_next", lambda page: calls.append("next"))
    monkeypatch.setattr(pub, "_attach_site_examples", lambda page, folder: calls.append(folder))
    pub._advance_to_done(Page(), tmp_path)
    assert calls == ["next", tmp_path, "next", "next"]


@pytest.mark.parametrize("value", ["2/5", "5/5", "1/3", ""])
def test_never_overwrite_portfolio_or_guess_an_unknown_limit(tmp_path, value):
    class Page:
        def get_by_text(self, pattern):
            assert pattern.search("Загружено работ: ")
            return self

        @property
        def first(self):
            return self

        def is_visible(self):
            return True

        def inner_text(self):
            return "Загружено работ: " + value

    pub._attach_site_examples(Page(), tmp_path)
