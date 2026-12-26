"""Письмо-отклик: что код проверяет в письме модели и как модель переспрашивает.

Почти все примеры — из настоящих черновиков модели (2026-12-07): по ним видно, что ловится.
"""

from __future__ import annotations

import json
import re

import pytest

from flbot.engine.proposal import (
    EXAMPLES,
    GATHERING_NOTE,
    NO_ABOUT,
    NO_PERSONA,
    NO_STEP_NOTE,
    SYSTEM,
    _days_named,
    _greeting_key,
    access_problem,
    assess_and_propose,
    copied_from_examples,
    days_problem,
    extract_json,
    is_quick,
    letter_problems,
    offtopic_sentences,
    parse_answer,
    price_problems,
    self_problems,
    self_sentences,
    split_paragraphs,
    suggest_days,
    to_tomorrow,
    today_problem,
    topic_skills,
    vary_greeting,
    with_price,
    without_offtopic,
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


def test_letter_needs_a_next_step_and_the_named_deadline():
    """Последняя строка — шаг для заказчика (оформить заказ, написать в чат) либо вопрос, на который
    отвечают одним словом. До 25 декабря 2026 требовался вопрос — заказчики на «какой формат…» не
    отвечали (владелец: «не поддерживают диалоги, а ещё не отвечают на поставленные вопросы»)."""
    no_step = GOOD_REPLY.replace("или только выбранные?", "или только выбранные.")
    assert letter_problems(no_step, 2) == [NO_STEP_NOTE]
    assert letter_problems(GOOD_REPLY, 2) == []  # «…или только выбранные?» — ответ в одно слово
    assert "не назван срок" in letter_problems(GOOD_REPLY, 3)[0]

    call = GOOD_REPLY.replace(
        "В таблице нужны все разделы каталога или только выбранные?",
        "Если план понятен — оформляйте заказ, начну сразу. Что-то иначе — напишите в чат.",
    )
    assert letter_problems(call, 2) == []
    for easy in ("Подходит такой план?", "Нужно ли сохранить одну структуру строк?", "Начинаем?"):
        assert letter_problems(GOOD_REPLY.replace("или только выбранные?", easy), 2) == []
    for homework in (
        "Какой формат аудио-файлов в архиве?",
        "Какой опыт с ПК-играми на выживание у вас есть?",
        "Сколько страниц будет в меню?",
    ):
        assert letter_problems(GOOD_REPLY.replace("или только выбранные?", homework), 2) == [
            GATHERING_NOTE
        ]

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


def test_letter_can_be_repriced_to_the_form_price():
    old = "Сделаю за два дня. Цена — 3 800 ₽. Стоимость работы — 3 800 руб."
    fixed = "Сделаю за два дня. Цена — 3 000 ₽. Стоимость работы — 3 000 руб."
    assert with_price(old, 3000) == fixed
    assert with_price("Цена $50.", 70) == "Цена $70." and with_price("Цена 50 $.", 70) == "Цена 70 $."
    assert with_price("Без суммы.", 3000) == "Без суммы."


def test_phrase_copied_from_the_examples_is_caught():
    copied = "Здравствуйте! Напоминания о записи тоже можно поставить в того же бота."
    assert copied_from_examples(copied) == "напоминания о записи тоже можно поставить"
    assert copied_from_examples(GOOD_REPLY) == ""
    # А формулы, которыми образцы показывают правила письма на старте, повторяют дословно: без этого
    # три письма из двенадцати браковались за «Сделаю сегодня, к вечеру» (проба 2026-12-12).
    assert copied_from_examples("Сделаю сегодня, к вечеру. Цена — 1 500 ₽.") == ""
    assert copied_from_examples("На второй день пришлю рабочую версию на тестовом боте.") == ""
    assert copied_from_examples("Понадобятся уже после заказа, при запуске.") == ""
    # …и последний шаг: модель пишет его словами правила («Если план понятен — оформляйте заказ») —
    # в пробе 2026-12-25 шесть писем из десяти браковались за него и три не прошли с трёх раз
    own = "Соберу страницу в Tilda: первый экран, форма, галерея.\n\n"
    call = "Цена — 6 000 ₽. Если план понятен — оформляйте заказ, начну в тот же день."
    assert copied_from_examples(own + call) == ""
    assert copied_from_examples(own + "По деталям — напишите в чат, обсудим до заказа.") == ""
    assert copied_from_examples(own + "Прайс нужен одним файлом или разбить по разделам?") == ""
    # …и где бы этот шаг ни стоял. Журнал 26 декабря: «Если план понятен — оформляйте заказ, начну
    # сразу» стояло отдельной строкой перед «Что-то иначе — напишите в чат» — браковалось почти
    # каждое письмо, по две-три лишние попытки модели
    twice = "Если план понятен — оформляйте заказ, начну сразу.\nЧто-то иначе — напишите в чат."
    assert copied_from_examples(own + twice) == ""
    inline = "Цена — 6 000 ₽. Оформляйте заказ — начну сегодня. Если удобнее — пишите в чат."
    assert copied_from_examples(own + inline + "\nЖду ваш заказ.") == ""
    priced = "Цена — 8 000 ₽. Если план понятен — оформляйте заказ, начну сразу."
    assert copied_from_examples(own + priced + "\nПо деталям — напишите в чат.") == ""
    # а остальное письмо по-прежнему проверяется — скопированная фраза из образца видна и перед ним,
    # и в одной строке с шагом
    assert copied_from_examples(copied + "\nОформляйте заказ — начну сегодня.") == (
        "напоминания о записи тоже можно поставить"
    )
    assert copied_from_examples(
        "Напоминания о записи тоже можно поставить в того же бота. Оформляйте заказ — начну сегодня."
    ) == ("напоминания о записи тоже можно поставить")


def test_bot_talk_is_looked_for_as_words():
    """«Я бот» — о себе; «у меня бот», «я бота настрою» — о работе заказчика."""
    bot = check_style("Простите, я бот, отвечаю шаблонно.")
    assert any(problem.startswith("штамп «я бот»") for problem in bot)
    assert not any("я бот" in problem for problem in check_style("Покажу, как у меня бот принимает заявку."))
    assert not any("я бот" in problem for problem in check_style("Сначала я бота напишу, потом таблицу."))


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
    order = _order(budget_min=5_000, budget_max=25_000, currency="RUB")  # цена для отклика — 15 000 ₽
    at_price = GOOD_REPLY.replace("цена — 4 000 ₽.", "цена — 15 000 ₽.")
    silent = at_price.replace("или только выбранные?", "или только выбранные.")  # одна ошибка
    wrong_price = silent.replace("15 000", "4 500")  # две: цена и без вопроса
    engine = Sequence(
        [
            GOOD_PARTS | {"reply": wrong_price},
            GOOD_PARTS | {"reply": silent},
            GOOD_PARTS | {"reply": wrong_price},
        ]
    )
    assessment = await assess_and_propose(chain_with(engine), order, PERSONA.as_text())
    assert engine.calls == 3 and assessment is not None
    assert assessment.proposal == silent and assessment.problems == [NO_STEP_NOTE]
    assert "не прошёл проверку" in engine.prompts[1] and "ровно 15 000 ₽" in engine.prompts[1]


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
    """Какую цену называть в письме, модель узнаёт из задания: сумма та, что уйдёт в форму.
    По умолчанию — середина бюджета (25 декабря 2026 владелец забраковал минимум: «он берёт
    минимальную цену»); уровень у каждого человека свой."""
    order = _order(budget_min=15_000, budget_max=45_000, currency="RUB")
    engine = Sequence([GOOD_PARTS])
    await assess_and_propose(chain_with(engine), order, PERSONA.as_text())
    assert "Цена для отклика: 30\u00a0000 ₽ — назови в письме ровно её" in engine.prompts[0]
    assert "Бюджет: от 15\u00a0000 до 45\u00a0000 ₽\n" in engine.prompts[0]
    engine = Sequence([GOOD_PARTS])
    await assess_and_propose(chain_with(engine), order, PERSONA.as_text(), price_level="min")
    assert "Цена для отклика: 15\u00a0000 ₽ — назови в письме ровно её" in engine.prompts[0]
    engine = Sequence([GOOD_PARTS])
    await assess_and_propose(chain_with(engine), order, PERSONA.as_text(), price_level="top")
    assert "Цена для отклика: 45\u00a0000 ₽ — назови в письме ровно её" in engine.prompts[0]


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


# --- письмо на старте: правила из настоящих откликов 2026-12-12 (29 писем, 0 заказов) ---


def test_prompt_tells_a_seller_without_reviews_how_to_write():
    assert "понадобятся после заказа" in SYSTEM  # ключи и доступы не просят до заказа
    assert "о себе не пиши вовсе" in SYSTEM  # «о себе» — только по теме заказа
    assert "«сделаю сегодня»" in SYSTEM and "«Задача — …»" in SYSTEM
    # Образец больше не учит просить токен до заказа и показывает короткую работу «на сегодня»
    assert "нужно от вас заранее" not in EXAMPLES and "понадобятся уже после заказа" in EXAMPLES
    assert "Сделаю сегодня, к вечеру." in EXAMPLES and "Задача —" not in EXAMPLES
    # Последняя строка — шаг для заказчика, а не вопрос, на который надо собирать ответ (25.12.2026)
    assert "позови оформить заказ" in SYSTEM and "не обещай скорость ответа в чате" in SYSTEM
    assert "с ответом в одно слово" in SYSTEM and "это выяснится в чате" in SYSTEM
    assert EXAMPLES.lower().count("оформляйте заказ") == 2 and EXAMPLES.rstrip().endswith("по разделам?»")


def test_promise_to_pay_for_a_service_out_of_own_pocket_is_a_cliche():
    """Настоящий черновок: «возьму на себя оплату сервиса speech2text» — на заказ за 3 000 ₽."""
    promise = "Плюс возьму на себя оплату сервиса speech2text за 12 часов."
    assert any(problem.startswith("штамп «возьму на себя оплат»") for problem in check_style(promise))
    retold = "Задача — собрать цены из каталога в одну таблицу. " + GOOD_REPLY
    assert any(problem.startswith("начало — пересказ") for problem in check_style(retold))


def test_words_about_another_skill_are_removed_from_the_letter():
    site = (
        "Здравствуйте! Создам персональный сайт психолога на Tilda.\n\n"
        "Пишу боты на Python. Учту вашу профессиональную информацию и услуги.\n\n"
        "Работаю на Tilda и в веб-разработке. Сделаю за два дня. Цена — 5 000 ₽.\n\n"
        "Есть ли предпочтения в цветовой гамме?"
    )
    topic = "Красивый персональный сайт психолога на Tilda\nСайты\n"
    assert offtopic_sentences(site, topic) == ["Пишу боты на Python."]  # про Tilda — по теме
    assert without_offtopic(site, topic) == site.replace("Пишу боты на Python. ", "")
    assert "Пишу боты на Python." in without_offtopic(site, "Написать бота на python")  # о ботах — по теме

    # Приветствие, оставшееся одно в абзаце, переезжает к следующему
    hello = "Здравствуйте!\n\nПишу боты на Python.\n\nСоберу сайт на Tilda за два дня."
    assert without_offtopic(hello, topic) == "Здравствуйте! Соберу сайт на Tilda за два дня."

    # «бот» узнаётся и внутри «SaleBot»; цена и вопрос из письма не пропадают
    salebot = "Прикручу оплату к SaleBot.\n\nПишу ботов на Python. Цена — 5 000 ₽.\n\nНа каком тарифе?"
    assert without_offtopic(salebot, "К SaleBot прикрутить оплату") == salebot
    priced = "Сделаю сайт на Tilda.\n\nРаботаю с парсерами, цена — 5 000 ₽.\n\nКакой стиль?"
    assert without_offtopic(priced, topic) == priced


def test_what_matches_the_order_is_found_in_the_questionnaire():
    persona = (
        "Имя: Саня\nУмею: боты; парсеры; 1С Битрикс; сайты на Tilda; распознавание речи\n"
        "Инструменты: python, excel"
    )
    site = "Создать сайт - ворд пресс или тильда\nРазработка сайта\n"
    assert topic_skills(persona, site) == ["сайты на Tilda"]
    assert topic_skills(persona, "Спарсить цены в Excel") == ["парсеры"]
    assert topic_skills(persona, "Доработать каталог на 1С-Битрикс") == ["1С Битрикс"]
    # Видео на 8–9 часов: цифра 1 в заказе — не повод писать «Делаю на 1С Битрикс» в письме о звуке
    assert topic_skills(persona, "Перевести видео уроки в текст\nЗаписей: 8-9 часов, 1 месяц") == []


def test_letter_asking_for_access_before_the_order_is_sent_back():
    """Настоящие письма: в каждом третьем — «нужен API-ключ», «какой у вас сервер?»."""

    def problem(sentence: str) -> str | None:
        return access_problem(f"Сделаю бота для клуба на Python.\n\n{sentence}\n\nЦена — 5 000 ₽.")

    asked = "письмо просит у заказчика доступы"
    assert asked in problem("Важно: нужен API-ключ и ID плательщика из CloudPayments для проверки статуса.")
    assert asked in problem("Единственное, что нужно от вас заранее, — токен бота и чат, куда падают заявки.")
    assert asked in problem("Какой формат у ваших таблиц и где хостинг?")
    assert asked in problem("Нужен ли доступ к курсу на Геткурс?")
    assert asked in problem("Пришлите, пожалуйста, доступ к админке сайта.")
    assert asked in problem("Есть ли у вас готовый VPS для теста или нужно время на подключение?")

    assert problem("Токен и чат для заявок понадобятся уже после заказа, при запуске.") is None
    assert problem("Для работы потребуется доступ к курсу после оформления заказа.") is None
    assert problem("Какие ключевые блоки в ТЗ требуют особого внимания?") is None  # «ключевые» — не про ключи
    assert problem("Заберу данные запросами, с паузами, чтобы сайт не закрыл доступ.") is None
    assert problem("После утверждения передам вам доступы для установки на ваш хостинг.") is None
    assert problem("Какой формат файлов для текстов предпочтительнее — docx или txt?") is None


def test_quick_job_is_promised_for_today_and_never_today_when_it_is_late():
    assert is_quick(4) and not is_quick(7) and not is_quick(None)
    assert today_problem("Сделаю за три дня.", 4, 3) == (
        "работы здесь примерно на 4 ч — напиши «сделаю сегодня» и поставь days=1"
    )
    assert today_problem("Сделаю сегодня.", 4, 1) is None
    assert today_problem("Сделаю за два дня.", 8, 2) is None  # работы не быстрые — срок любой

    quick = GOOD_PARTS | {
        "hours": 3,
        "days": 1,
        "reply": GOOD_REPLY.replace(TERMS_LINE, "Работу сдам сегодня, цена — 4 000 ₽."),
    }
    day = parse_answer(quick, persona=PERSONA.as_text())
    assert day.quick and day.problems == []
    evening = parse_answer(quick, persona=PERSONA.as_text(), now_hour=22)
    assert "сдам завтра" in evening.proposal and "сегодня" not in evening.proposal.lower()
    assert evening.problems == []  # вечером «сегодня» — это завтра
    assert to_tomorrow("Сегодня сделаю. Сегодняшние правки.") == "Завтра сделаю. Завтрашние правки."
    both = parse_answer(quick | {"reply": evening.proposal + " А эскиз пришлю сегодня?"}, now_hour=22)
    assert both.problems == ["уже вечер — не обещай «сегодня»: напиши «завтра»"]


def test_unrealistic_deadline_is_told_how_long_is_enough():
    assert days_problem(1, 8) == "срок 1 дн. нереален при оценке 8 ч — назови дольше, не меньше 2 дн."
    assert days_problem(2, 20) == "срок 2 дн. нереален при оценке 20 ч — назови дольше, не меньше 5 дн."
    too_big = days_problem(10, 120)  # редизайн за 200 000 ₽: в максимальный срок биржи не влезает
    assert too_big is not None and too_big.startswith("работа на 120 ч") and "только вручную" in too_big
    assert days_problem(14, 84) is None  # ровно в максимальный срок — успевается


def test_json_with_a_bare_word_instead_of_a_string_is_still_read():
    """Модель пишет «"risk": low» без кавычек — из-за этой описки письмо переспрашивалось целиком."""
    data = extract_json('{"can_execute": true, "reason": "", "risk": low, "days": 2, "reply": "Сделаю."}')
    assert data == {"can_execute": True, "reason": "", "risk": "low", "days": 2, "reply": "Сделаю."}
    with pytest.raises(ValueError):
        extract_json("Не понял задание.")


async def test_model_is_told_what_of_the_questionnaire_suits_this_order_and_the_time():
    engine = Sequence([GOOD_PARTS])
    await assess_and_propose(chain_with(engine), _order(), PERSONA.as_text())
    assert "Время сейчас:" in engine.prompts[0] and "по Москве" in engine.prompts[0]
    assert "С заказом совпадает то, что ты умеешь: python." in engine.prompts[0]

    engine = Sequence([GOOD_PARTS])
    site = _order(title="Сайт психолога на Tilda", description="Собрать персональный сайт на Tilda")
    letter = await assess_and_propose(chain_with(engine), site, PERSONA.as_text())
    assert "С заказом не совпадает ничего из того, что ты умеешь" in engine.prompts[0]
    assert "Пишу парсеры" not in letter.proposal and letter.problems == []  # о парсерах — убрано кодом


async def test_quick_job_deadline_is_asked_once_and_never_blocks_the_letter():
    engine = Sequence([GOOD_PARTS | {"hours": 2}])  # работы на два часа, а срок — «за два дня»
    letter = await assess_and_propose(chain_with(engine), _order(), PERSONA.as_text())
    assert engine.calls == 2 and "«сделаю сегодня»" in engine.prompts[1]
    assert letter is not None and letter.problems == []  # модель не послушалась — письмо всё равно уходит


async def test_letter_asking_for_access_is_rewritten_by_the_model():
    pushy = GOOD_PARTS | {
        "reply": GOOD_REPLY.replace(
            "В таблице нужны все разделы каталога или только выбранные?",
            "Пришлите доступ к каталогу, чтобы я посмотрел структуру?",
        )
    }
    engine = Sequence([pushy, GOOD_PARTS])
    letter = await assess_and_propose(chain_with(engine), _order(), PERSONA.as_text())
    assert engine.calls == 2 and letter is not None and letter.proposal == GOOD_REPLY
    assert "доступы, ключи или сервер до заказа" in engine.prompts[1]
