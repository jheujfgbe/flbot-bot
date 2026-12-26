"""Конфигурация: секреты из .env, поведение из config/settings.yaml."""

from __future__ import annotations

from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel
from pydantic_settings import BaseSettings, SettingsConfigDict

from flbot.core.filters import FilterRules

ROOT = Path(__file__).resolve().parent.parent


class Env(BaseSettings):
    """То, что не должно попадать в репозиторий."""

    model_config = SettingsConfigDict(env_file=ROOT / ".env", env_file_encoding="utf-8", extra="ignore")

    telegram_bot_token: str = ""
    llm_base_url: str = "https://api.z.ai/api/paas/v4"
    llm_api_key: str = ""
    llm_model: str = "glm-4.7-flash"
    # Несколько моделей через запятую: пока одна упирается в лимит, работает следующая.
    llm_models: str = "glm-4.7-flash,glm-4.5-flash"
    # Рассуждение модели перед ответом: медленнее и дороже по токенам, здесь не нужно.
    llm_thinking: bool = False
    # Вторая копия бота на этом же коде — платная, для пользователей (задача users.yml на сервере).
    state_branch: str = "state"  # STATE_BRANCH — ветка с зашифрованным состоянием
    session_seed: str = ""  # SESSION_SEED — ключ файлов сессий бирж, если он не из токена этого бота
    payment_text: str = ""  # PAYMENT_TEXT — цена подписки и реквизиты; пусто — доступ по заявке

    @property
    def session_key(self) -> str:
        """Чем расшифровываются файлы сессий бирж: по умолчанию токен этого бота.

        Платная копия работает с тем же установщиком входа, что и первый бот, а тот шифрует
        файлы открытым ключом из кода — ключевой парой первого бота. Поэтому ей передаётся
        его токен как seed: пара получается та же, и файлы обоих ботов взаимозаменяемы.
        """
        return self.session_seed or self.telegram_bot_token


class EngineConfig(BaseModel):
    call_timeout_sec: int = 90
    max_drafts_per_scan: int = 12  # беречь дневной лимит: остальные карточки — без черновика
    # Черновики под анкету пользователей (не владельца): за один раз и за день на человека —
    # лимит бесплатной модели общий, и он не должен уходить весь на одного.
    user_drafts_per_scan: int = 8
    user_drafts_per_day: int = 30


class AutoConfig(BaseModel):
    """Что бот делает сам, без кнопки человека. Переключатели по умолчанию выключены: каждый
    включает их себе в «🎛 Режим». Пороги и лимиты — общие."""

    auto_replies: bool = False  # в режиме «Авто» сам отправляет отклики на подходящие заказы
    auto_jobs: bool = False  # в режиме «Авто» берёт заказ в работу, когда заказчик оформил заказ из отклика
    auto_delivery: bool = False  # в режиме «Авто» сам отправляет готовую работу заказчику в чат Kwork
    # «Авто-ответы в чате»: заказчик написал первым — бот сам отправляет ему готовый ответ в чат Kwork,
    # в любом режиме, кроме паузы. Выключен по умолчанию: кнопка в «🎛 Режим» (с 26 декабря 2026).
    auto_chat: bool = False
    # «Авто-кворки» и «Авто-примеры»: придуманные кворки и примеры работ бот ставит на Kwork сам,
    # без кнопки человека — заполняет форму и нажимает «Готово» / «Сохранить»; после сбоя Kwork
    # пробует ещё раз сам. Выключены по умолчанию: кнопки в «🎛 Режим» (с 27 декабря 2026).
    auto_kworks: bool = False
    auto_samples: bool = False
    min_fit: int = 6  # соответствие анкете не ниже
    min_clarity: int = 5  # ТЗ достаточно ясное
    max_offers: int = 10  # у заказа уже столько откликов — опаздывать поздно, коннект не тратится
    max_hours: float = 20  # оценки крупнее — только вручную (и для оформленного заказа тоже)
    max_daily_replies: int = 20  # авто-откликов в сутки на человека
    max_jobs: int = 2  # работ выполняется одновременно
    # Коннекты Kwork: месячный запас, докупить нельзя. Столько в день бот тратит сам; не потраченное
    # за день не сгорает — назавтра можно на один больше. Настройка личная: кнопка в «🎛 Режим».
    connects_pace: int = 2
    # Какую цену бот называет в отклике и ставит в форму: низ, середина или верх бюджета заказа.
    # Настройка личная: кнопка в «🎛 Режим». До 25 декабря 2026 всегда был минимум.
    price_level: Literal["min", "mid", "top"] = "mid"
    # «Молния»: бот сам отправляет отклик через 2–3 минуты после появления заказа — только
    # на лучшие. Работает в любом режиме, кроме паузы.
    lightning: bool = False
    lightning_min_fit: int = 7  # соответствие анкете не ниже
    lightning_max_offers: int = 10  # у заказа уже столько откликов — опаздывать поздно
    lightning_min_budget: float = 2000  # дешевле — отклик не окупится


class KworkConfig(BaseModel):
    """Какие категории каталога Kwork читать: id категории → сколько страниц за один опрос."""

    categories: dict[int, int] = {11: 2}
    # Категории быстрого обхода (первые страницы каждые пару минут); пусто — все категории.
    quick: list[int] = []


class BotConfig(BaseModel):
    mode: Literal["off", "manual", "auto"] = "manual"
    poll_interval_sec: int = 240
    poll_jitter_sec: int = 60
    quick_interval_sec: int = 90  # пауза между быстрыми проверками Kwork; 0 — выключены
    digest_flush_sec: float = 90  # присылать готовые заказы, не дожидаясь конца обхода
    summary_hour: int = 21  # час сводки за сутки по Москве; вне 0–23 — сводки выключены
    deliver_hours: float = 6  # заказы, отобранные раньше, новым пользователям не шлём
    engine: EngineConfig = EngineConfig()
    auto: AutoConfig = AutoConfig()
    filters: FilterRules = FilterRules()
    telegram_channels: list[str] = []
    kwork: KworkConfig = KworkConfig()
    freelancer_pages: int = 3  # страниц каталога Freelancer.com за один опрос
    mql5_pages: int = 2  # страниц биржи MQL5 (третья повторяет вторую)
    zelenka_pages: int = 2  # страниц Zelenka.work


def load_config(path: Path) -> BotConfig:
    """Читает settings.yaml, подставляя значения по умолчанию там, где ключей нет."""
    if not path.exists():
        return BotConfig()
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    return BotConfig.model_validate(data)
