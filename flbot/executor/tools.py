"""Инструменты агента: файлы и shell строго внутри папки заказа."""

from __future__ import annotations

import os
import platform
import re
import subprocess
import sys
from datetime import datetime
from pathlib import Path

from flbot.executor.documents import read_document

MAX_FILE = 200_000  # знаков в ответе инструмента
SHELL_TIMEOUT = 120  # секунд на одну команду
DOCUMENT_MAX_BYTES = 50 * 1024 * 1024  # больше этого файл заказчика не читается

# Команды, способные повредить систему: агент работает с правами владельца компьютера.
DANGEROUS = re.compile(
    r"\b(format|shutdown|diskpart|vssadmin|bcdedit|mkfs)\s"
    r"|\breg\s+(add|delete|import|restore)"
    r"|\b(rd|rmdir|del|erase)\s+[^;\n|&]*\s/[sq]"
    r"|\brm\s+(-\w*r\w*f|-\w*f\w*r)\b"
    r"|remove-item\b[^;\n|&]*-recurse[^;\n|&]*-force"
    r"|chmod\s+-r\s+777\s+/"
    r"|invoke-expression|\biex\b|\.\s+\b(iex|invoke-expression)\b"
    r"|curl[^|;&\n]*\|\s*(sh|bash|zsh|powershell|pwsh|iex)\b"
    r"|wget[^|;&\n]*\|\s*(sh|bash|zsh)\b"
    r"|start-process\b[^;\n]*-verb\s+runas"
    r"|set-?itemproperty\b[^;\n]*(runonce|startup)"
    r"|schtasks\s+/create"
    r"|\bcrontab\s+-r",
    re.I,
)


class ToolError(Exception):
    """Инструмент не смог выполнить действие."""


class Tools:
    """Рабочее место агента: все пути относительны папке заказа, каждое действие пишется в журнал."""

    def __init__(self, workdir: Path) -> None:
        self.workdir = workdir.resolve()
        self.workdir.mkdir(parents=True, exist_ok=True)
        self.log_path = self.workdir / "actions.log"
        self._shell: tuple[str, ...] | None = None

    def _log(self, action: str) -> None:
        stamp = datetime.now().strftime("%H:%M:%S")
        with self.log_path.open("a", encoding="utf-8") as handle:
            handle.write(f"[{stamp}] {action}\n")

    def _safe(self, rel_path: str) -> Path:
        """Путь внутри папки заказа. Абсолютный путь и выход через «..» не пропускаются."""
        raw = str(rel_path or "").strip()
        if not raw or raw in (".", ".."):
            raise ToolError("нужен путь к файлу внутри папки заказа")
        candidate = Path(raw)
        if candidate.is_absolute():
            raise ToolError(f"путь {raw} вне папки заказа: нужен относительный путь")
        path = (self.workdir / candidate).resolve()
        if path == self.workdir or not path.is_relative_to(self.workdir):
            raise ToolError(f"путь {raw} выходит за папку заказа")
        return path

    def write_file(self, path: str, content: str) -> str:
        target = self._safe(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        text = str(content)
        target.write_text(text, encoding="utf-8")
        self._log(f"write_file {path} ({len(text)} знаков)")
        return f"записано {len(text)} знаков в {path}"

    def read_file(self, path: str) -> str:
        target = self._safe(path)
        if target.is_dir():
            return f"{path} — это папка. Вот что внутри:\n{self.list_files(prefix=path)}"
        text = target.read_text(encoding="utf-8", errors="replace")
        return text[:MAX_FILE] if text else "(файл пуст)"

    def read_document(self, path: str, member: str = "", offset: int = 0) -> str:
        """Файл заказчика текстом: Word, Excel, PowerPoint, PDF, архивы — по кускам.

        read_file для них покажет кашу из служебных знаков, а здесь — текст документа.
        """
        target = self._safe(path)
        if target.is_dir():
            return f"{path} — это папка. Вот что внутри:\n{self.list_files(prefix=path)}"
        if not target.is_file():
            raise ToolError(f"файла {path} нет в папке заказа")
        if target.stat().st_size > DOCUMENT_MAX_BYTES:
            raise ToolError("файл больше 50 МБ — прочитать целиком не получится")
        self._log(f"read_document {path}" + (f" ({member})" if member else ""))
        return read_document(target, None, member=str(member or ""), offset=max(0, int(offset)))

    def list_files(self, prefix: str = "") -> str:
        base = self._safe(prefix) if prefix else self.workdir
        rows = []
        for item in sorted(base.rglob("*")):
            if any(part in {".git", "__pycache__", ".venv", "node_modules"} for part in item.parts):
                continue
            rel = item.relative_to(self.workdir).as_posix()  # всегда через «/»: как в путях инструмента
            rows.append(f"{rel}/" if item.is_dir() else f"{rel} ({item.stat().st_size} Б)")
            if len(rows) >= 200:
                rows.append("…")
                break
        return "\n".join(rows) or "(папка пуста)"

    def run_shell(self, command: str) -> str:
        """Shell в папке заказа. Опасные команды отклоняются без запуска."""
        command = str(command or "").strip()
        if not command:
            return "ОТКАЗ: пустая команда"
        self._log(f"run_shell: {command}")
        if DANGEROUS.search(command):
            return "ОТКАЗ: команда запрещена правилами безопасности"
        if self._shell is None:
            self._shell = (
                ("powershell", "-NoProfile", "-NonInteractive", "-Command")
                if platform.system() == "Windows"
                else ("bash", "-c")
            )
        env = dict(os.environ, PYTHONUTF8="1", PYTHONIOENCODING="utf-8")
        # Python из окружения проекта: у него есть нужные библиотеки.
        venv_bin = str(Path(sys.executable).parent)
        env["PATH"] = venv_bin + os.pathsep + env.get("PATH", "")
        if platform.system() == "Windows":
            # PowerShell печатает в кодировке консоли; просим UTF-8, чтобы кириллица не ломалась.
            command = "[Console]::OutputEncoding=[System.Text.Encoding]::UTF8; " + command
        try:
            proc = subprocess.run(
                [*self._shell, command],
                cwd=self.workdir,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=SHELL_TIMEOUT,
                env=env,
            )
        except subprocess.TimeoutExpired:
            return f"ОТКАЗ: команда не завершилась за {SHELL_TIMEOUT} с"
        output = proc.stdout or ""
        if proc.stderr:
            output += f"\nSTDERR:\n{proc.stderr}"
        return f"exit={proc.returncode}\n{output[:MAX_FILE] or '(нет вывода)'}"

    def dispatch(self, name: str, args: dict) -> str:
        """Вызов инструмента по имени из tool_call; ошибки превращаются в текст для модели."""
        try:
            if name not in ("write_file", "read_file", "read_document", "list_files", "run_shell"):
                return f"ОТКАЗ: неизвестный инструмент {name}"
            result = getattr(self, name)(**args)
        except ToolError as exc:
            return f"ОТКАЗ: {exc}"
        except TypeError as exc:
            return f"ОТКАЗ: неверные аргументы ({exc})"
        except Exception as exc:  # noqa: BLE001 — наверх нужен текст, а не исключение
            return f"ОТКАЗ: {exc.__class__.__name__}: {exc}"
        return str(result)


TOOLS_SPEC = [
    {
        "type": "function",
        "function": {
            "name": "write_file",
            "description": "Создать или перезаписать файл в папке заказа (путь относительный).",
            "parameters": {
                "type": "object",
                "properties": {"path": {"type": "string"}, "content": {"type": "string"}},
                "required": ["path", "content"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "read_file",
            "description": "Прочитать файл из папки заказа.",
            "parameters": {
                "type": "object",
                "properties": {"path": {"type": "string"}},
                "required": ["path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "read_document",
            "description": (
                "Прочитать файл заказчика текстом: Word, Excel, PowerPoint, PDF, архив (для архива "
                "укажи member — имя файла внутри), CSV, HTML. Отдаёт по 12000 знаков; для "
                "продолжения вызови снова с offset из подсказки в конце."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string"},
                    "member": {"type": "string"},
                    "offset": {"type": "integer"},
                },
                "required": ["path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_files",
            "description": "Список файлов в папке заказа.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "run_shell",
            "description": (
                "Выполнить команду shell в папке заказа: python, pip install, pytest и т.п. "
                "Серверы и долгие процессы не запускать."
            ),
            "parameters": {
                "type": "object",
                "properties": {"command": {"type": "string"}},
                "required": ["command"],
            },
        },
    },
]
