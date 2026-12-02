"""Инструменты данных X3: хвосты закрытых задач и оценка вызова руководителя (W33).

Проверяем поведение, а не текст:

* `tools/close_backlog_leftovers.py` — dry-run ничего не пишет; `--apply` без явного
  `--data-dir` и на боевом каталоге отказывает; применяет только к хвостам закрытых
  задач (принята/архив), кладёт резервную копию и повторно ничего не находит;
* `tools/estimate_lead_call.py` — считает знаки материалов (свод, постановка, решения,
  дерево без версий свода, итоговые файлы) и токены, ничего не переписывает; на
  несуществующей задаче отдаёт нули с честной подсказкой, а не падает.

Данные вымышленные: комната `cafe`, задача «План запуска на 90 дней». Живой
каталог не читается и не пишется.
"""
from __future__ import annotations

import contextlib
import io
import json
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
for _path in (str(PROJECT_ROOT), str(PROJECT_ROOT / "tools")):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import close_backlog_leftovers as cbl  # noqa: E402
import estimate_lead_call as est  # noqa: E402

ROOM = "cafe"
TITLE = "План запуска кофейни на 90 дней"
TEXT = "Нужен план запуска: этапы, кто что делает, критерии готовности."
SUMMARY = "## Коротко: план собран, три этапа."


def _quiet(fn, *args):
    """Вызов инструмента без печати отчёта в вывод тестов."""
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
        return fn(*args), buf.getvalue()


def _write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def _make_board(path: Path) -> None:
    con = sqlite3.connect(str(path))
    try:
        con.execute("CREATE TABLE tasks (id TEXT PRIMARY KEY, title TEXT, body TEXT, status TEXT,"
                    " created_at INTEGER)")
        con.execute("CREATE TABLE task_links (parent_id TEXT, child_id TEXT)")
        rows = [("t_a1", "План запуска", "Постановка задачи.", "done", 100),
                ("t_a1s", "Обновление свода (авто)", "СВОД-ТЕКСТ " * 5, "done", 140),
                ("t_a1c", "Собрать этапы", "Работа исполнителя по этапам.", "done", 120),
                ("t_a2", "Смета", "Смета на 30 дней.", "archived", 90),
                ("t_a3", "Каналы", "Каналы продвижения.", "done", 80)]
        con.executemany("INSERT INTO tasks VALUES (?,?,?,?,?)", rows)
        con.executemany("INSERT INTO task_links VALUES (?,?)",
                        [("t_a1", "t_a1s"), ("t_a1", "t_a1c")])
        con.commit()
    finally:
        con.close()


class _Base(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="w33x3-")
        self.data = Path(self._tmp.name) / "data"
        self.board = Path(self._tmp.name) / "board.db"
        self.files = Path(self._tmp.name) / "files"
        self.files.mkdir(parents=True)
        (self.files / "итог.md").write_text("Итог: план на 90 дней, три этапа.", encoding="utf-8")
        (self.files / "черновик.bak-1.md").write_text("не считаем", encoding="utf-8")
        _write_json(self.data / "rooms.json", {"version": 1, "rooms": [{"id": ROOM, "title": "Кофейня"}]})
        state = self.data / "state" / ROOM
        _write_json(state / "backlog.json", {"room": ROOM, "updated_at": 1, "items": [
            {"id": "t_a1:q_1", "kind": "open_question", "text": "Нужен ответ: да или нет?",
             "status": "open", "source_request": "t_a1"},
            {"id": "t_a1:ns_1", "kind": "next_step", "text": "Собрать смету", "status": "open",
             "source_request": "t_a1"},
            {"id": "t_a2:q_2", "kind": "open_question", "text": "Архивный вопрос", "status": "open",
             "source_request": "t_a2"},
            {"id": "t_a3:q_3", "kind": "open_question", "text": "Живой вопрос", "status": "open",
             "source_request": "t_a3"},
            {"id": "t_a4:d_1", "kind": "decision", "text": "Снятое решение", "status": "dismissed",
             "source_request": "t_a1"},
        ]})
        _write_json(state / "accepted.json", {"t_a1": {"at": 1}})
        _write_json(state / "decisions.json", {"room": ROOM, "decisions": [
            {"id": "t_a1:d_1", "text": "Цена — 12 R$", "why": "решение владельца",
             "status": "accepted", "source_request": "t_a1"},
            {"id": "t_a3:d_2", "text": "Телеграм первым", "source_request": "t_a3"},
        ]})
        _write_json(state / "requests.json", {"room": ROOM, "requests": [
            {"root_id": "t_a1", "title": TITLE, "text": TEXT, "summary": SUMMARY, "version": 2},
        ]})
        _make_board(self.board)

    def _fake_live(self) -> Path:
        """Каталог с приметами боевого: инструменты обязаны отказать, ничего не записав."""
        live = Path(self._tmp.name) / "live"
        (live / "state" / ROOM).mkdir(parents=True)
        (live / "rooms.json").write_text("{}", encoding="utf-8")
        for marker in ("backups", "stt-recordings"):
            (live / marker).mkdir()
        (live / "state" / ROOM / "backlog.json").write_text(json.dumps({"items": []}), encoding="utf-8")
        (live / "state" / ROOM / "requests.json").write_text(json.dumps({"requests": []}), encoding="utf-8")
        return live

    def tearDown(self) -> None:
        self._tmp.cleanup()


class CloseBacklogLeftoversTest(_Base):
    def test_dry_run_writes_nothing(self) -> None:
        path = self.data / "state" / ROOM / "backlog.json"
        before = path.read_bytes()
        code, out = _quiet(cbl.main, ["--data-dir", str(self.data), "--board-db", str(self.board)])
        self.assertIn("dry-run", out)
        self.assertEqual(code, 0)
        self.assertEqual(path.read_bytes(), before, "dry-run не должен писать файл")
        self.assertEqual(list(path.parent.glob("backlog.json.bak-*")), [])
        plan = cbl.plan_room(path, cbl.closed_roots(
            self.data, ROOM, cbl.board_statuses(self.board, {"t_a1", "t_a2", "t_a3"}),
            {"t_a1", "t_a2", "t_a3"}))
        ids = {row["id"] for row in plan["changes"]}
        self.assertEqual(ids, {"t_a1:q_1", "t_a1:ns_1", "t_a2:q_2"})

    def test_apply_closes_and_keeps_backup(self) -> None:
        path = self.data / "state" / ROOM / "backlog.json"
        code, out = _quiet(cbl.main, ["--data-dir", str(self.data), "--board-db", str(self.board), "--apply"])
        self.assertIn("записано", out)
        self.assertEqual(code, 0)
        data = json.loads(path.read_text(encoding="utf-8"))
        status = {item["id"]: item["status"] for item in data["items"]}
        self.assertEqual(status["t_a1:q_1"], "dismissed")
        self.assertEqual(status["t_a2:q_2"], "dismissed")
        self.assertEqual(status["t_a3:q_3"], "open", "хвост незакрытой задачи не трогаем")
        self.assertEqual(status["t_a4:d_1"], "dismissed")
        backups = list(path.parent.glob("backlog.json.bak-*"))
        self.assertEqual(len(backups), 1)
        self.assertEqual(json.loads(backups[0].read_text(encoding="utf-8"))["items"][0]["status"], "open")
        again = cbl.plan_room(path, cbl.closed_roots(
            self.data, ROOM, cbl.board_statuses(self.board, {"t_a1", "t_a2", "t_a3"}),
            {"t_a1", "t_a2", "t_a3"}))
        self.assertEqual(again["changes"], [], "повтор ничего не находит")

    def test_apply_requires_data_dir(self) -> None:
        code, out = _quiet(cbl.main, ["--apply"])
        self.assertEqual(code, 2)
        self.assertIn("--data-dir", out)

    def test_apply_refuses_live_looking_dir(self) -> None:
        live = self._fake_live()
        backlog = live / "state" / ROOM / "backlog.json"
        self.assertTrue(cbl.is_live(live))
        code, out = _quiet(cbl.main, ["--data-dir", str(live), "--apply"])
        self.assertEqual(code, 3)
        self.assertIn("боевой", out)
        self.assertEqual(json.loads(backlog.read_text(encoding="utf-8"))["items"], [])


class EstimateLeadCallTest(_Base):
    def test_counts_materials_and_does_not_write(self) -> None:
        state = self.data / "state" / ROOM
        snapshot = {p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in state.iterdir()}
        rows, meta = est.materials(self.data, self.board, ROOM, "t_a1", self.files)
        by_name = {row["name"]: row for row in rows}
        self.assertEqual(by_name["свод (последняя версия)"]["chars"], len("СВОД-ТЕКСТ " * 5))
        self.assertEqual(by_name["свод — короткое «что получилось»"]["chars"], len(SUMMARY))
        self.assertEqual(by_name["постановка задачи (название и текст)"]["chars"], len(TITLE) + len(TEXT))
        self.assertEqual(by_name["решения"]["count"], 1)
        self.assertEqual(by_name["решения"]["chars"], len("Цена — 12 R$") + len("решение владельца"))
        self.assertEqual(by_name["дерево задачи (карточки, без версий свода)"]["count"], 2,
                         "корень и рабочая карточка; версия свода — отдельной строкой")
        self.assertEqual(by_name["итоговые файлы"]["count"], 1, "резервная копия не считается")
        self.assertEqual(meta["svod_card"], "t_a1s")
        for name, (body, mtime) in snapshot.items():
            path = state / name
            self.assertEqual(path.read_bytes(), body, "%s не должен меняться" % name)
            self.assertEqual(path.stat().st_mtime_ns, mtime, "%s не должен переписываться" % name)
        report_tokens = est._tokens(sum(row["chars"] for row in rows), 3.0)
        self.assertGreater(report_tokens, 0)

    def test_estimate_refuses_live_looking_dir(self) -> None:
        live = self._fake_live()
        code, out = _quiet(est.main, ["--data-dir", str(live), "--room", ROOM, "--request", "t_a1"])
        self.assertEqual(code, 3)
        self.assertIn("ОТКАЗ", out)

    def test_missing_request_gives_zeros(self) -> None:
        rows, meta = est.materials(self.data, self.board, ROOM, "t_none", None)
        self.assertFalse(meta["record"])
        self.assertEqual(meta["svod_card"], "")
        self.assertEqual(sum(row["chars"] for row in rows), 0)
        self.assertEqual([row for row in rows if row["name"] == "решения"][0]["count"], 0)
        code, out = _quiet(est.main, ["--data-dir", str(self.data), "--room", ROOM, "--request", "t_none"])
        self.assertEqual(code, 0)
        self.assertIn("Внимание", out)


if __name__ == "__main__":
    unittest.main()
