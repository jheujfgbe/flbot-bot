"""Перегруженная бесплатная модель: работа ждёт и продолжается сама, а сообщения — словами."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from flbot.config import Env
from flbot.core.filters import FilterEngine, FilterRules
from flbot.core.persona import save_persona
from flbot.core.pipeline import OVERLOAD_NOTE, Pipeline
from flbot.db import Database
from flbot.engine import chain as chain_module
from flbot.engine import openai_compat
from flbot.engine.base import EngineBusy, EngineError, humanize
from flbot.engine.chain import Chain, patience
from flbot.executor import runner as runner_module
from flbot.executor.runner import REVIEW_UNPARSED, JobRunner, fake_message, parse_review
from flbot.platforms.browser import SendResult
from flbot.telegram import bot as bot_module
from flbot.telegram.bot import JOB_RETRY_STEPS, job_wait_key
from tests.test_bot_parts import GOOD_PARTS, GOOD_REPLY, PERSONA, MemoryDB, StubEngine, _order, stub_chain
from tests.test_sessions_transfer import FakeCallback, make_app

# Текст, который владелец получил в чате до исправления
REPORTED = (
    "openai_compat: glm-4.7-flash: RateLimitError: Error code: 429 - The service may be temporarily "
    "overloaded, please try again later; glm-4.5-flash: RateLimitError: Error code: 429 - The service "
    "may be temporarily overloaded, please try again later"
)
OVERLOADED = "Error code: 429 - The service may be temporarily overloaded, please try again later"
LIMITED = "Error code: 429 - The rate limit has been reached"
REVIEW_OK = '{"ok": true, "summary": "Скрипт и README на месте", "issues": []}'
NOISE = ("RateLimitError", "Error code", "429", "openai_compat", "glm-")


def test_engine_errors_speak_to_a_human():
    assert humanize(REPORTED) == "сервис модели перегружен"
    assert humanize("APITimeoutError: Request timed out.") == "модель не ответила вовремя"
    assert humanize("Request timed out.") == "модель не ответила вовремя"  # настоящий текст SDK, без класса
    assert humanize("APIConnectionError: Connection error.") == "нет связи с сервисом модели"
    assert humanize("Connection error.") == "нет связи с сервисом модели"
    assert humanize("InternalServerError: Error code: 503 - Service Unavailable") == (
        "нет связи с сервисом модели"
    )
    assert humanize("AuthenticationError: Error code: 401 - Invalid API Key") == (
        "ключ модели не подходит (LLM_API_KEY)"
    )
    assert humanize("NotFoundError: Error code: 404 - model not found") == (
        "модель с таким именем не найдена (LLM_MODELS в .env)"
    )
    assert humanize(TimeoutError()) == "модель не ответила вовремя"
    # то, что двигатель уже объяснил словами, не искажается
    assert humanize("модель лежит") == "модель лежит"
    assert humanize("нет ключа модели — заполните LLM_API_KEY в .env") == (
        "нет ключа модели — заполните LLM_API_KEY в .env"
    )


class ApiError(Exception):
    """Ошибка SDK: у настоящих есть статус-код и текст «Error code: N - …»."""

    def __init__(self, status: int, text: str) -> None:
        super().__init__(text)
        self.status_code = status


def scripted_engine(monkeypatch, **script: list) -> tuple[object, list[str], list[float]]:
    """Двигатель с поддельным API: модель отвечает по сценарию, последний ответ повторяется."""
    calls: list[str] = []
    pauses: list[float] = []
    answer = SimpleNamespace(content="готово", tool_calls=None)

    async def create(model: str, **kwargs):
        calls.append(model)
        steps = script[model]
        step = steps.pop(0) if len(steps) > 1 else steps[0] if steps else None
        if isinstance(step, Exception):
            raise step
        return SimpleNamespace(choices=[SimpleNamespace(message=answer)])

    async def no_sleep(seconds: float) -> None:
        pauses.append(seconds)

    monkeypatch.setattr(openai_compat, "_sleep", no_sleep)
    engine = openai_compat.OpenAICompatEngine("https://example.invalid/v1", "key", list(script))
    engine._client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    return engine, calls, pauses


async def test_overloaded_model_gives_way_to_the_healthy_one(monkeypatch):
    engine, calls, pauses = scripted_engine(monkeypatch, a=[ApiError(429, OVERLOADED)], b=[])
    assert await engine.complete("система", "вопрос") == "готово"
    assert calls == ["a", "b"] and pauses == []


async def test_overload_everywhere_is_temporary_and_worded_for_humans(monkeypatch):
    engine, calls, pauses = scripted_engine(
        monkeypatch, a=[ApiError(429, OVERLOADED)], b=[ApiError(429, OVERLOADED)]
    )
    with pytest.raises(EngineBusy) as caught:
        await engine.complete("система", "вопрос")
    assert str(caught.value) == "сервис модели перегружен"
    assert not any(noise in str(caught.value) for noise in NOISE)
    assert calls == ["a", "b"] and pauses == []  # перегрузку не долбят, её пережидают выше
    assert issubclass(EngineBusy, EngineError)  # старые обработчики продолжают работать


async def test_wrong_key_is_not_worth_waiting_for(monkeypatch):
    denied = ApiError(401, "Error code: 401 - Invalid API Key")
    engine, _, _ = scripted_engine(monkeypatch, a=[denied], b=[denied])
    with pytest.raises(EngineError) as caught:
        await engine.complete("система", "вопрос")
    assert not isinstance(caught.value, EngineBusy)
    assert str(caught.value) == "ключ модели не подходит (LLM_API_KEY)"


async def test_rate_limit_sends_one_model_to_rest(monkeypatch):
    engine, calls, _ = scripted_engine(monkeypatch, a=[ApiError(429, LIMITED)], b=[])
    assert await engine.complete("система", "вопрос") == "готово"
    assert engine.resting("a") and "лимит" in engine.status()
    assert await engine.complete("система", "вопрос") == "готово"
    assert calls == ["a", "b", "b"]  # отдыхающую модель второй раз не трогают


async def test_connection_glitch_is_retried_before_anyone_notices(monkeypatch):
    glitch = ApiError(503, "Error code: 503 - Service Unavailable")
    engine, calls, pauses = scripted_engine(monkeypatch, a=[glitch, glitch, None])
    assert await engine.complete("система", "вопрос") == "готово"
    assert calls == ["a", "a", "a"] and pauses == [2, 4]


async def test_connection_lost_for_good_is_still_temporary(monkeypatch):
    engine, calls, _ = scripted_engine(monkeypatch, a=[ApiError(502, "Error code: 502 - Bad Gateway")])
    with pytest.raises(EngineBusy, match="нет связи с сервисом модели"):
        await engine.complete("система", "вопрос")
    assert len(calls) == 3


async def test_hanging_model_does_not_hold_up_the_spare(monkeypatch):
    """Модель виснет до таймаута, а запасная отвечает: держать отклик лишние минуты нельзя."""
    engine, calls, pauses = scripted_engine(monkeypatch, a=[TimeoutError()], b=[])
    assert await engine.complete("система", "вопрос") == "готово"
    assert calls == ["a", "b"] and pauses == []
    assert engine.resting("a")  # зависнувшая отдыхает, пока работает запасная
    assert await engine.complete("система", "вопрос") == "готово"
    assert calls == ["a", "b", "b"]


async def test_connection_glitch_with_a_spare_model_moves_on_without_retrying(monkeypatch):
    engine, calls, pauses = scripted_engine(monkeypatch, a=[ApiError(503, "Error code: 503 - Down")], b=[])
    assert await engine.complete("система", "вопрос") == "готово"
    assert calls == ["a", "b"] and pauses == []
    assert engine.resting("a")


async def test_model_that_keeps_saying_overloaded_gets_a_rest(monkeypatch):
    engine, calls, _ = scripted_engine(monkeypatch, a=[ApiError(429, OVERLOADED)], b=[])
    for _ in range(openai_compat.OVERLOAD_STRIKES):
        assert await engine.complete("система", "вопрос") == "готово"
    assert calls == ["a", "b"] * openai_compat.OVERLOAD_STRIKES
    assert engine.resting("a")  # надоело отвечать «перегружена» каждым запросом — пусть отдохнет
    assert await engine.complete("система", "вопрос") == "готово"
    assert calls[-2:] == ["b", "b"]
    # хороший ответ списывает счётчик: одна перегрузка после него — ещё не повод отдыхать
    rested, _, _ = scripted_engine(monkeypatch, a=[ApiError(429, OVERLOADED), None], b=[])
    assert await rested.complete("система", "вопрос") == "готово"
    assert await rested.complete("система", "вопрос") == "готово" and not rested.resting("a")
    assert await rested.complete("система", "вопрос") == "готово"
    assert not rested.resting("a") and rested._strikes["a"] == 0


async def test_a_slow_answer_is_waited_for_only_when_there_is_nobody_else(monkeypatch):
    """Пока есть запасная, модель получает короткий срок; последней достаётся весь срок."""
    monkeypatch.setattr(openai_compat, "FIRST_TRY_SEC", 0.05)
    calls: list[str] = []
    slow = asyncio.Event()
    message = SimpleNamespace(content="готово", tool_calls=None)

    async def create(model: str, **kwargs):
        calls.append(model)
        if slow.is_set():
            await asyncio.sleep(0.3)
        return SimpleNamespace(choices=[SimpleNamespace(message=message)])

    def engine(models: list[str]):
        one = openai_compat.OpenAICompatEngine("https://example.invalid/v1", "key", models)
        one._client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
        return one

    slow.set()
    pair = engine(["a", "b"])
    assert await pair.complete("система", "вопрос", timeout_sec=5) == "готово"
    assert calls == ["a", "b"] and pair.resting("a")  # a не уложилась в короткий срок — ждём b
    slow.clear()
    assert await pair.complete("система", "вопрос", timeout_sec=5) == "готово"
    assert calls == ["a", "b", "b"]  # a ещё отдыхает — спросили только b
    pair._cooldown.clear()  # отдых закончился — первой снова спрашивают основную
    assert await pair.complete("система", "вопрос", timeout_sec=5) == "готово"
    assert calls[-1] == "a" and not pair.resting("a")
    alone = engine(["only"])
    slow.set()
    assert await alone.complete("система", "вопрос", timeout_sec=5) == "готово"
    assert calls[-1] == "only" and not alone.resting("only")  # единственной модели — весь срок


async def test_overload_pauses_the_chain_briefly_and_is_not_a_breakdown():
    chain, engine = stub_chain(EngineBusy("сервис модели перегружен"))
    with pytest.raises(EngineBusy):
        await chain.complete("система", "вопрос")
    assert chain.busy and chain.down_for.total_seconds() <= 60 and chain._failures == 0
    assert "перегружена" in chain.status()

    with pytest.raises(EngineBusy):  # пока пауза — модель не дёргают
        await chain.complete("система", "вопрос")
    assert engine.calls == 1

    chain._last_call, chain._down_until = None, datetime.now(UTC) - timedelta(seconds=1)
    with pytest.raises(EngineBusy):
        await chain.complete("система", "вопрос")
    assert engine.calls == 2 and chain.busy  # спросили снова — и снова пережидают


async def test_real_breakdown_keeps_the_long_pause_and_the_plain_error():
    chain, _ = stub_chain(EngineError("ключ модели не подходит (LLM_API_KEY)"))
    for _ in range(3):
        chain._last_call = None
        with pytest.raises(EngineError):
            await chain.complete("система", "вопрос")
    assert not chain.busy and chain.down_for.total_seconds() > 60
    with pytest.raises(EngineError, match="недоступна"):
        await chain.complete("система", "вопрос")


# --- запрос по кнопке человека ---


def quick_waits(monkeypatch) -> list[float]:
    """Ожидание перегруженной модели в запросе по кнопке проходит мгновенно; паузы записываются."""
    pauses: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        pauses.append(seconds)

    monkeypatch.setattr(chain_module, "_sleep", fake_sleep)
    monkeypatch.setattr(chain_module, "MIN_INTERVAL", 0.0)
    return pauses


class SomedayEngine(StubEngine):
    """Модель оживает с N-го запроса, до этого — «перегружена»."""

    def __init__(self, busy: int, answer: object = "готово") -> None:
        super().__init__(None)
        self.busy, self.good = busy, answer

    async def complete(self, system: str, user: str, *, timeout_sec: int = 90) -> str:
        self.calls += 1
        if self.calls <= self.busy:
            raise EngineBusy("сервис модели перегружен")
        return self.good if isinstance(self.good, str) else json.dumps(self.good, ensure_ascii=False)


def person_chain(busy: int, answer: object = "готово") -> tuple[Chain, SomedayEngine]:
    engine = SomedayEngine(busy, answer)
    chain = Chain(Env(llm_api_key=""), timeout_sec=5)
    chain.engines = [engine]
    return chain, engine


async def test_a_persons_request_waits_out_the_overload_and_gets_its_answer(monkeypatch):
    pauses = quick_waits(monkeypatch)
    notes: list[int] = []

    async def note() -> None:
        notes.append(1)

    chain, engine = person_chain(busy=2)
    async with patience(note):
        assert await chain.complete("система", "вопрос") == "готово"
        assert await chain.complete("система", "вопрос") == "готово"  # модель ожила — дальше без ожидания
    assert engine.calls == 4 and pauses == [chain_module.PATIENT_STEP] * 2
    assert notes == [1]  # о ожидании сказали один раз, а не перед каждой попыткой
    assert not chain.busy  # ответ модели снял и общую паузу цепочки


async def test_a_persons_request_waits_no_longer_than_five_minutes(monkeypatch):
    pauses = quick_waits(monkeypatch)
    chain, engine = person_chain(busy=1000)
    async with patience():
        with pytest.raises(EngineBusy):
            await chain.complete("система", "вопрос")
    assert sum(pauses) == chain_module.PATIENT_WAIT_SEC == 5 * 60
    assert max(pauses) == chain_module.PATIENT_STEP and engine.calls == 11  # попытка каждые полминуты
    with pytest.raises(EngineBusy):  # терпение не расходуется на фоновые запросы
        await chain.complete("система", "вопрос")
    assert sum(pauses) == chain_module.PATIENT_WAIT_SEC


async def test_a_persons_request_is_not_held_by_the_chains_own_pause(monkeypatch):
    """После перегрузки цепочка минуту не дёргает модель — но человек, нажавший кнопку, ждёт ответа."""
    quick_waits(monkeypatch)
    chain, engine = person_chain(busy=1)
    with pytest.raises(EngineBusy):  # фоновый запрос: неудача — и минутная пауза для таких же
        await chain.complete("система", "вопрос")
    assert chain.busy and engine.calls == 1
    async with patience():
        assert await chain.complete("система", "вопрос") == "готово"  # человека не отсылают «ещё раз»
    assert engine.calls == 2 and not chain.busy


async def test_a_broken_model_is_not_waited_for_even_by_a_person(monkeypatch):
    quick_waits(monkeypatch)
    chain, engine = stub_chain(EngineError("ключ модели не подходит (LLM_API_KEY)"))
    for _ in range(3):
        chain._last_call = None
        with pytest.raises(EngineError):
            await chain.complete("система", "вопрос")
    async with patience():
        with pytest.raises(EngineError, match="недоступна"):
            await chain.complete("система", "вопрос")
    assert engine.calls == 3  # сломанный двигатель не терзают повторами


async def test_draft_button_waits_for_the_model_instead_of_sending_the_person_away(tmp_path, monkeypatch):
    """Журнал сервера: «черновик не написался … нажми ещё раз» — шесть раз за полчаса одному человеку."""
    pauses = quick_waits(monkeypatch)
    db = await Database.open(tmp_path / "bot.db")
    try:
        chain, engine = person_chain(2, GOOD_PARTS)
        app = make_app(db, chain)
        app.owner_id = 1
        await save_persona(db, 1, PERSONA)
        await db.add_orders([_order()])

        await app.cb_draft(FakeCallback(1, "draft:kwork:1"))

        assert engine.calls == 3 and pauses == [chain_module.PATIENT_STEP] * 2
        assert app.bot.sent[0] == bot_module.MODEL_WAITING
        assert app.bot.sent.count(bot_module.MODEL_WAITING) == 1  # не перед каждой попыткой
        assert GOOD_REPLY[:40] in app.bot.sent[-1]  # карточка с откликом пришла — без новых нажатий
        assert "пяти минут" in bot_module.MODEL_WAITING  # обещание сходится с chain.PATIENT_WAIT_SEC
    finally:
        await db.close()


async def test_send_button_waits_for_the_model_to_write_the_reply(tmp_path, monkeypatch):
    """«📤» на карточке без черновика: текст пишет модель, и перегрузка не должна останавливать отправку."""
    pauses = quick_waits(monkeypatch)
    db = await Database.open(tmp_path / "bot.db")
    try:
        chain, engine = person_chain(2, GOOD_PARTS)
        app = make_app(db, chain)
        app.owner_id = 1
        await save_persona(db, 1, PERSONA)
        await db.add_orders([_order()])
        await db.kv_set("sessions:1", {"kwork": True})
        # первым откликом человек уже пользовался — значит, отправка в одно касание
        await db.kv_set("send_ok:1", True)
        sent: list[tuple[int, str, str]] = []

        async def send(chat_id, order, text):
            sent.append((chat_id, order.external_id, text))
            return SendResult(True, "ок")

        monkeypatch.setattr(app, "send_offer", send)

        await app.cb_send(FakeCallback(1, "send:kwork:1"))

        assert engine.calls == 3 and pauses == [chain_module.PATIENT_STEP] * 2
        assert len(sent) == 1 and GOOD_REPLY[:40] in sent[0][2]
        assert app.bot.sent.count(bot_module.MODEL_WAITING) == 1
    finally:
        await db.close()


# --- исполнитель ---


class JobChain:
    """Цепочка для исполнителя: агенту и проверяющему отвечает по сценарию, последний ответ повторяется."""

    def __init__(self, answers: list, reviews: list | None = None, clock: list[float] | None = None) -> None:
        self.answers = answers
        self.reviews = reviews or [REVIEW_OK]
        self.clock = clock
        self.sent: list[list[dict]] = []

    async def chat(self, messages: list[dict], tools=None):
        self.sent.append([dict(message) for message in messages])
        answer = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        if isinstance(answer, dict):  # {"work": 1600, "reply": …} — модель думала столько секунд
            self.clock[0] += answer["work"]
            return answer["reply"]
        if isinstance(answer, Exception):
            raise answer
        return answer

    async def complete(self, system: str, user: str) -> str:
        answer = self.reviews.pop(0) if len(self.reviews) > 1 else self.reviews[0]
        if isinstance(answer, Exception):
            raise answer
        return answer


def no_waiting(monkeypatch, pauses: list[float] | None = None) -> list[float]:
    """Ожидание модели в исполнителе проходит мгновенно; паузы записываются."""
    pauses = [] if pauses is None else pauses

    async def fake_sleep(seconds: float) -> None:
        pauses.append(seconds)

    monkeypatch.setattr(runner_module, "_sleep", fake_sleep)
    return pauses


async def test_agent_waits_out_overload_without_losing_its_place(tmp_path, monkeypatch):
    pauses = no_waiting(monkeypatch)
    chain = JobChain(
        [
            fake_message("", [("call-1", "list_files", "{}")]),
            EngineBusy("сервис модели перегружен"),
            EngineBusy("модель перегружена, попробуй через пару минут"),
            fake_message("Сделано: README и скрипт"),
        ]
    )
    runner = JobRunner(chain, _order(), tmp_path)
    assert await runner._agent_round() == "Сделано: README и скрипт"
    assert runner.steps == 1 and pauses == [30, 30] and runner.waited == 60
    # после ожидания модель получает тот же разговор: вызов инструмента и его результат на месте
    last = chain.sent[-1]
    assert [message["role"] for message in last] == ["system", "user", "assistant", "tool"]
    assert last[3]["tool_call_id"] == "call-1"


async def test_agent_gives_up_only_after_ten_minutes_of_waiting(tmp_path, monkeypatch):
    pauses = no_waiting(monkeypatch)
    notes = []

    async def notify() -> None:
        notes.append(1)

    runner = JobRunner(JobChain([EngineBusy("сервис модели перегружен")]), _order(), tmp_path, notify=notify)
    with pytest.raises(EngineBusy):
        await runner._agent_round()
    assert sum(pauses) == runner_module.JOB_WAIT_SEC == 600
    assert max(pauses) == runner_module.WAIT_STEP and notes == [1]  # о ожидании сказали один раз


async def test_reviewer_too_waits_for_the_model(tmp_path, monkeypatch):
    no_waiting(monkeypatch)
    chain = JobChain([fake_message("Готово")], reviews=[EngineBusy("сервис модели перегружена"), REVIEW_OK])
    runner = JobRunner(chain, _order(), tmp_path)
    assert (await runner.review("отчёт"))["ok"] is True


# --- проверяющий отвечает не по формату (журнал сервера 17.12: «Работа сорвалась» на готовой работе) ---


def test_broken_review_json_is_repaired_on_the_spot():
    broken = (  # забор, слова вокруг, кавычки в текстах и лишняя запятая — всё как у живой модели
        "Вот проверка:\n```json\n"
        '{"ok": false, "summary": "Пункт 1 "не" сделан", "issues": ["файла "app.py" нет"],}\n```\n'
        "Нужно доработать."
    )
    assert parse_review(broken) == {
        "ok": False,
        "summary": 'Пункт 1 "не" сделан',
        "issues": ['файла "app.py" нет'],
    }
    assert parse_review('{"ok": True, "summary": "Ок", "issues": []}')["ok"] is True
    ahead = '{"ok": true, "summary": "Сделано "хорошо"", "issues": []}'  # кавычка перед закрывающей
    assert parse_review(ahead)["summary"] == 'Сделано "хорошо"'
    assert parse_review('{"ok": true, "summary": "Сделано "хорошо", но", "issues": []}')["summary"] == (
        'Сделано "хорошо", но'
    )
    lost = '{"ok": true "summary": "Первая\nстрока", "issues": []}'  # запятая забыта, перенос в тексте
    assert parse_review(lost)["summary"] == "Первая строка"
    with pytest.raises(ValueError):  # вердикта нет — работа не может считаться принятой
        parse_review('{"summary": "Всё хорошо", "issues": []}')
    with pytest.raises(ValueError):
        parse_review("По-моему, всё сделано")


class AskingChain(JobChain):
    """Та же цепочка, но помнит, о чём просили проверяющего."""

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.asked: list[str] = []

    async def complete(self, system: str, user: str, *, timeout_sec: int = 90) -> str:
        self.asked.append(user)
        return await super().complete(system, user)


async def test_reviewer_is_asked_again_more_strictly_when_its_answer_does_not_parse(tmp_path, monkeypatch):
    no_waiting(monkeypatch)
    words = "Посмотрел: скрипт на месте, README короткий."
    chain = AskingChain([fake_message("Сделано")], reviews=[words, REVIEW_OK])  # со второй попытки — JSON
    report, review = await JobRunner(chain, _order(), tmp_path).execute()
    assert report == "Сделано" and review["ok"] is True and len(chain.asked) == 2
    assert "НЕ РАЗОБРАЛСЯ КАК JSON" in chain.asked[1] and "НЕ РАЗОБРАЛСЯ" not in chain.asked[0]


async def test_finished_work_survives_a_reviewer_that_never_answers_json(tmp_path, monkeypatch):
    no_waiting(monkeypatch)
    chain = AskingChain([fake_message("Сделано: скрипт")], reviews=["всё хорошо"])
    report, review = await JobRunner(chain, _order(), tmp_path).execute()
    assert report == "Сделано: скрипт"  # работа не выброшена
    assert review == {"ok": False, "summary": REVIEW_UNPARSED, "issues": []}
    assert len(chain.asked) == runner_module.REVIEW_TRIES == 2  # два раза спросил — и перестал


async def test_waiting_for_model_is_not_counted_as_work_time(tmp_path, monkeypatch):
    clock = [0.0]
    monkeypatch.setattr(runner_module, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    monkeypatch.setattr(runner_module, "JOB_WAIT_SEC", 2000)

    async def waiting_sleep(seconds: float) -> None:
        clock[0] += seconds  # ожидание шло по часам

    monkeypatch.setattr(runner_module, "_sleep", waiting_sleep)
    # 54 раза по 30 секунд = 27 минут ожидания — больше четверти часа чистой работы
    chain = JobChain(
        [EngineBusy("сервис модели перегружен")] * 54
        + [fake_message("", [("call-1", "list_files", "{}")]), fake_message("Готово")],
        clock=clock,
    )
    assert await JobRunner(chain, _order(), tmp_path).execute() == ("Готово", {
        "ok": True,
        "summary": "Скрипт и README на месте",
        "issues": [],
    })

    slow = JobChain(
        [{"work": 1600, "reply": fake_message("", [("call-2", "list_files", "{}")])}, fake_message("Готово")],
        clock=clock,
    )
    report = await JobRunner(slow, _order(), tmp_path)._agent_round()
    assert report.startswith("ОСТАНОВЛЕН")  # а вот 27 минут самой работы в круг не влезут


# --- бот ---


class FlakyEngine(StubEngine):
    """Модели нет: и агенту, и проверяющу — «перегружена»."""

    id = "flaky"

    async def chat(self, messages, tools=None):
        self.calls += 1
        raise EngineBusy("сервис модели перегружен")

    async def complete(self, system: str, user: str, *, timeout_sec: int = 90) -> str:
        self.calls += 1
        raise EngineBusy("сервис модели перегружен")


class JobEngine(StubEngine):
    """Модель ожила: агент сразу сдаёт отчёт, проверяющий принимает."""

    id = "job"

    def __init__(self) -> None:
        super().__init__(None)
        self.briefs: list[str] = []

    async def chat(self, messages, tools=None):
        self.calls += 1
        if tools is None:  # проверяющий: тот же метод у движка, но без инструментов
            return fake_message(REVIEW_OK)
        self.briefs.append(messages[1]["content"])
        return fake_message("Сделано: скрипт и README")

    async def complete(self, system: str, user: str, *, timeout_sec: int = 90) -> str:
        return REVIEW_OK


BLIND = "Посмотрел: сделано нормально."


class BlindReviewer(JobEngine):
    """Проверяющий отвечает словами, а не JSON — так бывает у бесплатной модели."""

    async def complete(self, system: str, user: str, *, timeout_sec: int = 90) -> str:
        self.calls += 1
        return BLIND

    async def chat(self, messages, tools=None):
        self.calls += 1
        if tools is None:
            return fake_message(BLIND)
        self.briefs.append(messages[1]["content"])
        return fake_message("Сделано: скрипт и README")


async def test_job_comes_to_the_person_unchecked_instead_of_failing(tmp_path, monkeypatch):
    """Журнал сервера 17.12: исполнитель закончил заказ, проверящий ответил не по формату —
    и человек получил «Работа сорвалась». Теперь готовая работа приходит к нему без проверки."""
    db = await Database.open(tmp_path / "bot.db")
    try:
        app, _ = quick_app(monkeypatch, tmp_path, db, BlindReviewer())
        folder = tmp_path / "workspace" / "jobs" / "kwork-1"
        folder.mkdir(parents=True)
        await app._run_job(_order(), folder, 1, [], False)
        job = await db.job_get("kwork", "1")
        assert job["status"] == "review" and "Сделано: скрипт и README" in job["report"]
        shown = "".join(app.bot.sent)
        assert "Работа сделана без проверки" in shown and "сорвалась" not in shown
        assert "посмотри её сам" in shown
    finally:
        await db.close()


def record_retries(monkeypatch, app) -> list[tuple[str, float]]:
    """Вместо паузы перед автоповтором — записать, какую работу и когда собрались продолжить."""
    planned: list[tuple[str, float]] = []

    async def fake_retry(key: str, delay: float) -> None:
        planned.append((key, delay))

    monkeypatch.setattr(app, "_retry_job_later", fake_retry)
    return planned


async def settle(app) -> None:
    """Дождаться фоновых задач бота: работы, автоповторы."""
    current = {task for task in app._tasks if not task.done()}
    while current:
        await asyncio.gather(*current, return_exceptions=True)
        current = {task for task in app._tasks if not task.done()}


def quick_app(monkeypatch, tmp_path, db: Database, engine) -> tuple[object, Chain]:
    """Бот с заданным двигателем: работы — во временную папку, ожидание модели — мгновенное."""
    monkeypatch.setattr(bot_module, "ROOT", tmp_path)
    no_waiting(monkeypatch)
    chain = Chain(Env(llm_api_key=""), timeout_sec=5)
    chain.engines = [engine]
    app = make_app(db, chain)
    app.owner_id = 1
    return app, chain


async def test_job_waits_for_the_model_and_finishes_by_itself(tmp_path, monkeypatch):
    db = await Database.open(tmp_path / "bot.db")
    try:
        app, chain = quick_app(monkeypatch, tmp_path, db, FlakyEngine(None))
        retries = record_retries(monkeypatch, app)
        order = _order()
        await db.add_orders([order])

        await app.start_job(order, requester=1)
        await settle(app)
        job = await db.job_get("kwork", "1")
        assert job["status"] == "waiting"  # не «не удалась»: работа не брошена
        record = await db.kv_get(job_wait_key("kwork:1"))
        assert record["tries"] == 1 and record["requester"] == 1 and record["auto"] is False
        assert retries == [("kwork:1", JOB_RETRY_STEPS[0])]  # первый повтор — через 2 минуты
        said = "\n".join(app.bot.sent)
        assert "не бросаю" in said and "через 2 мин" in said and "Модель перегружена" in said
        assert not any(noise in said for noise in NOISE)  # никаких «RateLimitError: Error code: 429»

        # модель ожила: работа продолжается сама и доходит до конца
        chain._down_until, chain._down_kind = None, None
        chain.engines = [JobEngine()]
        await app.resume_waiting_job("kwork:1", announce=True)
        await settle(app)
        job = await db.job_get("kwork", "1")
        assert job["status"] == "ready" and job["rounds"] == 1
        assert "▶️ Продолжаю работу" in app.bot.sent[-3]
        assert await db.kv_get(job_wait_key("kwork:1")) is None
    finally:
        await db.close()


async def test_job_is_given_up_only_after_a_series_of_retries(tmp_path, monkeypatch):
    db = await Database.open(tmp_path / "bot.db")
    try:
        app, _ = quick_app(monkeypatch, tmp_path, db, FlakyEngine(None))
        retries = record_retries(monkeypatch, app)
        folder = tmp_path / "workspace" / "jobs" / "kwork-1"
        folder.mkdir(parents=True)
        for _ in JOB_RETRY_STEPS:
            await app._run_job(_order(), folder, 1, [], False)
            assert (await db.job_get("kwork", "1"))["status"] == "waiting"
        assert [delay for _, delay in retries] == list(JOB_RETRY_STEPS)  # 2, 5, 10, 15, 15 минут

        await app._run_job(_order(), folder, 1, [], False)
        assert (await db.job_get("kwork", "1"))["status"] == "failed"
        assert "больше часа была недоступна" in app.bot.sent[-2]
        assert await db.kv_get(job_wait_key("kwork:1")) is None
    finally:
        await db.close()


async def test_waiting_jobs_survive_a_restart(tmp_path, monkeypatch):
    no_waiting(monkeypatch)
    chain = Chain(Env(llm_api_key=""), timeout_sec=5)
    chain.engines = [JobEngine()]
    db = await Database.open(tmp_path / "bot.db")
    try:
        app = make_app(db, chain)
        app.owner_id = 1
        retries = record_retries(monkeypatch, app)
        folder = tmp_path / "kwork-1"
        folder.mkdir()
        await db.add_orders([_order()])
        await db.job_upsert("kwork", "1", status="waiting", folder=str(folder))
        await db.kv_set(
            job_wait_key("kwork:1"),
            {"requester": 1, "auto": False, "issues": ["нет README"], "tries": 2, "at": 0},
        )
        await app.resume_waiting_jobs()
        await settle(app)
        assert retries == [("kwork:1", bot_module.JOB_RESUME_DELAY)]

        # работу, запущенную тем временем кнопкой, вторая копия не дублирует
        await db.job_upsert("kwork", "1", status="running")
        await app.resume_waiting_job("kwork:1", announce=True)
        assert app.bot.sent == [] and (await db.job_get("kwork", "1"))["status"] == "running"

        # ждущую — продолжает, помня, для кого и с какими замечаниями
        await db.job_upsert("kwork", "1", status="waiting")
        await app.resume_waiting_job("kwork:1", announce=True)
        await settle(app)
        assert (await db.job_get("kwork", "1"))["status"] == "ready"
        assert "исправь" in chain.engines[0].briefs[0].lower()
    finally:
        await db.close()


async def test_job_cut_by_a_restart_is_started_again_for_the_same_person(tmp_path, monkeypatch):
    """Бота перезапустили, пока шла работа: в новом процессе её никто не делает, а в базе она
    навсегда «в работе» — и держит слот. Такая работа продолжается сама и для того же человека."""
    db = await Database.open(tmp_path / "bot.db")
    try:
        app, chain = quick_app(monkeypatch, tmp_path, db, JobEngine())
        chats: list[int] = []
        original = app.bot.send_message

        async def send_message(chat_id, text, reply_markup=None):
            chats.append(chat_id)
            await original(chat_id, text, reply_markup=reply_markup)

        app.bot.send_message = send_message
        (tmp_path / "kwork-1").mkdir()
        (tmp_path / "kwork-2").mkdir()
        await db.add_orders([_order(), _order(external_id="2")])
        await db.job_upsert("kwork", "1", status="running", folder=str(tmp_path / "kwork-1"))  # старая
        await db.job_upsert("kwork", "2", status="running", folder=str(tmp_path / "kwork-2"))
        await db.kv_set(
            job_wait_key("kwork:2"), {"requester": 5, "auto": True, "issues": [], "tries": 0, "at": 0}
        )
        await app.resume_waiting_jobs()
        await settle(app)
        assert (await db.job_get("kwork", "1"))["status"] == "ready"  # начата заново и доведена
        assert (await db.job_get("kwork", "2"))["status"] == "ready"
        assert any("Продолжаю работу" in text for text in app.bot.sent)
        assert 1 in chats and 5 in chats  # без записи — для владельца, с записью — для того человека

        # новая работа запоминает, для кого она, — на случай следующего перезапуска
        await app.start_job(_order(external_id="3"), requester=5, auto=True)
        record = await db.kv_get(job_wait_key("kwork:3"))
        assert record["requester"] == 5 and record["auto"] is True
    finally:
        await db.close()


async def test_fix_button_does_not_start_a_second_copy_of_a_running_job(tmp_path):
    db = await Database.open(tmp_path / "bot.db")
    try:
        app = make_app(db)
        app.owner_id = 1
        await db.add_orders([_order()])
        await db.job_upsert("kwork", "1", status="running", folder=str(tmp_path))
        click = FakeCallback(1, "fix:kwork:1")
        await app.cb_job(click)
        assert click.answers == ["Этот заказ уже в работе"]
        assert (await db.job_get("kwork", "1"))["status"] == "running"
    finally:
        await db.close()


async def test_draft_button_explains_overload_in_plain_words(tmp_path):
    db = await Database.open(tmp_path / "bot.db")
    try:
        chain, _ = stub_chain(EngineBusy("сервис модели перегружен"))
        app = make_app(db, chain)
        answer = await app.draft_for(_order(), 1, PERSONA, redo=True)
        assert "перегружена" in answer and "«✍️»" in answer
        assert not any(noise in answer for noise in NOISE)
    finally:
        await db.close()


async def test_scan_gives_an_overloaded_order_one_more_round(tmp_path):
    db = await Database.open(tmp_path / "bot.db")
    try:
        chain, engine = stub_chain(EngineBusy("сервис модели перегружен"))
        app = make_app(db, chain)
        app.owner_id = 1
        await save_persona(db, 1, PERSONA)
        await db.add_orders([_order(title="Первый"), _order(title="Второй", external_id="2")])

        async def nothing(quick=False) -> list:
            return []

        app.registry = SimpleNamespace(statuses={}, fetched=set(), fetch_orders=nothing)
        await app.run_scan()
        assert engine.calls == 1  # дальше перегруженную модель не дёргают
        held = [tuple(key) for key in await db.kv_get(bot_module.HELD_KV, [])]
        waiting = await db.pending_orders()
        assert len(held) == 1 and [order.key for order in waiting] == [f"{p}:{e}" for p, e in held]
        # остальные уехали сразу: карточка без черновика лучше тишины, и пометка — словами
        other = await db.get_order_full("kwork", "2" if held[0][1] == "1" else "1")
        note = json.loads(other["decision"])["note"]
        assert note == OVERLOAD_NOTE and not any(noise in note for noise in NOISE)

        chain._last_call, chain._down_until, chain._down_kind = None, None, None
        await app.run_scan()  # перегрузка затянулась: второй раз заказ не ждёт
        assert engine.calls == 2 and len(await db.pending_orders()) == 0
        assert await db.kv_get(bot_module.HELD_KV, []) == []
        last = await db.get_order_full(*held[0])
        assert json.loads(last["decision"])["note"] == OVERLOAD_NOTE

        # модель ожила: новый заказ получает черновик как ни в чём не бывало
        chain._last_call, chain._down_until, chain._down_kind = None, None, None
        chain.engines = [StubEngine(GOOD_PARTS)]
        await db.add_orders([_order(title="Третий", external_id="3")])
        await app.run_scan()
        assert (await db.get_proposal("kwork", "3", str(app.owner_id)))["text"] == GOOD_REPLY
    finally:
        await db.close()


async def test_pipeline_returns_overloaded_orders_and_explains_waiting_cards():
    chain, engine = stub_chain(EngineBusy("сервис модели перегружен"))
    pipeline = Pipeline(MemoryDB(), FilterEngine(FilterRules()), chain)
    item = await pipeline.process_one(_order(), PERSONA)
    assert item.busy and item.note == "сервис модели перегружен" and not item.has_draft

    held = await pipeline.process_one(_order(), PERSONA)  # пауза у цепочки: модель не вызывается
    assert not held.busy and "перегружена" in held.note and engine.calls == 1
