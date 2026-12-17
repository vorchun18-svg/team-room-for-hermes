# -*- coding: utf-8 -*-
"""Волна 38, K7 / Д102, Д106, Д117 — свод из карточек исполнения и статус проекта.

Проверяем:
* ``execution = {total, done, working, blocked, items:[{id,title,assignee,status,
  result_short, commit|file}]}`` в детали задачи, в ``synthesis.execution`` и в картине;
* ``subtasks_summary`` и строка руководителя ``lead_summary``
  «Руководитель: разбил на N подзадач, собрано M»;
* статус проекта «в работе» по K1 (``project_status/board_column``) при done-корне
  и незавершённых подзадачах; ``stage_reason`` объясняет причину;
* ``subtasks_for``/``execution_for`` читают итоги из карточек, а не из переписки.
"""
from __future__ import annotations

import contextlib
import sys
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from server import projects as projects_mod  # noqa: E402
from tests.helpers import Sandbox, SimAgents  # noqa: E402

ROOM_ID = "cafe"


class ExecutionSummaryTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._stack = contextlib.ExitStack()
        cls.sb = cls._stack.enter_context(Sandbox())
        cls.cfg = cls.sb.cfg
        from server import app as app_mod
        from server import registry
        cls.app = app_mod.App(cls.cfg, port=0)
        cls.app.call("rooms", "seed_defaults", ((cls.cfg,), {}))
        cls.room = cls.app._room(ROOM_ID)
        cls.sa = SimAgents(cls.sb)
        cls.root = cls.sa.card("Проект: кофейня у дома", "team-director", status="done",
                               tenant="room:cafe", created_by="Комната команды")
        registry.add_request(cls.cfg, ROOM_ID, {
            "root_id": cls.root, "title": "Проект: кофейня у дома", "text": "Сделать меню",
            "created_at": 1793000000, "kind": "root"})
        from server import task_spec
        store = task_spec.load(cls.cfg, cls.root) or {"rid": cls.root}
        store.update({"version": 1, "title": "ТЗ меню", "items": [{"id": "i1", "text": "Меню"}],
                      "approved_at": int(time.time()), "source_sig": "test"})
        task_spec.save(cls.cfg, store)
        cls.c1 = cls.sa.card("1.1 Рецепт капучино", "coder", status="todo",
                             tenant="room:cafe", parent=cls.root)
        cls.c2 = cls.sa.card("1.2 Упаковка стаканов", "ornith", status="todo",
                             tenant="room:cafe", parent=cls.root)
        cls.c3 = cls.sa.card("1.3 Закупка молока", "coder", status="todo",
                             tenant="room:cafe", parent=cls.root)
        cls.sa.finish(
            cls.c1, "Готов рецепт; commit abcdef1234567890abcdef1234567890abcdef12",
            {"svod": {"short": "Рецепт капучино готов: 180 мл молока"},
             "artifacts": [{"path": "C:/Work/Rooms/cafe/menu.md", "title": "Меню"}]})
        cls.sa.start(cls.c2)
        con = cls.sa.connect()
        try:
            con.execute("UPDATE tasks SET status='blocked', block_kind='needs_input', "
                        "last_failure_error='Нужно «да» на удаление старых стаканов' WHERE id=?",
                        (cls.c3,))
            con.commit()
        finally:
            con.close()

    def test_01_execution_counts_and_items_from_cards(self):
        status, detail, _headers = self.app.h_request_get({}, {}, self.root)
        self.assertEqual(status, 200)
        ex = detail["execution"]
        self.assertEqual((ex["total"], ex["done"], ex["blocked"], ex["working"]), (3, 1, 1, 1))
        by_id = {item["id"]: item for item in ex["items"]}
        self.assertEqual(set(by_id), {self.c1, self.c2, self.c3})
        c1 = by_id[self.c1]
        self.assertEqual(c1["assignee"], "coder")
        self.assertEqual(c1["status"], "done")
        self.assertIn("Рецепт капучино готов", c1["result_short"])
        self.assertEqual(c1["commit"], "abcdef1234567890abcdef1234567890abcdef12")
        self.assertEqual(c1["file"], "C:/Work/Rooms/cafe/menu.md")
        self.assertEqual(detail["synthesis"]["execution"]["total"], 3)

    def test_02_lead_summary_and_project_status(self):
        _status, detail, _headers = self.app.h_request_get({}, {}, self.root)
        self.assertEqual(detail["lead_summary"], "Руководитель: разбил на 3 подзадач, собрано 1")
        self.assertEqual(detail["subtasks_summary"],
                         {"total": 3, "done": 1, "working": 1, "blocked": 1, "new": 0})
        self.assertEqual(detail["project_status"], "working")
        self.assertEqual(detail["project_status_label"], "В работе")
        self.assertEqual(detail["board_column"], "working")
        # причина — ожидание ответа по заблокированной подзадаче (K1/K5)
        self.assertEqual(detail["stage_reason"], "ждёт вашего ответа: 1")
        # строка руководителя и на доске комнаты
        _st, board, _headers = self.app.h_room_tasks({}, {}, ROOM_ID)
        row = {item["id"]: item for item in board["tasks"]}[self.root]
        self.assertEqual(row["lead_summary"],
                         "Руководитель: разбил на 3 подзадач, собрано 1")
        self.assertEqual(row["children_count"], 3)
        self.assertEqual(row["children_done"], 1)
        self.assertEqual(row["children_blocked"], 1)
        self.assertEqual(row["column"], "working")
        self.assertEqual(row["stage_reason"], detail["stage_reason"])

    def test_03_picture_carries_execution_and_svod_digest_has_subtasks(self):
        status, payload, _headers = self.app.h_picture_get({}, {}, self.root)
        self.assertEqual(status, 200)
        self.assertEqual(payload["picture"].get("execution", {}).get("total"), 3)
        text = projects_mod.child_results_text(self.cfg, self.room, self.root)
        self.assertIn("ИТОГИ ПОДЗАДАЧ", text)
        self.assertIn("Рецепт капучино готов", text)
        self.assertIn("1.1 Рецепт капучино", text)


if __name__ == "__main__":
    unittest.main()
