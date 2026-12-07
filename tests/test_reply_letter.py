"""Письмо-отклик: что код проверяет в письме модели и как модель переспрашивает.

Почти все примеры — из настоящих черновиков модели (2026-12-07): по ним видно, что ловится.
"""

from __future__ import annotations

import json
import re

import pytest

from flbot.engine.proposal import (
    EXAMPLES,
    NO_ABOUT,
    NO_PERSONA,
    SYSTEM,
    _days_named,
    _greeting_key,
    assess_and_propose,
    copied_from_examples,
    extract_json,
    letter_problems,
    parse_answer,
    price_problems,
    self_problems,
    self_sentences,
    split_paragraphs,
    suggest_days,
    vary_greeting,
)
from flbot.engine.style import BANNED, PAST_WORK, check_style
from tests.test_bot_parts import GOOD_PARTS, GOOD_REPLY, PERSONA, StubEngine, _order

SELF_LINE = "Пишу парсеры на Python, такие выгрузки делаю в pandas. "
TERMS_LINE = "Работу сдам за два дня, цена — 4 000 ₽."
TERMS = "Работу сдам за два дня, цена — {} ₽."


def priced(amount: str) -> dict:
    return GOOD_PARTS | {"reply": GOOD_REPLY.replace(TERMS_LINE, TERMS.format(amount))}


def without_self() -> dict:
    """Письмо, в котором модели нечего сказать о себе, — она об этом просто умалчивает."""
    return GOOD_PARTS | {"reply": GOOD_REPLY.replace(SELF_LINE, "")}


def test_prompt_asks_for_a_whole_letter_and_names_what_the_code_checks():
    assert '"reply": "<письмо целиком>"' in SYSTEM
    assert '"self"' not in SYSTEM  # поле «о себе» убрано: модель заполняла его пересказом задачи
    assert "только то, что есть в анкете" in SYSTEM
    assert "«регулярно», «уже делал подобные»" in SYSTEM  # опыт не подчёркивают словами


def test_examples_do_not_break_the_rules_the_letter_is_checked_by():
    """Образец со штампом — модель его копирует, а код бракует: письмо не пройдёт с первого раза."""
    for pattern in BANNED:
        assert not re.search(pattern, EXAMPLES.lower()), pattern
    assert not PAST_WORK.search(EXAMPLES.lower())  # и без рассказов о прошлых заказах


def test_invented_experience_is_stopped_when_the_persona_lists_no_real_works():
    """Настоящие фразы модели (проба 2026-12-07): в анкете нет работ, а она сочиняет заказы и клиентов."""
    def flagged(text: str, **kwargs) -> list[str]:
        return [p for p in check_style(text, **kwargs) if p.startswith(("штамп", "выдуманный"))]

    assert flagged("Разрабатываю боты на Python — успешно реализовал подобную систему для другого проекта.") == [  # noqa: E501
        "штамп «для другого проекта» — другими словами",
        "выдуманный опыт «реализовал» — в анкете нет реальных работ: пиши только, что делаешь и на чём",
    ]
    tilda = flagged("Делаю сайты на Tilda уже несколько лет — недавно собирал страницу, клиент остался доволен.")  # noqa: E501
    assert tilda[:1] == ["штамп «уже несколько лет» — другими словами"] and any(
        problem.startswith("выдуманный опыт «собирал»") for problem in tilda
    )
    assert "штамп «клиент остался» — другими словами" in tilda
    assert any(p.startswith("выдуманный опыт «делал»") for p in flagged("Делал переводы документов."))

    # с реальными работами в анкете за этими словами стоит настоящая работа — разрешено
    real = "Собирал страницу сертификатов в Tilda по макету из Figma."
    assert flagged(real, with_cases=True) == [] and flagged(real)
    invented = GOOD_PARTS | {"reply": GOOD_REPLY.replace(SELF_LINE, "Реализовал подобную систему. ")}
    assert any(p.startswith("выдуманный опыт") for p in parse_answer(invented, persona=PERSONA.as_text()).problems)  # noqa: E501
    assert not any(
        p.startswith("выдуманный опыт")
        for p in parse_answer(invented, persona=PERSONA.as_text(), with_cases=True).problems
    )


def test_extract_json_survives_fences_chatter_and_unescaped_quotes():
    assert extract_json('Вот ответ:\n```json\n{"fit": 7, "can_execute": true}\n```\nУдачи!') == {
        "fit": 7,
        "can_execute": True,
    }
    chatty = extract_json('{"reply": "Первая строка\nВторая, со словом "готово" внутри."}')
    assert chatty["reply"].startswith("Первая строка") and '"готово"' in chatty["reply"]
    assert extract_json('{"a": 1}') == {"a": 1}
    with pytest.raises(ValueError):
        extract_json("Извини, я не понял задание.")


def test_days_named_in_the_letter():
    assert _days_named("Сделаю за два дня, к четвергу.") == {2}
    assert _days_named("Уложусь за 2 недели.") == {14}
    assert _days_named("Готов через неделю.") == {7}
    assert _days_named("Сделаю за 1 месяц.") == {30}
    assert _days_named("Пришлю завтра.") == {1}
    assert _days_named("Добрый день! Сделаю в течение дня.") == {1}  # «добрый день» — не срок
    assert _days_named("Добрый день! Сделаю.") == set()


def test_letter_needs_a_question_and_the_named_deadline():
    no_question = GOOD_REPLY.replace("или только выбранные?", "или только выбранные.")
    assert letter_problems(no_question, 2) == [
        "в письме нет вопроса заказчику — последней строкой задай один короткий вопрос"
    ]
    assert letter_problems(GOOD_REPLY, 2) == []
    assert "не назван срок" in letter_problems(GOOD_REPLY, 3)[0]

    two = GOOD_REPLY.replace("Один момент учту сразу:", "Есть капча на сайте? Один момент учту сразу:")
    assert letter_problems(two, 2) == []  # вопрос посреди письма — живая речь, не брак
    three = two.replace("В таблице нужны", "Нужны все разделы? В таблице нужны")
    assert len(letter_problems(three, 2)) == 1 and "вопроса" in letter_problems(three, 2)[0]


def test_suggested_deadline_follows_the_exchange_list():
    assert suggest_days(None) == 1
    assert suggest_days(6) == 2 and suggest_days(7) == 3
    assert suggest_days(120) == 14  # дольше, чем предлагает биржа, — самый длинный из списка


def test_price_in_letter_is_exactly_the_form_price():
    assert price_problems("Сделаю за два дня.", None, None, 5000) == [
        "в письме не названа цена — напиши её: 5 000 ₽"
    ]
    assert price_problems("Цена — 4 000 руб.", None, None, 5000) == [
        "в письме цена должна быть ровно 5 000 ₽, а написано 4 000 ₽"
    ]
    assert price_problems("Цена — 5 000 ₽.", None, None, 5000) == []
    assert price_problems("Цена — 30 000 ₽.", 15_000, 45_000) == []  # цены для отклика нет
    assert price_problems("Цена — 100 000 ₽.", 15_000, 45_000) == ["цена 100 000 ₽ выше бюджета заказа (45 000 ₽)"]  # noqa: E501


def test_phrase_copied_from_the_examples_is_caught():
    copied = "Здравствуйте! Единственное, что нужно от вас заранее, — токен бота и чат."
    assert copied_from_examples(copied) == "единственное что нужно от вас заранее"
    assert copied_from_examples(GOOD_REPLY) == ""


def test_about_self_is_looked_for_in_the_letter_itself():
    assert self_sentences(GOOD_REPLY) == [SELF_LINE.strip()]

    # Настоящее письмо модели: пересказ задачи, ни слова о себе. Отдельное поле «о себе» она
    # заполняла первым же предложением — и контроль проходил.
    loophole = (
        "Приветствую! Сделаю выгрузку из 1С в таблицу с ежедневными остатками. Нужно просто "
        "подключить и настроить выгрузку, чтобы приходили данные за каждый день квартала и "
        "сходились по дням. Весь процесс автоматизирую, чтобы остатки всегда были актуальными.\n\n"
        "По срокам — два дня, цена — 19 000 ₽. Какой у вас 1С и как сейчас настроена выгрузка?"
    )
    assert self_sentences(loophole) == []
    assert self_problems(loophole, PERSONA.as_text()) == []  # в анкете нет работ — и не надо
    assert self_problems(loophole, PERSONA.as_text(), required=True) == [NO_ABOUT]
    assert self_sentences("Я разработчик, делаю парсеры. Для меня это знакомая работа.") == [
        "Я разработчик, делаю парсеры.",
        "Для меня это знакомая работа.",
    ]


def test_about_self_takes_numbers_only_from_the_persona():
    persona = "Имя: Александр\nУмею: python\nСтавка: 2000 руб/час"
    assert self_problems("Пишу на Python, ставка та же — 2000 руб.", persona) == []
    assert self_problems("Пишу на Python 8 лет, 30 проектов.", persona) == [
        "о себе есть цифры, которых нет в анкете: 8 лет, 30 проектов"
    ]
    assert self_problems("Пишу на Python 8 лет.", persona + "\nОпыт: 8 лет") == []


def test_about_self_is_required_only_when_the_persona_lists_real_works():
    """В анкете без реальных работ модель трижды переписывала письмо и не добавляла «о себе»."""
    assert parse_answer(without_self(), persona=PERSONA.as_text()).problems == []
    assert parse_answer(without_self(), persona=NO_PERSONA, with_cases=True).problems == []
    assert parse_answer(without_self(), persona=PERSONA.as_text(), with_cases=True).problems == [NO_ABOUT]
    assert parse_answer(GOOD_PARTS, persona=PERSONA.as_text(), with_cases=True).problems == []


def test_letter_is_returned_with_assessment_and_its_problems():
    assessment = parse_answer(GOOD_PARTS, 15_000, 45_000, PERSONA.as_text(), 4000)
    assert assessment.can_execute and assessment.declined is None
    assert assessment.proposal == GOOD_REPLY and assessment.problems == []
    assert (assessment.fit, assessment.hours, assessment.days, assessment.clarity) == (8, 6.0, 2, 8)
    assert parse_answer(GOOD_PARTS | {"can_execute": False, "reason": "нужен выезд"}).proposal == ""
    assert parse_answer(GOOD_PARTS | {"reply": ""}).problems == ["модель не написала текст"]


def test_greetings_are_rotated_by_code():
    """Модель три письма подряд начинает с «Приветствую!» и не слышит замечаний."""
    letter = "Приветствую! Сделаю бота для приёма заявок."
    assert vary_greeting(letter) == letter  # прошлых писем нет — как написала, так и оставляем
    assert vary_greeting(letter, [letter, "Приветствую! Сверстаю страницу."]) == (
        "Здравствуйте! Сделаю бота для приёма заявок."
    )
    used_up = [letter, letter, "Здравствуйте! Сверстаю страницу."]
    assert vary_greeting(letter, used_up) == "Добрый день! Сделаю бота для приёма заявок."

    addressed = "Здравствуйте, Анна! Сделаю бота."
    assert vary_greeting(addressed, [letter, letter]) == addressed  # за приветствием — обращение
    assert vary_greeting("Сделаю бота.", [letter, letter]) == "Сделаю бота."
    casual = ["Привет, сделаю бота.", "Привет, сверстаю страницу."]
    assert vary_greeting("Привет, сделаю бота.", casual) == "Здравствуйте! Сделаю бота."  # не обращение
    assert _greeting_key("Доброго дня!") == _greeting_key("Добрый день") == "добрый день"
    assert _greeting_key("Здравствуй!") == "здравствуйте" and _greeting_key("Сделаю.") == ""


def test_rotated_greeting_is_what_gets_stored_and_shown():
    previous = ["Приветствую! Первое письмо.", "Приветствую! Второе письмо."]
    assessment = parse_answer(GOOD_PARTS, persona=PERSONA.as_text(), previous=previous)
    assert assessment.proposal == GOOD_REPLY  # своё «Здравствуйте!» встречалось реже — осталось

    model = GOOD_PARTS | {"reply": "Приветствую! " + GOOD_REPLY.removeprefix("Здравствуйте! ")}
    assessment = parse_answer(model, persona=PERSONA.as_text(), previous=previous)
    assert assessment.problems == [] and assessment.proposal.startswith("Здравствуйте! Соберу")


def test_style_rules_come_from_real_drafts():
    office = "Основная сложность заключается в том, что таблицы разъезжаются при печати."
    problems = check_style(office)
    assert any(problem.startswith("штамп «основная сложность» — другими словами") for problem in problems)
    assert any(problem.startswith("штамп «заключается в»") for problem in problems)
    template = check_style("Здравствуйте! Готов выполнить перевод документов за два дня.")
    assert any(problem.startswith("штамп «готов выполнить»") for problem in template)
    assert not any(problem.startswith("штамп") for problem in check_style("Заберу данные запросами."))
    assert any(problem.startswith("штамп «данном»") for problem in check_style("В данном каталоге цены."))

    retold = "Нужно сделать бота для приёма заявок. " + GOOD_REPLY
    assert any(problem.startswith("начало — пересказ") for problem in check_style(retold))

    assert "слишком короткий (8 знаков, нужно 350–800)" in check_style("Коротко.")
    assert any("один сплошной абзац" in problem for problem in check_style(GOOD_REPLY.replace("\n", " ")))

    hello = ["Приветствую! Одно письмо.", "Приветствую! Другое письмо."]
    again = "Приветствую! " + GOOD_REPLY.removeprefix("Здравствуйте! ")
    assert "прошлые письма уже начинались словом «приветствую» — начни иначе" in check_style(
        again, hello
    )
    plain = ["Сделаю бота для приёма заявок.", "Сделаю выгрузку из каталога."]
    assert not any("начинались словом" in problem for problem in check_style(GOOD_REPLY, plain))


class Sequence(StubEngine):
    """Двигатель, отвечающий по очереди; последний ответ повторяется. Запоминает запросы."""

    def __init__(self, answers: list[object]) -> None:
        super().__init__(None)
        self.answers = answers
        self.prompts: list[str] = []

    async def complete(self, system: str, user: str, *, timeout_sec: int = 90) -> str:
        self.calls += 1
        self.prompts.append(user)
        self.answer = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        if isinstance(self.answer, Exception):
            raise self.answer
        if isinstance(self.answer, str):
            return self.answer
        return json.dumps(self.answer, ensure_ascii=False)


def chain_with(engine) -> object:
    from flbot.config import Env
    from flbot.engine.chain import Chain

    chain = Chain(Env(llm_api_key=""), timeout_sec=5)
    chain.engines = [engine]
    return chain


async def test_good_letter_passes_with_one_call():
    engine = Sequence([GOOD_PARTS])
    assessment = await assess_and_propose(chain_with(engine), _order(), PERSONA.as_text())
    assert assessment is not None and assessment.problems == [] and engine.calls == 1
    assert "Прошлые письма начинались" not in engine.prompts[0]  # прошлых не было — и заметки нет


async def test_letter_without_about_self_is_sent_back_with_what_is_wrong():
    engine = Sequence([without_self(), GOOD_PARTS])
    assessment = await assess_and_propose(
        chain_with(engine), _order(), PERSONA.as_text(), with_cases=True
    )
    assert assessment is not None and assessment.proposal == GOOD_REPLY and assessment.problems == []
    assert engine.calls == 2
    assert "нет ни слова о себе" in engine.prompts[1]
    assert GOOD_REPLY.replace(SELF_LINE, "")[:60] in engine.prompts[1]  # и какой текст не прошёл


async def test_unparseable_answer_costs_one_more_call():
    engine = Sequence(["Извини, не понял.", GOOD_PARTS])
    assessment = await assess_and_propose(chain_with(engine), _order(), PERSONA.as_text())
    assert assessment is not None and assessment.problems == [] and engine.calls == 2
    engine = Sequence(["не JSON", "снова не JSON"])
    assert await assess_and_propose(chain_with(engine), _order(), PERSONA.as_text()) is None


async def test_best_of_three_is_returned_when_the_model_keeps_failing():
    order = _order(budget_min=15_000, budget_max=45_000, currency="RUB")  # цена для отклика — 19 000 ₽
    at_price = GOOD_REPLY.replace("цена — 4 000 ₽.", "цена — 19 000 ₽.")
    silent = at_price.replace("или только выбранные?", "или только выбранные.")  # одна ошибка
    wrong_price = silent.replace("19 000", "4 500")  # две: цена и без вопроса
    engine = Sequence(
        [
            GOOD_PARTS | {"reply": wrong_price},
            GOOD_PARTS | {"reply": silent},
            GOOD_PARTS | {"reply": wrong_price},
        ]
    )
    assessment = await assess_and_propose(chain_with(engine), order, PERSONA.as_text())
    assert engine.calls == 3 and assessment is not None
    assert assessment.proposal == silent and assessment.problems == [
        "в письме нет вопроса заказчику — последней строкой задай один короткий вопрос"
    ]
    assert "не прошёл проверку" in engine.prompts[1] and "ровно 19 000 ₽" in engine.prompts[1]


async def test_model_is_told_straight_that_the_persona_lists_no_real_works():
    engine = Sequence([GOOD_PARTS])
    await assess_and_propose(chain_with(engine), _order(), PERSONA.as_text())
    assert "Реальных работ в анкете нет" in engine.prompts[0]
    engine = Sequence([GOOD_PARTS])
    await assess_and_propose(chain_with(engine), _order(), PERSONA.as_text(), with_cases=True)
    assert "Реальных работ в анкете нет" not in engine.prompts[0]


async def test_model_sees_how_previous_letters_started():
    engine = Sequence([GOOD_PARTS])
    previous = ["Приветствую! Сделаю бота.\n\nПишу на Python.", "Соберу страницу в Tilda за два дня."]
    await assess_and_propose(chain_with(engine), _order(), PERSONA.as_text(), previous)
    assert "Прошлые письма начинались так. Начни иначе" in engine.prompts[0]
    assert "«Приветствую! Сделаю бота.»" in engine.prompts[0]
    assert "«Соберу страницу в Tilda за два дня.»" in engine.prompts[0]


async def test_price_for_the_form_is_spelled_out_for_the_model():
    engine = Sequence([GOOD_PARTS])
    order = _order(budget_min=15_000, budget_max=45_000, currency="RUB")
    await assess_and_propose(chain_with(engine), order, PERSONA.as_text())
    assert "Цена для отклика: 19\u00a0000 ₽ — назови в письме ровно её" in engine.prompts[0]
    assert "Бюджет: от 15\u00a0000 до 45\u00a0000 ₽\n" in engine.prompts[0]


async def test_insisting_owner_overrules_the_model_refusal():
    engine = Sequence([GOOD_PARTS | {"can_execute": False, "reason": "нужен выезд"}])
    refused = await assess_and_propose(chain_with(engine), _order(), PERSONA.as_text())
    assert refused is not None and refused.declined == "нужен выезд"
    engine = Sequence([GOOD_PARTS | {"can_execute": False, "reason": "нужен выезд"}])
    insisted = await assess_and_propose(chain_with(engine), _order(), PERSONA.as_text(), insist=True)
    assert insisted is not None and insisted.can_execute and insisted.proposal == GOOD_REPLY


def test_letter_written_as_one_solid_paragraph_is_split_without_changing_a_word():
    """Маленькая модель пишет письмо без абзацев, и переспрашивание не помогает —
    на живом ключе три перегенерации дали тот же сплошной текст. Абзацы расставляет код."""
    solid = " ".join(GOOD_REPLY.split())
    assert "\n" not in solid
    split = split_paragraphs(solid)
    assert " ".join(split.split()) == solid  # ни слова не изменилось — только абзацы
    paragraphs = split.split("\n\n")
    assert len(paragraphs) == 4  # приветствие с делом, подробности, о себе, вопрос
    assert paragraphs[0].startswith("Здравствуйте!") and paragraphs[-1].endswith("?")
    assert paragraphs[2].startswith("Пишу парсеры")  # о себе — с нового абзаца
    assert split_paragraphs(GOOD_REPLY) == GOOD_REPLY  # письмо с абзацами не трогают
    assert split_paragraphs("Привет! Сделаю за два дня.") == "Привет! Сделаю за два дня."  # нечего делить
    points = " ".join(f"Пункт {number} сделаю аккуратно и проверю перед сдачей." for number in range(1, 13))
    long_text = f"Привет! {points} Подходит?"
    assert all(len(part) <= 460 for part in split_paragraphs(long_text).split("\n\n"))  # без стен текста


async def test_solid_paragraph_letter_passes_on_the_first_try():
    solid = " ".join(GOOD_REPLY.split())
    engine = Sequence([GOOD_PARTS | {"reply": solid}])
    result = await assess_and_propose(chain_with(engine), _order(), PERSONA.as_text())
    assert result is not None and " ".join(result.proposal.split()) == solid and result.problems == []
    assert engine.calls == 1  # без перегенераций: каждая стоила бы ещё двух обращений к модели
