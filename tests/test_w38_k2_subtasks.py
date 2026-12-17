# -*- coding: utf-8 -*-
"""Волна 38, K2 / Д99, Д115, Д116 — подзадачи как в CRM и возврат сирот.

Проверяем:
* источник связей — union projects.json + task_links доски + сироты (вычислением);
* сироты: рабочая карточка комнаты, созданная руководителем/assignee корня после
  старта корня, в комнате с единственным корнем (или со ссылкой на root_id);
  служебные карточки (критика/свод/сверка/уточнение) — НЕ подзадачи;
* ``projects.adopt_orphans(dry_run)`` только показывает, ``--apply`` пишет ТОЛЬКО
  projects.json; доска не меняется; повтор идемпотентен;
* ``GET /api/rooms/<room>/tasks`` отдаёт ``parent_id/children_count/children_done/
  children_blocked/kind``; подзадача открывается как задача (``parent``, ``siblings``);
* ``GET /api/requests/<root>`` отдаёт ``subtasks`` и ``subtasks_summary``.
"""
from __future__ import annotations

import contextlib
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from server import projects as projects_mod   # noqa: E402
from server import read_cache as cache_mod    # noqa: E402
from tests.helpers import Sandbox, SimAgents  # noqa: E402

ROOM_ID = "cafe"


class SubtasksCrmTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._stack = contextlib.ExitStack()
        cls.sb = cls._stack.enter_context(Sandbox())
        cls.cfg = cls.sb.cfg
        from server import app as app_mod
        from server import registry
        cls.registry = registry
        cls.app = app_mod.App(cls.cfg, port=0)
        cls.app.call("rooms", "seed_defaults", ((cls.cfg,), {}))
        cls.room = cls.app._room(ROOM_ID)
        cls.sa = SimAgents(cls.sb)
        cls.root = cls.sa.card("Проект: меню кофейни", "team-director", status="done",
                               tenant="room:cafe", created_by="Комната команды")
        registry.add_request(cls.cfg, ROOM_ID, {
            "root_id": cls.root, "title": "Проект: меню кофейни", "text": "Собрать меню",
            "created_at": 1793000000, "kind": "root"})
        # Три рабочие карточки руководителя без связей с корнем (сироты Д116)
        cls.k1 = cls.sa.card("0.1-a Рецептура напитков", "coder", status="done",
                             tenant="room:cafe", created_by="team-director")
        cls.k2 = cls.sa.card("0.2 Витрина и цены", "coder", status="blocked",
                             tenant="room:cafe", created_by="team-director")
        cls.k3 = cls.sa.card("0.3 Поставщик молока", "ornith", status="todo",
                             tenant="room:cafe", created_by="team-director")
        cls.sa.finish(cls.k1, "Рецептура готова, файл menu.md", {"svod": {"short": "Готово"}})
        # Служебная карточка (не подзадача!)
        cls.service = cls.sa.card("Критика ответа (раунд 1)", "team-critic", status="done",
                                  tenant="room:cafe", created_by="team-director")

    def setUp(self):
        cache_mod.invalidate()

    def _projects_file(self):
        return Path(self.cfg.state_dir) / ROOM_ID / "projects.json"

    def test_01_orphans_are_computed_without_writing(self):
        if self._projects_file().exists():
            self._projects_file().unlink()
        res = projects_mod.adopt_orphans(self.cfg, self.room, self.root, dry_run=True)
        ids = {item["id"] for item in res["candidates"]}
        self.assertEqual(ids, {self.k1, self.k2, self.k3})
        self.assertNotIn(self.service, ids, "служебная карточка не сирота")
        self.assertTrue(res["dry_run"])
        self.assertFalse(self._projects_file().exists(), "dry-run ничего не пишет")
        # вычислением при чтении сироты уже видны как подзадачи
        subtasks = projects_mod.subtasks_for(self.cfg, self.room, self.root)
        self.assertEqual({s["id"] for s in subtasks}, {self.k1, self.k2, self.k3})
        summary = projects_mod.subtasks_summary(subtasks)
        self.assertEqual(summary["total"], 3)
        self.assertEqual(summary["done"], 1)
        self.assertEqual(summary["blocked"], 1)
        self.assertGreaterEqual(summary["new"] + summary["working"], 1)

    def test_02_apply_writes_only_projects_json_and_is_idempotent(self):
        before_links = len(self.sb.rows("SELECT * FROM task_links"))
        res = projects_mod.adopt_orphans(self.cfg, self.room, self.root, dry_run=False)
        self.assertEqual(set(res["adopted"]), {self.k1, self.k2, self.k3})
        self.assertTrue(self._projects_file().exists())
        data = json.loads(self._projects_file().read_text(encoding="utf-8"))
        self.assertEqual(set(data[self.root]["children"]), {self.k1, self.k2, self.k3})
        self.assertEqual(data[self.k1]["parent"], self.root)
        after_links = len(self.sb.rows("SELECT * FROM task_links"))
        self.assertEqual(before_links, after_links, "доска не меняется")
        again = projects_mod.adopt_orphans(self.cfg, self.room, self.root, dry_run=False)
        self.assertEqual(again["count"], 0, "повтор идемпотентен")

    def test_03_board_rows_and_task_fields(self):
        _status, payload, _headers = self.app.h_room_tasks({}, {}, ROOM_ID)
        rows = {row["id"]: row for row in payload["tasks"]}
        self.assertIn(self.k1, rows, "подзадача видна на доске комнаты")
        self.assertNotIn(self.service, rows, "служебные — не подзадачи")
        for rid in (self.root, self.k1, self.k2):
            for key in ("parent_id", "children_count", "children_done",
                        "children_blocked", "kind", "stage_reason"):
                self.assertIn(key, rows[rid], (rid, key))
        root_row = rows[self.root]
        self.assertEqual(root_row["kind"], "root")
        self.assertEqual(root_row["children_count"], 3)
        self.assertEqual(root_row["children_done"], 1)
        self.assertEqual(rows[self.k1]["parent_id"], self.root)
        self.assertEqual(rows[self.k1]["kind"], "subtask")

    def test_04_root_detail_has_subtasks_and_subtask_opens_as_task(self):
        _status, detail, _headers = self.app.h_request_get({}, {}, self.root)
        ids = [item["id"] for item in detail["subtasks"]]
        self.assertEqual(set(ids), {self.k1, self.k2, self.k3})
        self.assertEqual(detail["subtasks_summary"],
                         {"total": 3, "done": 1, "working": 0, "blocked": 1, "new": 1})
        k2 = next(item for item in detail["subtasks"] if item["id"] == self.k2)
        self.assertEqual(k2["blocked"]["who_unblocks"], "owner")
        self.assertTrue(k2["blocked"]["reason"])
        # подзадача открывается как полноценная задача (даже если её нет в реестре)
        status, sub_detail, _headers = self.app.h_request_get({}, {}, self.k1)
        self.assertEqual(status, 200)
        self.assertEqual(sub_detail["id"], self.k1)
        self.assertEqual(sub_detail["parent"]["id"], self.root)
        self.assertEqual({s["id"] for s in sub_detail["siblings"]}, {self.k2, self.k3})

    def test_05_tool_prints_list_by_default(self):
        from tools import adopt_orphans as tool
        # в песочнице env уже указывает на временные данные; dry-run ничего не пишет
        path = self._projects_file()
        before = path.read_text(encoding="utf-8") if path.exists() else None
        rc = tool.main(["--room", ROOM_ID, "--root", self.root])
        self.assertEqual(rc, 0)
        after = path.read_text(encoding="utf-8") if path.exists() else None
        self.assertEqual(before, after, "по умолчанию инструмент только читает")


if __name__ == "__main__":
    unittest.main()
