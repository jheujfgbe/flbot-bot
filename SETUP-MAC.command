#!/bin/sh
# flbot: установка на компьютер Mac. Запускается двойным кликом или из Терминала:
#
#     bash ~/Downloads/SETUP-MAC.command
#
# Скачивает свежую версию проекта (если файл запущен не из папки самого проекта) и
# обновляет скачанную раньше копию, при необходимости ставит Python, затем библиотеки
# и браузер — и открывает окно входа на биржу.
# Секретов не требует: файл сессии шифруется открытым ключом бота из кода.
#
# Написан для /bin/sh (в macOS это bash 3.2): без массивов и прочих новшеств bash 4,
# с переносами строк LF — иначе Терминал не находит интерпретатор.

REPO="jheujfgbe/flbot-bot"  # откуда качать проект, если этот файл запущен не из папки проекта
PYTHON_PKG="https://www.python.org/ftp/python/3.12.10/python-3.12.10-macos11.pkg"

export PYTHONUTF8=1

say() { printf '%s\n' "$*"; }
step() { say ""; say ">>> $*"; }
pause() {
    say ""
    say "Нажми Enter, чтобы закончить."
    read -r answer
}
fail() {
    say ""
    say "$*"
    pause
    exit 1
}

say "===================================================="
say "  flbot: установка на компьютер Mac"
say "  Нужен интернет. Займет 5-10 минут, потом все готово."
say "===================================================="

# Программе входа нужен этот же Терминал: она спрашивает в нём Telegram ID. Без него
# (файл запустили, например, через «curl | sh») она не сможет спросить.
if [ ! -t 0 ]; then
    say ""
    say "Запусти файл из Терминала: открой его (Command и пробел, набери «Терминал»),"
    say "вставь строку и нажми Enter:"
    say "    bash \"$0\""
    exit 1
fi

# Файлы берём из папки, где лежит этот файл, если это сам проект (в нём есть .git),
# иначе — свежий архив с GitHub. Скачанная раньше копия обновляется при каждом запуске:
# иначе правки бота не доезжают до компьютера, где вход уже делали.
SELF="$(cd "$(dirname "$0")" && pwd)/$(basename "$0")"
HERE="$(dirname "$SELF")"
if [ -d "$HERE/.git" ]; then
    TARGET="$HERE"
else
    if [ -f "$HERE/flbot/login.py" ]; then TARGET="$HERE"; else TARGET="$HOME/flbot"; fi
    mkdir -p "$TARGET" 2>/dev/null || fail "Не получилось создать папку $TARGET."
    step "Скачиваю проект (свежую версию) в $TARGET ..."
    WORK="$(mktemp -d "${TMPDIR:-/tmp}/flbot-setup.XXXXXX")" || fail "Не получилось приготовить место для загрузки. Запусти файл еще раз."
    if ! curl -fL --retry 5 --retry-delay 3 --connect-timeout 20 -sS -o "$WORK/flbot.zip" "https://github.com/$REPO/archive/refs/heads/main.zip"; then
        rm -rf "$WORK"
        fail "Не получилось скачать проект. Проверь интернет и запусти файл еще раз."
    fi
    if ! unzip -q -o "$WORK/flbot.zip" -d "$WORK/unpacked"; then
        rm -rf "$WORK"
        fail "Архив проекта не раскрылся. Запусти файл еще раз."
    fi
    SOURCE="$(find "$WORK/unpacked" -mindepth 1 -maxdepth 1 -type d | head -n 1)"
    if [ -z "$SOURCE" ] || ! cp -R "$SOURCE"/. "$TARGET"/; then
        rm -rf "$WORK"
        fail "Не получилось сложить проект в папку $TARGET. Запусти файл еще раз."
    fi
    rm -rf "$WORK"
fi
[ -f "$TARGET/requirements.txt" ] || fail "В папке $TARGET нет файлов бота. Запусти файл еще раз."

python_ok() { "$1" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 12) else 1)' 2>/dev/null; }

# От младшей из подходящих: с ней библиотеки точно есть готовыми. python.org кладёт свой
# Python в Frameworks, Homebrew — в /opt/homebrew (Intel — /usr/local); из PATH берём последним:
# при запуске двойным кликом PATH короткий.
CANDIDATES="python3.12 python3.13 python3.14 python3.15"
CANDIDATES="$CANDIDATES /Library/Frameworks/Python.framework/Versions/3.*/bin/python3"
CANDIDATES="$CANDIDATES /opt/homebrew/opt/python@3.*/bin/python3.1*"
CANDIDATES="$CANDIDATES /usr/local/opt/python@3.*/bin/python3.1*"
CANDIDATES="$CANDIDATES /opt/homebrew/bin/python3 /usr/local/bin/python3 python3"

PYTHON=""
for candidate in $CANDIDATES; do
    exe="$(command -v "$candidate" 2>/dev/null)"
    [ -n "$exe" ] || continue
    # /usr/bin/python3 без средств разработчика (Xcode CLT) только предлагает их поставить —
    # окно посреди установки нам не нужно, да и Python там старый.
    if [ "$exe" = "/usr/bin/python3" ] && ! xcode-select -p >/dev/null 2>&1; then continue; fi
    if python_ok "$exe"; then PYTHON="$exe"; break; fi
done

if [ -z "$PYTHON" ]; then
    step "Python не найден — открываю установщик с python.org (версия 3.12)..."
    PKG="${TMPDIR:-/tmp}/flbot-python-3.12.pkg"
    curl -fL --retry 5 --retry-delay 3 --connect-timeout 20 -sS -o "$PKG" "$PYTHON_PKG" || fail "Установщик Python не скачался: проверь интернет и запусти файл еще раз."
    open "$PKG" 2>/dev/null || fail "Установщик Python не открылся. Открой его сам: $PKG"
    say ""
    say "Открылся установщик Python. В нём жми «Продолжить», затем «Установить» —"
    say "Mac спросит пароль, это нормально. Когда установка закончится, закрой"
    say "установщик и запусти этот файл еще раз — так же, как сейчас."
    exit 0
fi

VENV="$TARGET/.venv"
if [ -e "$VENV" ] && [ ! -x "$VENV/bin/python" ]; then
    if [ -e "$VENV/pyvenv.cfg" ] && [ ! -e "$VENV/Scripts" ]; then
        rm -rf "$VENV"  # окружение от Python, которого уже нет (например, Homebrew его обновил)
    else
        fail "Папка $VENV занята чем-то другим. Переименуй или убери её и запусти файл еще раз."
    fi
fi
if [ ! -x "$VENV/bin/python" ]; then
    step "Готовлю окружение Python..."
    "$PYTHON" -m venv "$VENV" || fail "Окружение не создалось. Запусти файл еще раз."
fi
PY="$VENV/bin/python"
[ -x "$PY" ] || fail "Окружение не создалось. Запусти файл еще раз."
step "Python: $PY"

step "Ставлю библиотеки (2-4 минуты, только в первый раз)..."
# Журнал установки — в файл: код ошибки нужен от pip, а не от хвоста журнала.
PIPLOG="$(mktemp "${TMPDIR:-/tmp}/flbot-pip.XXXXXX" 2>/dev/null)" || PIPLOG=/dev/null
if ! "$PY" -m pip install --disable-pip-version-check --quiet --retries 8 -r "$TARGET/requirements.txt" >"$PIPLOG" 2>&1; then
    tail -n 15 "$PIPLOG" 2>/dev/null
    rm -f "$PIPLOG" 2>/dev/null
    fail "Библиотеки не поставились — скорее всего, сеть моргнула. Запусти файл еще раз. Если не помогает — поставь Python 3.12 с python.org (https://www.python.org/downloads/) и запусти снова."
fi
rm -f "$PIPLOG" 2>/dev/null
step "Проверяю браузер для входа (около 200 МБ — только в первый раз)..."
# --no-shell: копия браузера без окна (её тянет и обычная установка) для входа не нужна,
# это ещё 130 МБ. А в папке самого проекта ставим целиком: отсюда может работать и сам
# бот — читает биржи без окна, ему нужна как раз эта копия. Не знает установленная версия
# Playwright такой опции — ставим как есть.
BROWSER=""
if [ "$TARGET" != "$HERE" ] || [ ! -d "$HERE/.git" ]; then BROWSER="--no-shell"; fi
"$PY" -m playwright install chromium $BROWSER || "$PY" -m playwright install chromium || fail "Браузер не скачался — проверь интернет и запусти файл еще раз."

say ""
say "===================================================="
say "  Установка готова. Папка бота: $TARGET"
say "===================================================="
cd "$TARGET" 2>/dev/null || fail "Не открылась папка $TARGET."
"$PY" -u -m flbot.login "$@"
CODE=$?
pause
exit "$CODE"
