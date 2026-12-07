"""Чтение файлов заказчика текстом: документы, таблицы, презентации, PDF, архивы, письма.

Без тяжёлых программ: офисные форматы (docx, xlsx, pptx) — это zip с XML внутри, они читаются
штатными средствами Python; для PDF нужна лёгкая чисто-питоновская pypdf. Старые двоичные
форматы (.doc, .xls, .ppt) так не читаются — инструмент честно говорит об этом агенту.
"""

from __future__ import annotations

import csv
import html
import io
import logging
import re
import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET

logging.getLogger("pypdf").setLevel(logging.ERROR)  # свои предупреждения о файле мы говорим сами

LIMIT = 12_000  # знаков за один вызов; дальше агент читает со сдвигом
ROWS_MAX = 400  # строк таблицы за один вызов
COLS_MAX = 40
MEMBERS_MAX = 200  # файлов в архиве, которые показываются списком

IMAGE = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp", ".heic", ".tif", ".tiff", ".ico"}
MEDIA = {".mp3", ".wav", ".ogg", ".m4a", ".flac", ".mp4", ".mov", ".avi", ".mkv", ".webm", ".3gp"}
LEGACY = {".doc": "docx", ".xls": "xlsx", ".ppt": "pptx"}
ARCHIVE = {".zip", ".jar", ".epub", ".fb2"}
TEXTLIKE = {
    ".txt", ".md", ".csv", ".tsv", ".json", ".xml", ".html", ".htm", ".yml", ".yaml", ".ini", ".log",
    ".py", ".js", ".ts", ".sql", ".bat", ".ps1", ".sh", ".conf", ".cfg", ".toml",
}  # fmt: skip

_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
_S = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
_TAG = re.compile(r"<[^>]+>")
_BLOCK = re.compile(
    r"</?(?:p|div|br|li|tr|table|h[1-6]|section|article|header|footer|blockquote|pre)\b[^>]*>",
    re.I,
)
_NUL = b"\x00"
_WORD = re.compile(r"[A-Za-zА-Яа-яЁё]+")
_MIXED = re.compile(r"(?:[A-Za-z]+[А-Яа-яЁё]|[А-Яа-яЁё]+[A-Za-z])[A-Za-zА-Яа-яЁё]*")


def _decode(data: bytes) -> str:
    """Текст в неизвестной кодировке. UTF-16 — только с меткой: без неё файл в Windows-1251
    чётной длины «успешно» читается как UTF-16 — в кашу из иероглифов."""
    if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return data.decode("utf-16")
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        pass
    text = data.decode("cp1251")  # никогда не падает: каждый байт — какой-нибудь знак
    words = _WORD.findall(text)
    # Западноевропейский файл (latin-1), прочитанный как Windows-1251, даёт слова вперемешку
    # из латиницы и кириллицы («cafй»); в настоящем русском тексте таких слов нет.
    if words and sum(bool(_MIXED.fullmatch(word)) for word in words) * 3 >= len(words):
        return data.decode("latin-1")
    return text


def _docx(data: bytes) -> str:
    root = ET.fromstring(zipfile.ZipFile(io.BytesIO(data)).read("word/document.xml"))
    lines = []
    for paragraph in root.iter(f"{_W}p"):
        line = "".join(piece.text or "" for piece in paragraph.iter(f"{_W}t"))
        if line.strip():
            lines.append(line)
    return "\n".join(lines)


def _xlsx(data: bytes) -> str:
    archive = zipfile.ZipFile(io.BytesIO(data))
    shared: list[str] = []
    if "xl/sharedStrings.xml" in archive.namelist():
        strings = ET.fromstring(archive.read("xl/sharedStrings.xml"))
        shared = [
            "".join(piece.text or "" for piece in item.iter(f"{_S}t"))
            for item in strings.iter(f"{_S}si")
        ]
    names = [
        sheet.get("name") or f"Лист {number}"
        for number, sheet in enumerate(ET.fromstring(archive.read("xl/workbook.xml")).iter(f"{_S}sheet"))
    ]
    sheets = sorted(
        (name for name in archive.namelist() if re.fullmatch(r"xl/worksheets/sheet\d+\.xml", name)),
        key=lambda name: int(re.search(r"sheet(\d+)", name).group(1)),
    )
    blocks = []
    for number, name in enumerate(sheets):
        rows = []
        for row in ET.fromstring(archive.read(name)).iter(f"{_S}row"):
            cells = []
            for cell in list(row.iter(f"{_S}c"))[:COLS_MAX]:
                value = cell.find(f"{_S}v")
                if cell.get("t") == "s" and value is not None and value.text is not None:
                    index = int(value.text)
                    text = shared[index] if index < len(shared) else ""
                elif cell.get("t") == "inlineStr":
                    text = "".join(piece.text or "" for piece in cell.iter(f"{_S}t"))
                else:
                    text = value.text if value is not None and value.text is not None else ""
                cells.append(text.replace("\n", " ").strip())
            while cells and not cells[-1]:
                cells.pop()
            if any(cells):
                rows.append(" | ".join(cells))
            if len(rows) >= ROWS_MAX:
                rows.append(f"… (показаны первые {ROWS_MAX} строк)")
                break
        title = names[number] if number < len(names) else name.rsplit("/", 1)[1]
        blocks.append(f"Лист «{title}»\n" + "\n".join(rows or ["(пустой)"]))
    return "\n\n".join(blocks)


def _pptx(data: bytes) -> str:
    archive = zipfile.ZipFile(io.BytesIO(data))
    slides = sorted(
        (name for name in archive.namelist() if re.fullmatch(r"ppt/slides/slide\d+\.xml", name)),
        key=lambda name: int(re.search(r"slide(\d+)", name).group(1)),
    )
    blocks = []
    for number, name in enumerate(slides, start=1):
        root = ET.fromstring(archive.read(name))
        lines = [piece.text or "" for piece in root.iter(f"{_A}t")]
        blocks.append(f"Слайд {number}\n" + "\n".join(line for line in lines if line.strip()))
    return "\n\n".join(blocks) or "(слайдов нет)"


def _odf(data: bytes) -> str:
    root = ET.fromstring(zipfile.ZipFile(io.BytesIO(data)).read("content.xml"))
    lines = []
    for paragraph in root.iter():
        if paragraph.tag.endswith("}p") or paragraph.tag.endswith("}h"):
            line = "".join(paragraph.itertext()).strip()
            if line:
                lines.append(line)
    return "\n".join(lines)


def _pdf(data: bytes) -> str:
    try:
        from pypdf import PdfReader
    except ImportError:
        return "PDF не прочитать: на сервере нет библиотеки pypdf (pip install pypdf)."
    try:
        reader = PdfReader(io.BytesIO(data))
    except Exception as exc:  # noqa: BLE001 — битый файл или не PDF на деле
        return f"PDF не читается: {exc.__class__.__name__}."
    pages = []
    for number, page in enumerate(reader.pages, start=1):
        text = (page.extract_text() or "").strip()
        if text:
            pages.append(f"Страница {number}\n{text}")
    return "\n\n".join(pages) or "В PDF нет текстового слоя — похоже, это скан."


def _html(text: str) -> str:
    text = re.sub(r"<(script|style|noscript)\b.*?</\1>", " ", text, flags=re.S | re.I)
    text = _BLOCK.sub("\n", text)  # абзацы, заголовки, строки таблиц — с новой строки
    text = _TAG.sub(" ", text)
    lines = [re.sub(r"[ \t]+", " ", line).strip() for line in html.unescape(text).splitlines()]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


def _table(text: str) -> str:
    sample = text[:4000]
    delimiter = max(",;\t|", key=sample.count)
    rows = []
    for row in csv.reader(io.StringIO(text), delimiter=delimiter):
        cells = [cell.strip().replace("\n", " ") for cell in row[:COLS_MAX]]
        if any(cells):
            rows.append(" | ".join(cells))
        if len(rows) >= ROWS_MAX:
            rows.append(f"… (показаны первые {ROWS_MAX} строк)")
            break
    return "\n".join(rows)


def _text_file(path: Path, data: bytes) -> str:
    text = _decode(data).replace("\r\n", "\n")
    suffix = path.suffix.lower()
    if suffix in {".html", ".htm"}:
        return _html(text)[:200_000]
    if suffix in {".csv", ".tsv"}:
        return _table(text)
    return text


def _listing(archive: zipfile.ZipFile) -> str:
    infos = archive.infolist()
    lines = [f"{info.filename} ({info.file_size} б)" for info in infos[:MEMBERS_MAX]]
    if len(infos) > MEMBERS_MAX:
        lines.append(f"… ещё {len(infos) - MEMBERS_MAX}")
    return "Архив. Чтобы прочитать файл из него, вызови ещё раз с member=<имя файла>:\n" + "\n".join(
        lines
    )


def unreadable_kind(name: str) -> str:
    """Почему модель этот файл не прочтёт: «изображение», «аудио или видео», «старый формат .doc»…
    Пусто — прочтёт (документы, таблицы, PDF, архивы, тексты)."""
    suffix = Path(name).suffix.lower()
    if suffix in IMAGE:
        return "изображение"
    if suffix in MEDIA:
        return "аудио или видео"
    if suffix in LEGACY:
        return f"старый формат {suffix}"
    return ""


def whole_text(path: Path, data: bytes) -> str:
    """Весь текст файла целиком — или объяснение, почему его не достать."""
    suffix = path.suffix.lower()
    if suffix in LEGACY:
        new = LEGACY[suffix]
        return (
            f"Старый формат {suffix}: текст так не достать. Если на компьютере есть LibreOffice, "
            f"переведи сам: soffice --headless --convert-to {new} \"{path.name}\" (в папке input/, "
            f"потом прочитай заново). Иначе попроси заказчика сохранить файл как .{new}."
        )
    if suffix in IMAGE:
        return "Изображение: текста в нём нет, модель его не видит. Можно только передать дальше."
    if suffix in MEDIA:
        return "Аудио или видео: расшифровки нет, модель его не слышит."
    if suffix == ".pdf":
        return _pdf(data)
    if suffix == ".docx":
        return _docx(data)
    if suffix in {".xlsx", ".xlsm"}:
        return _xlsx(data)
    if suffix == ".pptx":
        return _pptx(data)
    if suffix in {".odt", ".ods", ".odp", ".odg"}:
        return _odf(data)
    if suffix in ARCHIVE:
        return _listing(zipfile.ZipFile(io.BytesIO(data)))
    bom = data[:2] in (b"\xff\xfe", b"\xfe\xff")  # UTF-16 с меткой: нули в тексте — это не «двоичный»
    if suffix in TEXTLIKE or not data or bom or _NUL not in data[:2000]:
        return _text_file(path, data)
    return "Двоичный файл без известного формата: текст не извлечь."


def read_document(
    path: Path, data: bytes | None = None, *, member: str = "", offset: int = 0, limit: int = LIMIT
) -> str:
    """Текст файла кусками по limit знаков, начиная с offset. member — файл внутри архива.

    Битый архив — тоже результат: сообщение об этом, а не исключение.
    """
    data = path.read_bytes() if data is None else data
    if member:
        try:
            archive = zipfile.ZipFile(io.BytesIO(data))
            names = archive.namelist()
        except zipfile.BadZipFile:
            return "Архив не читается: файл повреждён или это не архив."
        if member not in names:
            return f"В архиве нет «{member}». Список файлов — вызовом без member."
        path, data = Path(member), archive.read(member)
    try:
        text = whole_text(path, data)
    except Exception as exc:  # noqa: BLE001 — битый офисный файл читается как сообщение, не как сбой
        return f"Файл не читается: повреждён или это не {path.suffix} на деле ({exc.__class__.__name__})."
    total = len(text)
    piece = text[offset : offset + limit]
    if offset + limit < total:
        piece += f"\n\n… всего {total} знаков; продолжение — offset={offset + limit}"
    return piece
