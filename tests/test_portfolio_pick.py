"""Список рубрик в окне примера работы: варианты появляются в нём только когда он открыт, и не сразу,
а клик по рамке может не дойти до страницы (27 декабря 2026: с сервера список через секунду оказался
пуст — бот решил, что «биржа переименовала рубрики», и примеры не ставились). Настоящий Kwork не
нужен: страница — заглушка, которая помнит, что открылось и что выбрано."""

from __future__ import annotations

import pytest

from flbot.market import portfolio as pf
from flbot.market.publisher import FormProblem

DEV = "Разработка и IT"
OPTIONS = [
    {"id": "vs-1__option-0", "text": "Дизайн"},
    {"id": "vs-1__option-1", "text": DEV},
    {"id": "vs-1__option-2", "text": "Тексты и переводы"},
]


class Box:
    def __init__(self, page, selector: str) -> None:
        self.page, self.selector = page, selector

    @property
    def first(self):
        return self

    def nth(self, _index):
        return self

    def locator(self, part: str):
        return Box(self.page, f"{self.selector} {part}")

    def click(self, timeout=None) -> None:
        page, selector = self.page, self.selector
        if "dropdown-toggle" in selector:
            page.open_list("клик по рамке", page.clicks_work)
        elif "open-indicator" in selector:
            page.open_list("клик по стрелке", True)
        elif selector.startswith("#"):
            page.choose(selector[1:], "клик по варианту", page.clicks_work)
        else:
            raise AssertionError(f"не ждали щелчка по {selector}")


class Page:
    """Окно примера: список открывается (когда клики доходят — кликом, иначе только событием), варианты
    появляются с задержкой в delay тактов после открытия; выбор встаёт в поле кликом по варианту
    (когда клики доходят) или событием click в него."""

    def __init__(self, *, options=OPTIONS, clicks_work=True, delay=2, opens=True, selects=True) -> None:
        self.options, self.clicks_work, self.delay = options, clicks_work, delay
        self.opens, self.selects = opens, selects
        self.clock, self.opened_at, self.selected = 0, None, ""
        self.log: list[str] = []

    def locator(self, selector: str):
        page = self

        class Counted(Box):
            def count(self) -> int:
                return 2 if selector == pf.CATEGORY_SELECTS else 1

        return Counted(page, selector)

    def wait_for_timeout(self, ms: int) -> None:
        self.clock += 1

    def open_list(self, how: str, works: bool) -> None:
        self.log.append(how if works else f"{how} — не дошёл")
        if works and self.opens:
            self.opened_at = self.clock

    def choose(self, option_id: str, how: str, works: bool = True) -> None:
        self.log.append(how if works else f"{how} — не дошёл")
        if works and self.selects:
            self.selected = next(option["text"] for option in self.options if option["id"] == option_id)

    def evaluate(self, js: str, arg=None):
        if js == pf.OPTIONS_JS:
            if self.opened_at is None or self.clock - self.opened_at < self.delay:
                return []
            return [dict(option) for option in self.options]
        if js == pf.MOUSEDOWN_JS:
            self.open_list("событие в рамку", True)
            return True
        if js == pf.SELECTED_JS:
            return self.selected
        if js == pf.OPTION_JS:
            self.choose(arg, "событие в вариант")
            return True
        raise AssertionError(f"не ждали такого скрипта: {js[:40]}")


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
    assert page.selected == DEV and page.log == ["клик по рамке", "клик по варианту"]


def test_when_clicks_do_not_reach_the_page_the_list_opens_by_event_and_the_choice_too():
    """Как на сервере 27.12.2026: клик по рамке не открыл список, клик по варианту не выбрал —
    остаётся событие прямо в элемент, и результат проверяется по надписи в поле."""
    page = Page(clicks_work=False)
    assert pf._pick(page, 0, DEV, "Рубрика") == DEV
    assert page.selected == DEV
    assert page.log == [
        "клик по рамке — не дошёл",
        "событие в рамку",
        "клик по варианту — не дошёл",
        "событие в вариант",
    ]

def test_options_that_come_late_are_waited_for():
    page = Page(delay=12)  # варианты — только через двенадцать тактов (несколько секунд)
    assert pf._pick(page, 0, DEV, "Рубрика") == DEV
    assert "событие в рамку" not in page.log and page.selected == DEV


def test_list_that_never_opens_is_not_a_renamed_rubric():
    page = Page(opens=False)
    with pytest.raises(FormProblem, match="не открылся") as caught:
        pf._pick(page, 0, DEV, "Рубрика")
    assert "переименовала" not in caught.value.args[0] and "Попробую ещё раз" in caught.value.args[0]
    assert page.log == ["клик по рамке", "событие в рамку", "клик по стрелке"]


def test_really_missing_rubric_is_still_reported_as_renamed():
    page = Page(options=[{"id": "vs-1__option-0", "text": "Дизайн"}])
    with pytest.raises(FormProblem, match="переименовала"):
        pf._pick(page, 0, DEV, "Рубрика")


def test_choice_that_does_not_register_is_reported():
    page = Page(selects=False)
    with pytest.raises(FormProblem, match="не выбирается"):
        pf._pick(page, 0, DEV, "Рубрика")
    assert "событие в вариант" in page.log


def test_missing_list_is_a_changed_page():
    page = Page()
    with pytest.raises(FormProblem, match="страница изменилась"):
        pf._pick(page, 5, DEV, "Подрубрика")
