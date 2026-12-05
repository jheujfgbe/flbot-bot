"""Все отклики — по схеме 70/20/10: о задаче заказчика / о себе / следующий шаг."""

from __future__ import annotations

import json

from flbot.engine.proposal import (
    NO_PERSONA,
    about_problems,
    assess_and_propose,
    parse_answer,
    scheme_problems,
)
from flbot.engine.proposal import SYSTEM as PROMPT
from tests.test_bot_parts import GOOD_PARTS, GOOD_REPLY, PERSONA, StubEngine, _order


def test_prompt_teaches_the_scheme_and_the_about_part():
    assert "70/20/10" in PROMPT and all(share in PROMPT for share in ("70%", "20%", "10%"))
    assert '"about": "..."' in PROMPT  # часть «о себе» — в схеме ответа модели
    assert "которых нет в анкете" in PROMPT  # и только по анкете, без выдуманных кейсов


def test_reply_goes_task_about_terms_question():
    blocks = GOOD_REPLY.split("\n\n")
    assert blocks[3] == GOOD_PARTS["about"] and blocks[4] == GOOD_PARTS["terms"]
    assert blocks[-1] == GOOD_PARTS["question"]


def test_good_reply_fits_the_scheme_with_a_persona():
    assert parse_answer(GOOD_PARTS, persona=PERSONA.as_text()).problems == []


def test_parts_out_of_their_share_are_named_for_the_model():
    assert scheme_problems("а" * 700, "б" * 200, "в" * 100) == []  # ровно 70/20/10
    assert scheme_problems("а" * 700, "", "в" * 100) == [
        "«о задаче» — 88% текста, нужно 55%–80%",
        "«о себе» — 0% текста, нужно 10%–30%",
    ]
    talkative = scheme_problems("а" * 100, "б" * 600, "в" * 100)
    assert talkative == ["«о задаче» — 12% текста, нужно 55%–80%", "«о себе» — 75% текста, нужно 10%–30%"]
    assert scheme_problems("а" * 100, "б" * 20, "в" * 80) == [
        "«о задаче» — 50% текста, нужно 55%–80%",
        "«следующий шаг» — 40% текста, нужно 5%–22%",
    ]
    assert scheme_problems("", "", "") == []


def test_missing_about_matters_only_when_there_is_a_persona():
    without = GOOD_PARTS | {"about": ""}
    flagged = parse_answer(without, persona=PERSONA.as_text()).problems
    assert any(problem.startswith("«о себе» — ") for problem in flagged)
    assert parse_answer(without).problems == []  # анкеты нет — и о себе спрашивать нечего
    assert parse_answer(without, persona=NO_PERSONA).problems == []


def test_about_takes_numbers_only_from_the_persona():
    persona = "Имя: Александр\nУмею: python\nСтавка: 2000 руб/час"
    assert about_problems("Пишу на Python, ставка та же — 2000 руб.", persona) == []
    assert about_problems("Опыт 5 лет, 30 проектов.", persona) == [
        "в «о себе» есть цифры, которых нет в анкете: 30, 5"
    ]
    invented = parse_answer(GOOD_PARTS | {"about": "У меня есть кейсы по парсерам."}, persona=persona)
    assert any("кейс" in problem for problem in invented.problems)  # ловит контроль стиля


class Sequence(StubEngine):
    """Двигатель, отвечающий по очереди; последний ответ повторяется. Запоминает запросы."""

    def __init__(self, answers: list[dict]) -> None:
        super().__init__(None)
        self.answers = answers
        self.prompts: list[str] = []

    async def complete(self, system: str, user: str, *, timeout_sec: int = 90) -> str:
        self.calls += 1
        self.prompts.append(user)
        self.answer = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        return json.dumps(self.answer, ensure_ascii=False)


def chain_with(engine) -> object:
    from flbot.config import Env
    from flbot.engine.chain import Chain

    chain = Chain(Env(llm_api_key=""), timeout_sec=5)
    chain.engines = [engine]
    return chain


async def test_good_answer_passes_with_one_call():
    engine = Sequence([GOOD_PARTS])
    assessment = await assess_and_propose(chain_with(engine), _order(), PERSONA.as_text())
    assert assessment is not None and assessment.problems == [] and engine.calls == 1


async def test_off_scheme_answer_is_sent_back_to_the_model_with_what_is_wrong():
    engine = Sequence([GOOD_PARTS | {"about": ""}, GOOD_PARTS])
    assessment = await assess_and_propose(chain_with(engine), _order(), PERSONA.as_text())
    assert assessment is not None and assessment.proposal == GOOD_REPLY and assessment.problems == []
    assert engine.calls == 2
    assert "«о себе» — 0% текста, нужно 10%–30%" in engine.prompts[1]  # модель узнала, что поправить
