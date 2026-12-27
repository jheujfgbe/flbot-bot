"""Окно примера на Kwork: клики, которые не доходят до страницы (сервер, 27.12.2026 — там не
открывались списки и окна формы кворка). Плитка загрузки открывает окно выбора файла событием,
«Сохранить» нажимается событием — только если запрос сохранения вообще не ушёл. Настоящего Kwork
не нужно: страница — заглушка, помнящая щелчки, запросы и то, открыто ли окно."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from flbot.market import portfolio as pf

PNG = Path("sample-1.png")


class Box:
    def __init__(self, page, selector: str) -> None:
        self.page, self.selector = page, selector

    @property
    def first(self):
        return self

    def count(self) -> int:
        return self.page.cards if self.selector == pf.MEDIA_CARDS else 0

    def click(self, timeout=None) -> None:
        self.page.clicks.append("клик")
        self.page.on_click()

    def evaluate(self, js: str, arg=None) -> None:
        assert js == pf.CLICK_ELEMENT_JS
        self.page.clicks.append("событие")
        self.page.on_event()


class Page:
    """Страница: что делают щелчок и событие — решает тест (on_click / on_event); запросы записи
    можно послать (post), служебный маячок — beacon; за каждую паузу страницы — один шаг (steps)."""

    def __init__(self) -> None:
        self.clicks: list[str] = []
        self.listeners: list = []
        self.cards = 0
        self.chooser: list[str] = []
        self.open = True
        self.on_click = lambda: None
        self.on_event = lambda: None
        self.steps: list = []
        self._chooser_expected = False
        self._chooser_opened = False

    def locator(self, selector: str):
        return Box(self, selector)

    def on(self, event: str, handler) -> None:
        assert event == "request"
        self.listeners.append(handler)

    def remove_listener(self, event: str, handler) -> None:
        self.listeners.remove(handler)

    def expect_file_chooser(self, timeout=None):
        page = self

        class Waiting:
            def __enter__(self):
                page._chooser_expected = True
                return self

            def __exit__(self, *exc) -> bool:
                page._chooser_expected = False
                if not page._chooser_opened:
                    raise TimeoutError("FileChooser.open: Timeout 15000ms exceeded.")
                return False

            @property
            def value(self):
                return SimpleNamespace(set_files=lambda path: page.chooser.append(str(path)))

        self._chooser_opened = False
        return Waiting()

    def open_chooser(self) -> None:  # страница открыла окно выбора файла
        self._chooser_opened = True

    def _request(self, method: str, url: str) -> None:
        for handler in list(self.listeners):
            handler(SimpleNamespace(method=method, url=url))

    def post(self, path: str) -> None:  # страница послала запрос записи
        self._request("POST", f"https://kwork.ru{path}?x=1")

    def beacon(self) -> None:  # служебный маячок защиты — записью не считается
        self._request("POST", "https://kwork.ru/%2Fportfolio&rn=1")

    def close_modal(self) -> None:
        self.open = False

    def wait_for_timeout(self, ms: int) -> None:
        self.cards += 1  # карточка с картинкой появилась в окне
        step = self.steps.pop(0) if self.steps else None
        if step is not None:
            step()

    def evaluate(self, js: str, arg=None):
        assert js == pf.MODAL_OPEN_JS
        return self.open


def test_upload_opens_the_file_chooser_by_click():
    page = Page()
    page.on_click = page.open_chooser
    pf._upload(page, PNG)
    assert page.clicks == ["клик"] and page.chooser == [str(PNG)]


def test_upload_opens_the_file_chooser_by_event_when_the_click_did_not_reach_the_page():
    page = Page()
    page.on_event = page.open_chooser
    pf._upload(page, PNG)
    assert page.clicks == ["клик", "событие"] and page.chooser == [str(PNG)]


def test_save_that_reached_the_page_is_never_pressed_again():
    """Первый щелчок дошёл: запрос ушёл, окно закрылось — второго нажатения нет."""

    def clicked() -> None:
        page.post("/portfolio/save")

    page = Page()
    page.on_click = clicked
    page.steps = [page.close_modal, page.close_modal]
    pf._press_save(page)
    assert page.clicks == ["клик"] and page.listeners == []


def test_save_that_did_not_reach_the_page_is_pressed_again_by_event(monkeypatch):
    """Щелчок не дошёл: ни запроса, ни подписей, окно стоит — кнопка нажимается событием."""
    monkeypatch.setattr(pf, "SAVE_AGAIN_SEC", 0)

    def event() -> None:
        page.post("/portfolio/save")

    page = Page()
    page.on_event = event
    page.steps = [None, page.close_modal, page.close_modal]
    pf._press_save(page)
    assert page.clicks == ["клик", "событие"]


def test_a_sent_save_is_not_pressed_again_even_if_the_window_stays_open(monkeypatch):
    """Запрос ушёл, ответа долго нет — второго нажатия быть не должно: оно сохранило бы пример дважды."""

    def clicked() -> None:
        page.beacon()
        page.post("/portfolio/save")

    page = Page()
    monkeypatch.setattr(pf, "SAVE_AGAIN_SEC", 0)
    monkeypatch.setattr(pf, "SAVE_TIMEOUT_MS", 400)
    page.on_click = clicked  # окно не закрывается, подписей нет
    pf._press_save(page)
    assert page.clicks == ["клик"] and page.listeners == []


def test_service_requests_do_not_count_as_a_save(monkeypatch):
    """Маячок защиты и «онлайн» — не сохранение: окно стоит без запроса записи, кнопка нажимается событием."""

    def clicked() -> None:
        page.beacon()
        page.post("/user_online")

    page = Page()
    monkeypatch.setattr(pf, "SAVE_AGAIN_SEC", 0)
    page.on_click = clicked
    page.on_event = page.close_modal
    page.steps = [None, None, page.close_modal]
    pf._press_save(page)
    assert page.clicks == ["клик", "событие"]
