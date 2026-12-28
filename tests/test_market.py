"""Кворк из головы модели, выбор характеристик рубрики, обложка, примеры работ и их кадры — без бота."""

from __future__ import annotations

import json
import struct

from flbot.config import Env
from flbot.engine.base import EngineError
from flbot.engine.chain import Chain
from flbot.market import art, covers
from flbot.market.art import BADGE, screen_html
from flbot.market.drafts import (
    PRICE_MAX_ASKED,
    PRICES,
    TOOLS,
    KworkDraft,
    draft_kwork,
    field_problems,
    from_answer,
    kwork_ideas,
    kwork_problems,
    kwork_twin,
    snap_price,
    unknown_tools,
)
from flbot.market.portfolio import prepare_sample
from flbot.market.publisher import PublishResult, choose, learn_kwork_success, prepare_kwork
from flbot.market.samples import SampleWork, Screen, draft_sample, sample_problems, tree_text
from flbot.market.samples import from_answer as sample_answer
from tests.test_bot_parts import StubEngine

PERSONA = "Имя: Саня\nУмею: телеграм боты на python; парсеры сайтов\nСтавка: от 3000"
DESC = (
    "Сделаю Telegram-бота под вашу задачу: приём заявок, запись клиентов, рассылки и напоминания. "
    "Код остаётся у вас вместе с инструкцией по запуску.\n\n"
    "Что входит: сценарий диалога, кнопки и проверка ввода, сохранение заявок, уведомления "
    "администратору.\n\n"
    "Перед началом обсудим сценарий, чтобы бот решал именно вашу задачу. Показываю результат "
    "в тестовом боте."
)
INSTR = (
    "Опишите задачу своими словами: что бот должен делать, кто им будет пользоваться, куда "
    "сохранять заявки и кому отправлять уведомления. Если есть пример бота, который нравится, "
    "расскажите о нём."
)
ANSWER = {
    "type": "Чат-боты",
    "title": "Сделаю Telegram-бота для записи клиентов",
    "description": DESC,
    "instruction": INSTR,
    "volume": "1 бот",
    "price": 2500,
    "days": 3,
    "languages": ["Python"],
    "platforms": ["Telegram"],
    "cover_tag": "Telegram-бот",
    "cover_title": "Бот для записи",
    "cover_subtitle": "Заявки и напоминания без рутины",
}
SAMPLE = {
    "title": "Пример: бот записи для барбершопа",
    "category": "Разработка и IT",
    "section": "Создание сайта",
    "attribute": "Новый сайт",
    "screens": [
        {
            "kind": "bot",
            "heading": "Бот записи",
            "subheading": "Записи за неделю",
            "items": [
                "Клиент: Здравствуйте, хочу записаться",
                "Бот: Выберите мастера: Антон или Игорь",
                "Клиент: К Антону на завтра",
                "Бот: Свободно 18:00 и 19:30. Какое время удобнее?",
                "Клиент: В 19:30",
            ],
            "numbers": [["Записей за неделю", "38"], ["Переносов", "2"], ["Средний чек", "1 200 ₽"]],
        },
        {
            "kind": "dashboard",
            "heading": "Записи по мастерам",
            "numbers": [["Записей", "384"], ["Клиентов", "212"], ["Средний чек", "1 200 ₽"]],
            "table": [["Мастер", "Записей"], ["Антон", "128"], ["Игорь", "116"], ["Марат", "140"]],
        },
    ],
}


class Scripted(StubEngine):
    """Модель-заглушка с сценарием: ответы по очереди, последний повторяется; помнит запросы."""

    def __init__(self, answers: list) -> None:
        super().__init__(None)
        self.answers = answers
        self.prompts: list[str] = []
        self.systems: list[str] = []

    async def complete(self, system: str, user: str, *, timeout_sec: int = 90) -> str:
        self.calls += 1
        self.prompts.append(user)
        self.systems.append(system)
        answer = self.answers[min(self.calls - 1, len(self.answers) - 1)]
        if isinstance(answer, Exception):
            raise answer
        return answer if isinstance(answer, str) else json.dumps(answer, ensure_ascii=False)


def chain_with(answers: list) -> tuple[Chain, Scripted]:
    engine = Scripted(answers)
    chain = Chain(Env(llm_api_key=""), timeout_sec=5)
    chain.engines = [engine]
    return chain, engine


def group(title, labels, kind="radio", max_count=0, checked=()):
    return {
        "title": title,
        "type": kind,
        "max": max_count,
        "checked": list(checked),
        "options": [{"id": f"{title}-{index}", "label": label} for index, label in enumerate(labels)],
    }


def png_size(path) -> tuple[int, int]:
    data = path.read_bytes()
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    return struct.unpack(">II", data[16:24])


# --- кворк от модели ---


def test_price_snaps_to_the_list_of_the_exchange():
    assert snap_price(1200) == 1000 and snap_price(2600) == 2500 and snap_price("5000") == 5000
    assert snap_price(0) == 0 and snap_price(20000) == 0 and snap_price("много") == 0
    assert snap_price(PRICE_MAX_ASKED) == PRICE_MAX_ASKED and 500 in PRICES and 10_000 in PRICES


def test_answer_becomes_a_draft_within_the_limits_of_the_exchange():
    draft = from_answer(
        {
            **ANSWER,
            "price": 2700,
            "days": "5",
            "platforms": ["Telegram", "ICQ", "Telegram", "Сайт", "MAX", "Email"],
            "languages": ["Python", "Kotlin", "1С"],
            "cover_tag": "телеграм-бот!",
        }
    )
    assert draft.price == 2500 and draft.days == 5 and draft.seller_price == 2000
    assert draft.platforms == ("Telegram", "Сайт", "MAX")  # незнакомые выкинуты, не больше трёх
    assert draft.languages == ("Python", "1С")
    assert draft.cover_tag == "ТЕЛЕГРАМ-БОТ"
    assert draft.language == "Python"
    assert from_answer({**ANSWER, "type": "Парсеры", "days": "скоро"}).platforms == ()
    assert from_answer({**ANSWER, "type": "Парсеры", "days": "скоро"}).days == 0


def test_good_draft_passes_and_stored_draft_survives_a_round_trip():
    draft = from_answer(ANSWER)
    assert kwork_problems(draft, PERSONA) == []
    assert KworkDraft.from_dict(json.loads(json.dumps(draft.to_dict()))) == draft
    assert isinstance(draft.to_dict()["platforms"], list)


def test_draft_is_checked_against_the_rules_of_the_exchange():
    checks = {
        "точкой": {**ANSWER, "title": ANSWER["title"] + "."},
        "начинаться с действия": {**ANSWER, "title": "Telegram-бот для записи клиентов"},
        "запрещённое": {**ANSWER, "title": "Сделаю бота, пишите +7 999 123-45-67"},
        "срок": {**ANSWER, "days": 9},
        "цена": {**ANSWER, "price": 0},
        "«type»": {**ANSWER, "type": "Дизайн"},
        "в анкете нет умения": {**ANSWER, "type": "Машинное обучение"},
        "описание": {**ANSWER, "description": "Коротко."},
        "почти совпадают": {**ANSWER, "instruction": DESC},
        "разметка": {**ANSWER, "description": "**Сделаю** бота.\n- первое\n- второе" * 8},
    }
    for word, answer in checks.items():
        problems = kwork_problems(from_answer(answer), PERSONA)
        assert any(word in problem for problem in problems), (word, problems)


def test_draft_promises_only_tools_named_in_the_questionnaire():
    # pandas есть в стеке самого бота — владельцу можно; Flutter нет никому
    pandas = from_answer({**ANSWER, "description": DESC.replace("Telegram-бота", "выгрузку в pandas")})
    assert any("pandas" in problem for problem in kwork_problems(pandas, PERSONA))
    assert kwork_problems(pandas, PERSONA, TOOLS) == []
    flutter = from_answer({**ANSWER, "description": DESC.replace("Telegram-бота", "Flutter-бота")})
    assert kwork_problems(flutter, PERSONA, TOOLS)  # стек бота — не право обещать любой инструмент
    # то же самое по-русски в анкете — тоже известно; словарь биржи умением не считается
    assert unknown_tools(["Бот в Telegram", "Kwork берёт 20%"], "делаю телеграм ботов") == []
    assert unknown_tools(["Напишу на Scala"], "делаю телеграм ботов") == ["scala"]
    # точка в конце предложения не превращает знакомый инструмент в неизвестный (живая модель писала
    # «на библиотеке aiogram. Подключу API.» — и хороший кворк показывался с предупреждением)
    tools = "делаю телеграм ботов; инструменты: aiogram"
    assert unknown_tools(["Напишу на aiogram. Подключу API."], tools, {"api"}) == []
    assert unknown_tools(["Сайт на node.js"], "делаю телеграм ботов", {"node.js"}) == []  # точка внутри
    assert unknown_tools(["Напишу на aiogram."], "делаю телеграм ботов") == ["aiogram"]


async def test_model_rewrites_the_variant_the_code_rejected():
    chain, engine = chain_with([{**ANSWER, "days": 12}, ANSWER])
    draft, problems = await draft_kwork(chain, PERSONA)
    assert engine.calls == 2 and problems == [] and draft.days == 3
    assert "ПРЕДЫДУЩИЙ ВАРИАНТ НЕ ПРОШЁЛ ПРОВЕРКУ" in engine.prompts[1]
    assert "срок" in engine.prompts[1]
    assert "АНКЕТА ИСПОЛНИТЕЛЯ" in engine.prompts[0] and "телеграм боты" in engine.prompts[0]


async def test_best_of_three_is_returned_when_the_model_keeps_failing():
    chain, engine = chain_with([{**ANSWER, "days": 12}])
    draft, problems = await draft_kwork(chain, PERSONA)
    assert engine.calls == 3 and draft.days == 12 and problems  # лучший всё равно показываем
    chain, engine = chain_with(["не JSON", "{", "опять не JSON"])
    assert await draft_kwork(chain, PERSONA) == (None, [])


async def test_theme_and_existing_kworks_reach_the_model():
    chain, engine = chain_with([ANSWER])
    draft, problems = await draft_kwork(chain, PERSONA, [ANSWER["title"]], "про барбершоп")
    assert "(про барбершоп)" in engine.prompts[0] and ANSWER["title"] in engine.prompts[0]
    assert any("слишком похоже" in problem for problem in problems)  # модель повторила тот же кворк


async def test_overload_and_failure_bubble_up():
    chain, _engine = chain_with([EngineError("сбой")])
    try:
        await draft_kwork(chain, PERSONA)
    except EngineError:
        pass
    else:
        raise AssertionError("сбой модели должен дойти до бота текстом, а не пустым кворком")


# --- характеристики рубрики ---


def test_attributes_follow_the_kwork():
    kinds = group("Вид", ["Написание и доработка", "Готовые"])
    langs = group("Язык разработки", ["C, C++", "C#", "Go", "Java", "PHP", "Python"], "checkbox")
    platforms = group(
        "Платформа", ["ВКонтакте", "Telegram", "MAX", "Сайт", "WhatsApp", "Другие"], "checkbox", 3
    )
    groups = {
        "attribute[208]": group("Тип", ["Парсеры", "Чат-боты", "Скрипты"], checked=["Чат-боты"]),
        "attribute[12407]": kinds,
        "attribute[12412]": langs,
        "attribute[3610]": platforms,
    }
    draft = from_answer({**ANSWER, "platforms": ["WhatsApp", "Telegram", "Viber"]})
    assert choose(groups, draft) == ("attribute[12407]", [kinds["options"][0]])  # вид — из кворка
    kinds["checked"] = ["Написание и доработка"]
    assert choose(groups, draft) == ("attribute[12412]", [langs["options"][5]])  # язык — Python
    langs["checked"] = ["Python"]
    wanted = choose(groups, draft)
    assert wanted[0] == "attribute[3610]"
    assert [option["label"] for option in wanted[1]] == ["WhatsApp", "Telegram"]  # в порядке кворка
    platforms["checked"] = ["WhatsApp"]
    assert choose(groups, draft) is None  # всё выбрано


def test_attributes_fall_back_sensibly():
    kinds = group("Тип", ["Парсеры", "Чат-боты"])
    assert choose({"a": kinds}, KworkDraft(type="Интернет вещей (IoT)")) == (
        "a",
        [kinds["options"][0]],
    )
    # платформа не задана — берём ту, что названа в самом тексте, и принятую для рубрики
    platforms = group("Платформа", ["ВКонтакте", "Telegram", "WhatsApp"], "checkbox", 3)
    draft = KworkDraft(type="Чат-боты", description="Сделаю бота для WhatsApp")
    assert [o["label"] for o in choose({"a": platforms}, draft)[1]] == ["WhatsApp", "Telegram"]
    other = group("Источники", ["Свой вариант", "Сайты", "Файлы"])
    assert [o["label"] for o in choose({"a": other}, draft)[1]] == ["Сайты"]


def test_success_phrase_is_learned_from_the_exchange_answer():
    assert learn_kwork_success("Кворк «Бот» успешно создан и отправлен на модерацию") == (
        "Кворк «Бот» успешно создан"
    )
    assert learn_kwork_success("ничего понятно") == ""


async def test_without_login_nothing_opens(tmp_path):
    class NoLogin:
        def sources(self, platform, chat_id):
            return []

        def remember(self, *args):
            pass

    image = tmp_path / "01.png"
    image.write_bytes(b"\x89PNG")
    result = await prepare_kwork(NoLogin(), 1, from_answer(ANSWER))
    assert result.needs_confirm is False and "нет входа на Kwork" in result.text
    result = await prepare_sample(NoLogin(), 1, sample_answer(SAMPLE), [image])
    assert result.needs_confirm is False and "нет входа на Kwork" in result.text
    assert PublishResult(False, "текст").extra_shots == ()


# --- обложка и кадры ---


def test_cover_page_is_drawn_from_the_kwork():
    html = covers.cover_html(from_answer(ANSWER))
    assert "1320px" in html and "Бот для записи" in html and "2 500 ₽ · 3 дн." in html
    assert covers.palette("а") == covers.palette("а") != covers.palette("б")
    assert "&lt;b&gt;" in covers.cover_html(KworkDraft(title="<b>"))  # текст модели не становится разметкой
    long = covers.cover_html(KworkDraft(title="Сделаю " + "очень " * 12 + "длинный кворк"))
    assert "font-size:60px" in long and "font-size:92px" in html


def test_sample_layouts_are_pages_with_the_invented_texts():
    work = sample_answer(SAMPLE)
    bot, dashboard = work.screens
    assert "Бот записи" in screen_html(work, bot) and BADGE in screen_html(work, bot)
    assert "Клиент: " not in screen_html(work, bot)  # роль уходит в сторону пузыря
    assert "Записей" in screen_html(work, dashboard) and "Антон" in screen_html(work, dashboard)
    evil = SampleWork(
        "Пример",
        screens=(Screen(kind="script", heading="<script>x</script>", code=["print(1)"] * 12, items=["ок"]),),
    )
    page = screen_html(evil, evil.screens[0])
    assert "<script>" not in page and "&lt;script&gt;" in page
    for kind in ("landing", "table", "doc"):
        html = screen_html(work, Screen(kind=kind, heading="Проверка", items=["Тема — пояснение"] * 4))
        assert "Проверка" in html and BADGE in html
    assert art._split_feature("Название — пояснение") == ("Название", "пояснение")
    assert art._split_feature("Просто строка") == ("Просто строка", "")
    assert art._table([["а", "б", "в"], ["1", "2"]], fill_to=3).count("<tr") == 3


def test_cover_and_frames_render_in_a_real_browser(tmp_path):
    from playwright.sync_api import sync_playwright

    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            cover = covers.render_cover(browser, from_answer(ANSWER), tmp_path / "cover.png")
            paths = art.render_work(browser, sample_answer(SAMPLE), tmp_path / "sample")
        finally:
            browser.close()
    assert png_size(cover) == (1320, 880) and cover.stat().st_size > 30_000
    assert [path.name for path in paths] == ["01-bot.png", "02-dashboard.png"]
    assert all(png_size(path) == (1920, 1280) and path.stat().st_size < 2_000_000 for path in paths)


# --- пример работы ---


def test_sample_scene_is_checked_by_its_kind():
    work = sample_answer(SAMPLE)
    assert sample_problems(work, PERSONA) == []
    assert SampleWork.from_dict(json.loads(json.dumps(work.to_dict()))) == work
    assert work.screens[0].numbers[0] == ("Записей за неделю", "38") and len(work.screens[0].numbers) == 3
    no_table = sample_answer({**SAMPLE, "screens": [{"kind": "table", "heading": "Т"}]})
    missing = sample_problems(no_table, PERSONA)
    assert any("kind=table нужно 5–9 строк таблицы" in problem for problem in missing)
    wrong = sample_problems(sample_answer({**SAMPLE, "category": "Дизайн", "attribute": "Логотипы"}), PERSONA)
    assert any('"section" не из рубрики «Дизайн»' in problem for problem in wrong)
    assert tree_text().startswith("Разработка и IT: Создание сайта (Новый сайт | Копия сайта)")
    with_phone = {**SAMPLE["screens"][0], "items": ["Клиент: звоните +7 999 123-45-67"] * 5}
    phone = sample_answer({**SAMPLE, "screens": [with_phone]})
    assert any("запрещённое" in problem for problem in sample_problems(phone, PERSONA))
    stranger = sample_problems(work, "Имя: Пётр\nУмею: переводы с английского")
    assert any("нет умения" in problem for problem in stranger)


async def test_model_invents_a_sample_and_rewrites_it_when_rejected():
    chain, engine = chain_with([{**SAMPLE, "screens": SAMPLE["screens"][:1], "title": ""}, SAMPLE])
    work, problems = await draft_sample(chain, PERSONA)
    assert engine.calls == 2 and problems == [] and len(work.screens) == 2
    assert "нет названия" in engine.prompts[1]  # первый ответ пришёл без названия
    assert "Рубрики портфолио:" in engine.systems[0] and "Презентации и инфографика" in engine.systems[0]
    chain, engine = chain_with(["мимо"])
    assert await draft_sample(chain, PERSONA) == (None, [])


async def test_service_ideas_come_in_a_batch_and_stay_within_the_questionnaire():
    batch = {
        "ideas": [
            "бот записи клиентов для барбершопа",
            "бот записи клиентов для барбершопа",  # повтор — не считается
            "парсер цен конкурентов в таблицу",
            "мобильное приложение на Flutter",  # чужого инструмента в анкете нет
            "  **Бот напоминаний** об оплате  ",
            "",
        ]
    }
    chain, engine = chain_with([batch])
    ideas = await kwork_ideas(chain, PERSONA, ["Старый кворк"])
    assert ideas == [
        "бот записи клиентов для барбершопа",
        "парсер цен конкурентов в таблицу",
        "Бот напоминаний об оплате",
    ]
    assert "Придумай 12 разных идей услуг." in engine.prompts[0] and "— Старый кворк" in engine.prompts[0]
    chain, _engine = chain_with(["не json", {"ideas": "не список"}])
    assert await kwork_ideas(chain, PERSONA) == [] and await kwork_ideas(chain, PERSONA) == []


def test_hand_written_text_is_checked_only_for_what_it_adds():
    draft = from_answer(ANSWER)
    assert field_problems(draft, "title", "Сделаю бота для записи") == []
    assert any("точкой" in p for p in field_problems(draft, "title", "Бот для записи."))
    assert any("действия" in p for p in field_problems(draft, "title", "Бот для записи"))
    assert any("100 до 1200" in p for p in field_problems(draft, "description", "Коротко."))
    assert field_problems(draft, "instruction", "а " * 200) == []  # поле одно — остальные ни при чём
    assert field_problems(draft, "price", "500") == ["такого поля в кворке нет"]
    weak = from_answer({**ANSWER, "instruction": "Слишком коротко."})  # модель уже оставила огрех
    assert field_problems(weak, "title", "Сделаю бота для записи") == []  # чужой огрех не мешает правке


# --- первые кворки ---


def test_first_kworks_are_small_and_cheap():
    """Кворков на бирже нет — отзывы брать неоткуда: первыми стоят недорогие и быстрые услуги."""
    pricey = from_answer(ANSWER)  # 2 500 ₽ и три дня
    assert kwork_problems(pricey, PERSONA) == []  # услуги уже есть — цена и срок любые из списка
    first = kwork_problems(pricey, PERSONA, starter=True)
    assert any("не выше 1500 ₽" in problem for problem in first)
    assert any("не больше 2 дней" in problem for problem in first)
    assert kwork_problems(from_answer({**ANSWER, "price": 1500, "days": 2}), PERSONA, starter=True) == []


async def test_model_is_told_to_make_the_first_kworks_small():
    small = {**ANSWER, "price": 1500, "days": 1}
    chain, engine = chain_with([ANSWER, small])
    made, problems = await draft_kwork(chain, PERSONA, starter=True)
    assert made is not None and made.price == 1500 and problems == [] and engine.calls == 2
    assert "У продавца на бирже ещё нет отзывов" in engine.prompts[0]
    assert "не выше 1500" in engine.prompts[1]  # дорогой первый кворк модель переделывает
    chain, engine = chain_with([ANSWER])
    await draft_kwork(chain, PERSONA)
    assert "У продавца на бирже ещё нет отзывов" not in engine.prompts[0]

    chain, _engine = chain_with([{"ideas": ["бот записи для барбершопа"]}])
    assert await kwork_ideas(chain, PERSONA, starter=True) == ["бот записи для барбершопа"]
    assert "небольшая работа на пару часов" in chain.engines[0].prompts[0]  # идеи — тоже небольшие


def test_two_kworks_are_one_service_when_they_say_the_same_in_different_words():
    """Партия кворков от 14.12.2026: трижды «адаптивную одностраничную сайт-визитку» — модель меняла
    глагол, а не услугу. Tilda и WordPress в той же партии — другие услуги."""
    visitka = KworkDraft(
        title="Сделаю адаптивную одностраничную сайт-визитку для бизнеса",
        description="Одна страница под телефон и компьютер: структура, тексты, кнопка, форма.",
    )
    same = KworkDraft(
        title="Создам адаптивную одностраничную сайт-визитку",
        description="Сайт-визитка на одну страницу: блоки, анимация, адаптив под телефон.",
    )
    again = KworkDraft(
        title="Сделаю адаптивную одностраничную визитку под ваш бизнес",
        description="Визитка для малого бизнеса: о вас, услуги, контакты, карта.",
    )
    tilda = KworkDraft(
        title="Создам лендинг на Tilda для вашего проекта",
        description="Соберу лендинг в конструкторе Tilda по вашему тексту: блоки, формы, анимация.",
    )
    wordpress = KworkDraft(
        title="Сделаю одностраничный сайт на WordPress с шаблоном",
        description="Поставлю WordPress, соберу одну страницу из блоков шаблона, подключу домен.",
    )
    placed = [visitka, tilda, wordpress]
    assert kwork_twin(same, placed) is visitka
    assert kwork_twin(again, placed) is visitka
    for own in placed:  # себя не считает близнецом, соседей по партии — тем более
        assert kwork_twin(own, placed) is None
    bots = KworkDraft(title="Сделаю Telegram-бота для записи клиентов в салон", description=DESC)
    advice = KworkDraft(
        title="Сделаю Telegram-бота для онлайн-консультаций по косметике",
        description="Бот-консультант: каталог, вопросы к специалисту, запись на приём, оплата.",
    )
    assert kwork_twin(bots, [advice]) is None  # названия разные — общая тема не в счёт
    copied = KworkDraft(title="Всё под ключ", description=visitka.description)  # описание скопировано
    assert kwork_twin(copied, [visitka]) is visitka
    assert kwork_twin(KworkDraft(title="", description=""), [KworkDraft(title="", description="")]) is None
    to_excel = KworkDraft(title="Выгрузка в Excel", description="Данные из таблицы — в файл Excel.")
    from_1c = KworkDraft(title="Настрою выгрузку из 1С")  # одно общее слово — не одна услуга
    assert kwork_twin(to_excel, [from_1c]) is None and kwork_twin(from_1c, [to_excel]) is None


def test_site_languages():
    group = {"checked": False, "title": "Язык разработки",
             "options": [{"id": "1", "label": "PHP"}, {"id": "2", "label": "JavaScript"}]}
    draft = KworkDraft(title="Сайт на Tilda", category="Создание сайта")
    assert choose({"lang": group}, draft)[1][0]["label"] == "JavaScript"
    draft.description = "Обработка формы на PHP."
    assert choose({"lang": group}, draft)[1][0]["label"] == "PHP"
    draft.title, draft.description = "Сайт на WordPress", ""
    assert choose({"lang": group}, draft)[1][0]["label"] == "PHP"
