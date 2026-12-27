"""Пакеты кворка на Kwork: «Эконом / Стандарт / Бизнес» — что придумывает модель, что считает код
по правилам биржи, как это показывается в карточке и как заполняется форма (на фальшивой странице)."""

from __future__ import annotations

import re

import pytest

from flbot.engine.base import EngineError
from flbot.market import publisher as pub
from flbot.market.drafts import (
    CATEGORY_NAME,
    DEFAULT_OPTIONS,
    DEFAULT_PACKAGE_TEXTS,
    OPTION_NAME_MAX,
    PACKAGE_DAYS_MAX,
    PACKAGES,
    PRICE_MAX_ASKED,
    PRICES,
    KworkDraft,
    fixed_options,
    from_answer,
    next_price,
    option_line,
    package_texts,
)
from tests.test_market import ANSWER, DESC, INSTR
from tests.test_market_bot import invented, market_app, stored_id
from tests.test_tz_files import Click

PACKAGED = {
    **ANSWER,
    "packages": {
        "standard": "Бот по одному сценарию: кнопки, приём заявок, уведомления админу, инструкция",
        "medium": "Всё из «Эконом» + база данных, выгрузка заявок в таблицу, два круга правок",
        "premium": "Всё из «Стандарт» + оплата, рассылка, запуск на сервере, поддержка неделю",
    },
    "options": [
        {
            "name": "Инструкция",
            "hint": "Как запустить бота у себя",
            "in": ["эконом", "стандарт", "бизнес"],
        },
        {
            "name": "Выгрузка в таблицу",
            "hint": "Заявки уходят в Гугл Таблицу",
            "in": ["стандарт", "бизнес"],
        },
        {"name": "Запуск на сервере", "hint": "Бот работает круглосуточно", "in": ["бизнес"]},
    ],
}


# --- что выходит из ответа модели ---


def test_packages_and_options_are_taken_from_the_model_answer():
    draft = from_answer(PACKAGED)
    assert [package.title for package in draft.packages] == ["Эконом", "Стандарт", "Бизнес"]
    assert [package.price for package in draft.packages] == [2500, 4500, 8000]
    assert [package.days for package in draft.packages] == [3, 4, 5]
    assert draft.packages[1].text.startswith("Всё из «Эконом» + база данных")
    assert [(option.name, option.levels) for option in draft.options] == [
        ("Инструкция", (True, True, True)),
        ("Выгрузка в таблицу", (False, True, True)),
        ("Запуск на сервере", (False, False, True)),
    ]
    assert option_line(draft.options[0]) == "«Инструкция» — все пакеты"
    assert option_line(draft.options[2]) == "«Запуск на сервере» — Бизнес"


def test_without_packages_from_the_model_the_usual_ones_are_used():
    draft = from_answer(ANSWER)
    assert set(draft.package_texts) == {"standard", "medium", "premium"}  # кворк «с пакетами»
    assert draft.packages[0].text == DEFAULT_PACKAGE_TEXTS[0].format(unit="1 бот")
    assert draft.packages[2].text == DEFAULT_PACKAGE_TEXTS[2]
    assert [option.name for option in draft.options] == [name for name, _hint, _levels in DEFAULT_OPTIONS]
    counts = [sum(option.levels[index] for option in draft.options) for index in range(3)]
    # в «Бизнес» опций больше, чем в «Стандарт», в «Стандарт» — чем в «Эконом»
    assert counts[0] < counts[1] < counts[2]


@pytest.mark.parametrize(
    "offered",
    [
        [],
        [{"name": "Одна опция", "in": ["эконом"]}],
        [{"name": "A", "in": ["эконом"]}, {"name": "Б", "in": ["эконом"]}],
        [
            {"name": "A", "in": ["эконом", "бизнес"]},
            {"name": "Б", "in": ["стандарт"]},
            {"name": "В", "in": ["бизнес"]},
        ],
        [
            {"name": "Только Бизнес", "in": ["бизнес"]},
            {"name": "Всё", "in": ["эконом", "стандарт", "бизнес"]},
            {"name": "Середина", "in": ["стандарт", "бизнес"]},
            {"name": "Лишняя", "in": ["бизнес"]},
        ],
        [{"name": "Продажа сайтов с гарантией лучшего результата", "in": "бизнес"}, "мусор", 42],
    ],
)
def test_options_are_always_three_and_a_ladder(offered):
    options = fixed_options(offered)
    assert 3 == len(options) == len({option.name.lower() for option in options})
    assert all(0 < len(option.name) <= OPTION_NAME_MAX for option in options)
    counts = [sum(option.levels[index] for option in options) for index in range(3)]
    assert 0 < counts[0] < counts[1] < counts[2]
    assert sum(option.levels[0] for option in options) == 1 and options[0].levels == (True, True, True)


def test_option_name_is_cut_by_a_word_and_hint_is_short():
    options = fixed_options(
        [{"name": "Настрою выгрузку заявок в таблицу Excel", "hint": "Подсказка " * 30, "in": "эконом"}]
    )
    assert options[0].name == "Настрою выгрузку" and len(options[0].hint) <= 100
    assert fixed_options([{"name": "A", "in": ["эконом"]}, {"name": "a", "in": ["бизнес"]}])[0].name == "A"


@pytest.mark.parametrize("price", [item for item in PRICES if item <= PRICE_MAX_ASKED])
@pytest.mark.parametrize("days", [1, 2, 7, 29, 30])
def test_package_prices_and_days_follow_the_rules_of_the_exchange(price, days):
    economy, standard, premium = KworkDraft(price=price, days=days).packages
    # цены — из списка биржи, каждая следующая больше, «Бизнес» отличается от «Эконом» не более чем в 5 раз
    assert all(package.price in PRICES for package in (economy, standard, premium))
    assert economy.price < standard.price < premium.price
    assert premium.price / economy.price <= 5
    assert standard.price >= 1000 and premium.price >= 1500  # минимумы списков самой биржи
    # в более мощном пакете срок не меньше, чем в более слабом
    assert economy.days <= standard.days <= premium.days <= PACKAGE_DAYS_MAX
    assert economy.price == price and economy.days == days  # кнопки «💰» и «📅» меняют «Эконом»


def test_next_price_rounds_up_to_the_list_of_the_exchange():
    assert next_price(2700) == 3000 and next_price(2000) == 2000 and next_price(10**7) == PRICES[-1]


def test_texts_of_packages_are_one_line_clean_and_not_too_long():
    draft = from_answer(
        {
            **ANSWER,
            "packages": {
                "standard": "Мало",
                "medium": "Свяжитесь по телефону 8 900 000 00 00",
                "premium": "**Жирно** и CAPSLOCK\nвторая строка",
            },
        }
    )
    assert package_texts(draft)["standard"] == DEFAULT_PACKAGE_TEXTS[0].format(unit="1 бот")
    assert package_texts(draft)["medium"] == DEFAULT_PACKAGE_TEXTS[1].format(unit="1 бот")
    assert "\n" not in package_texts(draft)["premium"]
    assert package_texts(draft)["premium"] == DEFAULT_PACKAGE_TEXTS[2].format(unit="1 бот")
    long = from_answer({**ANSWER, "packages": {"standard": "Очень длинное описание пакета " * 12}})
    assert len(package_texts(long)["standard"]) <= 120
    assert max(len(text) for text in package_texts(from_answer(ANSWER)).values()) <= 120


def test_packages_survive_saving_and_old_drafts_say_they_have_none():
    draft = from_answer(PACKAGED)
    again = KworkDraft.from_dict(draft.to_dict())
    assert again.package_texts == draft.package_texts and again.options == draft.options
    assert KworkDraft.from_dict(draft.to_dict()).packages[2].price == draft.packages[2].price
    old = KworkDraft.from_dict({"title": "Старый кворк", "price": 1500, "days": 2, "volume": "1 скрипт"})
    assert old.package_texts == {} and old.options == ()  # придуман до пакетов — модели предстоит дописать
    assert old.packages[0].price == 1500 and old.packages[2].text  # а в карточке всё равно три пакета
    assert old.category == CATEGORY_NAME and len(PACKAGES) == 3


# --- карточка в боте ---


async def test_the_card_shows_three_packages_and_options(tmp_path, monkeypatch):
    answers = [{"ideas": ["бот записи клиентов"]}, PACKAGED]
    app, db, _engine = await market_app(tmp_path, monkeypatch, answers)
    await app.cb_market(Click(1, "kw:new"))
    caption = app.bot.photos[-1]
    assert "📦 Эконом 2 500 ₽ / 3 дн. · Стандарт 4 500 ₽ / 4 дн. · Бизнес 8 000 ₽ / 5 дн." in caption
    details = app.bot.sent[-1]
    assert "📦 <b>Пакеты на Kwork</b>" in details
    assert "Эконом — 2 500 ₽ · 3 дня: Бот по одному сценарию" in details
    assert "Бизнес — 8 000 ₽ · 5 дней: Всё из «Стандарт»" in details
    assert "· «Инструкция» — все пакеты" in details and "· «Выгрузка в таблицу» — Стандарт, Бизнес" in details
    assert "· «Запуск на сервере» — Бизнес" in details
    saved = (await db.kv_get("kwork_drafts:1", {}))[await stored_id(db)]["draft"]
    assert len(saved["options"]) == 3 and saved["options"][2]["levels"] == [False, False, True]


async def test_price_and_days_buttons_move_the_packages_too(tmp_path, monkeypatch):
    app, db, _engine = await invented(tmp_path, monkeypatch)
    item_id = await stored_id(db)
    await app.cb_market(Click(1, f"kw:price:{item_id}"))
    await app.cb_market(Click(1, f"kw:days:{item_id}"))
    assert (
        "📦 Эконом 3 000 ₽ / 4 дн. · Стандарт 6 000 ₽ / 5 дн. · Бизнес 10 000 ₽ / 6 дн."
        in app.bot.photos[-1]
    )


async def test_a_kwork_invented_before_packages_gets_them_from_the_model_when_shown(
    tmp_path, monkeypatch
):
    app, db, engine = await market_app(tmp_path, monkeypatch, [PACKAGES_ANSWER])
    old = {
        "title": "Напишу парсер цен",
        "description": DESC,
        "instruction": INSTR,
        "volume": "1 парсер",
        "price": 1500,
        "days": 2,
        "type": "Парсеры",
    }
    await db.kv_set("kwork_drafts:1", {"abc": {"draft": old, "created": 1}})
    assert engine.calls == 0
    await app.cb_market(Click(1, "kw:show:abc"))
    assert engine.calls == 1 and "Опиши пакеты" in engine.prompts[0]
    assert "Напишу парсер цен" in engine.prompts[0]
    saved = (await db.kv_get("kwork_drafts:1", {}))["abc"]["draft"]
    assert saved["package_texts"]["standard"] == PACKAGES_ANSWER["packages"]["standard"]
    assert saved["options"][0]["name"] == "Инструкция"
    assert (
        "📦 Эконом 1 500 ₽ / 2 дн. · Стандарт 3 000 ₽ / 3 дн. · Бизнес 5 000 ₽ / 4 дн."
        in app.bot.photos[-1]
    )
    await app.cb_market(Click(1, "kw:show:abc"))  # пакеты уже есть — модель больше не спрашивают
    assert engine.calls == 1


async def test_if_the_model_does_not_answer_the_old_kwork_shows_the_usual_packages(
    tmp_path, monkeypatch
):
    app, db, engine = await market_app(tmp_path, monkeypatch)
    engine.answers = [EngineError("модель молчит")]
    old = {"title": "Старый", "price": 500, "days": 1}
    await db.kv_set("kwork_drafts:1", {"abc": {"draft": old, "created": 1}})
    await app.cb_market(Click(1, "kw:show:abc"))
    assert engine.calls == 1 and "📦 Эконом 500 ₽ / 1 дн. · Стандарт 1 000 ₽ / 2 дн." in app.bot.photos[-1]
    assert (await db.kv_get("kwork_drafts:1", {}))["abc"]["draft"] == old


PACKAGES_ANSWER = {
    "packages": PACKAGED["packages"],
    "options": PACKAGED["options"],
}


# --- заполнение формы: фальшивая страница ---


class Box:
    """Элемент фальшивой страницы: щелчок ставит в него «курсор», ввод пишется в него же."""

    def __init__(self, page, selector: str) -> None:
        self.page, self.selector = page, selector

    @property
    def first(self):
        return self

    def locator(self, selector: str) -> Box:
        return Box(self.page, f"{self.selector} {selector}")

    def count(self) -> int:
        return self.page.count(self.selector)

    def is_disabled(self) -> bool:
        return self.page.switch_disabled

    def scroll_into_view_if_needed(self, timeout=None) -> None:
        self.page.log.append(("scroll", self.selector))

    def click(self, timeout=None) -> None:
        self.page.log.append(("click", self.selector))
        self.page.focus = self.selector

    def inner_text(self) -> str:
        return self.page.text(self.selector)

    def filter(self, has_text=None):
        # список цен: вариант — по доле продавца, а в самом поле списка стоит цена для заказчика
        key = self.selector.split(" ")[0][len("#price") : -len("Select_chosen")]
        seller = int(re.search(r"\d+", str(has_text)).group(0))
        self.page.prices[f"#price{key}Select"] = str(round(seller / 0.8))
        self.page.log.append(("filter", key, str(has_text)))
        return self

    def nth(self, index: int):
        return self

    def evaluate(self, js: str, arg=None):  # клик событием — то же, что щелчок
        assert js == pub.CLICK_ELEMENT_JS
        self.click()
        return None

    def input_value(self) -> str:  # что в поле: туда писала клавиатура или fill
        return self.page.typed.get(self.selector, "")

    def fill(self, text: str) -> None:
        self.page.typed[self.selector] = text
        self.page.log.append(("fill", self.selector, text))

    def wait_for(self, state="visible", timeout=None) -> None:
        self.page.log.append(("wait", self.selector, state))
        if state == "hidden" and not self.page.modal_closes:
            raise TimeoutError("окно не закрылось")
        if state == "visible" and self.page.no_modal:
            if "js-bundle-item__field_add-custom" not in "".join(
                entry[1] for entry in self.page.log if entry[0] == "evaluate"
            ):
                raise TimeoutError("окна нет")  # клик не дошёл — событием окно откроется


class Page:
    """Фальшивая страница формы: помнит, что ввели, что выбрали и как ответила биржа."""

    def __init__(
        self,
        *,
        has_switch=True,
        switch_disabled=False,
        switch_works=True,
        errors=(),
        modal_closes=True,
        modal_text="Добавление опции Добавить",
        names=None,
        tick_ok=True,
        save_stays_inactive=False,
        typing_lost=False,
    ) -> None:
        self.has_switch = has_switch
        self.switch_disabled = switch_disabled
        self.switch_works = switch_works
        self.switch = False
        self.errors = list(errors)
        self.modal_closes = modal_closes
        self.no_modal = False
        self.save_stays_inactive = save_stays_inactive
        self.typing_lost = typing_lost  # клавиатура печатает «мимо поля» — клик по полю не дошёл
        self.modal_text = modal_text
        self.names = names
        self.tick_ok = tick_ok
        self.bundle_only = False  # рубрика пакетного оформления («Создание сайта»): всё в колонке «Эконом»
        self.ready_ticked: list[str] = []  # какие готовые опции рубрики отмечены во «Экономе»
        self.log: list = []
        self.focus: str | None = None
        self.typed: dict[str, str] = {}
        self.values: dict[str, str] = {}
        self.prices: dict[str, str] = {}

    keyboard = property(lambda self: self)

    def locator(self, selector: str) -> Box:
        return Box(self, selector)

    def press(self, key: str) -> None:
        self.log.append(("key", key))

    def type(self, text: str, delay=None) -> None:
        lost = self.typing_lost and self.focus and "input[placeholder" in self.focus  # только окно опции
        if not lost:
            self.typed[self.focus] = self.typed.get(self.focus, "") + text
        self.log.append(("type", self.focus, text))

    def wait_for_timeout(self, ms: int) -> None:
        self.log.append(("pause", ms))

    def wait_for_function(self, js: str, arg=None, timeout=None) -> None:  # кнопка «Добавить» активна
        self.log.append(("wait_function", js[:40]))
        if self.save_stays_inactive:
            raise TimeoutError("кнопка «Добавить» не активна")

    def count(self, selector: str) -> int:
        if selector == pub.BUNDLE_ERRORS:
            return len(self.errors)
        return int(self.has_switch) if selector == "#bundle-switch" else 1

    def text(self, selector: str) -> str:
        if selector == pub.BUNDLE_ERRORS:
            return "; ".join(self.errors)
        return self.modal_text if selector == pub.OPTION_MODAL else next(iter(self.prices.values()), "")

    def evaluate(self, js: str, arg=None):
        if js == pub.DISABLED_JS:
            return self.switch_disabled
        if js == pub.CLICK_JS:
            self.log.append(("evaluate", "click", arg))
            self.switch = self.switch_works
            return None
        if js == pub.CHECKED_JS:
            return self.switch
        if js == pub.VALUE_JS:
            if "description" in arg:  # что редактор записал в хранилище — то, что в него ввели
                return self.typed.get(arg.replace("#bundle-", "#editor-bundle-"), "")
            return self.prices.get(arg, self.values.get(arg, ""))
        if js == pub.SET_SELECT_JS:
            self.values[arg[0]] = arg[1]
            self.log.append(("select", arg[0], arg[1]))
            return True
        if js == pub.OPTION_NAMES_JS:
            return list(self.names or [])
        if js == pub.TICK_OPTIONS_JS:
            self.log.append(("tick", arg))
            keys = ("standard", "medium", "premium")
            return [
                [index, key, bool(arg[index][column]) if self.tick_ok else False]
                for index in range(len(arg))
                for column, key in enumerate(keys)
            ]
        if js == pub.BUNDLE_ONLY_JS:
            return self.bundle_only
        if js == pub.READY_OPTIONS_JS:
            self.log.append(("ready", arg))
            return list(self.ready_ticked)
        if "window.scrollTo" in js:
            return None
        raise AssertionError(f"не ждали такого скрипта: {js[:60]}")

    def chosen_price(self, pattern: str) -> None:
        """Список цен отдаёт вариант по доле продавца — сама цена в поле списка."""
        seller = int(re.search(r"\d+", pattern).group(0))
        self.prices[f"#price{self.pending_key}Select"] = str(round(seller / 0.8))


def page_with(draft, **options) -> Page:
    return Page(names=[option.name for option in draft.options], **options)

@pytest.fixture
def no_shots(monkeypatch):
    monkeypatch.setattr(pub, "_screenshot", lambda page, name: None)


def test_where_the_exchange_keeps_one_package_the_form_stays_single(no_shots):
    draft = from_answer(PACKAGED)
    page = page_with(draft, switch_disabled=True)
    assert pub._fill_packages(page, draft) is False and not page.typed
    page = page_with(draft, switch_works=False)  # щёлкнули — переключатель не переключился
    assert pub._fill_packages(page, draft) is False and not page.typed
    page = page_with(draft, has_switch=False)
    assert pub._fill_packages(page, draft) is False


def test_packages_are_filled_in_the_order_of_the_exchange(no_shots):
    draft = from_answer(PACKAGED)
    page = page_with(draft)
    assert pub._fill_packages(page, draft) is True
    assert ("evaluate", "click", ["bundle-switch"]) in page.log  # сначала «3 пакета»
    assert [page.typed[f"#editor-bundle-{key}-description"] for key, _title in PACKAGES] == [
        package.text for package in draft.packages
    ]
    assert [(page.values[f"#bundle-{key}-days"]) for key, _title in PACKAGES] == ["3", "4", "5"]
    assert page.prices == {
        "#priceStandardSelect": "2500",
        "#priceMediumSelect": "4500",
        "#pricePremiumSelect": "8000",
    }
    ticks = [entry for entry in page.log if entry[0] == "tick"]
    assert ticks == [("tick", [[True, True, True], [False, True, True], [False, False, True]])]
    added = [entry[2] for entry in page.log if entry[0] == "type" and "input[placeholder" in str(entry[1])]
    assert added == ["Инструкция", "Как запустить бота у себя", "Выгрузка в таблицу",
                     "Заявки уходят в Гугл Таблицу", "Запуск на сервере", "Бот работает круглосуточно"]


def test_errors_of_the_exchange_about_packages_are_a_form_problem(no_shots):
    draft = from_answer(PACKAGED)
    page = page_with(draft, errors=["В пакете Бизнес должно быть предложено больше опций, чем в Стандарт"])
    with pytest.raises(pub.FormProblem, match="больше опций"):
        pub._fill_packages(page, draft)
    page = page_with(draft, tick_ok=False)
    with pytest.raises(pub.FormProblem, match="опций отмечено не так: 6"):
        pub._fill_packages(page, draft)


def test_an_option_the_exchange_did_not_accept_is_retried_without_a_hint_and_then_reported(no_shots):
    draft = from_answer(PACKAGED)
    page = page_with(draft, modal_closes=False)
    page.modal_text = "Добавление опции Название опции ошибка: опечатка"
    with pytest.raises(pub.FormProblem, match="Kwork не принял опцию пакетов «Инструкция»: .*опечатка"):
        pub._fill_packages(page, draft)
    # вторая попытка — без подсказки
    hint_field = f"{pub.OPTION_MODAL} {pub.OPTION_HINT}"
    hints = [entry for entry in page.log if entry[0] == "type" and entry[1] == hint_field]
    assert hints == [("type", hint_field, "Как запустить бота у себя")]
    assert ("click", ".add-package-extra-modal .k-modal-content__header-close") in page.log


def test_a_grey_save_button_is_reported_at_once(no_shots):
    """27.12.2026, сервер: окно опции открылось, а «Добавить» осталась серой — клик по ней ждал
    45 секунд и обрывал шаг пакетов. Теперь кнопка сперва ждёт, пока активна; не активна — сразу
    причина со снимком, без лишней минуты."""
    draft = from_answer(PACKAGED)
    page = page_with(draft, save_stays_inactive=True, modal_text="Добавление опции ошибка: поле пустое")
    with pytest.raises(pub.FormProblem, match="не включает кнопку «Добавить».*поле пустое"):
        pub._fill_packages(page, draft)
    assert ("wait_function", pub.OPTION_SAVE_ACTIVE_JS[:40]) in page.log
    clicked = [entry[1] for entry in page.log if entry[0] == "click"]
    assert f"{pub.OPTION_MODAL} {pub.OPTION_SAVE}" not in clicked  # по серой кнопке не щёлкали


def test_text_that_the_keyboard_did_not_deliver_is_written_into_the_field_itself(no_shots):
    """Клик по полю окна не дошёл — набранное ушло мимо; бот замечает пустое поле и вводит текст
    прямо в него."""
    draft = from_answer(PACKAGED)
    page = page_with(draft, typing_lost=True)
    assert pub._fill_packages(page, draft) is True
    name_field = f"{pub.OPTION_MODAL} {pub.OPTION_NAME}"
    hint_field = f"{pub.OPTION_MODAL} {pub.OPTION_HINT}"
    filled = [entry for entry in page.log if entry[0] == "fill"]
    assert ("fill", name_field, "Инструкция") in filled
    assert ("fill", hint_field, "Как запустить бота у себя") in filled
    names = [option.name for option in draft.options]
    assert [page.typed[name_field] for _ in names][-1] == names[-1]


def test_option_names_are_checked_against_what_the_exchange_stored(no_shots):
    draft = from_answer(PACKAGED)
    page = page_with(draft)
    page.names = ["Инструкция", "Другая опция", "Запуск на сервере"]
    with pytest.raises(pub.FormProblem, match="не так: Инструкция; Другая опция"):
        pub._fill_packages(page, draft)


def test_the_whole_form_reports_whether_the_kwork_has_packages(no_shots, monkeypatch):
    draft = from_answer(PACKAGED)
    done = []

    def step(name):
        def run(*args):
            done.append(name)

        return run

    for name in ("_fill_basics", "_click_next", "_fill_texts", "_fill_price"):
        monkeypatch.setattr(pub, name, step(name))
    page = page_with(draft)
    assert pub._fill_form(page, draft, None) is True
    assert done == ["_fill_basics", "_click_next", "_fill_texts", "_click_next", "_fill_price"]
    assert len(pub._review_shots(page, "x", packed=True)) == 4 and len(pub._review_shots(page, "x")) == 3
    monkeypatch.setattr(pub, "_fill_packages", lambda page, draft: False)
    assert pub._fill_form(page, draft, None) is False


def test_in_a_rubric_where_the_kwork_is_made_as_a_package_the_single_one_goes_the_same_way(
    no_shots, monkeypatch
):
    """27.12.2026, сервер: в рубрике «Создание сайта» полей объёма, цены и срока нет — кворк
    оформляется пакетом даже в одном варианте, всё в колонке «Эконом» с готовыми опциями рубрики.
    Бот останавливался с «На форме нет поля «Объём услуг»», и пять кворков владельца (сайт-визитки,
    лендинг на Tilda, сайт на WordPress) не ставились. Теперь такой кворк сразу идёт одним пакетом:
    описание, срок и цена — во «Эконом», из готовых опций отмечены те, о которых говорит кворк."""
    for name in ("_fill_basics", "_click_next", "_fill_texts"):
        monkeypatch.setattr(pub, name, lambda page, *args: None)
    price_step = []
    monkeypatch.setattr(pub, "_fill_price", lambda page, draft: price_step.append("цена обычная"))
    draft = from_answer(PACKAGED)
    page = page_with(draft)
    page.bundle_only, page.ready_ticked = True, ["Адаптивный сайт", "Форма обратной связи"]
    assert pub._fill_form(page, draft, None) is False
    assert price_step == []  # обычные поля объёма и цены в этой рубрике спрятаны — их не трогаем
    assert page.typed["#editor-bundle-standard-description"] == draft.packages[0].text
    assert page.values["#bundle-standard-days"] == "3"
    assert page.prices == {"#priceStandardSelect": "2500"}
    assert ("evaluate", "click", ["bundle-switch"]) not in page.log  # без «3 пакетов» — сразу одним
    assert ("ready", f"{draft.title} {draft.description}") in page.log
    assert not any(entry[0] == "type" and "input[placeholder" in str(entry[1]) for entry in page.log)

    page = page_with(draft, errors=["В пакете Эконом выберите хотя бы одну опцию"])
    page.bundle_only = True
    with pytest.raises(pub.FormProblem, match="не принимает пакет кворка: .*хотя бы одну опцию"):
        pub._fill_form(page, draft, None)


@pytest.mark.parametrize(
    "title, cms", [("Сайт на Tilda", "Tilda"), ("Сайт на WordPress", "Wordpress"), ("Сайт-визитка", "HTML")]
)
def test_site_chooses_only_its_own_platform(title, cms):
    draft = KworkDraft(title=title, category="Создание сайта")
    group = dict(
        title="CMS", checked=[], options=[{"label": x} for x in ("Joomla", "Tilda", "HTML", "Wordpress")]
    )
    assert pub.choose({"cms": group}, draft) == ("cms", [{"label": cms}])
