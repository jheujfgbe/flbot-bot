"""Ручная правка ТЗ и файлы к заказу: что человек прислал в диалоге взамен исходного задания.

У каждого человека своя правка на каждый заказ: один поправил описание под себя — у других
заказ остался каким его дала биржа. Файлы лежат в data/tz (уходит в сохранение состояния),
запись о них — в kv «tz:<chat_id>».
"""

from __future__ import annotations

import os
import re
import shutil
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

from flbot.db import Database

KV = "tz"
FILE_MAX_BYTES = 20 * 1024 * 1024  # больше Telegram ботам не отдаёт
ORDER_MAX_BYTES = 15 * 1024 * 1024  # на один заказ: в работу уходит копия, состояние бота — до 60 МБ
ORDER_MAX_FILES = 30
ROOT_MAX_BYTES = 25 * 1024 * 1024  # все файлы всех людей: состояние должно влезть в 60 МБ
INBOX_MAX_BYTES = 15 * 1024 * 1024  # файлы, присланные без заказа
INBOX_MAX_FILES = 10
TEXT_MAX = 6000  # столько знаков ТЗ исполнитель читает целиком
EDIT_TTL_SEC = 30 * 60  # режим правки гаснет, если человек пропал на полчаса
INBOX = "_inbox"  # файлы, которые пришли без заказа и ждут, когда выберут
_FORBIDDEN = re.compile(r'[\\/:*?"<>|\x00-\x1f\x7f]')


class TzFull(Exception):
    """К заказу больше не приложить: лимит файлов или места."""


@dataclass
class TzEdit:
    text: str = ""  # чем заменяем описание заказа; пусто — исходное
    files: list[str] = field(default_factory=list)  # имена файлов в папке заказа
    stale: bool = False  # текст менялся после того, как был написан черновик отклика
    updated: float = 0.0

    @property
    def empty(self) -> bool:
        return not self.text and not self.files


def safe_name(name: str, fallback: str = "файл") -> str:
    """Имя, которым можно назвать файл на диске: без пути и служебных знаков."""
    cleaned = _FORBIDDEN.sub("_", (name or "").split("/")[-1].split("\\")[-1]).strip(" .")
    cleaned = re.sub(r"\s+", " ", cleaned)
    return cleaned[:80] or fallback


def plural_files(count: int) -> str:
    """«1 файл», «2 файла», «5 файлов»."""
    if count % 10 in {2, 3, 4} and count % 100 not in {12, 13, 14}:
        word = "файла"
    elif count % 10 == 1 and count % 100 != 11:
        word = "файл"
    else:
        word = "файлов"
    return f"{count} {word}"


def unique_name(folder: Path, name: str) -> str:
    """«отчёт.xlsx», а если такой уже есть — «отчёт (2).xlsx»."""
    if not (folder / name).exists():
        return name
    stem, dot, suffix = name.rpartition(".")
    stem = stem if dot else name
    suffix = f".{suffix}" if dot and stem else ""
    number = 2
    while (folder / f"{stem} ({number}){suffix}").exists():
        number += 1
    return f"{stem} ({number}){suffix}"


def _size_of(folder: Path, names: list[str]) -> int:
    return sum((folder / name).stat().st_size for name in names if (folder / name).is_file())


class TzStore:
    def __init__(self, db: Database, root: Path) -> None:
        self.db = db
        self.root = root

    def folder(self, chat_id: int, platform: str, external_id: str) -> Path:
        return self.root / str(chat_id) / f"{platform}-{external_id}"

    @staticmethod
    def _key(platform: str, external_id: str) -> str:
        return f"{platform}:{external_id}"

    @staticmethod
    def _edit(saved: dict) -> TzEdit:
        return TzEdit(
            text=str(saved.get("text") or ""),
            files=[str(name) for name in saved.get("files") or []],
            stale=bool(saved.get("stale")),
            updated=float(saved.get("updated") or 0),
        )

    async def all(self, chat_id: int) -> dict[str, TzEdit]:
        """Все правки человека: ключ заказа (platform:id) → правка."""
        return {
            key: self._edit(saved) for key, saved in (await self.db.kv_get(f"{KV}:{chat_id}", {})).items()
        }

    async def get(self, chat_id: int, platform: str, external_id: str) -> TzEdit:
        saved = (await self.db.kv_get(f"{KV}:{chat_id}", {})).get(self._key(platform, external_id))
        if not saved:
            return TzEdit()
        edit = self._edit(saved)
        folder = self.folder(chat_id, platform, external_id)
        edit.files = [name for name in edit.files if (folder / name).is_file()]
        return edit

    async def save(self, chat_id: int, platform: str, external_id: str, edit: TzEdit) -> None:
        data = await self.db.kv_get(f"{KV}:{chat_id}", {})
        if edit.empty:
            data.pop(self._key(platform, external_id), None)
        else:
            data[self._key(platform, external_id)] = asdict(edit)
        await self.db.kv_set(f"{KV}:{chat_id}", data)

    async def set_text(self, chat_id: int, platform: str, external_id: str, text: str) -> TzEdit:
        """Новый текст ТЗ вместо прежнего. Черновик отклика, писавшийся по старому ТЗ, устарел."""
        edit = await self.get(chat_id, platform, external_id)
        text = text.strip()[:TEXT_MAX]
        if edit.text != text:
            edit.stale = bool(text)
        edit.text = text
        edit.updated = time.time()
        await self.save(chat_id, platform, external_id, edit)
        return edit

    async def clear_stale(self, chat_id: int, platform: str, external_id: str) -> None:
        """По этому ТЗ написан свежий черновик — пометка «устарел» больше не нужна."""
        edit = await self.get(chat_id, platform, external_id)
        if edit.stale:
            edit.stale = False
            await self.save(chat_id, platform, external_id, edit)

    async def reset(self, chat_id: int, platform: str, external_id: str) -> None:
        """Вернуть исходное задание: убрать и текст, и файлы."""
        data = await self.db.kv_get(f"{KV}:{chat_id}", {})
        data.pop(self._key(platform, external_id), None)
        await self.db.kv_set(f"{KV}:{chat_id}", data)
        shutil.rmtree(self.folder(chat_id, platform, external_id), ignore_errors=True)

    def used_bytes(self) -> int:
        """Сколько места занимают все файлы всех людей — состояние бота должно влезть в архив."""
        if not self.root.is_dir():
            return 0
        return sum(path.stat().st_size for path in self.root.rglob("*") if path.is_file())

    async def add_file(
        self, chat_id: int, platform: str, external_id: str, name: str, data: bytes
    ) -> str:
        """Сохранить файл в папку заказа и записать его в правке; вернётся имя на диске."""
        if len(data) > FILE_MAX_BYTES:
            raise TzFull("файл больше 20 МБ — Telegram не отдаёт ботам такие файлы")
        edit = await self.get(chat_id, platform, external_id)
        if len(edit.files) >= ORDER_MAX_FILES:
            raise TzFull(
                f"к заказу уже приложено {plural_files(ORDER_MAX_FILES)} — больше не нужно"
            )
        folder = self.folder(chat_id, platform, external_id)
        if _size_of(folder, edit.files) + len(data) > ORDER_MAX_BYTES:
            raise TzFull("файлы к заказу занимают больше 15 МБ — пришли только нужное")
        if self.used_bytes() + len(data) > ROOT_MAX_BYTES:
            raise TzFull(
                "в хранилище бота нет места для новых файлов (лимит 25 МБ на всех) — "
                "пришли архивом или файлом поменьше"
            )
        folder.mkdir(parents=True, exist_ok=True)
        saved = unique_name(folder, safe_name(name))
        (folder / saved).write_bytes(data)
        edit.files.append(saved)
        edit.updated = time.time()
        await self.save(chat_id, platform, external_id, edit)
        return saved

    def file_paths(self, chat_id: int, platform: str, external_id: str, edit: TzEdit) -> list[Path]:
        folder = self.folder(chat_id, platform, external_id)
        return [folder / name for name in edit.files]

    def copy_into(
        self, chat_id: int, platform: str, external_id: str, edit: TzEdit, target: Path
    ) -> list[str]:
        """Файлы заказа — в папку input/ работы исполнителя. Возвращаются имена."""
        if not edit.files:
            return []
        target.mkdir(parents=True, exist_ok=True)
        copied = []
        for source in self.file_paths(chat_id, platform, external_id, edit):
            destination = target / source.name
            if not destination.exists() or destination.stat().st_size != source.stat().st_size:
                shutil.copy2(source, destination)
            copied.append(destination.name)
        return copied

    def hold(self, chat_id: int, name: str, data: bytes) -> Path:
        """Файл, который пришёл без заказа: подождёт во входящих, пока выберут заказ."""
        if len(data) > FILE_MAX_BYTES:
            raise TzFull("файл больше 20 МБ — Telegram не отдаёт ботам такие файлы")
        waiting = self.held(chat_id)
        if len(waiting) >= INBOX_MAX_FILES or self._size(waiting) + len(data) > INBOX_MAX_BYTES:
            raise TzFull(
                f"в ожидании уже {plural_files(len(waiting))} — сначала выбери, к какому заказу их"
            )
        if self.used_bytes() + len(data) > ROOT_MAX_BYTES:
            raise TzFull("в хранилище бота нет места для новых файлов (лимит 25 МБ на всех)")
        folder = self.root / str(chat_id) / INBOX
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / unique_name(folder, safe_name(name))
        path.write_bytes(data)
        # held() держит файлы «как прислали» по времени изменения — а два файла за один такт
        # часов (в Windows это десятки миллисекунд) получают одно и то же время, и порядок
        # разваливается. Поэтому время нового файла — на микросекунду позже последнего из ждущих,
        # но не раньше настоящего.
        latest = self._fresh(waiting[-1][0]) if waiting else 0.0
        stamp = max(time.time(), latest + 1e-6)
        os.utime(path, (stamp, stamp))
        return path

    def held(self, chat_id: int) -> list[tuple[Path, str]]:
        """Файлы, присланные без заказа, — в том порядке, как их прислали."""
        folder = self.root / str(chat_id) / INBOX
        if not folder.is_dir():
            return []
        paths = sorted((path for path in folder.iterdir() if path.is_file()), key=self._fresh)
        return [(path, path.name) for path in paths]

    @staticmethod
    def _fresh(path: Path) -> float:
        return path.stat().st_mtime

    @staticmethod
    def _size(held: list[tuple[Path, str]]) -> int:
        return sum(path.stat().st_size for path, _ in held)

    def drop_held(self, path: Path) -> None:
        path.unlink(missing_ok=True)
