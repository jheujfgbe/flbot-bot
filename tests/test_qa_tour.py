"""QA-прогон (probes/qa.py) в общем наборе тестов: чтобы он не ослеп, если бот изменится."""

from __future__ import annotations

import inspect
import tempfile
from pathlib import Path

from flbot.platforms import browser
from probes import check_offer_form, qa


async def test_click_tour_finds_no_bugs_in_both_copies_of_the_bot():
    with tempfile.TemporaryDirectory(prefix="flbot-qa-test-") as folder:
        for scenario in qa.SCENARIOS:
            report = await qa.tour(scenario, Path(folder))
            assert [bug.line() for bug in report.bugs] == []
            if scenario.inside:
                assert report.pressed >= 20, f"{scenario.name}: тур нажал слишком мало — {report.pressed}"


def test_qa_checks_catch_what_is_broken():
    assert qa.self_check() == []
    assert qa.text_problems("<b>Привет!</b> Всё в порядке.", qa.TEXT_LIMIT) == []
    assert qa.button_problems(qa.SimpleNamespace(text="📤", callback_data="send:kwork:12345")) == []


def test_form_check_fills_the_form_but_never_submits_it():
    """Живая проверка формы ходит тем же маршрутом, что бот, но «Предложить» не нажимает:
    заполнение и отправка — разные функции, и проверка звать отправку не может."""
    source = inspect.getsource(browser._fill_form)
    assert "SUBMIT_BUTTON" not in source and "_run_offer_page" not in source
    assert "SUBMIT_BUTTON" in inspect.getsource(browser._run_offer_page)
    probe = inspect.getsource(check_offer_form)
    for forbidden in ("_run_offer_page", "SUBMIT_BUTTON", "send_offer"):
        assert forbidden not in probe, forbidden
