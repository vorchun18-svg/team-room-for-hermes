# -*- coding: utf-8 -*-
"""Волна 38, K1 / Д114 — жизненный цикл статусов и «замри».

Проверяем:
* «На проверке» — только при корневой карточке done + согласованном ТЗ + отсутствии
  открытых вопросов/решений/шагов/согласований + отсутствии подзадач не-done;
  иначе «В работе» с русской причиной ``stage_reason``;
* принято человеком → «Готово», архив → «В архиве» — полная заморозка;
* ручной перевод working → review держит «На проверке» (метка комнаты);
* миграция — вычислением: старый done без ТЗ сам показывается «В работе».

    python -m unittest tests.test_w38_k1_lifecycle -v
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

from server import read_cache as cache_mod       # noqa: E402
from server import tasks_board as board_mod     # noqa: E402
from tests.helpers import Sandbox, SimAgents    # noqa: E402

ROOM_ID = "cafe"
ROOM = {"id": ROOM_ID, "board": "team", "tenant": "room:cafe", "orchestrator": "team-director"}


class LifecyclePureTest(unittest.TestCase):
    """Чистая функция ``tasks_board.lifecycle`` (без доски и без записи)."""

    def _lc(self, **kw):
        return board_mod.lifecycle(None, ROOM, "t_root", **kw)

    def test_done_root_needs_spec_approved_and_no_open_items(self):
        base = dict(status="done", detail={"spec": {"state": "approved"}})
        got = self._lc(**base)
        self.assertEqual(got["column"], "review")
        self.assertIn("можно принять", got["stage_reason"])

        no_spec = self._lc(status="done", detail={"spec": {"state": "draft"}})
        self.assertEqual(no_spec["column"], "working")
        self.assertEqual(no_spec["stage_reason"], "ТЗ не согласовано")

    def test_open_question_keeps_task_in_work(self):
        detail = {
            "spec": {"state": "approved"},
            "open_questions": [{"id": "q1", "text": "Какой срок?", "for": "mikhail",
                                "answered": False}],
        }
        got = self._lc(status="done", detail=detail)
        self.assertEqual(got["column"], "working")
        self.assertEqual(got["stage_reason"], "ждёт вашего ответа: 1")

    def test_open_decision_step_approval_also_block_review(self):
        for key, item in (("decisions", {"id": "d1", "text": "Берём?", "status": "proposed"}),
                          ("next_steps", {"id": "s1", "text": "Позвонить", "state": "open"}),
                          ("approvals", {"id": "a1", "description": "rm", "needs_you": True}),
                          ("limits", {"id": "limit:t1", "kind": "limit"})):
            detail = {"spec": {"state": "approved"}, key: [item]}
            got = self._lc(status="done", detail=detail)
            self.assertEqual(got["column"], "working", key)
            self.assertTrue(got["stage_reason"].startswith("ждёт вашего ответа"), key)

    def test_unfinished_children_keep_task_in_work(self):
        children = [{"status": "done"}, {"status": "running"}, {"status": "blocked"}]
        got = self._lc(status="done", detail={"spec": {"state": "approved"}}, children=children)
        self.assertEqual(got["column"], "working")
        self.assertEqual(got["stage_reason"], "в работе 1 из 3 подзадач")
        self.assertEqual(got["conditions"]["children"]["blocked"], 1)

    def test_all_children_done_gives_review(self):
        children = [{"status": "done"}, {"status": "done"}]
        got = self._lc(status="done", detail={"spec": {"state": "approved"}}, children=children)
        self.assertEqual(got["column"], "review")

    def test_accepted_archived_and_manual_marks(self):
        self.assertEqual(self._lc(status="done", accepted=True)["column"], "done")
        self.assertEqual(self._lc(status="done", archived=True)["column"], "archived")
        self.assertEqual(self._lc(status="done", review_mark=True,
                                  detail={"spec": {"state": "draft"}})["column"], "review")
        got = self._lc(status="done", work_mark=True, detail={"spec": {"state": "approved"}})
        self.assertEqual(got["column"], "working", "возвращена в работу — не «На проверке»")

    def test_not_started_task_is_new(self):
        self.assertEqual(self._lc(status="todo")["column"], "new")
        self.assertEqual(self._lc(status="running")["column"], "working")


class LifecycleBoardTest(unittest.TestCase):
    """Сквозной сценарий через песочницу: доска, страница задачи, действие move."""

    @classmethod
    def setUpClass(cls):
        cls._stack = contextlib.ExitStack()
        cls.sb = cls._stack.enter_context(Sandbox())
        cls.cfg = cls.sb.cfg
        from server import app as app_mod
        from server import registry
        cls.app = app_mod.App(cls.cfg, port=0)
        cls.app.call("rooms", "seed_defaults", ((cls.cfg,), {}))
        cls.sa = SimAgents(cls.sb)
        cls.registry = registry

    def setUp(self):
        cache_mod.invalidate()
        for name in (board_mod.REVIEW_FILE, board_mod.WORK_FILE):
            path = Path(self.cfg.state_dir) / ROOM_ID / name
            if path.exists():
                path.unlink()
        self.root = self.sa.card("Проект: меню кофейни", "team-director", status="done",
                                 tenant="room:cafe", created_by="Комната команды")
        self.registry.add_request(self.cfg, ROOM_ID, {
            "root_id": self.root, "title": "Проект: меню кофейни",
            "text": "Собрать меню", "created_at": 1793000000, "kind": "root"})

    def _row(self, rid=None):
        _status, payload, _headers = self.app.h_room_tasks({}, {}, ROOM_ID)
        return {row["id"]: row for row in payload["tasks"]}.get(rid or self.root)

    def _approve_spec(self, rid=None):
        from server import task_spec
        rid = rid or self.root
        store = task_spec.load(self.cfg, rid) or {"rid": rid}
        store.update({"version": 1, "title": "ТЗ меню", "items": [{"id": "i1", "text": "Пункт"}],
                      "approved_at": int(time.time()), "source_sig": "test"})
        task_spec.save(self.cfg, store)

    def test_done_root_without_spec_is_working_with_reason(self):
        row = self._row()
        self.assertEqual(row["column"], "working", "миграция вычислением, не данными")
        self.assertEqual(row["stage_reason"], "ТЗ не согласовано")

    def test_review_only_when_all_children_done_and_spec_approved(self):
        child = self.sa.card("Подзадача: закупки", "coder", status="todo",
                             tenant="room:cafe", parent=self.root)
        self._approve_spec()
        cache_mod.invalidate()
        row = self._row()
        self.assertEqual(row["column"], "working")
        self.assertIn("из 1 подзадач", row["stage_reason"])
        self.assertEqual(row["children_count"], 1)
        self.assertEqual(row["kind"], "root")
        self.sa.finish(child, "Готово", {})
        cache_mod.invalidate()
        row = self._row()
        self.assertEqual(row["column"], "review")
        _status, detail, _headers = self.app.h_request_get({}, {}, self.root)
        self.assertEqual(detail["board_column"], "review")
        self.assertIn("можно принять", detail["stage_reason"])

    def test_move_working_to_review_is_manual_and_back(self):
        self._approve_spec()
        child = self.sa.card("Подзадача: упаковка", "coder", status="todo",
                             tenant="room:cafe", parent=self.root)
        cache_mod.invalidate()
        status, payload, _headers = self.app.h_request_actions(
            {}, {"action": "move", "to": "review", "comment": "проверьте вручную"}, self.root)
        self.assertEqual(status, 200, payload)
        self.assertEqual(payload["to"], "review")
        cache_mod.invalidate()
        row = self._row()
        self.assertEqual(row["column"], "review")
        self.assertEqual(row["stage_reason"], "отправлено на проверку вручную")
        # назад в работу — метка ручного «На проверке» снимается
        status, payload, _headers = self.app.h_request_actions(
            {}, {"action": "move", "to": "working"}, self.root)
        self.assertEqual(status, 200, payload)
        cache_mod.invalidate()
        self.assertEqual(self._row()["column"], "working")
        self.assertIn("из 1 подзадач", self._row()["stage_reason"])
        self.sa.finish(child, "Готово", {})


if __name__ == "__main__":
    unittest.main()
