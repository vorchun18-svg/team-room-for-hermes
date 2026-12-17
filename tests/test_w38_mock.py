# -*- coding: utf-8 -*-
"""Мок-контракты волны 38 (пакет P3): проверяем ответы мок-сервера по K1–K7.

    python -m unittest tests.test_w38_mock -v
"""
from __future__ import annotations

import json
import sys
import threading
import unittest
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(ROOT / "tools") not in sys.path:
    sys.path.insert(0, str(ROOT / "tools"))

import mock_server  # noqa: E402

ROOT_RID = "t_b38a0001"


class W38MockTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = mock_server.create_server(port=0)
        cls.base = "http://127.0.0.1:%d" % cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    def setUp(self):
        # Состояние мока живёт в памяти: каждый тест начинает с чистого листа.
        if hasattr(self.server.app, "w38_state"):
            del self.server.app.w38_state

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def _get(self, path):
        with urllib.request.urlopen(self.base + path, timeout=5) as res:
            return json.loads(res.read().decode("utf-8"))

    def _post(self, path, body=None):
        data = json.dumps(body or {}).encode("utf-8")
        req = urllib.request.Request(self.base + path, data=data, method="POST",
                                     headers={"Content-Type": "application/json",
                                              "Origin": self.base})
        with urllib.request.urlopen(req, timeout=5) as res:
            return json.loads(res.read().decode("utf-8"))

    def test_board_tasks_have_subtasks_and_reason(self):
        data = self._get("/api/rooms/cafe/tasks")
        tasks = {t["id"]: t for t in data["tasks"]}
        self.assertIn(ROOT_RID, tasks)
        root = tasks[ROOT_RID]
        self.assertEqual(root["kind"], "root")
        self.assertEqual(root["children_count"], 5)
        self.assertEqual(root["children_done"], 1)
        self.assertTrue(root["stage_reason"])
        self.assertEqual(root["waiting_you"], 4)
        sub = tasks["t_b38a0002"]
        self.assertEqual(sub["kind"], "subtask")
        self.assertEqual(sub["parent_id"], ROOT_RID)
        self.assertEqual(sub["subtask_index"], 1)
        self.assertEqual(sub["subtask_total"], 5)
        self.assertEqual(tasks["t_b38a0007"]["kind"], "service")
        # у обычных задач комнаты тоже есть причина статуса (K1)
        for task in data["tasks"]:
            self.assertIn("kind", task)
            if task.get("column") == "working" and task.get("kind") != "service":
                self.assertTrue(task.get("stage_reason"), task["id"])

    def test_root_detail_contract(self):
        d = self._get("/api/requests/" + ROOT_RID)
        self.assertEqual(d["board_column"], "working")
        self.assertTrue(d["stage_reason"])
        self.assertEqual(d["lead_summary"], "Руководитель: разбил на 5 подзадач, собрано 1")
        self.assertEqual(d["subtasks_summary"]["total"], 5)
        self.assertEqual(len(d["subtasks"]), 5)
        self.assertTrue(any(s.get("blocked") for s in d["subtasks"]))
        self.assertEqual(d["execution"]["total"], 5)
        self.assertEqual(d["execution"]["done"], 1)
        self.assertEqual(len(d["execution"]["items"]), 5)
        self.assertEqual(len(d["questions_open"]), 2)
        self.assertTrue(d["questions_open"][0]["blocking"])
        self.assertEqual(d["questions_open"][0]["asks_count"], 2)
        self.assertEqual(d["questions_open"][1]["suggest_close"]["message_id"], "m_42")
        self.assertEqual(len(d["questions_closed_auto"]), 1)
        self.assertEqual(d["questions_summary"]["open"], 2)
        self.assertEqual(d["needs_you_count"]["total"], 4)
        self.assertEqual(d["waiting_you"], 4)
        kinds = {it["kind"] for it in d["needs_you_items"]}
        self.assertEqual(kinds, {"limit", "action"})
        self.assertEqual(len(d["limits"]), 1)
        self.assertEqual(d["limits"][0]["provider"], "OpenRouter")
        self.assertEqual(len(d["blocked_waiting"]), 1)
        self.assertTrue(d["blocked_waiting"][0]["done_button"])
        self.assertEqual(d["blocked_waiting"][0]["who"], "owner")
        limit = next(it for it in d["needs_you_items"] if it["kind"] == "limit")
        self.assertTrue(limit["change_model"])
        self.assertIn("OpenRouter", limit["title"])
        action = next(it for it in d["needs_you_items"] if it["kind"] == "action")
        self.assertTrue(action["done_button"])
        self.assertEqual(action["who"], "owner")

    def test_subtask_detail_and_breadcrumbs_fields(self):
        d = self._get("/api/requests/t_b38a0003")
        self.assertEqual(d["parent_id"], ROOT_RID)
        self.assertEqual(d["parent"]["id"], ROOT_RID)
        self.assertEqual(d["kind"], "subtask")
        self.assertTrue(d["questions_open"] == [])
        self.assertTrue(d["needs_you_items"])

    def test_interrupted_and_resume_idempotent(self):
        data = self._get("/api/rooms/cafe/interrupted")
        self.assertEqual(data["count"], 1)
        self.assertEqual(data["items"][0]["root_id"], ROOT_RID)
        self.assertTrue(data["items"][0]["cards"][0]["pid_dead"])
        first = self._post("/api/requests/%s/resume" % ROOT_RID)
        self.assertEqual(first["resumed"], 1)
        after = self._get("/api/rooms/cafe/interrupted")
        self.assertEqual(after["count"], 0)
        again = self._post("/api/requests/%s/resume" % ROOT_RID)
        self.assertEqual(again["resumed"], 0)
        self.assertTrue(again.get("already"))

    def test_question_reopen_and_confirm_close(self):
        before = self._get("/api/requests/" + ROOT_RID)
        closed_id = before["questions_closed_auto"][0]["id"]
        reopened = self._post("/api/requests/%s/questions/%s/reopen" % (ROOT_RID, closed_id), {})
        self.assertTrue(reopened["ok"])
        after = self._get("/api/requests/" + ROOT_RID)
        ids = {q["id"] for q in after["questions_open"]}
        self.assertIn(closed_id, ids)
        self.assertEqual(after["questions_summary"]["open"], 3)
        # «похоже, ответ уже дан — закрыть?»
        qid = "q_w38_02"
        closed = self._post("/api/requests/%s/questions/%s/confirm-close" % (ROOT_RID, qid),
                            {"message_id": "m_42"})
        self.assertTrue(closed["ok"])
        final = self._get("/api/requests/" + ROOT_RID)
        self.assertNotIn(qid, {q["id"] for q in final["questions_open"]})
        self.assertTrue(any(x["id"] == qid for x in final["questions_closed_auto"]))
        self.assertEqual(final["questions_summary"]["open"], 2)

    def test_generic_detail_gets_new_contract_fields(self):
        d = self._get("/api/requests/t_9f3c2a10")
        self.assertIsInstance(d["questions_open"], list)
        self.assertIsInstance(d["questions_closed_auto"], list)
        self.assertIn("questions_summary", d)
        self.assertIn("needs_you_items", d)
        self.assertIn("waiting_you", d)
        self.assertTrue(d.get("stage_reason"))


if __name__ == "__main__":
    unittest.main()
