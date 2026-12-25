"""Тесты анкеты, разбора лент, карточек и конвейера."""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime

import pytest

from flbot.core.capabilities import rule_assess
from flbot.core.filters import FilterEngine, FilterRules, Verdict
from flbot.core.persona import Persona
from flbot.core.pipeline import Pipeline, Processed, order_card
from flbot.engine.base import EngineError
from flbot.engine.chain import Chain
from flbot.engine.proposal import Assessment, extract_json, parse_answer
from flbot.engine.style import check_style, similarity
from flbot.models import Order
from flbot.platforms.kwork import order_files, parse_card
from flbot.platforms.tg_channels import is_vacancy_post, looks_like_order, parse_channel
from flbot.telegram.keyboards import PAGE_SIZE


def test_persona_accepts_answers_from_chat_as_strings():
    """Ответы анкеты приходят сообщением: списки должны получаться из обычного текста."""
    persona = Persona.model_validate(
        {
            "name": "Александр",
            "skills": "программирование\nseo",
            "tools": ".",
            "cases": "-",
            "rates": "10000",
            "hours": "12",
        }
    )
    assert persona.skills == ["программирование", "seo"]
    assert persona.tools == [] and persona.cases == []
    assert persona.filled
    assert "Умею: программирование; seo" in persona.as_text()
    assert "Инструменты" not in persona.as_text()


def test_persona_answer_validates_and_dot_keeps_previous():
    persona = Persona(name="Анна")
    persona.answer("skills", "python, парсеры")
    assert persona.skills == ["python", "парсеры"]
    persona.answer("skills", ".")
    assert persona.skills == ["python", "парсеры"]
    persona.answer("no_such_field", "x")
    assert persona.name == "Анна"


def test_extract_json_from_fenced_answer():
    data = extract_json('```json\n{"fit": 7, "can_execute": true}\n```')
    assert data == {"fit": 7, "can_execute": True}


# Годное письмо: живая речь, три мысли и вопрос, фраза о себе из анкеты, цена и срок в тексте.
GOOD_REPLY = (
    "Здравствуйте! Соберу из каталога таблицу с товарами: название, артикул, цена, наличие и ссылка "
    "на карточку. Формат — Excel, чтобы можно было фильтровать и сортировать по любому столбцу.\n\n"
    "Один момент учту сразу: каталог подгружает список товаров частями при прокрутке, поэтому "
    "просто сохранить страницу мало — заберу данные запросами, с паузами между обращениями, "
    "чтобы сайт не закрыл доступ.\n\n"
    "Пишу парсеры на Python, такие выгрузки делаю в pandas. Работу сдам за два дня, цена — 4 000 ₽.\n\n"
    "В таблице нужны все разделы каталога или только выбранные?"
)
GOOD_PARTS = {
    "can_execute": True,
    "reason": "",
    "risk": "low",
    "flags": [],
    "hours": 6,
    "fit": 8,
    "clarity": 8,
    "days": 2,
    "reply": GOOD_REPLY,
}


def test_good_letter_passes_every_check():
    assert parse_answer(GOOD_PARTS, persona=PERSONA.as_text()).problems == []


def test_letter_keeps_paragraphs_and_loses_markup_noise():
    """Модель оборачивает письмо в markdown и пишет переносы escaped-символами — всё убирается."""
    noisy = json.dumps(GOOD_PARTS, ensure_ascii=False).replace("\\n", "\\\\n")
    noisy = noisy.replace(GOOD_REPLY.splitlines()[0], "### " + GOOD_REPLY.splitlines()[0])
    noisy = noisy.replace("Соберу", "**Соберу**")
    assessment = parse_answer(extract_json(f"```json\n{noisy}\n```"), persona=PERSONA.as_text())
    assert assessment.proposal == GOOD_REPLY and assessment.problems == []


def test_style_rejects_cliches_invented_cases_and_twins():
    assert check_style(GOOD_REPLY) == []
    assert check_style(GOOD_REPLY, [GOOD_REPLY]) == ["похож на прошлый отклик на 100%"]
    assert check_style(GOOD_REPLY, ["Совсем другой текст про лендинг и визитку для салона."]) == []

    invented = GOOD_REPLY.replace(
        "Пишу парсеры на Python, такие выгрузки делаю в pandas.",
        "Опыт 8 лет, регулярно делаю такое. Приложу кейсы, первую неделю бесплатно.",
    )
    problems = check_style(invented)
    assert any(problem.startswith("штамп «кейс»") for problem in problems)  # названо слово, не регулярка
    assert any("бесплатно" in problem for problem in problems)
    assert any("регулярно" in problem for problem in problems)

    cliches = parse_answer(GOOD_PARTS | {"reply": GOOD_REPLY.replace("Один момент", "Имею большой опыт, гарантирую качество. Один момент")})  # noqa: E501
    assert any("штамп" in problem for problem in cliches.problems)


def test_price_outside_order_budget_is_a_problem():
    terms = "Работу сдам за два дня, цена — {} ₽."

    def priced(amount: str) -> dict:
        return GOOD_PARTS | {"reply": GOOD_REPLY.replace("Работу сдам за два дня, цена — 4 000 ₽.", terms.format(amount))}  # noqa: E501

    over = parse_answer(priced("100 000"), 15_000, 45_000)
    assert any("выше бюджета" in problem for problem in over.problems)
    under = parse_answer(priced("2 000"), 15_000, 45_000)
    assert any("ниже бюджета" in problem for problem in under.problems)
    assert parse_answer(priced("30 000"), 15_000, 45_000).problems == []


def test_orders_to_bypass_site_protection_are_stopped():
    order = Order(
        platform="kwork",
        external_id="3",
        title="Разработка сложного парсера",
        description="Сайт блокирует обычные заходы через Cloudflare и капчу, скрипт ходит через прокси.",  # noqa: E501 — длинная регулярка/формула
    )
    verdict = FilterEngine(FilterRules()).check(order)
    assert not verdict.ok and "стоп-лист" in verdict.reason


@pytest.mark.parametrize(
    ("title", "description"),
    [
        # Настоящий заказ 2026-12-07, на который бот успел написать черновик.
        (
            "Бот для ловли слотов VFS Франция",
            "Нужен бот, который ловит слоты записи, при бане — смена прокси и новый IP.",
        ),
        ("Мониторинг слотов записи в консульство", "Уведомления о свободных слотах в telegram."),
        ("Парсер с ротацией прокси", "Сайт банит по IP — нужна ротация прокси."),
        ("Автозапись на визу", "Автоматическая запись на визы в посольство, бот ловит слоты."),
    ],
)
def test_slot_hunting_orders_are_stopped(title, description):
    """Ловля слотов записи — обход бана сайта сменой прокси: такие заказы бот не берёт."""
    order = Order(platform="kwork", external_id="4", title=title, description=description)
    verdict = FilterEngine(FilterRules()).check(order)
    assert not verdict.ok and "стоп-лист" in verdict.reason


@pytest.mark.parametrize(
    ("title", "description"),
    [
        ("Парсер товаров каталога", "Собрать цены и наличие в Excel, выгрузка раз в сутки."),
        ("Бот для записи клиентов", "Клиенты записываются кнопками, заявка приходит в чат."),
        ("Мониторинг цен конкурентов", "Следить за ценами на витрине магазина раз в день."),
        ("Онлайн-запись в салоне", "Запись на стрижку: выбор мастера и времени."),
    ],
)
def test_usual_parsing_and_booking_orders_pass(title, description):
    """Обычные парсеры и запись своих клиентов — не «ловля слотов»: должны проходить."""
    order = Order(platform="kwork", external_id="5", title=title, description=description)
    assert FilterEngine(FilterRules()).check(order).ok


def test_similarity_separates_texts():
    assert similarity("сделаю сайт на тильде", "сделаю сайт на тильде") == 1.0
    assert similarity("сделаю сайт на тильде", "напишу парсер цен на python") == 0.0


@pytest.mark.parametrize(
    ("title", "description", "rejected"),
    [
        ("Кадастровый инженер", "Нужен выезд на объект, замеры.", True),
        ("Сделать видео (9:16) про шапку ушанку", "Эффекты Kling, метель.", True),
        ("Ищем креаторов для создания видео об IT-платформе", "", True),
        ("Создание анимационного интро для шоу (2D)", "", True),
        ("Ручное тестирование Android-приложения по готовому чек-листу", "", True),
        ("Нужно набрать текст дореволюционной антикварной книги", "", True),
        ("SMM ведение двух социальных сетей ежедневно", "", True),
        ("Настроить контекстную рекламу в Яндекс Директ", "", True),
        ("А4 стикерпак", "Нарисованные стикеры для печати.", True),
        ("Нужен специалист", "Монтаж свадебного видео, цветокоррекция, нарезка клипов.", True),
        ("Сверстать лендинг по макету в figma", "Логотип приложу.", False),
        ("Сайт-портфолио для фотографа", "С анимацией при скролле.", False),
        ("Приложение для курьеров доставки", "Серверный рендер.", False),
        ("Сделать парсер товаров на python", "Выгрузка в excel.", False),
        # Чужая профессия только в описании разработки — не повод отказываться.
        ("Разработка ИИ-агента", "Задаёт вопросы по будущему дизайн-проекту.", False),
        ("Разработка VK-бота", "Меняет название, добавляет услуги, меняет аватарку.", False),
        ("Локальная установка n8n", "Спам и обычные письма игнорируются.", False),
    ],
)
def test_rule_rejects_only_what_bot_cannot_do(title, description, rejected):
    order = Order(platform="kwork", external_id="1", title=title, description=description)
    assert rule_assess(order).undeliverable is rejected


def test_profession_in_title_rejects_even_without_dev_markers():
    vague = Order(
        platform="flru",
        external_id="2",
        title="Нужен специалист",
        description="Монтаж свадебного видео, цветокоррекция, нарезка клипов.",
    )
    assert rule_assess(vague).undeliverable
    assert rule_assess(vague).blocker.startswith("Видео")


def test_kwork_card_parses_budget_client_and_time_left():
    order = parse_card(
        {
            "href": "/projects/3275761",
            "title": "Сделать парсинг соц сети",
            "description": "Нужен сбор постов.",
            "price": "Желаемый бюджет: до 1 000 ₽",
            "price_max": "Допустимый: до 3 000 ₽",
            "client": "https://kwork.ru/user/550953",
            "stats": ["Покупатель: 550953", "Размещено проектов на бирже: 253", "Нанято: 90%"],
            "informers": ["Осталось: 23 ч. 54 мин.", "Предложений: 1"],
        }
    )
    assert order is not None
    assert order.external_id == "3275761"
    assert order.budget_min == 1000 and order.budget_max == 3000
    assert order.raw == {
        "client_projects": 253,
        "client_hired_pct": 90,
        "offers": 1,
        "minutes_left": 23 * 60 + 54,
    }
    assert order.client_name == "550953"
    assert parse_card({"href": None, "title": "Без ссылки"}) is None


BRIEF_URL = "https://kwork.ru/files/x/26-tester-brief.docx"


def test_kwork_card_takes_publication_time_and_customer_files_from_the_page_data():
    """Kwork вкладывает в страницу каталога данные каждого проекта: время публикации (по Москве)
    и приложенные заказчиком файлы. Просьба владельца 2026-12-09: бот должен смотреть и файлы заказа."""
    order = parse_card(
        {
            "href": "/projects/3273795",
            "title": "Протестировать сервис бэкапов",
            "description": "Нужен отчёт.",
            "price": "Желаемый бюджет: до 3 000 ₽",
            "client": "https://kwork.ru/user/1",
            "stats": [],
            "informers": ["Предложений: 5"],
            "published": "2026-12-08 15:33:14",
            "files": [
                {"name": "26-tester-brief.docx", "url": BRIEF_URL, "size": 18432},
                {"name": "без ссылки.docx", "url": "", "size": 10},
            ],
        }
    )
    assert order.published_at == datetime(2026, 12, 8, 12, 33, 14, tzinfo=UTC)
    assert order_files(order.raw) == [{"name": "26-tester-brief.docx", "url": BRIEF_URL, "size": 18432}]
    # данных на странице нет — как раньше: без времени и без файлов
    bare = parse_card({"href": "/projects/1", "title": "Без данных", "price": "500 ₽", "published": "вчера"})
    assert bare is not None and bare.published_at is None and order_files(bare.raw) == []


def test_channel_post_must_look_like_order():
    order_post = (
        "Нужен разработчик: сделать бота для телеграм, который шлёт уведомления из таблицы.\n"
        "Бюджет: 15 000 ₽\nДедлайн: 10 декабря\nОтклик в комментарии, контакты в личку."
    )
    article = (
        "Пока ты скромничаешь, какой-то идиот занимает твоё место. Ты умнее, опытнее, "
        "работаешь больше. Только повышение получает тот, кто умеет вовремя открыть рот."
    )
    assert looks_like_order(order_post)
    assert not looks_like_order(article)
    assert not is_vacancy_post(order_post)
    assert is_vacancy_post(
        "Менеджер поддержки (удалённо). Зарплата 70 000 в месяц, график 5/2, оформление."
    )


def test_parse_channel_reads_posts_with_stable_ids():
    page = """
<div class="tgme_widget_message wrap_theme" data-post="jobs/1024" data-view="12">
<div class="tgme_widget_message_text js-message_text" dir="auto">
Нужен разработчик: сделать бота, бюджет 15&nbsp;000 ₽.<br/>Пишите в личку.</div>
<div class="tgme_widget_message_footer">
<time datetime="2026-11-26T15:35:00+00:00" class="time">18:35</time>
</div></div>
<div class="tgme_widget_message wrap_theme" data-post="jobs/1025">
<div class="tgme_widget_message_text js-message_text" dir="auto">Коротко</div>
<div class="tgme_widget_message_footer"></div></div>
"""
    orders = parse_channel(page, "jobs")
    assert [order.external_id for order in orders] == ["jobs-1024"]
    assert orders[0].budget_min == 15000
    assert orders[0].url == "https://t.me/jobs/1024"
    assert orders[0].published_at == datetime(2026, 11, 26, 15, 35, tzinfo=UTC)


def _order(**overrides) -> Order:
    fields = {
        "platform": "kwork",
        "external_id": "1",
        "title": "Сделать парсер товаров",
        "description": "Нужен парсинг каталога на python",
        "url": "https://kwork.ru/projects/1",
        "free_to_reply": True,
    }
    fields.update(overrides)
    return Order(**fields)


class StubEngine:
    """Двигатель-заглушка: отвечает заранее заданным JSON или ошибкой."""

    id = "stub"

    def __init__(self, answer: object) -> None:
        self.answer = answer
        self.calls = 0

    async def complete(self, system: str, user: str, *, timeout_sec: int = 90) -> str:
        self.calls += 1
        if isinstance(self.answer, Exception):
            raise self.answer
        return json.dumps(self.answer, ensure_ascii=False)


def stub_chain(answer: object) -> tuple[Chain, StubEngine]:
    """Цепочка с двигателем-заглушкой вместо настоящей модели."""
    from flbot.config import Env

    engine = StubEngine(answer)
    chain = Chain(Env(llm_api_key=""), timeout_sec=5)
    chain.engines = [engine]
    return chain, engine


# Письма на другие темы — для заказов в одном круге: одинаковое письмо на разные заказы
# контроль двойников бракует, и заглушка уходила бы в перегенерации.
OTHER_REPLIES = (
    "Добрый день! Сделаю лендинг для вашей студии по макету: первый экран с формой, блок с ценами "
    "и галерея работ. На телефоне блоки встанут в один столбец, кнопки останутся крупными.\n\n"
    "Форму заявки подключу к вашему Telegram, чтобы заявки не терялись в почте. Если макета нет, "
    "сначала пришлю структуру страницы на согласование.\n\n"
    "Соберу страницу за два дня, стоимость обсудим в переписке. Напишите, есть ли у вас готовый "
    "текст и картинки или подготовить их тоже?",
    "Переведу справки и свидетельства с английского на русский так, чтобы структура каждого "
    "документа осталась прежней — печати, подписи и таблицы встанут на свои места.\n\n"
    "Терминам и названиям учреждений сделаю список в конце, чтобы вы могли сверить их с оригиналом. "
    "Если какой-то лист читается плохо, отсканируйте его ещё раз в большем разрешении.\n\n"
    "Работу сдам за два дня. В каком формате нужны файлы — Word или PDF?",
    "Настрою бота для оповещений: таблица в Google Sheets проверяется каждые десять минут, и о новых "
    "строках бот пишет в ваш чат. Пока таблица пустая, бот молчит и не мешает.\n\n"
    "Перед стартом понадобятся ссылка на таблицу и список получателей: как их взять, пришлю "
    "инструкцией из двух шагов. Запущу за два дня и покажу, как добавлять людей в рассылку.\n\n"
    "Если план понятен — оформляйте заказ. По деталям — пишите в чат.",
)
REPLIES = (GOOD_REPLY, *OTHER_REPLIES)


class PerOrderEngine(StubEngine):
    """Каждому новому заказу — своё письмо из набора; один и тот же заказ получает одно и то же.
    Запоминает запросы модели."""

    def __init__(self, replies: tuple[str, ...] = REPLIES) -> None:
        super().__init__(None)
        self.replies = replies
        self.seen: list[str] = []
        self.prompts: list[str] = []

    async def complete(self, system: str, user: str, *, timeout_sec: int = 90) -> str:
        self.calls += 1
        self.prompts.append(user)
        title = re.search(r"^Заголовок: (.*)$", user, re.M).group(1)
        if title not in self.seen:
            self.seen.append(title)
        reply = self.replies[min(self.seen.index(title), len(self.replies) - 1)]
        return json.dumps(GOOD_PARTS | {"reply": reply}, ensure_ascii=False)


def varied_chain() -> tuple[Chain, PerOrderEngine]:
    """Цепочка, где модель отвечает разными письмами — как настоящая."""
    from flbot.config import Env

    engine = PerOrderEngine()
    chain = Chain(Env(llm_api_key=""), timeout_sec=5)
    chain.engines = [engine]
    return chain, engine


class MemoryDB:
    """База-заглушка: при разовой обработке конвейеру нужен только список заказов."""

    async def add_orders(self, orders: list[Order]) -> list[Order]:
        return orders


PERSONA = Persona(name="Александр", skills=["python"])


def _passed_item(title: str, key: str) -> Processed:
    return Processed(_order(title=title, external_id=key), Verdict(True))


def test_digest_pages_and_page_text():
    from flbot.core.pipeline import digest_page, split_pages

    long_title = "Заказ на разработку: нужно собрать и настроить компоненты" * 3
    items = [_passed_item(f"{long_title} {i}", str(i)) for i in range(20)]
    pages = split_pages(items, PAGE_SIZE)
    assert len(pages) == 3 and len(pages[0]) == PAGE_SIZE
    first = digest_page(pages[0], page=0, pages=len(pages), start=1)
    assert "стр. 1/3" in first and "столбец" not in first
    # нумерация сквозная: на второй странице номера продолжаются
    second = digest_page(pages[1], page=1, pages=len(pages), start=9)
    assert "\n9. <b>" in second
    escaped = digest_page([_passed_item("a <b> & c", "1")], 0, 1, 1)
    assert "&lt;b&gt; &amp; c" in escaped


async def test_pipeline_writes_draft_and_card_escapes_markup():
    chain, _ = stub_chain(GOOD_PARTS)
    pipeline = Pipeline(MemoryDB(), FilterEngine(FilterRules()), chain)
    item = await pipeline.process_one(_order(), PERSONA)
    assert item.has_draft and item.declined is None
    assert item.assessment.proposal == GOOD_REPLY
    assert item.verdict.ok and item.verdict.risk == "low" and item.verdict.in_scope

    html_card = order_card(item, markup=True)
    assert "<b>Сделать парсер товаров</b>" in html_card and "<blockquote>" in html_card
    titled = Processed(_order(title="a <b> & c"), item.verdict)
    assert "&lt;b&gt; &amp; c" in order_card(titled, markup=True)


async def test_model_refusal_hides_only_out_of_scope_orders():
    """Отказ модели прячет заказ, только если правила не считают его посильным."""
    rules = FilterEngine(FilterRules())
    refused, engine = stub_chain(GOOD_PARTS | {"can_execute": False, "reason": "нужен выезд"})

    item = await Pipeline(MemoryDB(), rules, refused).process_one(_order(), PERSONA)
    assert item.declined is None and not item.has_draft
    assert "сомневается" in item.note and engine.calls == 1

    vague = _order(title="Помочь с задачей", description="Нужно разобраться с вопросом")
    item = await Pipeline(MemoryDB(), rules, refused).process_one(vague, PERSONA)
    assert item.declined == "нужен выезд" and not item.has_draft

    flagged, _ = stub_chain(GOOD_PARTS | {"flags": ["просят данные чужого кабинета"]})
    item = await Pipeline(MemoryDB(), rules, flagged).process_one(_order(), PERSONA)
    assert item.declined and "флаги" in item.declined


async def test_out_of_scope_order_needs_low_model_risk():
    """Заказ вне привычных категорий модель пропускает только при низкой оценке риска."""
    rules = FilterEngine(FilterRules())
    vague = _order(title="Помочь с задачей", description="Нужно разобраться с вопросом")
    assert not rules.check(vague).in_scope

    medium, _ = stub_chain(GOOD_PARTS | {"risk": "medium"})
    item = await Pipeline(MemoryDB(), rules, medium).process_one(vague, PERSONA)
    assert item.declined and "вне привычных категорий" in item.declined

    low, _ = stub_chain(GOOD_PARTS | {"risk": "low"})
    item = await Pipeline(MemoryDB(), rules, low).process_one(vague, PERSONA)
    assert item.declined is None and item.has_draft


async def test_pipeline_explains_missing_draft_without_calling_model():
    failing, engine = stub_chain(EngineError("модель лежит"))
    rules = FilterEngine(FilterRules())

    empty_persona = await Pipeline(MemoryDB(), rules, failing).process_one(_order(), Persona())
    assert empty_persona.assessment is None and "анкета" in empty_persona.note

    broken = await Pipeline(MemoryDB(), rules, failing).process_one(_order(), PERSONA)
    assert broken.assessment is None and "лежит" in broken.note
    assert engine.calls == 1

    capped, _ = stub_chain(GOOD_PARTS)
    limited = await Pipeline(MemoryDB(), rules, capped).process_one(
        _order(), PERSONA, allow_draft=False
    )
    assert limited.assessment is None and "лимит" in limited.note

    filtered = await Pipeline(MemoryDB(), rules, capped).process_one(
        _order(title="Накрутка отзывов"), PERSONA
    )
    assert not filtered.verdict.ok and filtered.assessment is None


async def test_chain_counts_only_successful_calls_and_pauses_after_failures():
    chain, engine = stub_chain(GOOD_PARTS)
    assert json.loads(await chain.complete("s", "u")) == GOOD_PARTS and chain._count == 1

    engine.answer = EngineError("перегрузка")
    for _ in range(3):
        with pytest.raises(EngineError):
            await chain.complete("s", "u")
    assert chain._count == 1 and chain.down_for is not None
    with pytest.raises(EngineError, match="недоступна"):
        await chain.complete("s", "u")


def test_quick_orders_lead_the_list_and_are_marked():
    """«Первые заказы»: работы на пару часов стоят первыми и отмечены ⚡ — с таких заказчик без отзывов
    начинает."""
    from flbot.core.pipeline import digest_line, rank

    def item(key: str, hours: float | None) -> Processed:
        order = _order(external_id=key, title=f"Заказ {key}")
        return Processed(order, Verdict(True), Assessment(can_execute=True, hours=hours))

    slow, quick, unknown = item("1", 10), item("2", 2), item("3", None)
    assert sorted([slow, quick, unknown], key=rank) == [quick, slow, unknown]
    assert "⚡ ~2 ч — быстрый заказ" in order_card(quick) and "🕐 ~10 ч" in order_card(slow)
    assert "⚡ ~2 ч — быстрый заказ" in digest_line(quick, 1) and "🕐 ~10 ч" in digest_line(slow, 2)
    assert "🕐 ~— ч" in order_card(unknown) and "⚡" not in order_card(unknown)
    assert quick.assessment.quick and not slow.assessment.quick and not unknown.assessment.quick
