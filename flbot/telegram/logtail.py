"""Журнал бота: файл на диске и последние строки в памяти — для кнопки «📋 Логи»."""

from __future__ import annotations

import logging
from collections import deque
from pathlib import Path

LOG_FORMAT = "%(asctime)s %(levelname)s %(name)s: %(message)s"
TAIL_LINES = 800  # сколько последних строк держать в памяти


class TailHandler(logging.Handler):
    """Держит последние записи журнала в памяти; бот отдаёт их в Telegram."""

    def __init__(self, maxlen: int = TAIL_LINES) -> None:
        super().__init__()
        self.buffer: deque[str] = deque(maxlen=maxlen)
        self.setFormatter(logging.Formatter(LOG_FORMAT))

    def emit(self, record: logging.LogRecord) -> None:
        try:
            self.buffer.append(self.format(record))
        except Exception:  # noqa: BLE001 — журнал не должен ронять приложение
            pass


def setup_logging(log_file: Path | None = None) -> TailHandler:
    """Настраивает журнал: консоль, файл (если задан) и буфер для бота.

    Возвращает буфер — его кладут в бота, чтобы кнопка «📋 Логи» читала живые строки.
    Повторный вызов не дублирует обработчики.
    """
    root = logging.getLogger()
    tail = TailHandler()
    handlers: list[logging.Handler] = [logging.StreamHandler(), tail]
    if log_file is not None:
        log_file.parent.mkdir(parents=True, exist_ok=True)
        handlers.append(logging.FileHandler(log_file, encoding="utf-8"))
    formatter = logging.Formatter(LOG_FORMAT)
    for handler in handlers:
        handler.setFormatter(formatter)
    for old in list(root.handlers):
        root.removeHandler(old)
    for handler in handlers:
        root.addHandler(handler)
    root.setLevel(logging.INFO)
    # SDK модели печатает каждый запрос на INFO — в журнале бота это шум.
    for name in list(logging.root.manager.loggerDict):
        if name.startswith("httpx"):
            logging.getLogger(name).setLevel(logging.WARNING)
    return tail
