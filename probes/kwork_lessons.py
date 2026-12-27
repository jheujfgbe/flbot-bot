"""Пройти PDF-уроки Kwork в аккаунте владельца: python -m probes.kwork_lessons --run."""

import argparse
import re

from probes.check_offer_form import live_session
from probes.server_cabinet import Live

URL = "https://kwork.ru/kwork_book"
CARD = ".education__lessons-item"


def progress(page):
    page.goto(URL, wait_until="domcontentloaded", timeout=60000)
    page.locator(CARD).first.wait_for(timeout=20000)
    if page.get_by_text("Вход", exact=True).first.is_visible():
        raise RuntimeError("Обнови вход на Kwork.")
    result = {}
    for card in page.locator(CARD).all():
        title = card.inner_text().strip().splitlines()[0]
        match = re.match(r"Урок (\d+)\.", title)
        if not match or match[1] in result:
            raise RuntimeError("Изменились заголовки уроков Kwork.")
        result[match[1]] = (card, bool(re.search(r"\bпройден$", title, re.I)))
    return result


def run(page, apply):
    cards = progress(page)
    for number, (card, done) in cards.items():
        if done or not apply:
            continue
        print("Открываю урок", number, flush=True)
        card.get_by_text("Пройти урок", exact=True).click(timeout=10000)
        viewer = page.locator(".t-image-viewer:visible")
        viewer.locator(".pdf-view__page-ready canvas").first.wait_for(timeout=45000)
        scroll = viewer.locator(".iv-body__scroll")
        for _ in range(80):
            if scroll.evaluate("""e => {
                e.scrollBy(0, Math.max(200, e.clientHeight * 0.8));
                return e.scrollHeight - e.scrollTop <= e.clientHeight + 1;
            }"""):
                break
            page.wait_for_timeout(500)
        else:
            raise RuntimeError("Не удалось дойти до конца урока " + number)
        page.wait_for_timeout(1200)
        viewer.locator(".iv-close").click(timeout=8000)
        viewer.wait_for(state="hidden", timeout=8000)
    verified = progress(page) if apply else cards
    if cards.keys() != verified.keys():
        raise RuntimeError("Список уроков изменился.")
    left = [n for n, (_, done) in verified.items() if not done]
    print("Пройдено", len(cards) - len(left), "из", len(cards), "Остались:", left)
    return left


def main():
    from playwright.sync_api import sync_playwright

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", action="store_true", help="Открыть непройденные PDF-уроки")
    args = parser.parse_args()
    session = live_session("kwork")
    if not session:
        raise SystemExit("Нет сохранённого входа владельца на Kwork.")
    with sync_playwright() as pw, Live(session).open_context(pw, "kwork", 1, "state") as context:
        if run(context.new_page(), args.run) and args.run:
            raise SystemExit(1)


if __name__ == "__main__":
    main()
