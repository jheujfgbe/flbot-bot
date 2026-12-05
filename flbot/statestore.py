"""Состояние бота в репозитории — зашифрованный архив на отдельной ветке.

Репозиторий публичный: в нём только код. База, файлы сессий и папки работ лежат одним
зашифрованным файлом state.bin на ветке state. Ключ — из токена бота (vault.seal), он
есть только у сервера. Каждый раз файл кладётся новым корневым коммитом и ветка
перезаписывается целиком: история не растёт, старые версии состояния в репозитории
не остаются.

python -m flbot.statestore restore   — скачать и расшифровать (сервер, перед запуском бота)
python -m flbot.statestore save      — зашифровать и отправить (сервер, после остановки)

Модуль держится только на стандартной библиотеке: восстановление работает ещё до
установки зависимостей и не даёт боту стартовать, если состояние не прочиталось, —
иначе пустая база в конце запуска затёрла бы настоящую.
"""

from __future__ import annotations

import io
import os
import subprocess
import sys
import tarfile
import time
from datetime import UTC, datetime
from pathlib import Path

from flbot.platforms import vault

ROOT = Path(__file__).resolve().parents[1]
# У каждой копии бота своя ветка состояния (STATE_BRANCH в задаче сервера), иначе копии
# затирают состояние друг друга. Читается прямо из окружения: восстановление идёт ещё до
# установки зависимостей, и модуль держится только на стандартной библиотеке.
BRANCH = os.environ.get("STATE_BRANCH", "").strip() or "state"
FILE = "state.bin"
FOLDERS = ("data", "workspace/jobs")  # вторая отпадает, если архив вышел слишком большим
ALLOWED_TOP = {"data", "workspace"}
SKIP_PARTS = {"__pycache__", ".venv", "node_modules", ".git", "_archives", ".pytest_cache"}
SKIP_SUFFIXES = ("-shm", ".tmp", ".pyc")  # индекс WAL база построит заново; остальное — мусор
MAX_BYTES = 60 * 1024 * 1024  # с запасом до лимита GitHub на файл в 100 МБ
RETRIES = 3


class StateError(Exception):
    """Состояние не сохранилось или не прочиталось; текст — для журнала задачи."""


def _skip(path: Path, root: Path) -> bool:
    parts = path.relative_to(root).parts
    return any(part in SKIP_PARTS for part in parts) or path.name.endswith(SKIP_SUFFIXES)


def pack(root: Path, folders: tuple[str, ...] = FOLDERS) -> bytes:
    """tar.gz выбранных папок без мусора."""
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        for folder in folders:
            base = root / folder
            if not base.is_dir():
                continue
            for path in sorted(base.rglob("*")):
                if path.is_file() and not path.is_symlink() and not _skip(path, root):
                    archive.add(path, arcname=path.relative_to(root).as_posix(), recursive=False)
    return buffer.getvalue()


def unpack(blob: bytes, root: Path) -> int:
    """Распаковывает архив в папку; возвращает число файлов. Всё, что выходит за пределы
    data/ и workspace/ или не является обычным файлом, пропускается."""
    written = 0
    with tarfile.open(fileobj=io.BytesIO(blob), mode="r:gz") as archive:
        for member in archive.getmembers():
            path = Path(member.name)
            suspicious = (
                not member.isfile()
                or path.is_absolute()
                or "\\" in member.name
                or ":" in member.name
                or ".." in path.parts
                or not path.parts
                or path.parts[0] not in ALLOWED_TOP
            )
            if suspicious:
                continue
            source = archive.extractfile(member)
            if source is None:
                continue
            target = root / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(source.read())
            written += 1
    return written


def _git(root: Path, *args: str, data: bytes | None = None) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(
            ["git", *args], cwd=root, input=data, capture_output=True, timeout=180, check=False
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise StateError(f"git не запустился: {exc.__class__.__name__}") from exc


def restore(root: Path, token: str) -> int:
    """Скачивает ветку state и расшифровывает архив. 0 — готово (в т.ч. «состояния ещё нет»)."""
    listed = _git(root, "ls-remote", "--exit-code", "--heads", "origin", BRANCH)
    if listed.returncode == 2:
        print("Ветки state ещё нет — начинаю с пустого состояния.")
        return 0
    if listed.returncode != 0:
        raise StateError("репозиторий не отвечает, состояние не проверено")
    fetched = _git(root, "fetch", "--quiet", "--depth=1", "origin", BRANCH)
    shown = _git(root, "show", f"FETCH_HEAD:{FILE}") if fetched.returncode == 0 else None
    if shown is None or shown.returncode != 0:
        raise StateError("файл состояния не скачался")
    blob = vault.unseal(shown.stdout, token)
    if blob is None:
        raise StateError("файл состояния не расшифровывается: изменён токен бота или файл повреждён")
    count = unpack(blob, root)
    print(f"Состояние восстановлено: файлов — {count}.")
    return 0


def store(root: Path, token: str) -> int:
    """Шифрует архив и перезаписывает им ветку state. 0 — сохранено."""
    blob = pack(root)
    if len(blob) > MAX_BYTES:
        print(f"Архив {len(blob) // (1024 * 1024)} МБ — папки работ не влезают, сохраняю только базу.")
        blob = pack(root, FOLDERS[:1])
    if len(blob) > MAX_BYTES:
        raise StateError("архив больше 60 МБ — состояние не сохранить")
    sealed = vault.seal(blob, token)
    blob_sha = _git(root, "hash-object", "-w", "--stdin", data=sealed)
    tree_sha = (
        _git(root, "mktree", data=f"100644 blob {blob_sha.stdout.decode().strip()}\t{FILE}\n".encode())
        if blob_sha.returncode == 0
        else None
    )
    stamp = datetime.now(UTC).strftime("%Y-%m-%dT%H:%MZ")
    commit = (
        _git(
            root,
            "-c",
            "user.name=flbot",
            "-c",
            "user.email=flbot@users.noreply.github.com",
            "commit-tree",
            tree_sha.stdout.decode().strip(),
            "-m",
            f"state {stamp}",
        )
        if tree_sha is not None and tree_sha.returncode == 0
        else None
    )
    if commit is None or commit.returncode != 0:
        raise StateError("не получилось собрать коммит состояния")
    target = f"{commit.stdout.decode().strip()}:refs/heads/{BRANCH}"
    for attempt in range(1, RETRIES + 1):
        if _git(root, "push", "--quiet", "--force", "origin", target).returncode == 0:
            print(f"Состояние сохранено: {len(blob) // 1024} КБ, ветка {BRANCH}.")
            return 0
        if attempt < RETRIES:
            print(f"Отправка не прошла, попытка {attempt} из {RETRIES}…")
            time.sleep(10)
    raise StateError("ветка state не отправилась — состояние этого запуска не сохранено")


def main(argv: list[str]) -> int:
    command = argv[1] if len(argv) > 1 else ""
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "")
    if command not in {"restore", "save"}:
        print("Использование: python -m flbot.statestore restore | save")
        return 2
    if not token:
        print("❌ Нет TELEGRAM_BOT_TOKEN — ключ состояния неизвестен.")
        return 1
    try:
        return restore(ROOT, token) if command == "restore" else store(ROOT, token)
    except StateError as exc:
        print(f"❌ {exc}")
        return 1
    except (OSError, tarfile.TarError, ValueError) as exc:
        done = "восстановлено" if command == "restore" else "сохранено"
        print(f"❌ Состояние не {done}: {exc.__class__.__name__}")
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
