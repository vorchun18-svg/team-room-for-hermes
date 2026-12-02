#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Оценка размера вызова руководителя для сборки картины задачи (W33 X3 §2).

Что считает
===========
Сколько материала руководитель получит в одном вызове «собери картину»:

* **свод** — текст последней версии свода (карточка «Обновление свода») и короткое
  «что получилось» из записи задачи;
* **постановка** — название и исходный текст задачи (что просил человек);
* **решения** — действующие и прежние решения этой задачи из реестра комнаты;
* **дерево** — карточки задачи из доски: корень и все потомки, названия и описания;
* **итоговые файлы** — текстовые файлы результата из указанной папки (только чтение).

Таблица «материал — знаков — ≈токенов» и ориентир «сколько токенов на один вызов».
Цен нет: стоимость считается по тарифу модели, который у каждого свой.

Безопасность
============
* Только чтение: ни одного ``open(..., "w")``.
* На боевом каталоге данных отказывается (код 3): оценка — только на копии в песочнице.
* Доска открывается как копия (``mode=ro``), каталог данных не переписывается.
* Файлы берутся из явно указанной папки (``--files-dir``); ничего не копируется.

    python tools/estimate_lead_call.py --data-dir C:/path/to/data --board-db C:/path/to/board.db \\
        --room cafe --request t_00000001 --files-dir C:/path/to/task-files
    python tools/estimate_lead_call.py ... --json

Только stdlib + свои модули.
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
for _path in (str(ROOT), str(ROOT / "tools")):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from server import statefiles as sf  # noqa: E402
from cleanup_decision_echoes import is_live  # noqa: E402

#: Знаков на токен по умолчанию: русский текст в современных моделях ≈ 2,5–3,5.
CHARS_PER_TOKEN = 3.0
#: Знаков на токен для нижней границы оценки (пессимистично — больше токенов).
CHARS_PER_TOKEN_LOW = 2.5
#: Что считаем текстовым файлом результата.
TEXT_EXT = (".md", ".txt", ".csv", ".json", ".yaml", ".yml", ".html", ".py", ".js")
SVOD_TITLES = ("обновление свода",)


def _tokens(chars: int, per: float) -> int:
    return int(round(chars / per)) if chars else 0


def load_request(data_dir: Path, room_id: str, rid: str) -> dict | None:
    data = sf.read_json(data_dir / "state" / room_id / "requests.json", None)
    for item in (data or {}).get("requests") or [] if isinstance(data, dict) else []:
        if isinstance(item, dict) and str(item.get("root_id") or "") == rid:
            return item
    return None


def load_decisions(data_dir: Path, room_id: str, rid: str) -> list[dict]:
    data = sf.read_json(data_dir / "state" / room_id / "decisions.json", None)
    items = data.get("decisions") if isinstance(data, dict) else data
    out = []
    for item in items or []:
        if not isinstance(item, dict):
            continue
        ident = str(item.get("id") or "")
        root = str(item.get("source_request") or item.get("root_id") or ident.partition(":")[0])
        if root == rid:
            out.append(item)
    return out


def open_board(board_db: Path | None):
    if board_db is None or not Path(board_db).is_file():
        return None
    uri = "file:%s?mode=ro" % str(board_db).replace("\\", "/")
    try:
        con = sqlite3.connect(uri, uri=True)
    except sqlite3.Error:
        return None
    con.row_factory = sqlite3.Row
    return con


def tree_rows(con, rid: str) -> list[dict]:
    """Корень и все потомки по связям доски (только чтение)."""
    if con is None:
        return []
    try:
        rows = con.execute(
            "WITH RECURSIVE tree(id, depth) AS ("
            " SELECT id, 0 FROM tasks WHERE id = ?"
            " UNION ALL SELECT l.child_id, tree.depth + 1 FROM task_links l"
            " JOIN tree ON l.parent_id = tree.id)"
            " SELECT t.id, t.title, t.body, t.status, t.created_at FROM tree JOIN tasks t ON t.id = tree.id"
            " ORDER BY tree.depth", (rid,)).fetchall()
    except sqlite3.Error:
        return []
    return [{"id": str(r["id"]), "title": str(r["title"] or ""), "body": str(r["body"] or ""),
             "status": str(r["status"] or ""), "created_at": int(r["created_at"] or 0)} for r in rows]


def is_svod(row: dict) -> bool:
    """Карточка версии свода: её текст считается отдельной строкой «свод»."""
    title = str(row.get("title") or "").strip().lower()
    return any(title.startswith(word) for word in SVOD_TITLES)


def svod_chars(rows: list[dict], summary: str) -> tuple[int, str]:
    """Знаки свода: тело самой свежей карточки «Обновление свода» (иначе — короткое)."""
    svods = [row for row in rows if is_svod(row) and row["body"]]
    if svods:
        best = max(svods, key=lambda row: (row["created_at"], row["id"]))
        return len(best["body"]), best["id"]
    return len(summary or ""), ""


def files_chars(files_dir: Path | None) -> tuple[int, int]:
    if files_dir is None or not Path(files_dir).is_dir():
        return 0, 0
    total = count = 0
    for path in sorted(Path(files_dir).rglob("*")):
        if not path.is_file():
            continue
        name = path.name.lower()
        if name.startswith(".") or ".bak" in name or path.suffix.lower() not in TEXT_EXT:
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        total += len(text)
        count += 1
    return count, total


def materials(data_dir: Path, board_db: Path | None, room_id: str, rid: str,
              files_dir: Path | None) -> tuple[list[dict], dict]:
    record = load_request(data_dir, room_id, rid)
    con = open_board(board_db)
    try:
        rows = tree_rows(con, rid)
    finally:
        if con is not None:
            con.close()
    summary = str((record or {}).get("summary") or "")
    svod_n, svod_id = svod_chars(rows, summary)
    decisions = load_decisions(data_dir, room_id, rid)
    dec_chars = sum(len(str(item.get("text") or "")) + len(str(item.get("why") or ""))
                    for item in decisions)
    work = [row for row in rows if not is_svod(row)]
    tree_chars = sum(len(row["title"]) + len(row["body"]) for row in work)
    files_n, files_c = files_chars(files_dir)
    post_chars = len(str((record or {}).get("title") or "")) + len(str((record or {}).get("text") or ""))
    rows_out = [
        {"name": "свод (последняя версия)", "chars": svod_n, "count": 1 if svod_n else 0,
         "note": svod_id or "нет карточки свода"},
        {"name": "свод — короткое «что получилось»", "chars": len(summary), "count": 1 if summary else 0},
        {"name": "постановка задачи (название и текст)", "chars": post_chars,
         "count": 1 if post_chars else 0},
        {"name": "решения", "chars": dec_chars, "count": len(decisions)},
        {"name": "дерево задачи (карточки, без версий свода)", "chars": tree_chars, "count": len(work)},
        {"name": "итоговые файлы", "chars": files_c, "count": files_n},
    ]
    meta = {"request": rid, "room": room_id, "record": bool(record), "tree_rows": len(rows),
            "svod_card": svod_id, "files_dir": str(files_dir or "")}
    return rows_out, meta


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description="Оценка вызова руководителя для сборки картины задачи. Только чтение.")
    parser.add_argument("--data-dir", default="", help="каталог данных копии (C:/…)")
    parser.add_argument("--board-db", default="", help="копия доски kanban.db (только чтение)")
    parser.add_argument("--room", required=True, help="комната")
    parser.add_argument("--request", required=True, help="корень задачи (t_…)")
    parser.add_argument("--files-dir", default="", help="папка итоговых файлов задачи")
    parser.add_argument("--chars-per-token", type=float, default=CHARS_PER_TOKEN,
                        help="знаков на токен (по умолчанию %.1f)" % CHARS_PER_TOKEN)
    parser.add_argument("--json", action="store_true", help="отчёт в JSON")
    args = parser.parse_args(argv)

    data_dir = Path(args.data_dir) if args.data_dir else (ROOT / "data")
    if not (data_dir / "state").is_dir():
        print("Нет каталога %s — нечего считать." % (data_dir / "state"), file=sys.stderr)
        return 1
    if is_live(data_dir):
        print("ОТКАЗ: %s — боевой каталог данных. Оценку делайте на копии в песочнице "
              "(боевые данные не читаем)." % data_dir, file=sys.stderr)
        return 3
    per = args.chars_per_token if args.chars_per_token > 0 else CHARS_PER_TOKEN
    rows, meta = materials(data_dir, Path(args.board_db) if args.board_db else None,
                           args.room, args.request, Path(args.files_dir) if args.files_dir else None)
    for row in rows:
        row["tokens"] = _tokens(row["chars"], per)
    total_chars = sum(row["chars"] for row in rows)
    total_tokens = _tokens(total_chars, per)
    report = {"mode": "read-only", "materials": rows, "total": {"chars": total_chars,
              "tokens": total_tokens, "tokens_low": _tokens(total_chars, CHARS_PER_TOKEN_LOW)},
              "chars_per_token": per, "meta": meta}
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0
    print("Материалы вызова руководителя: комната %s, задача %s" % (args.room, args.request))
    print("  %-42s %8s %10s" % ("материал", "знаков", "≈токенов"))
    for row in rows:
        name = row["name"] + ((" (%d)" % row["count"]) if row["count"] and row["count"] > 1 else "")
        print("  %-42s %8d %10d" % (name[:42], row["chars"], row["tokens"]))
    print("  %-42s %8d %10d" % ("ИТОГО", total_chars, total_tokens))
    tokens, low = total_tokens, report["total"]["tokens_low"]
    if tokens:
        head = ("около %.1f тыс. токенов входа (при %.1f знака/токен; при %.1f — до %.1f тыс.)"
                % (tokens / 1000, per, CHARS_PER_TOKEN_LOW, low / 1000))
    else:
        head = "материалов не нашлось (0 токенов)"
    print("Ориентир: один вызов руководителя «собери картину»: %s." % head)
    print("Сверх этого идут правила контракта, ответ руководителя и повторные проходы. "
          "Цены не считаются: стоимость — по тарифу вашей модели.")
    if not meta["record"]:
        print("Внимание: записи задачи нет в requests.json комнаты — считаны только доска и файлы.")
    if not meta["svod_card"]:
        print("Внимание: карточки свода в дереве нет — взят короткий пересказ из записи задачи.")
    if not meta["files_dir"]:
        print("Итоговые файлы не указаны (--files-dir) — в сумме 0 знаков.")
    elif not rows[-1]["count"]:
        print("В папке итоговых файлов текстовых файлов не нашлось — 0 знаков.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
