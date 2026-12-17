"""Правка ТЗ своими словами и файлы заказчика: хранение, приём в диалоге, чтение исполнителем."""

from __future__ import annotations

import io
import json
import time
from types import SimpleNamespace

import pytest

from flbot.config import ROOT, Env, load_config
from flbot.core import tz as tz_module
from flbot.core.filters import FilterEngine, Verdict
from flbot.core.persona import save_persona
from flbot.core.pipeline import Pipeline, Processed
from flbot.core.tz import EDIT_TTL_SEC, TzFull, TzStore, plural_files, safe_name, unique_name
from flbot.db import Database
from flbot.engine.chain import Chain
from flbot.engine.proposal import Assessment
from flbot.executor import documents
from flbot.executor.documents import unreadable_kind
from flbot.executor.runner import AGENT_SYSTEM, JobRunner, brief_file, fake_message
from flbot.executor.tools import TOOLS_SPEC, Tools
from flbot.telegram import bot as bot_module
from flbot.telegram.bot import BotApp, media_file, tz_note
from tests.sample_files import tiny_docx, tiny_pdf, tiny_pptx, tiny_xlsx, zipped
from tests.test_bot_parts import PERSONA, StubEngine, _order, varied_chain

TOKEN = "123456789:ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijk"  # вид настоящего токена: aiogram проверяет формат
SETTINGS_PATH = ROOT / "config" / "settings.yaml"
REVIEW_OK = '{"ok": true, "summary": "готово", "issues": []}'
REWRITTEN = "Только выгрузка из каталога в Excel, сайт делать не нужно"
DOCX = tiny_docx("Сделать выгрузку товаров", "Колонки: название, цена, наличие")
KEY = ("kwork", "1")


def callbacks(markup) -> list[str]:
    return [
        str(button.callback_data)
        for row in markup.inline_keyboard
        for button in row
        if getattr(button, "callback_data", None) is not None
    ]


def document(file_id: str, name: str, size: int | None = 100) -> SimpleNamespace:
    return SimpleNamespace(file_id=file_id, file_name=name, file_size=size)


class FakeBot:
    """Бот без сети: помнит отправленное и отдаёт те файлы, которые «прислали» в чат."""

    def __init__(self) -> None:
        self.sent: list[str] = []
        self.markups: list = []
        self.files: dict[str, bytes] = {}
        self.photos: list = []  # подписи к отправленным фото
        self.documents: list = []

    async def send_message(self, chat_id: int, text: str, reply_markup=None) -> None:
        self.sent.append(text)
        self.markups.append(reply_markup)

    async def send_photo(self, chat_id: int, photo, caption=None, reply_markup=None) -> None:
        self.photos.append(caption)
        self.markups.append(reply_markup)

    async def send_document(self, chat_id: int, document, caption=None) -> None:
        self.documents.append(caption)

    async def get_file(self, file_id: str):
        if file_id not in self.files:
            raise RuntimeError("file is too old or wrong")
        return SimpleNamespace(file_id=file_id, file_path=f"documents/{file_id}")

    async def download_file(self, path: str, timeout: int = 30) -> io.BytesIO:
        return io.BytesIO(self.files[path.rsplit("/", 1)[-1]])


class Note:
    """Сообщение человека боту: текст, документ или фото."""

    def __init__(self, chat_id: int, text: str = "", *, doc=None, photo: tuple[str, ...] = ()) -> None:
        self.chat = SimpleNamespace(id=chat_id)
        self.from_user = SimpleNamespace(id=chat_id)
        self.text = text
        self.document = doc
        self.photo = [SimpleNamespace(file_id=file_id) for file_id in photo]
        self.answers: list[str] = []
        self.sheets: list = []

    async def answer(self, text: str, reply_markup=None) -> None:
        self.answers.append(text)
        self.sheets.append(reply_markup)


class Click:
    def __init__(self, chat_id: int, data: str) -> None:
        self.from_user = SimpleNamespace(id=chat_id)
        self.data = data
        self.message = None
        self.answers: list = []

    async def answer(self, text: str | None = None, show_alert: bool = False) -> None:
        self.answers.append(text)


async def make(tmp_path, monkeypatch, *, drafted: bool = False):
    """Бот с базой во временной папке: один заказ, заполненная анкета, владелец — чат 1."""
    monkeypatch.setattr(bot_module, "ROOT", tmp_path)  # файлы заказов — во временную папку
    db = await Database.open(tmp_path / "bot.db")
    chain, engine = varied_chain()
    config = load_config(SETTINGS_PATH)
    app = BotApp(Env(telegram_bot_token=TOKEN), config, db, Pipeline(db, FilterEngine(config.filters), chain))
    app.bot = FakeBot()
    app.owner_id = 1
    order = _order()
    await db.add_orders([order])
    await save_persona(db, 1, PERSONA)
    if drafted:
        assessment = Assessment(
            can_execute=True, fit=8, clarity=8, hours=6, risk="low", days=2, proposal="Письмо"
        )
        item = Processed(order, Verdict(True, "", "low", (), True), assessment)
        await db.save_decision("kwork", "1", passed=True, decision=item.to_dict())
        await db.save_proposal("kwork", "1", "Письмо", persona_key="1")
    return app, db, engine, order


# --- хранение правок ---


def test_file_names_lose_paths_and_never_collide(tmp_path):
    assert safe_name("C:\\Users\\Иван\\Мои файлы\\ТЗ (final).docx") == "ТЗ (final).docx"
    assert safe_name("../../etc/passwd") == "passwd"
    assert safe_name("a/b:c?") == "b_c_"
    assert safe_name("  ", "фото.jpg") == "фото.jpg"
    (tmp_path / "отчёт.xlsx").write_bytes(b"x")
    assert unique_name(tmp_path, "отчёт.xlsx") == "отчёт (2).xlsx"
    (tmp_path / "архив").mkdir()
    assert unique_name(tmp_path, "архив") == "архив (2)"
    assert plural_files(1) == "1 файл" and plural_files(2) == "2 файла" and plural_files(12) == "12 файлов"
    assert plural_files(21) == "21 файл"


async def test_edits_belong_to_one_person_and_one_order(tmp_path):
    db = await Database.open(tmp_path / "bot.db")
    try:
        store = TzStore(db, tmp_path / "tz")
        edit = await store.set_text(1, *KEY, REWRITTEN)
        assert edit.text == REWRITTEN and edit.stale  # черновик по прежнему ТЗ устарел
        assert tz_note(edit) == f"✏️ ТЗ: текст — твой, {len(REWRITTEN)} знаков — поменять: «✏️ ТЗ и файлы»"
        await store.set_text(2, *KEY, "x")
        await store.add_file(1, *KEY, "а.txt", b"a")
        await store.add_file(1, *KEY, "б.txt", b"b")
        assert "2 файла" in tz_note(await store.get(1, *KEY))
        assert (await store.get(2, *KEY)).text == "x"  # у другого человека — своя правка
        assert (await store.get(1, "kwork", "2")).empty  # другого заказа это не касается
        await store.clear_stale(1, *KEY)
        assert not (await store.get(1, *KEY)).stale
        await store.set_text(1, *KEY, REWRITTEN)  # тот же текст ещё раз — черновик не устаревает
        assert not (await store.get(1, *KEY)).stale
        await store.set_text(1, *KEY, "Совсем другое")
        assert (await store.get(1, *KEY)).stale
        assert set(await store.all(1)) == {"kwork:1"}
        expected = f"✏️ ТЗ: текст — твой, {len('Совсем другое')} знаков · 2 файла — поменять: «✏️ ТЗ и файлы»"
        assert tz_note(await store.get(1, *KEY)) == expected
        await store.reset(1, *KEY)
        assert await store.all(1) == {} and (await store.get(1, *KEY)).empty
    finally:
        await db.close()


async def test_edits_survive_a_restart(tmp_path):
    path = tmp_path / "bot.db"
    db = await Database.open(path)
    store = TzStore(db, tmp_path / "tz")
    await store.set_text(7, "kwork", "12", "Своя редакция")
    saved = await store.add_file(7, "kwork", "12", "данные.xlsx", b"PK\x03\x04table")
    await db.close()
    db = await Database.open(path)  # бот перезапустился: база та же
    try:
        edit = await TzStore(db, tmp_path / "tz").get(7, "kwork", "12")
        assert edit.text == "Своя редакция" and edit.files == [saved]
        assert (tmp_path / "tz" / "7" / "kwork-12" / saved).read_bytes() == b"PK\x03\x04table"
    finally:
        await db.close()


async def test_files_that_do_not_fit_are_refused_with_a_reason(tmp_path, monkeypatch):
    monkeypatch.setattr(tz_module, "FILE_MAX_BYTES", 100)
    monkeypatch.setattr(tz_module, "ORDER_MAX_BYTES", 150)
    monkeypatch.setattr(tz_module, "ORDER_MAX_FILES", 2)
    monkeypatch.setattr(tz_module, "INBOX_MAX_FILES", 1)
    db = await Database.open(tmp_path / "bot.db")
    try:
        store = TzStore(db, tmp_path / "tz")
        with pytest.raises(TzFull, match="больше 20 МБ"):
            await store.add_file(1, *KEY, "гигант.mp4", b"x" * 101)
        await store.add_file(1, *KEY, "а.txt", b"x" * 100)
        with pytest.raises(TzFull, match="больше 15 МБ"):
            await store.add_file(1, *KEY, "б.txt", b"x" * 60)
        await store.add_file(1, *KEY, "б.txt", b"x" * 50)
        with pytest.raises(TzFull, match="уже приложено 2 файла"):
            await store.add_file(1, *KEY, "в.txt", b"x")
        store.hold(1, "ждёт.txt", b"x")
        with pytest.raises(TzFull, match="в ожидании уже 1 файл"):
            store.hold(1, "ещё.txt", b"x")
        assert [name for _, name in store.held(1)] == ["ждёт.txt"]
    finally:
        await db.close()


async def test_files_sent_within_one_clock_tick_keep_their_order(tmp_path, monkeypatch):
    """Ждущие файлы держатся «как прислали» по времени изменения. Два файла за один такт часов
    (в Windows это десятки миллисекунд) получали одно время — и порядок разваливался: мигавшая
    неудача в QA 17.12. Теперь время нового файла — чуть позже последнего из ждущих."""
    db = await Database.open(tmp_path / "bot.db")
    try:
        store = TzStore(db, tmp_path / "tz")
        monkeypatch.setattr(tz_module.time, "time", lambda: 1_700_000_000.25)  # часы стоят
        sent = ["данные.xlsx", "ТЗ.docx", "ещё.txt"]  # не по алфавиту и не так, как в папке
        for name in sent:
            store.hold(1, name, b"x")
        assert [name for _, name in store.held(1)] == sent
        monkeypatch.setattr(tz_module.time, "time", lambda: 1_699_999_000.0)  # часы ушли назад
        store.hold(1, "четвёртый.txt", b"x")
        assert [name for _, name in store.held(1)] == [*sent, "четвёртый.txt"]  # всё равно последний
    finally:
        await db.close()


def test_which_files_the_model_can_read():
    assert unreadable_kind("ТЗ.docx") == "" and unreadable_kind("исходники.zip") == ""
    assert unreadable_kind("скриншот.png") == "изображение"
    assert unreadable_kind("песня.mp3") == "аудио или видео"
    assert unreadable_kind("старый.doc") == "старый формат .doc"


def test_documents_are_read_as_text_in_pieces(tmp_path):
    folder = tmp_path / "job"
    inbox = folder / "input"
    inbox.mkdir(parents=True)
    samples = {
        "задание.docx": DOCX,
        "данные.xlsx": tiny_xlsx([["Название", "Цена"], ["Виджет", "500"]]),
        "справка.pdf": tiny_pdf("Hello TZ 123"),
        "слайды.pptx": tiny_pptx(["Заголовок слайда", "Вторая строка"], ["Итог"]),
        "заметки.txt": "строка раз\nстрока два\n".encode("cp1251"),
        "запрос.sql": "SELECT * FROM users WHERE name = 'Иван'".encode("cp1251"),
        "меню.html": (
            "<html><body><h1>Прайс</h1><script>var x = 1;</script>"
            "<p>Текст &amp; ещё</p><table><tr><td>1</td><td>2</td></tr></table></body></html>"
        ).encode(),
    }
    for name, data in samples.items():
        (inbox / name).write_bytes(data)
    (inbox / "проект.zip").write_bytes(zipped({"src/main.py": "print('привет')"}))
    (inbox / "фото.jpg").write_bytes(b"\xff\xd8\xff\xe0")
    (inbox / "мусор.bin").write_bytes(b"\x00\x01\x00\x02" * 10)
    (inbox / "битый.pdf").write_bytes(b"%PDF-1.4 broken")
    (inbox / "битый.docx").write_bytes(b"PK\x03\x04 not really")
    tools = Tools(folder)

    def read(name: str, **extra) -> str:
        return tools.dispatch("read_document", {"path": f"input/{name}", **extra})

    assert read("задание.docx") == "Сделать выгрузку товаров\nКолонки: название, цена, наличие"
    assert read("данные.xlsx") == "Лист «Данные»\nНазвание | Цена\nВиджет | 500"
    assert "Hello TZ 123" in read("справка.pdf")
    assert read("слайды.pptx") == "Слайд 1\nЗаголовок слайда\nВторая строка\n\nСлайд 2\nИтог"
    assert read("заметки.txt") == "строка раз\nстрока два\n"
    assert "WHERE name = 'Иван'" in read("запрос.sql")
    assert read("меню.html") == "Прайс\n\nТекст & ещё\n\n1 2"
    assert "src/main.py (21 б)" in read("проект.zip")
    assert read("проект.zip", member="src/main.py") == "print('привет')"
    assert "В архиве нет" in read("проект.zip", member="nope.py")
    assert "Изображение" in read("фото.jpg") and "скан" not in read("фото.jpg")
    assert "не читается" in read("битый.pdf").lower() and "не читается" in read("битый.docx").lower()
    assert "текст не извлечь" in read("мусор.bin")
    assert "ОТКАЗ" in read("нет-такого.docx") and "ОТКАЗ" in read("../вне.txt")
    folder_listing = tools.dispatch("read_document", {"path": "input"})
    assert "input — это папка" in folder_listing and "input/задание.docx" in folder_listing
    assert [tool["function"]["name"] for tool in TOOLS_SPEC] == [
        "write_file", "read_file", "read_document", "list_files", "run_shell",
    ]
    # длинный текст — кусками, с подсказкой где продолжать
    (inbox / "длинный.txt").write_text("абв" * 20_000, encoding="utf-8")
    first = read("длинный.txt")
    assert len(first) < 12_100 and "продолжение — offset=12000" in first
    whole = documents.read_document(inbox / "длинный.txt", offset=59_990)
    assert whole == "вабвабвабв" and "продолжение" not in whole  # конец файла — без подсказки
    piece = documents.read_document(inbox / "длинный.txt", offset=12_000, limit=3)
    assert piece == "абв\n\n… всего 60000 знаков; продолжение — offset=12003"


def test_old_encodings_and_western_files_are_told_apart():
    assert documents._decode("строка раз\nстрока два\n".encode("cp1251")) == "строка раз\nстрока два\n"
    western = "café déjà vu\nDeuxième ligne\n"
    assert documents._decode(western.encode("latin-1")) == western
    assert documents._decode("Привет\n".encode("utf-16")) == "Привет\n"
    assert documents._decode("Привет\n".encode("utf-8-sig")) == "Привет\n"


# --- диалог: файлы и текст ТЗ ---


async def test_files_sent_without_an_order_wait_until_one_is_chosen(tmp_path, monkeypatch):
    app, db, _, _ = await make(tmp_path, monkeypatch)
    try:
        app.bot.files["d1"] = DOCX
        first = Note(1, doc=document("d1", "../../ТЗ.docx"))
        await app.on_document(first)
        assert "убрал в ожидание" in first.answers[0] and "добавлю к нему сам" in first.answers[0]
        assert first.sheets[0] is None  # заказ ещё не открывали — кнопки «к заказу» нет

        await app.cb_card(Click(1, "card:kwork:1"))  # открыл карточку — запомнили заказ
        app.bot.files["d2"] = tiny_xlsx([["a"], ["b"]])
        second = Note(1, doc=document("d2", "данные.xlsx"))
        await app.on_document(second)
        assert "ждут 2 файла" in second.answers[0] and callbacks(second.sheets[0]) == ["att"]

        press = Click(1, "att")
        await app.cb_attach(press)
        edit = await app.tz.get(1, *KEY)
        assert edit.files == ["ТЗ.docx", "данные.xlsx"] and not app.tz.held(1)
        assert "Добавил: ТЗ.docx, данные.xlsx" in app.bot.sent[-1]
        assert "2 файла: ТЗ.docx, данные.xlsx" in app.bot.sent[-1]
        # «↩️» тоже есть: она убирает всё, что человек приложил к заказу
        assert callbacks(app.bot.markups[-1]) == ["tzdone:kwork:1", "tzreset:kwork:1"]
        # файл, который уже никуда не приложить: кнопка честно говорит об этом
        again = Click(1, "att")
        await app.cb_attach(again)
        assert "Ждущих файлов нет" in again.answers[0]
    finally:
        await db.close()


async def test_task_text_can_be_rewritten_and_the_old_draft_is_not_sent(tmp_path, monkeypatch):
    app, db, engine, order = await make(tmp_path, monkeypatch, drafted=True)
    try:
        await app.cb_card(Click(1, "card:kwork:1"))
        assert "Нужен парсинг каталога" in app.bot.sent[-1]
        assert "text:kwork:1" in callbacks(app.bot.markups[-1])  # черновик готов — его показывают

        await app.cb_tz(Click(1, "tz:kwork:1"))
        assert app.tz_active(1) == KEY
        assert "как на бирже" in app.bot.sent[-1] and "Файлов нет" in app.bot.sent[-1]

        note = Note(1, REWRITTEN)
        await app.on_text(note)
        assert f"твой, {len(REWRITTEN)} знаков" in note.answers[0]
        assert "Черновик отклика писался по прежнему ТЗ" in note.answers[0]
        assert callbacks(note.sheets[0]) == ["tzdone:kwork:1", "tzreset:kwork:1"]

        await app.cb_tz_done(Click(1, "tzdone:kwork:1"))
        assert app.tz_active(1) is None
        card = app.bot.sent[-1]
        assert REWRITTEN in card and "Нужен парсинг каталога" not in card and "Письмо" not in card
        assert "draft:kwork:1" in callbacks(app.bot.markups[-1])  # старый черновик не предлагают
        assert "✏️ ТЗ и файлы ✓" in app.bot.markups[-1].inline_keyboard[1][0].text
        assert await app.ready_keys(1, [await app.load_card(1, *KEY)]) == set()
        # другой человек видит исходный заказ со старым черновиком: правка — не его
        assert (await app.load_card(2, *KEY)).order.description == order.description

        result = await app.draft_for(order, 1, PERSONA, redo=False)
        assert isinstance(result, Processed) and REWRITTEN in engine.prompts[-1]  # модель читает его ТЗ
        assert not (await app.tz.get(1, *KEY)).stale
        assert "kwork:1" in await app.ready_keys(1, [await app.load_card(1, *KEY)])

        await app.cb_tz_done(Click(1, "tzreset:kwork:1"))
        assert (await app.tz.all(1)) == {} and "Нужен парсинг каталога" in app.bot.sent[-1]
    finally:
        await db.close()


async def test_edit_mode_ends_by_word_timeout_or_another_screen(tmp_path, monkeypatch):
    app, db, _, _ = await make(tmp_path, monkeypatch)
    try:
        await app.cb_tz(Click(1, "tz:kwork:1"))
        await app.on_text(Note(1, "Только первый пункт"))
        assert (await app.tz.get(1, *KEY)).text == "Только первый пункт"

        await app.cb_tz(Click(1, "tz:kwork:1"))
        await app.on_text(Note(1, "стоп"))
        assert app.tz_active(1) is None
        stray = Note(1, "привет, как дела")
        await app.on_text(stray)
        assert "Не понял" in stray.answers[0]
        assert (await app.tz.get(1, *KEY)).text == "Только первый пункт"  # записанное не тронуто

        await app.cb_tz(Click(1, "tz:kwork:1"))
        await app.cmd_persona(Note(1, ""))  # открыл анкету — правка ТЗ закрылась
        assert app.tz_active(1) is None and app.story_active(1) and 1 not in app.wizard
        app._story.pop(1, None)

        await app.cb_tz(Click(1, "tz:kwork:1"))
        app._tz_mode[1] = (*KEY, time.time() - EDIT_TTL_SEC - 1)  # ушёл на полчаса
        assert app.tz_active(1) is None
        app.bot.files["d9"] = b"late"
        late = Note(1, doc=document("d9", "позже.txt"))
        await app.on_document(late)
        assert "убрал в ожидание" in late.answers[0]  # режим погас — файл не прилип к заказу
    finally:
        await db.close()


async def test_files_in_edit_mode_join_the_order_and_unreadable_ones_are_flagged(tmp_path, monkeypatch):
    app, db, _, _ = await make(tmp_path, monkeypatch)
    try:
        await app.cb_tz(Click(1, "tz:kwork:1"))
        app.bot.files["d1"] = DOCX
        app.bot.files["p1"] = b"\xff\xd8jpeg"
        doc = Note(1, doc=document("d1", "ТЗ.docx"))
        await app.on_document(doc)
        assert "Добавил: ТЗ.docx" in doc.answers[0] and "не прочтёт" not in doc.answers[0]
        photo = Note(1, photo=("small", "p1"))
        await app.on_media(photo)
        assert "Добавил: фото.jpg" in photo.answers[0] and "не прочтёт (изображение)" in photo.answers[0]
        assert (await app.tz.get(1, *KEY)).files == ["ТЗ.docx", "фото.jpg"]

        too_big = Note(1, doc=document("big", "ролик.mp4", size=tz_module.FILE_MAX_BYTES + 1))
        await app.on_document(too_big)
        assert "больше 20 МБ" in too_big.answers[0]
        missing = Note(1, doc=document("gone", "старый.pdf"))
        await app.on_document(missing)
        assert "Не получилось скачать" in missing.answers[0]
        unnamed = Note(1, doc=document("p1", ""))
        await app.on_document(unnamed)
        assert "Добавил: файл" in unnamed.answers[0]
    finally:
        await db.close()


def test_every_media_kind_becomes_a_file():
    def message(attribute: str, item) -> object:
        fields = {"photo": None, attribute: item}
        return SimpleNamespace(**fields)

    photo = SimpleNamespace(file_id="small"), SimpleNamespace(file_id="big")
    assert media_file(message("photo", photo)) == ("big", "фото.jpg", "изображение")
    assert media_file(message("video", SimpleNamespace(file_id="v", file_name="ролик.mp4"))) == (
        "v", "ролик.mp4", "аудио или видео"
    )
    assert media_file(message("audio", SimpleNamespace(file_id="a", file_name=""))) == (
        "a", "аудио.mp3", "аудио или видео"
    )
    assert media_file(message("voice", SimpleNamespace(file_id="s"))) == (
        "s", "голосовое.ogg", "аудио или видео"
    )
    assert media_file(message("video_note", SimpleNamespace(file_id="n"))) == (
        "n", "кружок.mp4", "аудио или видео"
    )
    assert media_file(message("animation", SimpleNamespace(file_id="g"))) == (
        "g", "анимация.mp4", "аудио или видео"
    )
    assert media_file(SimpleNamespace(text="просто текст")) is None


# --- исполнитель ---


async def test_job_is_done_by_the_rewritten_task_with_the_customers_files(tmp_path, monkeypatch):
    app, db, _, order = await make(tmp_path, monkeypatch)
    try:
        await app.cb_tz(Click(1, "tz:kwork:1"))
        await app.on_text(Note(1, REWRITTEN))
        app.bot.files["d1"] = DOCX
        await app.on_document(Note(1, doc=document("d1", "ТЗ.docx")))
        folder = tmp_path / "workspace" / "jobs" / "kwork-1"
        edited, names = await app.prepare_job(order, folder, 1)
        assert edited.description == REWRITTEN and names == ["ТЗ.docx"]
        assert (folder / "input" / "ТЗ.docx").read_bytes() == DOCX
        brief = (folder / "brief.md").read_text(encoding="utf-8")
        assert REWRITTEN in brief and "## Файлы заказчика (input/)" in brief and "- ТЗ.docx" in brief

        # работа другого человека — по исходному ТЗ и без чужих файлов
        stranger, stranger_names = await app.prepare_job(_order(), folder.parent / "other", 2)
        assert stranger.description == order.description and stranger_names == []
        assert not (folder.parent / "other" / "input").exists()

        # после «Доработать» файл и правка на месте, второй раз ничего не дублируется
        _, again = await app.prepare_job(_order(), folder, 1)
        assert again == ["ТЗ.docx"] and sorted(p.name for p in (folder / "input").iterdir()) == ["ТЗ.docx"]
    finally:
        await db.close()


async def test_agent_is_told_about_input_files_and_reads_them_as_text(tmp_path):
    folder = tmp_path / "job"
    inputs = folder / "input"
    inputs.mkdir(parents=True)
    (inputs / "ТЗ.docx").write_bytes(DOCX)
    (inputs / "проект.zip").write_bytes(zipped({"src/main.py": "print('привет')"}))

    class ReadingEngine(StubEngine):
        """Агент, который сначала читает файлы заказчика, потом сдаёт работу."""

        def __init__(self) -> None:
            super().__init__(None)
            self.results: list[str] = []
            self.briefs: list[str] = []

        async def chat(self, messages, tools=None):
            if tools is None:  # проверяющий
                return fake_message(REVIEW_OK)
            self.briefs.append(messages[1]["content"])
            if messages[-1]["role"] == "tool":
                self.results.append(messages[-1]["content"])
                if len(self.results) == 1:
                    member_call = {"path": "input/проект.zip", "member": "src/main.py"}
                    return fake_message(None, [("call-2", "read_document", json.dumps(member_call))])
                return fake_message("Готово: выгрузка сделана по файлу заказчика.")
            return fake_message(None, [("call-1", "read_document", '{"path": "input/ТЗ.docx"}')])

        async def complete(self, system: str, user: str, *, timeout_sec: int = 90) -> str:
            return REVIEW_OK

    engine = ReadingEngine()
    chain = Chain(Env(llm_api_key=""), timeout_sec=5)
    chain.engines = [engine]
    runner = JobRunner(chain, _order(), folder, files=["ТЗ.docx", "проект.zip"])
    report, review = await runner.execute()
    assert report.startswith("Готово") and review["ok"]
    assert "ВХОДНЫЕ ФАЙЛЫ ЗАКАЗЧИКА (папка input/)" in engine.briefs[0]
    assert "— input/ТЗ.docx" in engine.briefs[0] and "read_document" in engine.briefs[0]
    assert engine.results == [
        "Сделать выгрузку товаров\nКолонки: название, цена, наличие",
        "print('привет')",
    ]
    assert "папке input/ лежат файлы заказчика" in AGENT_SYSTEM
    assert "read_document" in AGENT_SYSTEM.split("Инструменты:")[-1]
    assert "## Файлы заказчика (input/)" in brief_file(_order(), ["ТЗ.docx"])


# --- заодно: ответ на вопрос фильтров текстом ---


async def test_owner_answers_a_filter_question_with_a_number(tmp_path, monkeypatch):
    app, db, _, _ = await make(tmp_path, monkeypatch)
    try:
        click = Click(1, "flt:min_budget")
        await app.cb_filter(click)
        note = Note(1, "2000")
        await app.on_text(note)
        assert app.config.filters.min_budget == 2000 and "Сохранил" in note.answers[0]
        assert callbacks(note.sheets[0])[:2] == ["flt:min_budget", "flt:max_budget"]
        wrong = Note(1, "две тысячи")
        await app.cb_filter(Click(1, "flt:max_budget"))
        await app.on_text(wrong)
        assert "Нужно число" in wrong.answers[0]
    finally:
        await db.close()
