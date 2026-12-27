"""Список рубрик в окне примера работы: варианты появляются в нём только когда он открыт, и не сразу
(порой не всё сразу), а клик по рамке может не дойти до страницы (27 декабря 2026: с сервера список
то был пуст, то открывался без нужной рубрики — бот решил, что «биржа переименовала рубрики», и
примеры не ставились). Настоящий Kwork не нужен: страница — заглушка, которая помнит, что открылось
и что выбрано, по каждому списку отдельно."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from flbot.market import portfolio as pf
from flbot.market.publisher import FormProblem
from flbot.market.samples import SampleWork, Screen, native_rubric

DEV = "Разработка и IT"
Screens = (Screen(kind="bot", heading="Бот записи", items=("Клиент: привет",) * 5),)
DESIGN = {"id": "vs-1__option-0", "text": "Дизайн"}
DEV_OPTION = {"id": "vs-1__option-1", "text": DEV}
TEXTS = {"id": "vs-1__option-2", "text": "Тексты и переводы"}
OPTIONS = [DESIGN, DEV_OPTION, TEXTS]


class Box:
    def __init__(self, page, selector: str) -> None:
        self.page, self.selector = page, selector

    @property
    def first(self):
        return self

    def nth(self, index):
        self.index = index
        return self

    def locator(self, part: str):
        inner = Box(self.page, f"{self.selector} {part}")
        inner.index = getattr(self, "index", 0)  # «первый .dropdown-toggle» — того списка, что выбрали nth
        return inner

    def count(self) -> int:
        return len(self.page.lists) if self.selector == pf.SELECTS_JS else 1

    def click(self, timeout=None) -> None:
        page, selector = self.page, self.selector
        index = getattr(self, "index", 0)
        if "dropdown-toggle" in selector:
            page.open_list("клик по рамке", page.clicks_work, index)
        elif "open-indicator" in selector:
            page.open_list("клик по стрелке", True, index)
        elif selector.startswith("#"):
            page.choose(selector[1:], "клик по варианту", page.clicks_work, page.current)
        else:
            raise AssertionError(f"не ждали щелчка по {selector}")


class Page:
    """Окно примера: списки открываются (когда клики доходят — кликом, иначе только событием),
    варианты появляются с задержкой в delay тактов после открытия, а все сразу — через grow_at;
    выбор встаёт в поле кликом по варианту (когда клики доходят) или событием click в него.
    lists — варианты по номеру списка; иначе один список с OPTIONS."""

    def __init__(
        self,
        *,
        options=OPTIONS,
        lists: dict | None = None,
        clicks_work=True,
        delay=2,
        grow_at=0,
        opens=True,
        selects=True,
    ) -> None:
        self.lists = lists if lists is not None else {0: list(options)}
        self.clicks_work, self.delay, self.grow_at = clicks_work, delay, grow_at
        self.opens, self.selects = opens, selects
        self.clock = 0
        self.opened_at: dict[int, int] = {}
        self.selected: dict[int, str] = {}
        self.log: list[str] = []

    def locator(self, selector: str):
        return Box(self, selector)

    def wait_for_timeout(self, ms: int) -> None:
        self.clock += 1

    def _options_of(self, index: int) -> list[dict]:
        options = self.lists.get(index, [])
        if self.grow_at and self.clock - self.opened_at.get(index, 0) < self.grow_at:
            return options[:1]  # сначала приходит только первый вариант
        return options

    def open_list(self, how: str, works: bool, index: int) -> None:
        self.log.append(how if works else f"{how} — не дошёл")
        if works and self.opens:
            self.opened_at.setdefault(index, self.clock)
            self.current = index

    def choose(self, option_id: str, how: str, works: bool, index: int) -> None:
        self.log.append(how if works else f"{how} — не дошёл")
        if works and self.selects:
            names = [option["text"] for option in self._options_of(index) if option["id"] == option_id]
            self.selected[index] = names[0]

    def evaluate(self, js: str, arg=None):
        if js == pf.OPTIONS_JS:
            opened = self.opened_at.get(arg)
            if opened is None or self.clock - opened < self.delay:
                return []
            return [dict(option) for option in self._options_of(arg)]
        if js == pf.MOUSEDOWN_JS:
            self.open_list("событие в рамку", True, arg)
            return True
        if js == pf.SELECTED_JS:
            return self.selected.get(arg, "")
        if js == pf.OPTION_JS:
            self.choose(arg, "событие в вариант", True, self.current)
            return True
        raise AssertionError(f"не ждали такого скрипта: {js[:40]}")

    current = 0  # в каком списке выбирают вариант событием — том, что открывали последним


@pytest.fixture(autouse=True)
def quick_lists(monkeypatch):
    """Ждать варианты и выбор — миллисекунды, а не как на сервере: заглушке хватает нескольких тактов."""
    monkeypatch.setattr(pf, "_screenshot", lambda page, name: None)
    monkeypatch.setattr(pf, "POLL_MS", 0)
    monkeypatch.setattr(pf, "OPTION_WAIT_MS", 40)
    monkeypatch.setattr(pf, "CHOICE_WAIT_SEC", 0.01)


def test_list_opens_by_click_and_the_choice_is_checked():
    page = Page()
    assert pf._pick(page, 0, DEV, "Рубрика") == DEV
    assert page.selected == {0: DEV} and page.log == ["клик по рамке", "клик по варианту"]


def test_when_clicks_do_not_reach_the_page_the_list_opens_by_event_and_the_choice_too():
    """Как на сервере 27.12.2026: клик по рамке не открыл список, клик по варианту не выбрал —
    остаётся событие прямо в элемент, и результат проверяется по надписи в поле."""
    page = Page(clicks_work=False)
    assert pf._pick(page, 0, DEV, "Рубрика") == DEV
    assert page.selected == {0: DEV}
    assert page.log == [
        "клик по рамке — не дошёл",
        "событие в рамку",
        "клик по варианту — не дошёл",
        "событие в вариант",
    ]


def test_options_that_come_late_are_waited_for():
    page = Page(delay=12)  # варианты — только через двенадцать тактов (несколько секунд)
    assert pf._pick(page, 0, DEV, "Рубрика") == DEV
    assert "событие в рамку" not in page.log and page.selected == {0: DEV}


def test_options_that_come_in_part_are_waited_for():
    """Сервер 27.12.2026: список открылся, но нужной рубрики в нём в первую секунду не было —
    она приходит позже остальных. Ждём её, а не объявляем «биржа переименовала рубрики»."""
    page = Page(grow_at=30)
    assert pf._pick(page, 0, DEV, "Рубрика") == DEV
    assert page.log == ["клик по рамке", "клик по варианту"] and page.selected == {0: DEV}


def test_list_that_never_opens_is_not_a_renamed_rubric():
    page = Page(opens=False)
    with pytest.raises(FormProblem, match="не открылся") as caught:
        pf._pick(page, 0, DEV, "Рубрика")
    assert "переименовала" not in caught.value.args[0] and "Попробую ещё раз" in caught.value.args[0]
    assert page.log == ["клик по рамке", "событие в рамку", "клик по стрелке"]


def test_really_missing_rubric_is_reported_as_renamed_with_what_the_list_had():
    """Рубрики правда нет — в сообщении перечислено, что было в списке: по журналу видно, что
    увидела страница (сервер 27.12.2026: «нет рубрики» без единого слова о списке)."""
    page = Page()
    with pytest.raises(FormProblem, match="переименовала.*в списке: Дизайн; Разработка и IT") as caught:
        pf._pick(page, 0, "Пение", "Рубрика")
    assert "Пение" in caught.value.args[0]
    assert page.log == ["клик по рамке"]  # список открыт — нужную рубрику ждали до конца, не переоткрывая


def test_rubric_is_looked_up_in_the_other_list_when_the_exchange_swapped_them():
    page = Page(lists={0: [DESIGN], 1: [DEV_OPTION, TEXTS]})
    assert pf._pick(page, 0, DEV, "Рубрика") == DEV
    assert page.log == ["клик по рамке", "клик по рамке", "клик по варианту"]
    assert page.selected == {1: DEV}


def test_choice_that_does_not_register_is_reported():
    page = Page(selects=False)
    with pytest.raises(FormProblem, match="не выбирается"):
        pf._pick(page, 0, DEV, "Рубрика")
    assert "событие в вариант" in page.log


def test_missing_list_is_a_changed_page():
    page = Page()
    with pytest.raises(FormProblem, match="страница изменилась"):
        pf._pick(page, 5, DEV, "Подрубрика")


def test_a_sample_whose_rubric_is_not_on_the_exchange_goes_to_the_native_one():
    """27.12.2026, сервер: четвёртый пример владельца нёс подрубрику «Веб-приложения» — такой на
    Kwork нет, и пример не ставился; первый нёс название самой рубрики вместо подрубрики. Такой
    пример встаёт в родную подрубрику своей рубрики; годная рубрика не трогается."""
    home = native_rubric(
        SampleWork(title="Пример: бот записи", category=DEV, section="Веб-приложения", screens=Screens)
    )
    assert (home.category, home.section, home.attribute) == (DEV, "Создание сайта", "Новый сайт")
    assert home.title == "Пример: бот записи" and home.screens == Screens  # сам пример — как был
    wrong = native_rubric(SampleWork(category=DEV, section=DEV))
    assert (wrong.section, wrong.attribute) == ("Создание сайта", "Новый сайт")
    design = native_rubric(SampleWork(category="Дизайн", section="Логотипы"))
    assert (design.section, design.attribute) == ("Презентации и инфографика", "Презентации")
    nowhere = native_rubric(SampleWork(category="Музыка", section="Бит"))
    assert (nowhere.category, nowhere.section) == (DEV, "Создание сайта")
    good = SampleWork(category=DEV, section="Верстка", attribute="Верстка по макету")
    assert native_rubric(good) == good


def test_the_modal_is_filled_with_the_native_rubric(monkeypatch):
    picked: list[tuple[int, str]] = []
    monkeypatch.setattr(pf, "_pick", lambda page, index, wanted, name: picked.append((index, wanted)))
    monkeypatch.setattr(pf, "_fill_attributes", lambda page, wanted: picked.append((-1, wanted)))
    page = SimpleNamespace(
        keyboard=SimpleNamespace(press=lambda *_: None, type=lambda *_args, **_kw: None),
        wait_for_timeout=lambda ms: None,
    )

    class Box:
        def __init__(self, count: int) -> None:
            self.number = count

        @property
        def first(self):
            return self

        def count(self) -> int:
            return self.number

        def click(self, timeout=None) -> None:
            pass

        def get_attribute(self, name: str) -> str:
            return "kw-button--green"

    page.locator = lambda selector: Box(1 if selector in (pf.TITLE_FIELD, pf.SAVE_BUTTON) else 0)
    monkeypatch.setattr(pf, "_errors", lambda page: "")
    pf._fill_modal(page, SampleWork(title="Пример: бот", category=DEV, section="Веб-приложения"), [])
    assert picked == [(0, DEV), (1, "Создание сайта"), (-1, "Новый сайт")]
