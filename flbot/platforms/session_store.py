"""Переносимая сессия биржи: cookies и localStorage в зашифрованном файле.

Профиль браузера для переноса не годится: его cookies зашифрованы ключом Windows и на
другом компьютере или на сервере не открываются. Поэтому сразу после входа браузер сам
отдаёт сессию (storage_state), её шифруют открытым ключом бота и кладут в
data/sessions/<биржа>-<id>.flbot. Файл перекидывают куда угодно — например, отправляют
боту в Telegram, — а открыть его может только бот: закрытый ключ есть лишь у него.

Шифрование асимметричное, поэтому инструмент входа на компьютере пользователя не
нуждается ни в токене бота, ни в других секретах.
"""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime
from pathlib import Path

from flbot.config import ROOT
from flbot.platforms.vault import seal_for, session_keys, unseal_with

SESSION_DIR = ROOT / "data" / "sessions"
SUFFIX = ".flbot"
MAX_BYTES = 512 * 1024  # сессия с куками весит десятки килобайт
VERSION = 2
# Открытая точка бота (X25519). Выведена из токена: после смены токена обнови её —
# python -m flbot.platforms.session_store напечатает новую для токена из .env.
PUBLIC_KEY = bytes.fromhex("69299470312d027b0a6a8bb468a773f5471d2da2de3c0654f9e55bd0b9e23166")


def state_path(platform: str, chat_id: int) -> Path:
    return SESSION_DIR / f"{platform}-{chat_id}{SUFFIX}"


def build(platform: str, chat_id: int, state: dict, user_agent: str) -> dict:
    return {
        "v": VERSION,
        "platform": platform,
        "chat_id": chat_id,
        "saved_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "user_agent": user_agent,
        "state": state,
    }


def encode(session: dict) -> bytes:
    """Шифрует для бота: открытого ключа из кода достаточно, токен не нужен."""
    return seal_for(json.dumps(session, ensure_ascii=False).encode("utf-8"), PUBLIC_KEY)


def parse(blob: bytes, token: str) -> dict | None:
    """Расшифровывает закрытым ключом бота и проверяет. None — повреждён, чужой или неполный."""
    if not blob or len(blob) > MAX_BYTES or not token:
        return None
    raw = unseal_with(blob, session_keys(token)[0])
    if raw is None:
        return None
    try:
        session = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None
    return session if _valid(session) else None


def _valid(session: object) -> bool:
    if not isinstance(session, dict) or session.get("v") != VERSION:
        return False
    chat_id = session.get("chat_id")
    if not isinstance(session.get("platform"), str) or type(chat_id) is not int or chat_id <= 0:
        return False
    state = session.get("state")
    if not isinstance(state, dict):
        return False
    cookies, origins = state.get("cookies"), state.get("origins")
    if not isinstance(cookies, list) or not isinstance(origins, list):
        return False
    return all(
        isinstance(cookie, dict)
        and isinstance(cookie.get("name"), str)
        and isinstance(cookie.get("value"), str)
        and isinstance(cookie.get("domain"), str)
        for cookie in cookies
    )


def _write(path: Path, blob: bytes) -> Path:
    """Запись через временный файл: читатель никогда не видит недописанный файл."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + ".tmp")
    temp.write_bytes(blob)
    os.replace(temp, path)
    return path


def save(platform: str, chat_id: int, state: dict, user_agent: str) -> Path:
    """Складывает сессию, полученную от браузера; возвращает путь к файлу."""
    return _write(state_path(platform, chat_id), encode(build(platform, chat_id, state, user_agent)))


def write_raw(blob: bytes, platform: str, chat_id: int) -> Path:
    """Кладёт уже зашифрованный файл как есть (его прислал пользователь)."""
    return _write(state_path(platform, chat_id), blob)


def read(platform: str, chat_id: int | None, token: str) -> dict | None:
    """Сессия пользователя — расшифровывает только бот (закрытый ключ из его токена)."""
    if chat_id is None or not token:
        return None
    try:
        blob = state_path(platform, chat_id).read_bytes()
    except OSError:
        return None
    return parse(blob, token)


def latest(platform: str, token: str) -> dict | None:
    """Свежая сессия любой из пользователей биржи: для чтения общедоступных вошедшим страниц."""
    if not token:
        return None
    try:
        files = sorted(
            SESSION_DIR.glob(f"{platform}-*{SUFFIX}"), key=lambda path: path.stat().st_mtime, reverse=True
        )
    except OSError:
        return None
    for path in files:
        session = parse(path.read_bytes(), token)
        if session is not None and session["platform"] == platform:
            return session
    return None


def remove(platform: str, chat_id: int) -> None:
    try:
        state_path(platform, chat_id).unlink()
    except OSError:
        pass


if __name__ == "__main__":
    from flbot.config import Env

    print(session_keys(Env().telegram_bot_token)[1].hex())
