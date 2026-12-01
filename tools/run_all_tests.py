#!/usr/bin/env python3
"""Прогон Python-тестов «Комнаты команды» по МОДУЛЯМ — с логом на каждый модуль.

Зачем: один большой ``python -m unittest discover`` падает целиком от одного
красного модуля, тянет состояние между тестами и не даёт понять, какой модуль
завис. Здесь каждый модуль — отдельный процесс со своим пределом времени и своим
логом; в конце — короткая сводка «зелёные / красные / по времени».

    python tools/run_all_tests.py                 # все tests/test_*.py
    python tools/run_all_tests.py --match e2e     # только модули с «e2e» в имени
    python tools/run_all_tests.py --timeout 180   # свой предел на модуль, секунды
    python tools/run_all_tests.py --list          # показать модули и выйти

Логи: ``data/logs/tests/<время>/<модуль>.log`` (полный вывод модуля). Путь к
каталогу логов печатается в конце. Код возврата: 0 — все зелёные, 1 — есть
красные или превышен предел.

Боевые порты и данные не занимаются: модули сами ходят в песочницы
(``tests/helpers.Sandbox``), а этот прогонщик ничего не пишет вне логов.
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TESTS = ROOT / "tests"
DEFAULT_TIMEOUT_S = 240
#: Служебные файлы тестового каталога — не модули с тестами.
NOT_MODULES = {"__init__.py", "helpers.py", "ci_marks.py", "fake-dom.mjs", "mini-dom.mjs"}


def discover(match: str = "", skip: str = "") -> list[str]:
    """Модули ``tests/test_*.py`` (по алфавиту), с фильтрами по подстроке."""
    names = []
    for path in sorted(TESTS.glob("test_*.py")):
        if path.name in NOT_MODULES:
            continue
        name = path.stem
        if match and match.lower() not in name.lower():
            continue
        if skip and skip.lower() in name.lower():
            continue
        names.append(name)
    return names


def run_module(name: str, timeout_s: int, log_dir: Path) -> dict:
    """Один модуль отдельным процессом: ``python -m unittest tests.<name>``."""
    started = time.monotonic()
    env = dict(os.environ)
    env.setdefault("PYTHONIOENCODING", "utf-8")
    env.setdefault("PYTHONUNBUFFERED", "1")
    try:
        proc = subprocess.run(
            [sys.executable, "-m", "unittest", "tests.%s" % name],
            cwd=str(ROOT), env=env, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=timeout_s,
        )
        output = (proc.stdout or "") + (proc.stderr or "")
        code = int(proc.returncode)
        timed_out = False
    except subprocess.TimeoutExpired as exc:            # модуль завис
        output = ((exc.stdout or "") if isinstance(exc.stdout, str) else "") + \
                 ((exc.stderr or "") if isinstance(exc.stderr, str) else "")
        code = -1
        timed_out = True
    spent = time.monotonic() - started
    log_path = log_dir / ("%s.log" % name)
    try:
        log_dir.mkdir(parents=True, exist_ok=True)
        header = ("# модуль: tests/%s\n# команда: %s -m unittest tests.%s\n"
                  "# предел: %d с, прошло: %.1f с, код: %s%s\n\n"
                  % (name, sys.executable, name, timeout_s, spent, code,
                     " (ПРЕВЫШЕН ПРЕДЕЛ)" if timed_out else ""))
        log_path.write_text(header + output, encoding="utf-8")
    except OSError:
        log_path = None
    return {"module": name, "code": code, "ok": code == 0, "timed_out": timed_out,
            "spent": spent, "log": str(log_path) if log_path else "",
            "tail": _tail(output)}


def _tail(text: str, lines: int = 6) -> str:
    """Последние содержательные строки вывода (для сводки)."""
    rows = [row.rstrip() for row in (text or "").splitlines() if row.strip()]
    return "\n".join(rows[-lines:])


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Прогон Python-тестов по модулям")
    parser.add_argument("--match", default="", help="только модули с этой подстрокой")
    parser.add_argument("--skip", default="", help="пропустить модули с этой подстрокой")
    parser.add_argument("--timeout", type=int, default=DEFAULT_TIMEOUT_S,
                        help="предел на модуль в секундах (по умолчанию %d)" % DEFAULT_TIMEOUT_S)
    parser.add_argument("--log-dir", default="", help="куда сложить логи (по умолчанию data/logs/tests/<время>)")
    parser.add_argument("--list", action="store_true", help="только показать модули")
    args = parser.parse_args(argv)

    modules = discover(args.match, args.skip)
    if args.list:
        for name in modules:
            print(name)
        return 0
    if not modules:
        print("Модулей не найдено: проверьте --match/--skip.", file=sys.stderr)
        return 1

    log_dir = Path(args.log_dir) if args.log_dir else (
        ROOT / "data" / "logs" / "tests" / datetime.now().strftime("%Y%m%d-%H%M%S"))

    results = []
    started = time.monotonic()
    for index, name in enumerate(modules, 1):
        print("[%d/%d] %s …" % (index, len(modules), name), flush=True)
        result = run_module(name, args.timeout, log_dir)
        results.append(result)
        mark = "OK " if result["ok"] else ("TIME" if result["timed_out"] else "FAIL")
        print("       %-4s %6.1f с  %s" % (mark, result["spent"], result["log"]), flush=True)

    green = [r for r in results if r["ok"]]
    red = [r for r in results if not r["ok"]]
    print("\nИтог: зелёных %d, красных %d, всего %d (%.0f с)"
          % (len(green), len(red), len(results), time.monotonic() - started))
    if red:
        print("\nКрасные модули:")
        for result in red:
            reason = "превышен предел %d с" % args.timeout if result["timed_out"] else \
                "код %s" % result["code"]
            print("  - tests.%s — %s" % (result["module"], reason))
            if result["tail"]:
                for row in result["tail"].splitlines():
                    print("      %s" % row)
    print("\nЛоги: %s" % log_dir)
    return 0 if not red else 1


if __name__ == "__main__":
    sys.exit(main())
