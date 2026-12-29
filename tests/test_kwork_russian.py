"""Поле «объём услуги» — по-русски. 27.12.2026 Kwork отказал кворку, который бот ставил с сервера:
«Не менее 35% текста должно быть написано на русском языке» — в поле стояло «1 Telegram-бот»,
три русские буквы против восьми латинских. Теперь объём приводится к правилу биржи всегда — и новым
кворкам, и придуманным до правила, — а в длинных полях латиница сверх меры бракуется сразу."""

from __future__ import annotations

import pytest

from flbot.market.drafts import (
    RUSSIAN_MIN,
    SYSTEM,
    KworkDraft,
    KworkOption,
    from_answer,
    kwork_problems,
    russian_option_text,
    russian_share,
    russian_volume,
)
from tests.test_market import ANSWER, DESC, INSTR, PERSONA


def test_the_volume_the_exchange_refused_is_written_in_russian():
    assert russian_share("1 Telegram-бот") < 0.35  # то самое поле из прогона #192
    assert russian_volume("1 Telegram-бот") == "1 Телеграм-бот"
    assert russian_share("1 Телеграм-бот") == 1.0


@pytest.mark.parametrize(
    ("offered", "expected"),
    [
        ("1 скрипт", "1 скрипт"),  # годное поле не трогается
        ("1 CRM-бот", "1 CRM-бот"),  # половина русских букв — бирже достаточно
        ("1 бот (WhatsApp)", "1 бот (Ватсап)"),
        ("1 бот для Telegram", "1 бот для Телеграм"),
        ("1 WordPress-сайт", "1 Вордпресс-сайт"),  # не «Ворд»
        ("1 бот на aiogram", "1 бот"),  # неизвестное латинское слово и предлог от него — убираются
        ("1 интеграция с Google Sheets и Excel", "1 интеграция с Гугл и Эксель"),  # «Sheets» выпало
        ("Logo", "1 услуга"),  # не осталось русских слов
        ("3 лого и favicon", "3 лого"),
        ("", ""),
    ],
)
def test_volume_is_brought_to_the_rule_of_the_exchange(offered, expected):
    assert russian_volume(offered) == expected
    assert russian_share(expected) >= RUSSIAN_MIN


def test_every_kwork_gets_a_russian_volume_including_the_old_ones():
    assert KworkDraft(volume="1 Telegram-бот").volume == "1 Телеграм-бот"
    old = KworkDraft.from_dict(
        {"title": "Старый кворк", "price": 1500, "days": 2, "volume": "1 Telegram-бот"}
    )
    assert old.volume == "1 Телеграм-бот"  # придуман до правила — на форму уйдёт уже исправленный
    assert from_answer({**ANSWER, "volume": "1 Telegram-бот"}).volume == "1 Телеграм-бот"
    assert from_answer(ANSWER).volume == "1 бот"


def test_a_field_with_too_much_latin_is_reported_before_the_exchange_sees_it():
    draft = from_answer(ANSWER)
    assert kwork_problems(draft, PERSONA) == []
    english = from_answer(
        {**ANSWER, "description": "I will build a Telegram bot for your business needs " * 5}
    )
    assert any("слишком много латиницы" in problem for problem in kwork_problems(english, PERSONA))
    assert "«volume»" not in " ".join(kwork_problems(english, PERSONA))  # объём исправлен сам
    assert russian_share(DESC) > 0.9 and russian_share(INSTR) > 0.9


def test_option_names_and_hints_do_not_mix_alphabets():
    """27.12.2026, сервер: окно опции не закрылось — «Необходимо исправить ошибки или опечатки в
    тексте. (Многоязычность)»: в опции «Интеграция CRM» смешивались русский и латиница. Проверка
    текста у биржи строже, чем правило 35%: в названии и подсказке — один алфавит."""
    mixed = KworkOption("Интеграция CRM", "Связь бота с вашей CRM для заказов", (False, True, True))
    latin = KworkOption("Email", "Отправка файла на почту", (False, False, True))
    clean = KworkOption("Инструкция", "Как запустить бота у себя", (True, True, True))
    draft = KworkDraft(options=(mixed, latin, clean))
    assert [(option.name, option.hint) for option in draft.options] == [
        ("Интеграция СРМ", "Связь бота с вашей СРМ для заказов"),
        ("Почта", "Отправка файла на почту"),
        ("Инструкция", "Как запустить бота у себя"),
    ]
    ladders = [(False, True, True), (False, False, True), (True, True, True)]
    assert [option.levels for option in draft.options] == ladders  # где какая опция входит — не тронуто
    assert russian_option_text("Logo Pro", 18, "Опция") == "Logo Pro"  # целиком латинское — не смесь
    assert russian_option_text("AI-модуль", 18, "Опция") == "ИИ-модуль"
    assert russian_option_text("Настройка Qwerty", 18, "Опция") == "Настройка"  # неизвестное слово выпало
    assert russian_option_text("Выгрузка в Google Таблицу", 100) == "Выгрузка в Гугл Таблицу"


def test_the_model_is_told_to_keep_the_volume_russian():
    assert "объём одной услуги, до 30 знаков, по-русски и без латинских букв" in SYSTEM
    assert "опция пакета, до 18 знаков, только по-русски, без латинских букв" in SYSTEM


def test_kwork_title_preserves_the_service_and_unknown_names():
    from flbot.market.drafts import localized_title, title_needs_russian

    assert localized_title("Создам Telegram-бот") == "Создам Telegram-бот"
    assert localized_title("Сделаю Telegram Bot 24/7") == "Сделаю Телеграм бот 24/7"
    assert title_needs_russian("Создам API / CRM / AI")
    assert not title_needs_russian("Настрою Telegram-бот")
    assert localized_title("Сделаю YourBot.io 24/7") == "Сделаю YourBot.io 24/7"
