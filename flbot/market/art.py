"""Кадры примера работы: страница HTML, снятая браузером, — 1920×1280.

Шесть видов кадра, каждый — «снимок экрана» сделанной работы: переписка с ботом, сайт, редактор
с кодом, таблица, панель показателей, документ. Тексты придумывает модель, раскладку рисует код.
"""

from __future__ import annotations

import html
import random
import re
from pathlib import Path

from flbot.market.covers import palette
from flbot.market.samples import SCREEN_LIMIT, SampleWork, Screen

SIZE = {"width": 1920, "height": 1280}
BADGE = "пример · нарисовано кодом"  # стоит в углу каждого кадра: образец честно называет себя образцом

CSS = """
*{box-sizing:border-box;margin:0;padding:0}
body{width:1920px;height:1280px;overflow:hidden;position:relative;color:#17202a;
  font-family:'Segoe UI','Helvetica Neue',Arial,sans-serif}
.stage{width:1920px;height:1280px;display:flex;align-items:center;justify-content:center;gap:130px}
.badge{position:absolute;right:30px;bottom:16px;font-size:22px;color:#51606f;opacity:.85}
.win{border-radius:22px;overflow:hidden;display:flex;flex-direction:column;background:#fff;
  box-shadow:0 40px 90px rgba(15,23,42,.26),0 0 0 1px rgba(15,23,42,.06)}
.win.dark{background:#1e2430;color:#d6dde8}
.winbar{height:54px;display:flex;align-items:center;gap:10px;padding:0 22px;flex:none;background:#e6e9ef}
.win.dark .winbar{background:#2a2f3d}
.winbar i{width:13px;height:13px;border-radius:50%;display:block;flex:none}
.winbar .addr{flex:1;margin-left:14px;border-radius:999px;padding:7px 20px;font-size:21px;
  background:#fff;color:#566;white-space:nowrap;overflow:hidden}
.win.dark .addr{background:#363d4d;color:#9aa6b8}
.winbar span{font-size:22px;color:#566;white-space:nowrap}
.win.dark .winbar span{color:#9aa6b8}
.winbody{flex:1;min-height:0;overflow:hidden;position:relative;display:flex;flex-direction:column}
.phone{width:600px;height:1170px;border-radius:64px;background:#0e1621;position:relative;display:flex;
  flex-direction:column;box-shadow:0 40px 90px rgba(15,23,42,.35),0 0 0 14px #1c2733}
.phead{height:150px;padding:62px 28px 0;display:flex;align-items:center;gap:18px;background:#17212b;flex:none}
.avatar{width:84px;height:84px;border-radius:50%;background:#2b5278;color:#fff;display:flex;align-items:center;
  justify-content:center;font-size:42px;font-weight:700;flex:none}
.pname{font-size:33px;font-weight:600;color:#fff;max-width:440px;white-space:nowrap;overflow:hidden;
  text-overflow:ellipsis}
.prole{font-size:24px;color:#7d8b99}
.chat{flex:1;padding:84px 24px 24px;display:flex;flex-direction:column;gap:18px;overflow:hidden}
.bubble{max-width:82%;padding:16px 24px;border-radius:24px;font-size:29px;line-height:1.35;color:#fff}
.in{align-self:flex-start;background:#182533;border-bottom-left-radius:6px}
.out{align-self:flex-end;background:#2b5278;border-bottom-right-radius:6px}
.inputbar{height:90px;background:#17212b;display:flex;align-items:center;gap:16px;padding:0 26px;flex:none}
.inputbar div{flex:1;height:56px;border-radius:28px;background:#242f3d}
.inputbar b{width:56px;height:56px;border-radius:50%;background:#2b5278}
.stats{background:#182533;border-radius:24px;padding:20px 28px;align-self:flex-end;width:88%}
.stats h4{font-size:25px;font-weight:600;color:#fff;margin-bottom:10px}
.stat{display:flex;justify-content:space-between;font-size:26px;padding:9px 0;border-top:1px solid #243447}
.stat span{color:#8fa0b3}.stat b{color:#fff}
.panel{background:#fff;border:1px solid #e6ebf2;border-radius:18px;padding:24px 28px;display:flex;
  flex-direction:column;min-height:0}
.panel h4{font-size:26px;font-weight:700;margin-bottom:14px}
.chart{width:100%;flex:1;min-height:0}
.bars{display:flex;align-items:flex-end;gap:14px;flex:1;min-height:0}
.bars i{flex:1;border-radius:8px 8px 0 0;background:linear-gradient(180deg,#7ba2ff,#3b6cf6)}
.kpis{display:flex;gap:24px}
.kpi{flex:1;background:#fff;border:1px solid #e6ebf2;border-radius:18px;padding:26px 30px;min-width:0}
.kpi span{display:block;font-size:24px;color:#5b6675;white-space:nowrap;overflow:hidden;
  text-overflow:ellipsis}
.kpi b{display:block;font-size:54px;font-weight:800;margin-top:6px;white-space:nowrap}
table.data{width:100%;border-collapse:collapse;font-size:26px;table-layout:fixed}
table.data th{background:#107c41;color:#fff;font-weight:600;text-align:left;padding:14px 18px;
  white-space:nowrap;overflow:hidden}
table.data td{padding:13px 18px;border-bottom:1px solid #e6ebf2;white-space:nowrap;overflow:hidden}
table.data tr:nth-child(even) td{background:#f3f7f4}
table.plain th{background:#eef2f8;color:#17202a}
table.plain tr:nth-child(even) td{background:#f8fafd}
table.data tr.void td{background:#fff}
"""


def _esc(text: object) -> str:
    return html.escape(str(text or ""), quote=True)


def _window(
    address: str, title: str, inner: str, *, width: int = 1760, height: int = 1120, dark: bool = False
) -> str:
    dots = "".join(f'<i style="background:{color}"></i>' for color in ("#ff5f57", "#febc2e", "#28c840"))
    kind = "win dark" if dark else "win"
    return (
        f'<div class="{kind}" style="width:{width}px;height:{height}px">'
        f'<div class="winbar">{dots}<div class="addr">{_esc(address)}</div>'
        f"<span>{_esc(title)}</span></div>"
        f'<div class="winbody">{inner}</div></div>'
    )


def _page(body: str, background: str, extra_css: str = "") -> str:
    """Готовая страница кадра: фон, содержимое и честная пометка в углу."""
    return (
        '<!doctype html><html><head><meta charset="utf-8"><style>'
        f"{CSS}{extra_css}</style></head>"
        f'<body style="background:{background}"><div class="stage">{body}</div>'
        f'<div class="badge">{BADGE}</div></body></html>'
    )


def _line_svg(seed: str, color: str = "#3b6cf6") -> str:
    """Линия «за 15 недель»: гладкая случайная прогулка с общим подъёмом — стабильная для своего семени."""
    rng = random.Random(seed)
    points = []
    value = 150.0
    for step in range(15):
        value = min(250.0, max(40.0, value + rng.uniform(-34, 30) + 4))
        points.append(f"{20 + step * 50},{280 - value:.0f}")
    line = " ".join(points)
    return (
        '<svg class="chart" viewBox="0 0 740 280" preserveAspectRatio="none">'
        f'<polygon points="20,280 {line} 720,280" fill="{color}" fill-opacity=".16"/>'
        f'<polyline points="{line}" fill="none" stroke="{color}" stroke-width="6" '
        'stroke-linejoin="round" stroke-linecap="round"/></svg>'
    )


def _bars(seed: str, color: str = "#3b6cf6") -> str:
    rng = random.Random(seed)
    columns = "".join(
        f'<i style="height:{rng.randint(22, 96)}%;background:linear-gradient(180deg,{color}66,{color})"></i>'
        for _ in range(8)
    )
    return f'<div class="bars">{columns}</div>'


def _table(rows, plain: bool = False, fill_to: int = 0) -> str:
    """Таблица с заголовком в первой строке; все строки подравниваются по самой короткой.

    fill_to — докинуть пустых строк до этого числа, чтобы лист выглядел листом.
    """
    rows = [tuple(row) for row in rows if row]
    if not rows:
        return ""
    width = min(len(row) for row in rows)
    head = "".join(f"<th>{_esc(cell)}</th>" for cell in rows[0][:width])
    body = "".join(
        "<tr>" + "".join(f"<td>{_esc(cell)}</td>" for cell in row[:width]) + "</tr>" for row in rows[1:]
    )
    blank = '<tr class="void">' + "<td>&nbsp;</td>" * width + "</tr>"
    body += blank * max(0, fill_to - len(rows))
    kind = "data plain" if plain else "data"
    return f'<table class="{kind}"><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table>'


def _split_feature(item: str) -> tuple[str, str]:
    for mark in (" — ", " - ", ": "):
        head, sep, tail = item.partition(mark)
        if sep and tail:
            return head.strip(), tail.strip()
    return item.strip(), ""


# --- кадры ---


def _bubble(line: str, index: int) -> str:
    """Реплика из текста модели: «Клиент: …» слева, «Бот: …» справа; без роли — по очереди."""
    role, sep, spoken = line.partition(":")
    who = role.strip().lower() if sep else ""
    if who.startswith("клиент"):
        side, text = "in", spoken
    elif who.startswith("бот"):
        side, text = "out", spoken
    else:
        side, text = ("in", "out")[index % 2], line
    return f'<div class="bubble {side}">{_esc(text.strip() or line)}</div>'


def _phone(name: str, role: str, chat: str) -> str:
    return (
        f'<div class="phone"><div class="phead"><div class="avatar">{_esc(name[:1].upper() or "Б")}</div>'
        f'<div><div class="pname">{_esc(name)}</div><div class="prole">{_esc(role)}</div></div></div>'
        f'<div class="chat">{chat}</div>'
        '<div class="inputbar"><div></div><b></b></div></div>'
    )


def _bot(work: SampleWork, screen: Screen) -> str:
    """Два телефона: переписка клиента с ботом и то, что бот присылает заказчику."""
    lines = list(screen.items) or ["Клиент: Здравствуйте!", "Бот: Здравствуйте! Чем помочь?"]
    cut = max(3, len(lines) - 2)
    first = "".join(_bubble(line, index) for index, line in enumerate(lines[:cut]))
    second = "".join(_bubble(line, index + cut) for index, line in enumerate(lines[cut:]))
    stats = "".join(
        f'<div class="stat"><span>{_esc(label)}</span><b>{_esc(value)}</b></div>'
        for label, value in screen.numbers
    )
    if stats:
        title = _esc(screen.subheading or "Статистика за неделю")
        second += f'<div class="stats"><h4>{title}</h4>{stats}</div>'
    name = screen.heading or "Бот"
    body = _phone(name, "бот", first) + _phone(name, "админ", second)
    return _page(body, "linear-gradient(135deg,#dbe9f4,#f1f6fb)")


def _landing(work: SampleWork, screen: Screen) -> str:
    """Сайт в окне браузера: первый экран, преимущества и тарифы."""
    dark, light, _, chip, chip_text = palette(screen.heading or work.title)
    name = screen.heading or "Сайт"
    features = "".join(
        f'<div class="feat"><h3>{_esc(_split_feature(item)[0])}</h3>'
        f"<p>{_esc(_split_feature(item)[1])}</p></div>"
        for item in (screen.items or ("Понятная структура — всё видно с первого экрана",))[:4]
    )
    plans = "".join(
        f'<div class="plan"><span>{_esc(label)}</span><b>{_esc(value)} ₽</b></div>'
        for label, value in screen.numbers[:3]
    )
    pricing = f'<div class="pricing">{plans}</div>' if plans else ""
    site = re.sub(r"[^a-z0-9]", "", name.lower())[:20] or "example"
    extra = (
        ".hero{padding:50px 70px 58px;color:#fff;background:linear-gradient(120deg,@dark,@light)}"
        ".nav{display:flex;align-items:center;justify-content:space-between;font-size:27px}"
        ".nav b{font-size:36px}.nav span{margin-left:44px;opacity:.9}"
        ".cta{background:@chip;color:@chip_text;border-radius:999px;padding:14px 34px;font-weight:700;"
        "font-size:26px}"
        ".hero h1{font-size:80px;line-height:1.1;margin:50px 0 20px;max-width:1250px}"
        ".hero p{font-size:35px;opacity:.92;max-width:1100px}"
        ".hero .cta{display:inline-block;margin-top:44px}"
        ".feats{display:grid;grid-template-columns:repeat(auto-fit,minmax(300px,1fr));gap:26px;"
        "padding:42px 70px 0}"
        ".feat{border:1px solid #e3e7ee;border-radius:22px;padding:28px 30px}.feat h3{font-size:32px}"
        ".feat p{font-size:25px;color:#5b6675;margin-top:8px;line-height:1.35}"
        ".pricing{display:flex;gap:26px;padding:36px 70px 0}"
        ".plan{flex:1;background:#f4f6fa;border-radius:22px;padding:26px 30px;display:flex;"
        "justify-content:space-between;align-items:center;font-size:28px;min-width:0}"
        ".plan span{white-space:nowrap;overflow:hidden;text-overflow:ellipsis}"
        ".plan b{font-size:34px;margin-left:16px;white-space:nowrap}"
    )
    for token, value in (("@dark", dark), ("@light", light), ("@chip", chip), ("@chip_text", chip_text)):
        extra = extra.replace(token, value)
    inner = (
        '<div class="hero"><div class="nav"><b>' + _esc(name) + "</b><span>"
        + '<span>Услуги</span><span>Цены</span><span>Отзывы</span>'
        + '<span class="cta">Оставить заявку</span></span></div>'
        + "<h1>" + _esc(screen.subheading or "Сделаю под вашу задачу") + "</h1>"
        + "<p>Показываю результат до оплаты, правки — до приёмки</p>"
        + '<span class="cta">Оставить заявку</span></div>'
        + '<div class="feats">' + features + "</div>" + pricing
    )
    return _page(
        _window(f"https://{site}.ru", name, inner, width=1680, height=1100),
        "linear-gradient(135deg,#e9edf3,#f7f8fb)",
        extra,
    )


_TOKEN = re.compile(
    r"(?P<comment>#.*$)|(?P<string>[frb]{0,2}\"(?:[^\"\\]|\\.)*\"|[frb]{0,2}'(?:[^'\\]|\\.)*')"
    r"|(?P<kw>\b(?:def|class|import|from|return|if|elif|else|for|while|in|with|as|async|await|try|"
    r"except|finally|raise|lambda|None|True|False|and|or|not|print|const|let|function|new)\b)"
    r"|(?P<num>\b\d+(?:\.\d+)?\b)|(?P<call>\b[A-Za-z_]\w*(?=\())"
)
CODE_CSS = (
    ".t-comment{color:#7f8c98;font-style:italic}.t-string{color:#a5d6a7}.t-kw{color:#c792ea}"
    ".t-num{color:#f78c6c}.t-call{color:#82aaff}"
)


def _highlight(line: str) -> str:
    """Подсветка кода: комментарии, строки, ключевые слова, числа, вызовы."""
    out, pos = [], 0
    for match in _TOKEN.finditer(line):
        out.append(_esc(line[pos : match.start()]))
        out.append(f'<span class="t-{match.lastgroup}">{_esc(match.group(0))}</span>')
        pos = match.end()
    out.append(_esc(line[pos:]))
    return "".join(out)


SCRIPT_CSS = (
    ".editor{flex:1;display:flex;min-height:0}"
    ".tree{width:330px;background:#181c26;padding:26px 18px;font-size:25px;flex:none}"
    ".tree h5{font-size:21px;letter-spacing:1px;color:#7f8c98;margin-bottom:14px}"
    ".file{padding:9px 14px;border-radius:10px;color:#aeb8c6;white-space:nowrap;overflow:hidden}"
    ".file.on{background:#2c3542;color:#fff}"
    ".code{flex:1;display:flex;flex-direction:column;min-width:0}"
    ".tabs{height:58px;background:#181c26;font-size:24px;display:flex;align-items:center;"
    "padding:0 24px;color:#fff;flex:none}"
    ".lines{flex:1;padding:18px 0;overflow:hidden}"
    ".line{display:flex;font-size:26px;line-height:1.5;white-space:pre}"
    ".num{width:70px;text-align:right;padding-right:22px;color:#5c6675;flex:none;font-size:22px}"
    ".line code{font-family:'Cascadia Code','Consolas',monospace;font-size:25px}"
    ".term{height:240px;background:#10141b;padding:18px 28px;font-family:'Consolas',monospace;"
    "font-size:24px;line-height:1.5;color:#c5d1de;flex:none;overflow:hidden}"
    ".term .cmd{color:#7ee787}"
)


def _script(work: SampleWork, screen: Screen) -> str:
    """Редактор кода: дерево файлов, сам код с подсветкой и вывод при запуске."""
    name = screen.heading or "main.py"
    code = list(screen.code) or ["print('Готово')"]
    lines = "".join(
        f'<div class="line"><span class="num">{number}</span><code>{_highlight(text)}</code></div>'
        for number, text in enumerate(code[:18], start=1)
    )
    files = "".join(
        f'<div class="file{" on" if item == name else ""}">{_esc(item)}</div>'
        for item in (name, "requirements.txt", "README.md", "config.ini", "data")
    )
    output = "".join(f"<div>{_esc(item)}</div>" for item in screen.items)
    inner = (
        f'<div class="editor"><div class="tree"><h5>ПРОЕКТ</h5>{files}</div>'
        f'<div class="code"><div class="tabs">{_esc(name)}</div><div class="lines">{lines}</div></div></div>'
        f'<div class="term"><div class="cmd">&gt; python {_esc(name)}</div>{output}</div>'
    )
    return _page(
        _window(f"проект — {screen.subheading or 'скрипт'}", name, inner, dark=True),
        "linear-gradient(135deg,#d5dae2,#eceff4)",
        CODE_CSS + SCRIPT_CSS,
    )


SHEET_CSS = (
    ".ribbon{height:78px;display:flex;align-items:center;gap:30px;padding:0 34px;background:#f3f6fb;"
    "border-bottom:1px solid #e2e7ee;font-size:25px;flex:none}"
    ".ribbon b{color:#107c41}"
    ".sheet{flex:1;display:flex;gap:28px;padding:28px 34px;min-height:0}"
    ".grid{flex:1.5;overflow:hidden;border:1px solid #e2e7ee;border-radius:12px}"
    ".grid table{font-size:25px}"
    ".side{flex:1;display:flex;flex-direction:column;gap:24px;min-width:0}"
    ".side .panel:first-child{flex:1.15}.side .panel:last-child{flex:1}"
    ".kv{display:flex;justify-content:space-between;font-size:26px;padding:11px 0;"
    "border-bottom:1px solid #e6ebf2;gap:16px}"
    ".kv span{color:#5b6675;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}"
    ".kv b{white-space:nowrap}"
)


def _table_screen(work: SampleWork, screen: Screen) -> str:
    """Таблица с данными, рядом — график и итоги."""
    name = screen.heading or "Лист1"
    stats = "".join(
        f'<div class="kv"><span>{_esc(label)}</span><b>{_esc(value)}</b></div>'
        for label, value in screen.numbers
    )
    totals = f'<div class="panel"><h4>Итоги</h4>{stats}</div>' if stats else ""
    file_name = (work.title or name).removeprefix("Пример: ").strip() or name
    inner = (
        '<div class="ribbon"><b>Файл</b><span>Главная</span><span>Вставка</span><span>Формулы</span>'
        '<span>Данные</span></div>'
        f'<div class="sheet"><div class="grid">{_table(screen.table, fill_to=10)}</div>'
        f'<div class="side"><div class="panel"><h4>График</h4>'
        f'{_bars(name, "#1f8f4e")}</div>{totals}</div></div>'
    )
    return _page(
        _window(f"{file_name}.xlsx — Excel", name, inner),
        "linear-gradient(135deg,#e4ebe6,#f3f6f4)",
        SHEET_CSS,
    )


DASH_CSS = (
    ".app{flex:1;display:flex;min-height:0}"
    ".menu{width:300px;background:#1f2a44;color:#c9d3e6;padding:34px 26px;flex:none;font-size:26px}"
    ".menu h5{font-size:29px;color:#fff;margin-bottom:24px;font-weight:700;"
    "white-space:nowrap;overflow:hidden;text-overflow:ellipsis}"
    ".menu div{padding:12px 18px;border-radius:12px}.menu .on{background:#33436a;color:#fff}"
    ".main{flex:1;padding:30px 38px;display:flex;flex-direction:column;min-width:0;min-height:0}"
    ".main h2{font-size:42px;font-weight:800;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}"
    ".main .sub{font-size:26px;color:#5b6675;margin-top:4px;white-space:nowrap;overflow:hidden}"
    ".charts{display:flex;gap:24px;margin-top:24px;flex:1;min-height:0}"
    ".charts .panel{flex:1;min-width:0}.charts .panel:first-child{flex:1.5}"
    ".main table{margin-top:22px;flex:none}"
)


def _dashboard(work: SampleWork, screen: Screen) -> str:
    """Панель показателей: меню, цифры за период, графики и таблица."""
    name = screen.heading or "Панель"
    cards = "".join(
        f'<div class="kpi"><span>{_esc(label)}</span><b>{_esc(value)}</b></div>'
        for label, value in screen.numbers[:4]
    )
    brand = (work.title or name).removeprefix("Пример: ").strip() or name
    inner = (
        f'<div class="app"><div class="menu"><h5>{_esc(brand)}</h5>'
        '<div class="on">Обзор</div><div>Заказы</div><div>Клиенты</div><div>Отчёты</div>'
        '<div>Настройки</div></div>'
        '<div class="main">'
        f"<h2>{_esc(name)}</h2>"
        f'<div class="sub">{_esc(screen.subheading or "Показатели за месяц")}</div>'
        f'<div class="kpis" style="margin-top:28px">{cards}</div>'
        '<div class="charts"><div class="panel"><h4>Динамика</h4>'
        f"{_line_svg(name)}</div>"
        f'<div class="panel"><h4>По неделям</h4>{_bars(name)}</div></div>'
        f"{_table(screen.table[:6], plain=True)}"
        "</div></div>"
    )
    return _page(
        _window("https://app.example.ru/overview", name, inner),
        "linear-gradient(135deg,#e2e6f0,#f1f3f8)",
        DASH_CSS,
    )


DOC_CSS = (
    ".viewer{height:74px;display:flex;justify-content:space-between;align-items:center;padding:0 40px;"
    "background:#2f3642;color:#dfe5ee;font-size:25px;flex:none}"
    ".desk{flex:1;position:relative;background:#dfe4ea;display:flex;align-items:center;"
    "justify-content:center}"
    ".paper{width:700px;height:950px;background:#fff;padding:58px 56px;position:relative;"
    "box-shadow:0 30px 70px rgba(15,23,42,.22);display:flex;flex-direction:column;overflow:hidden}"
    ".paper.back{position:absolute;transform:translate(44px,-24px);background:#f3f5f8;"
    "box-shadow:0 20px 50px rgba(15,23,42,.16)}"
    ".paper .over{font-size:22px;letter-spacing:3px;color:#2563eb;font-weight:700}"
    ".paper h1{font-size:50px;line-height:1.15;margin:18px 0 14px}"
    ".paper .lead{font-size:27px;line-height:1.4;color:#5b6675}"
    ".paper .rule{height:5px;width:110px;background:#2563eb;border-radius:3px;margin:26px 0 22px}"
    ".paper h3{font-size:28px;margin-bottom:10px}"
    ".toc{list-style:none}.toc li{display:flex;align-items:baseline;font-size:26px;line-height:1.65;"
    "gap:10px}"
    ".toc li i{flex:1;border-bottom:2px dotted #c5cdd8;transform:translateY(-6px)}"
    ".toc li b{color:#2563eb}"
    ".paper table{font-size:23px}.paper th,.paper td{padding:10px 12px}"
    ".paper .foot{margin-top:auto;font-size:21px;color:#8a94a3;display:flex;"
    "justify-content:space-between}"
)


def _doc(work: SampleWork, screen: Screen) -> str:
    """Документ: титульная страница с содержанием и небольшой таблицей."""
    name = screen.heading or "Документ"
    toc = "".join(
        f'<li><span>{_esc(item)}</span><i></i><b>{page}</b></li>'
        for page, item in enumerate(screen.items[:7], start=2)
    )
    table = _table(screen.table[:4], plain=True)
    if table:
        table = f'<div style="margin-top:26px">{table}</div>'
    stamp = _esc(work.title.removeprefix("Пример: ").strip() or name)
    inner = (
        f'<div class="viewer"><span>{_esc(name)}.pdf</span><span>1 / 12</span></div>'
        '<div class="desk"><div class="paper back"></div>'
        f'<div class="paper"><div class="over">ДОКУМЕНТ</div>'
        f"<h1>{_esc(name)}</h1>"
        f'<div class="lead">{_esc(screen.subheading)}</div>'
        f'<div class="rule"></div><h3>Содержание</h3><ul class="toc">{toc}</ul>{table}'
        f'<div class="foot"><span>{stamp}</span><span>2026</span></div></div></div>'
    )
    return _page(
        _window(name, "просмотр", inner, width=1500, height=1150),
        "linear-gradient(135deg,#e6e9ee,#f3f4f7)",
        DOC_CSS,
    )


LAYOUTS = {
    "bot": _bot,
    "landing": _landing,
    "script": _script,
    "table": _table_screen,
    "dashboard": _dashboard,
    "doc": _doc,
}


def screen_html(work: SampleWork, screen: Screen) -> str:
    """Страница одного кадра примера."""
    return LAYOUTS.get(screen.kind, _landing)(work, screen)


def render_work(browser, work: SampleWork, folder: Path) -> list[Path]:
    """Снять все кадры примера в PNG. Браузер — уже запущенный Playwright; файлы перезаписываются."""
    folder.mkdir(parents=True, exist_ok=True)
    paths = []
    for index, screen in enumerate(work.screens[:SCREEN_LIMIT], start=1):
        target = folder / f"{index:02d}-{screen.kind}.png"
        page = browser.new_page(viewport=SIZE)
        try:
            page.set_content(screen_html(work, screen), wait_until="load")
            page.screenshot(path=str(target), type="png")
        finally:
            page.close()
        paths.append(target)
    return paths


def render_work_sync(work: SampleWork, folder: Path) -> list[Path]:
    """То же из отдельного потока: сам запускает и закрывает браузер."""
    from playwright.sync_api import sync_playwright

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        try:
            return render_work(browser, work, folder)
        finally:
            browser.close()
