"""Самообновление сервера: заметил в репозитории новую версию — бот завершает работу.

Задача GitHub Actions после бота сохраняет состояние и запускает себя занову; новый запуск
забирает из репозитория уже новый код. Так «ЗАГРУЗКА НА СЕРВЕР» доезжает до сервера сам,
без кнопок на сайте GitHub. Работает только на сервере: там есть GH_TOKEN.
"""

from __future__ import annotations

import base64
import math
import os
import subprocess

MAX_UPTIME_SEC = 335 * 60  # задача живёт до 340 минут: уйти раньше и закрыть базу аккуратно


def enabled() -> bool:
    return bool(os.environ.get("GH_TOKEN")) and bool(os.environ.get("GITHUB_REPOSITORY"))


def max_uptime_sec() -> float:
    return MAX_UPTIME_SEC if os.environ.get("GITHUB_ACTIONS") else math.inf


def _git(*args: str, auth: str = "") -> str | None:
    command = ["git"]
    if auth:
        command += ["-c", f"http.extraheader=AUTHORIZATION: basic {auth}"]  # токен не попадает в конфиг
    try:
        done = subprocess.run(
            [*command, *args], capture_output=True, text=True, timeout=90, check=False
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return done.stdout.strip() if done.returncode == 0 else None


def remote_sha() -> str | None:
    """Что сейчас в ветке на GitHub. None — запрос не удался (сетевая ошибка не должна ронять бота)."""
    if not enabled():
        return None
    branch = os.environ.get("GITHUB_REF_NAME", "main")
    # Сначала так, как настроен сам репозиторий (checkout на сервере уже хранит доступ);
    # не вышло — с явным токеном задачи.
    if _git("fetch", "--quiet", "origin", branch) is None:
        token = os.environ["GH_TOKEN"]
        auth = base64.b64encode(f"x-access-token:{token}".encode()).decode()
        if _git("fetch", "--quiet", "origin", branch, auth=auth) is None:
            return None
    return _git("rev-parse", "FETCH_HEAD")


def pending() -> bool:
    """В репозитории коммит, которого нет в работающей версии."""
    remote = remote_sha()
    return bool(remote) and remote != _git("rev-parse", "HEAD")
