"""Отправка отклика на Kwork: настоящая форма для вошедшего (снята с живой 2026-12-06)."""

from __future__ import annotations

import contextlib
import re
import tempfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from flbot.platforms import browser

SHOTS = Path(tempfile.gettempdir())
LONG = "x" * 40  # хвост, по которому проверяем, что текст вписался целиком
CHOSEN = f"{browser.DEADLINE_SELECT} {browser.DEADLINE_CHOSEN}:visible"
OFFER = browser.OFFER_BUTTON
REVIEW = ".projects-offer-btn.want-card__open-review"


class FakeLocator:
    def __init__(self, page, selector: str, elements: list[dict]) -> None:
        self.page, self.selector, self.elements = page, selector, elements

    @property
    def first(self):
        return self

    @property
    def last(self):
        return FakeLocator(self.page, self.selector, self.elements[-1:])

    def all(self):
        return [FakeLocator(self.page, self.selector, [element]) for element in self.elements]

    def filter(self, has_text=None, has_not_text=None):
        kept = [
            element
            for element in self.elements
            if (has_text is None or has_text.search(element["text"]))
            and (has_not_text is None or not has_not_text.search(element["text"]))
        ]
        return FakeLocator(self.page, self.selector, kept)

    def count(self):
        return len(self.elements)

    def all_inner_texts(self):
        return [element["text"] for element in self.elements]

    def _one(self):
        if not self.elements:
            raise AssertionError(f"нет элемента {self.selector}")
        return self.elements[0]

    def is_visible(self):
        return self._one()["visible"]

    def inner_text(self, timeout=None):
        return self._one()["text"]

    def input_value(self, timeout=None):
        return self._one()["value"]

    def get_attribute(self, name, timeout=None):
        return self._one()["attrs"].get(name)

    def wait_for(self, state=None, timeout=None):
        if not self.elements or (state == "visible" and not self._one()["visible"]):
            raise AssertionError(f"{self.selector} не в состоянии {state}")

    def click(self, timeout=None):
        text = self._one()["text"]
        self.page.actions.append(("click", self.selector, text[:30]))
        self.page.focus = self._one()
        self.page.hooks.get(self.selector, lambda text: None)(text)

    def fill(self, value, timeout=None):
        self._one()["value"] = value
        self.page.actions.append(("fill", self.selector, value))
        self.page.focus = self._one()

    def press(self, key):
        self.page.keyboard.press(key)

    def hover(self):
        self.page.actions.append(("hover", self.selector))


class FakeKeyboard:
    def __init__(self, page) -> None:
        self.page = page

    def press(self, key: str) -> None:
        self.page.actions.append(("key", key))
        if self.page.focus is not None and key in ("Delete", "Backspace"):
            self.page.focus["text"] = ""

    def insert_text(self, text: str) -> None:
        self.page.actions.append(("insert", text[:30]))
        if self.page.focus is not None and not self.page.drop_typing:
            self.page.focus["text"] += text


class FakePage:
    """Страница с «элементами»: видимость, текст, значения — и журнал действий бота."""

    def __init__(self, url: str, elements: dict[str, list[dict]]) -> None:
        self.url = url
        self.elements = elements
        self.actions: list[tuple] = []
        self.hooks: dict[str, object] = {}  # что страница делает в ответ на клик по элементу
        self.focus: dict | None = None
        self.drop_typing = False  # редактор после очистки потерял фокус — ввод пропал
        self.keyboard = FakeKeyboard(self)

    def locator(self, selector: str):
        if ":visible" in selector:  # псевдо Playwright: остаются только видимые
            base = selector.replace(":visible", "")
            found = self.elements.get(selector, self.elements.get(base, []))
            return FakeLocator(self, selector, [e for e in found if e["visible"]])
        return FakeLocator(self, selector, self.elements.get(selector, []))

    def get_by_text(self, phrase: str, exact=False):
        found = [
            {"text": element["text"], "visible": element["visible"], "value": "", "attrs": {}}
            for elements in self.elements.values()
            for element in elements
            if phrase in element["text"]
        ]
        return FakeLocator(self, f"text={phrase}", found)

    def wait_for_timeout(self, ms: int) -> None:
        pass

    def goto(self, url: str, **kwargs) -> None:
        self.actions.append(("goto", url))  # адрес после перехода задан в конструкторе: биржа перекидывает

    def wait_for_url(self, pattern: str, **kwargs) -> None:
        self.actions.append(("wait_url", pattern))

    def set_viewport_size(self, size: dict) -> None:
        self.actions.append(("viewport", size["height"]))

    def evaluate(self, script: str) -> None:
        pass

    def screenshot(self, path: str) -> None:
        self.actions.append(("shot", Path(path).name.split("-")[0]))


def element(text: str = "", *, visible: bool = True, value: str = "", placeholder: str = "") -> dict:
    attrs = {"placeholder": placeholder} if placeholder else {}
    return {"text": text, "visible": visible, "value": value, "attrs": attrs}


def test_deadline_rounds_up_to_what_kwork_offers():
    assert browser._deadline(None) == (3, "3 дня")  # срок не указан — три дня
    assert browser._deadline(5) == (5, "5 дней")
    assert browser._deadline(8) == (10, "10 дней")  # восьми дней в списке нет
    assert browser._deadline(14) == (14, "2 недели")
    assert browser._deadline(45) == (60, "2 месяца")  # дольше двух месяцев Kwork не предлагает


def test_price_limits_come_from_the_field_hint():
    page = FakePage("", {browser.PRICE_FIELD: [element(placeholder="2\u00a0000 - 30\u00a0000")]})
    assert browser._price_limits(page) == (2000, 30000)
    assert browser._price_limits(FakePage("", {})) == (None, None)


def test_offer_button_must_be_visible_and_not_about_the_customer():
    # в карточках общего списка та же кнопка спрятана (видна только на телефоне)
    listing = FakePage("https://kwork.ru/projects", {OFFER: [element("Предложить услугу", visible=False)]})
    assert browser._find_offer_button(listing) is None

    order = FakePage(
        "https://kwork.ru/projects/1/view",
        {
            REVIEW: [element("Оставить отзыв")],
            OFFER: [
                element("Оставить отзыв"),
                element("Предложить услугу", visible=False),
                element("Предложить услугу"),
            ],
        },
    )
    assert browser._find_offer_button(order).inner_text() == "Предложить услугу"


def test_closed_orders_button_for_the_customer_is_not_an_offer_button():
    """26.12.2026: заказ закрылся раньше автоотправки, и на его месте Kwork показал ту же по стилю
    кнопку заказчика «Опубликовать похожий проект» — бот нажал её и уехал в форму заказчика."""
    closed = FakePage(
        "https://kwork.ru/projects/3280790/view",
        {
            OFFER: [
                element("Опубликовать похожий проект"),
                element("Смотреть все проекты"),
            ]
        },
    )
    assert browser._find_offer_button(closed) is None
    with pytest.raises(browser.OrderClosed):  # откликов на странице нет — заказ закрыт
        browser._open_offer_form(closed)


def test_customers_project_form_after_the_click_means_the_order_is_closed():
    """Страховка: если после нажатия открылась форма заказчика, а не отклика, — заказ закрыт, а не
    «форма не заполнилась»."""
    page = FakePage(
        "https://kwork.ru/new_project?id=1",
        {OFFER: [element("Предложить услугу")]},
    )
    with pytest.raises(browser.OrderClosed):
        browser._open_offer_form(page)


def test_closed_order_is_recognised_by_the_silent_redirect():
    def opened(url):
        return SimpleNamespace(new_page=lambda: FakePage(url, {}), close=lambda: None)

    with pytest.raises(browser.OrderClosed):  # закрытый заказ Kwork молча уводит в общий список
        browser._open_offer_page(opened("https://kwork.ru/projects"), "1")
    with pytest.raises(browser.SessionError, match="войти"):
        browser._open_offer_page(opened("https://kwork.ru/login"), "1")
    page = browser._open_offer_page(opened("https://kwork.ru/projects/1/view"), "1")
    assert page.url.endswith("/projects/1/view")


def test_form_wait_gives_the_button_time_to_appear(monkeypatch):
    monkeypatch.setattr(browser, "SCREENSHOTS", SHOTS)
    waited = []
    original = FakeLocator.wait_for

    def spy(self, state=None, timeout=None):
        waited.append((self.selector, state, timeout))
        original(self, state, timeout)

    monkeypatch.setattr(FakeLocator, "wait_for", spy)
    page = FakePage("https://kwork.ru/projects/1/view", {OFFER: [element("Предложить услугу")]})
    browser._open_offer_form(page)
    assert waited[0] == (OFFER, "attached", 12_000)  # страница достраивается позже события загрузки
    assert ("click", OFFER, "Предложить услугу") in page.actions
    assert ("wait_url", "**/new_offer*") in page.actions


def test_typed_text_replaces_the_saved_draft_and_must_really_land():
    # Kwork хранит черновик формы: открывается она уже с текстом
    saved = FakePage("", {browser.DESCRIPTION_EDITOR: [element("прежний черновик" + LONG)]})
    assert browser._type_text(saved, browser.DESCRIPTION_EDITOR, "новый текст" + LONG) is True
    assert saved.elements[browser.DESCRIPTION_EDITOR][0]["text"] == "новый текст" + LONG
    assert ("key", "Control+A") in saved.actions and ("key", "Delete") in saved.actions
    # после очистки редактор перерисовывается: без второго клика ввод пропадает — и это видно
    saved.focus, saved.drop_typing = None, True
    assert browser._type_text(saved, browser.DESCRIPTION_EDITOR, "новый текст" + LONG) is False
    # остаток прежнего черновика рядом с новым текстом — тоже не годится
    stuck = FakePage("", {browser.DESCRIPTION_EDITOR: [element("остаток" + LONG)]})
    stuck.drop_typing = True
    assert browser._type_text(stuck, browser.DESCRIPTION_EDITOR, "новый текст" + LONG) is False
    assert browser._type_text(FakePage("", {}), browser.DESCRIPTION_EDITOR, "текст") is False


def form_page() -> FakePage:
    return FakePage(
        "https://kwork.ru/new_offer?project=1",
        {
            browser.DESCRIPTION_EDITOR: [element()],
            browser.TITLE_EDITOR: [element()],
            browser.PRICE_FIELD: [element(placeholder="2 000 - 30 000")],
            browser.DEADLINE_TOGGLE: [element("")],
            browser.DEADLINE_OPTION: [element(label, visible=False) for label in browser.DEADLINES.values()],
            CHOSEN: [element(value="")],
            "button": [element("Предложить услугу"), element("Окей!"), element("Предложить")],
        },
    )


# Что Kwork кладёт в поле срока, когда в списке выбрано «2 недели» и т. п.
STORED_AS = {"2 недели": "14 дней", "3 недели": "21 день", "1 месяц": "30 дней", "2 месяца": "60 дней"}


def kwork_shows_the_choice(page: FakePage) -> None:
    """Список срока закрыт; клик по нему открывает варианты, клик по открытому — закрывает.
    Выбранный срок Kwork кладёт в отдельное поле — текстом списка его не прочесть."""

    def toggle(text):
        if page.elements.get(browser.DEADLINE_OPEN):  # открыт → закрыть
            page.elements[browser.DEADLINE_OPEN] = []
            for option in page.elements[browser.DEADLINE_OPTION]:
                option["visible"] = False
            return
        page.elements[browser.DEADLINE_OPEN] = [element()]
        for option in page.elements[browser.DEADLINE_OPTION]:
            option["visible"] = True

    page.hooks[browser.DEADLINE_TOGGLE] = toggle
    page.hooks[browser.DEADLINE_OPTION] = lambda text: page.elements[CHOSEN][0].update(
        value=STORED_AS.get(text, text)
    )


def test_deadline_choice_is_verified_by_the_field_kwork_shows_it_in():
    page = form_page()
    kwork_shows_the_choice(page)
    assert browser._pick_deadline(page, None) == "3 дня"
    assert browser._pick_deadline(page, 9) == "10 дней"
    page.hooks[browser.DEADLINE_OPTION] = lambda text: None  # выбор не сработал
    assert browser._pick_deadline(page, None) == ""
    page.elements[browser.DEADLINE_TOGGLE] = []  # списка нет вовсе
    assert browser._pick_deadline(page, None) == ""


def test_deadline_list_left_open_by_the_price_field_is_closed_before_opening():
    """Настоящий сбой 2026-12-07: у заказов подороже Tab из цены сам уводит курсор в список срока —
    он «открыт», но вариантов в нём нет, и клик бота его просто закрывал."""
    page = form_page()
    kwork_shows_the_choice(page)
    page.elements[browser.DEADLINE_OPEN] = [element()]
    assert browser._pick_deadline(page, 2) == "2 дня"
    clicks = [action for action in page.actions if action[:2] == ("click", browser.DEADLINE_TOGGLE)]
    assert len(clicks) == 2  # закрыть, затем открыть


def test_two_weeks_are_recognised_by_what_kwork_stores_in_the_field():
    page = form_page()
    kwork_shows_the_choice(page)
    assert browser._pick_deadline(page, 14) == "2 недели"
    assert page.elements[CHOSEN][0]["value"] == "14 дней"  # в списке «2 недели», в поле — «14 дней»
    assert browser._same_deadline("1 месяц", "30 дней")
    assert not browser._same_deadline("2 недели", "21 день") and not browser._same_deadline("3 дня", "")


def test_deadline_list_that_did_not_open_is_tried_again():
    page = form_page()
    kwork_shows_the_choice(page)
    steady = page.hooks[browser.DEADLINE_TOGGLE]
    swallowed = [1]

    def flaky(text):  # первый клик страница проглотила — форма перестраивалась
        if swallowed[0]:
            swallowed[0] -= 1
            return
        steady(text)

    page.hooks[browser.DEADLINE_TOGGLE] = flaky
    assert browser._pick_deadline(page, 5) == "5 дней"


def test_pricier_orders_have_no_title_field_and_that_is_fine():
    """Поля «Название заказа» в форме может не быть вовсе — оно необязательное, и пропускать его
    нельзя считать неудачей. (На дорогих заказах оно скрыто, пока не выбран порядок оплаты, —
    это отдельный случай, ниже.)"""
    page = form_page()
    kwork_shows_the_choice(page)
    page.elements[browser.TITLE_EDITOR] = [element(visible=False)]
    missing, _ = browser._fill_form(page, "Текст отклика", 9000, 5, "Название")
    assert missing == ""
    page.elements[browser.TITLE_EDITOR] = []  # или его нет вовсе
    assert browser._fill_form(page, "Текст отклика", 9000, 5, "Название")[0] == ""


FULL = "Целиком, когда заказ выполнен"
STAGES = "По мере выполнения задач"


def kwork_asks_how_to_pay(page: FakePage, *, obey: bool = True) -> None:
    """Дорогой заказ: Kwork спрашивает «Желаемый порядок оплаты» и прячет «Название заказа», пока
    порядок не выбран; выбранному варианту ставит класс active."""
    full, stages = element(FULL), element(STAGES)
    full["attrs"]["class"], stages["attrs"]["class"] = "offer-payment-type__item", "offer-payment-type__item"
    page.elements[browser.PAYMENT_BLOCK] = [element("Желаемый порядок оплаты")]
    page.elements[browser.PAYMENT_OPTION] = [full, stages]
    page.elements[browser.TITLE_EDITOR] = [element(visible=False)]

    def choose(text: str) -> None:
        for option in page.elements[browser.PAYMENT_OPTION]:
            chosen = " active" if option["text"] == text else ""
            option["attrs"]["class"] = "offer-payment-type__item" + chosen
        page.elements[browser.TITLE_EDITOR][0]["visible"] = text == FULL

    page.hooks[browser.PAYMENT_OPTION] = choose if obey else (lambda text: None)


def payment_clicks(page: FakePage) -> list[str]:
    return [action[2] for action in page.actions if action[:2] == ("click", browser.PAYMENT_OPTION)]


def test_expensive_order_is_always_paid_in_full_after_the_order_is_done():
    """Жалоба владельца 2026-12-09: на заказе с ценой побольше Kwork спрашивает, как оплатить заказ,
    и без выбора «Предложить» не отправляет. Всегда «Целиком, когда заказ выполнен»."""
    page = form_page()
    kwork_shows_the_choice(page)
    kwork_asks_how_to_pay(page)
    missing, _ = browser._fill_form(page, "Текст отклика", 7000, 3, "Парсер резервной копии")
    assert missing == ""
    assert payment_clicks(page) == [FULL]
    assert page.elements[browser.PAYMENT_OPTION][0]["attrs"]["class"].endswith("active")
    assert not page.elements[browser.PAYMENT_OPTION][1]["attrs"]["class"].endswith("active")
    assert page.elements[browser.TITLE_EDITOR][0]["text"] == "Парсер резервной копии"  # название появилось


def test_when_kwork_does_not_take_the_choice_the_person_is_told_what_is_missing():
    page = form_page()
    kwork_shows_the_choice(page)
    kwork_asks_how_to_pay(page, obey=False)
    missing, _ = browser._fill_form(page, "Текст отклика", 7000, 3, "Парсер резервной копии")
    assert missing == "порядок оплаты (целиком или по частям)"  # человек увидит, что именно не вышло


def test_an_ordinary_order_is_not_asked_about_payment_at_all():
    page = form_page()
    kwork_shows_the_choice(page)
    assert browser._fill_form(page, "x" * 60, 2000, 2, "Т")[0] == ""
    assert payment_clicks(page) == []


def test_the_full_payment_option_is_found_even_if_its_wording_changes():
    page = form_page()
    kwork_shows_the_choice(page)
    kwork_asks_how_to_pay(page)
    page.elements[browser.PAYMENT_OPTION][0]["text"] = "Вся сумма по готовности"
    page.elements[browser.PAYMENT_OPTION][1]["text"] = "По мере задач"
    assert browser._fill_form(page, "x" * 60, 7000, 3, "Т")[0] == ""
    assert payment_clicks(page) == ["Вся сумма по готовности"]


def test_the_stages_option_is_never_taken_even_if_it_comes_first():
    """«Только после завершения — всегда»: стояй оплата по частям первой, бот всё равно возьмёт
    «Целиком»; а если он узнаёт только «по частям» — ничего не выберет и скажет об этом."""
    page = form_page()
    kwork_shows_the_choice(page)
    kwork_asks_how_to_pay(page)
    page.elements[browser.PAYMENT_OPTION] = [element(STAGES), element(FULL)]
    assert browser._pay_in_full(page) is True
    assert payment_clicks(page) == [FULL]
    page.elements[browser.PAYMENT_OPTION] = [element("Этапами, по задачам"), element("Вариант Б")]
    assert browser._pay_in_full(page) is False
    assert payment_clicks(page) == [FULL]  # во второй раз клика не было


def test_unknown_payment_options_are_never_guessed():
    """«Только после завершения — всегда»: если подписи изменились так, что не понять, где что,
    бот ничего не выбирает и говорит, чего не хватает, — лучше не отправить, чем выбрать части."""
    page = form_page()
    kwork_shows_the_choice(page)
    kwork_asks_how_to_pay(page)
    page.elements[browser.PAYMENT_OPTION][0]["text"] = "Вариант А"
    page.elements[browser.PAYMENT_OPTION][1]["text"] = "Вариант Б"
    assert browser._fill_form(page, "x" * 60, 7000, 3, "Т")[0] == "порядок оплаты (целиком или по частям)"
    assert payment_clicks(page) == []


def test_a_hidden_payment_block_is_no_question_at_all():
    """Блок есть в разметке, но спрятан (как у недорогого заказа): обычный заказ уходит как прежде."""
    page = form_page()
    kwork_shows_the_choice(page)
    page.elements[browser.PAYMENT_BLOCK] = [element("Желаемый порядок оплаты", visible=False)]
    page.elements[browser.PAYMENT_OPTION] = [element(FULL, visible=False), element(STAGES, visible=False)]
    assert browser._fill_form(page, "x" * 60, 2000, 2, "Т")[0] == ""
    assert payment_clicks(page) == []


def test_a_choice_already_made_is_not_clicked_again():
    page = form_page()
    kwork_shows_the_choice(page)
    kwork_asks_how_to_pay(page)
    page.elements[browser.PAYMENT_OPTION][0]["attrs"]["class"] = "offer-payment-type__item active"
    page.elements[browser.TITLE_EDITOR][0]["visible"] = True
    assert browser._pay_in_full(page) is True and payment_clicks(page) == []


def test_form_is_filled_the_way_kwork_expects():
    page = form_page()
    kwork_shows_the_choice(page)
    page.elements[browser.DESCRIPTION_EDITOR][0]["text"] = "старый черновик" + LONG
    comment = "Здравствуйте!\n\nСделаю под ключ." + LONG
    missing, note = browser._fill_form(page, comment, 500, None, "Парсер товаров" * 10)
    assert missing == ""
    assert note == "цену поставил 2000 ₽ — так требуют лимиты заказа"
    fields = page.elements
    assert fields[browser.DESCRIPTION_EDITOR][0]["text"] == comment  # прежний черновик заменён
    assert fields[browser.TITLE_EDITOR][0]["text"] == ("Парсер товаров" * 10)[: browser.TITLE_MAX]
    assert fields[browser.PRICE_FIELD][0]["value"] == "2000"
    assert fields[CHOSEN][0]["value"] == "3 дня"

    page = form_page()
    kwork_shows_the_choice(page)
    missing, note = browser._fill_form(page, comment, 9000, 5, "Т")
    assert missing == "" and note == "" and page.elements[browser.PRICE_FIELD][0]["value"] == "9000"
    # у заказа нет бюджета: бот берёт минимум, который разрешает Kwork, и говорит об этом
    bare = form_page()
    missing, note = browser._fill_form(bare, "x" * 60, None, None, "Т")
    assert missing == "срок выполнения (список на странице)"  # выбора срока на этой заглушке нет
    assert bare.elements[browser.PRICE_FIELD][0]["value"] == "2000"
    assert note == "цену поставил 2000 ₽ — так требуют лимиты заказа"


def test_submit_needs_kwork_to_confirm_or_it_is_not_marked_as_sent():
    assert browser._sent(FakePage("https://kwork.ru/manage-orders", {})) is True
    still = {browser.PRICE_FIELD: [element()]}
    assert browser._sent(FakePage("https://kwork.ru/new_offer?project=1", still)) is False
    assert browser._sent(FakePage("https://kwork.ru/login", {})) is False  # сессия слетела посреди дела
    assert browser._sent(FakePage("https://kwork.ru/projects/1/success", {})) is True  # ушёл с формы


@pytest.fixture
def no_browser(monkeypatch, tmp_path):
    monkeypatch.setattr("playwright.sync_api.sync_playwright", contextlib.nullcontext)
    monkeypatch.setattr(browser, "SCREENSHOTS", tmp_path)


def run_offer(monkeypatch, page: FakePage, *, submit: bool) -> browser.SendResult:
    monkeypatch.setattr(browser, "_open_logged_in", lambda *args: ("state", None, page))
    kwork_shows_the_choice(page)
    args = (None, "kwork", 1, "1", "Текст отклика" + LONG, 500, None, submit, "Название")
    return browser._run_offer_page(*args)


def test_prepare_stops_before_the_submit_button(monkeypatch, no_browser):
    page = form_page()
    result = run_offer(monkeypatch, page, submit=False)
    assert result.needs_confirm and not result.sent and "цену поставил 2000 ₽" in result.text
    assert "Нажми «✅ Подтвердить»" in result.text
    clicked = [action[2] for action in page.actions if action[0] == "click"]
    assert "Предложить" not in clicked  # кнопку отправки не трогали
    assert ("viewport", browser.FORM_VIEWPORT["height"]) in page.actions  # форма целиком в одном кадре
    assert page.actions[-1] == ("shot", "kwork")


def test_submit_presses_exactly_the_offer_button(monkeypatch, no_browser):
    page = form_page()
    result = run_offer(monkeypatch, page, submit=True)
    assert not result.sent  # страница формы осталась — отправка не подтверждена
    assert "Мои отклики" in result.text  # прежде чем повторять — проверь, не ушёл ли отклик
    assert page.actions[-1] == ("shot", "kwork")
    assert ("click", "button", "Предложить") in page.actions  # а не «Предложить услугу» и не «Окей!»


def test_browser_failure_after_click_is_ambiguous_and_not_a_retryable_error(monkeypatch, no_browser):
    def interrupted(*args, **kwargs):
        raise RuntimeError("соединение оборвалось")

    monkeypatch.setattr(browser, "_wait_for_sent", interrupted)
    page = form_page()
    result = run_offer(monkeypatch, page, submit=True)
    assert not result.sent and result.unconfirmed and "Мои отклики" in result.text
    assert ("click", "button", "Предложить") in page.actions

    monkeypatch.setattr(browser, "_fill_form", interrupted)
    page = form_page()
    result = run_offer(monkeypatch, page, submit=True)
    assert not result.sent and not result.unconfirmed
    assert ("click", "button", "Предложить") not in page.actions


def test_form_kwork_did_not_accept_is_explained_by_its_own_captions(monkeypatch, no_browser):
    page = form_page()
    page.elements[browser.FORM_ERRORS] = [element("Стоимость может быть от 2 000 руб. до 30 000 руб.")]
    result = run_offer(monkeypatch, page, submit=True)
    assert "Подписи биржи под полями: Стоимость может быть от 2 000 руб." in result.text


async def test_both_steps_carry_the_order_title_to_the_form(monkeypatch):
    seen = []

    async def fake_run(function, *args):
        seen.append(args)
        return browser.SendResult(True, "готово", needs_confirm=True)

    monkeypatch.setattr(browser.asyncio, "to_thread", fake_run)
    sessions, order = SimpleNamespace(), ("kwork", 1, "5", "текст", 100, None, "Парсер")
    assert (await browser.prepare_offer(sessions, *order)).needs_confirm
    await browser.submit_offer(sessions, *order)
    assert [args[7] for args in seen] == [False, True]  # первый шаг без отправки, второй — с ней
    assert all(args[8] == "Парсер" for args in seen)
    other = await browser.prepare_offer(sessions, "flru", 1, "5", "текст", 100, None)
    assert other.text == "Отправка на flru пока не подключена"


def test_slow_redirect_after_submit_counts_as_sent(monkeypatch):
    polls = []
    original = FakePage.wait_for_timeout

    def tick(self, ms):  # часы заглушки идут вместе с опросами
        polls.append(ms)
        original(self, ms)
        if len(polls) == 5:  # Kwork подумал две с половиной секунды и ушёл с формы
            self.url, self.elements = "https://kwork.ru/projects/1?offer=sent", {}

    monkeypatch.setattr(FakePage, "wait_for_timeout", tick)
    monkeypatch.setattr(browser, "_clock", lambda: len(polls) * 0.5)
    page = FakePage("https://kwork.ru/new_offer?project=1", {browser.PRICE_FIELD: [element()]})
    assert browser._wait_for_sent(page) is True and len(polls) == 5

    def plain(self, ms):  # теперь Kwork молчит и остаётся на форме
        polls.append(ms)
        original(self, ms)

    monkeypatch.setattr(FakePage, "wait_for_timeout", plain)
    polls.clear()
    page = FakePage("https://kwork.ru/new_offer?project=1", {browser.PRICE_FIELD: [element()]})
    assert browser._wait_for_sent(page, timeout_ms=3_000) is False  # Kwork молчит: сдаёмся через 3 с
    assert len(polls) == 6


def test_small_helpers():
    assert browser._squash(" a\n\n b \n c ") == "abc"
    assert browser.SUBMIT_BUTTON.search("Предложить")
    assert not browser.SUBMIT_BUTTON.search("Предложить услугу")
    assert re.fullmatch(r"\s*3 дня\s*", " 3 дня ")
