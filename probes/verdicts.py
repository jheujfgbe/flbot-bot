"""Снимок заказов бирж и вердикты фильтров по каждому — без обращений к модели.

    python -m probes.verdicts            # загрузить заказы заново и сохранить снимок
    python -m probes.verdicts --cached   # читать сохранённый снимок workspace/orders.json

Удобно точить правила, не перезагружая каталог каждый раз.
"""

from __future__ import annotations

import asyncio
import json
import sys
from collections import Counter
from pathlib import Path

from flbot.config import load_config
from flbot.core.filters import FilterEngine
from flbot.models import Order
from flbot.platforms.http_utils import HttpClient
from flbot.platforms.registry import Registry

ROOT = Path(__file__).resolve().parent.parent
SNAPSHOT = ROOT / "workspace" / "orders.json"


async def load_orders(cached: bool) -> list[Order]:
    if cached and SNAPSHOT.exists():
        return [Order.model_validate(item) for item in json.loads(SNAPSHOT.read_text("utf-8"))]
    config = load_config(ROOT / "config" / "settings.yaml")
    http = HttpClient()
    try:
        registry = Registry(http, config.telegram_channels, config.kwork.categories)
        orders = await registry.fetch_orders()
        print(registry.report())
    finally:
        await http.aclose()
    seen: dict[str, Order] = {}
    for order in orders:
        seen.setdefault(order.key, order)
    unique = list(seen.values())
    SNAPSHOT.parent.mkdir(parents=True, exist_ok=True)
    SNAPSHOT.write_text(
        json.dumps([order.model_dump(mode="json") for order in unique], ensure_ascii=False),
        encoding="utf-8",
    )
    return unique


async def main(cached: bool) -> None:
    orders = await load_orders(cached)
    engine = FilterEngine(load_config(ROOT / "config" / "settings.yaml").filters)
    passed, rejected = [], []
    for order in orders:
        verdict = engine.check(order)
        (passed if verdict.ok else rejected).append((order, verdict))
    print(f"\nвсего {len(orders)}: проходят {len(passed)}, отсев {len(rejected)}")
    print("\nПРОХОДЯТ (сначала с меньшим числом откликов):")
    for order, verdict in sorted(
        passed, key=lambda pair: (pair[0].raw.get("offers") is None, pair[0].raw.get("offers") or 0)
    ):
        offers = order.raw.get("offers", "?")
        scope = "" if verdict.in_scope else " · вне категорий"
        print(
            f"  откликов {offers!s:>3} | {order.budget_text[:24]:24} | {order.title[:58]:58} | "
            f"{verdict.risk}{scope}"
        )
    print("\nОТСЕВ:")
    for reason, _ in sorted(Counter(v.reason for _, v in rejected).items()):
        print(f"\n  {reason}:")
        for order, verdict in rejected:
            if verdict.reason == reason:
                print(f"      [{order.platform}] {order.title[:70]}")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    asyncio.run(main("--cached" in sys.argv))
