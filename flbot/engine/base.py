"""Двигатели — источник «мозга» с одним и тем же интерфейсом."""

from __future__ import annotations

from abc import ABC, abstractmethod


class EngineError(Exception):
    """Двигатель не смог ответить."""


class Engine(ABC):
    """Минимальный контракт: вопрос-ответ текстом. Метод chat с инструментами — по желанию."""

    id: str

    @abstractmethod
    async def complete(self, system: str, user: str, *, timeout_sec: int = 90) -> str:
        """Возвращает ответ модели текстом. Ошибки — EngineError."""
