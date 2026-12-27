"""JS-строки формы кворка и портфолио вычисляются настоящим движком (node): страница в тестах —
фальшивая, скрипты в ней не исполняются, и 27.12.2026 опечатка в скобках готовых опций рубрики
прошла все тесты и упала на настоящей форме («Page.evaluate: SyntaxError»). Node нет — тест пропущен."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from flbot.market import portfolio as pf
from flbot.market import publisher as pub

CHECK = """
const scripts = JSON.parse(require('fs').readFileSync(process.argv[1], 'utf8'));
const bad = [];
for (const [name, source] of scripts) {
  try { new Function('return (' + source + ')'); } catch (e) { bad.push(name + ': ' + String(e)); }
}
console.log(JSON.stringify(bad));
"""
NOT_JS = {"SELECTS_JS"}  # CSS-селектор для page.locator, а не скрипт
KNOWN_NODE = (r"C:\Program Files\nodejs\node.exe",)  # на машине владельца node не в PATH


def scripts() -> list[tuple[str, str]]:
    found = []
    for module in (pub, pf):
        short = module.__name__.split(".")[-1]
        for name in sorted(dir(module)):
            if name in NOT_JS or not (name.endswith("_JS") or name.endswith("_SCRIPT")):
                continue
            source = getattr(module, name)
            if isinstance(source, str):
                found.append((f"{short}.{name}", source))
    return found


def node() -> str | None:
    found = shutil.which("node")
    if found:
        return found
    return next((path for path in KNOWN_NODE if Path(path).is_file()), None)


def test_form_scripts_are_valid_javascript(tmp_path: Path) -> None:
    engine = node()
    if engine is None:
        pytest.skip("нет node — синтаксис JS не проверен")
    sources = scripts()
    assert len(sources) >= 30, "скрипты формы не найдены — проверка ничего не проверяет"
    batch = tmp_path / "scripts.json"
    batch.write_text(json.dumps(sources, ensure_ascii=False), encoding="utf-8")
    done = subprocess.run(
        [engine, "-e", CHECK, str(batch)], capture_output=True, text=True, encoding="utf-8", timeout=60
    )
    assert done.returncode == 0, done.stderr[-400:]
    broken = json.loads(done.stdout.strip().splitlines()[-1])
    assert broken == [], broken
