# -*- coding: utf-8 -*-
"""Волна 38, K5 / Д103, Д104, Д108 — что ждёт человека: действия, лимиты, «да».

Проверяем:
* заблокированная карточка ``blocked + needs_input`` → пункт ``kind:"action"`` с
  ``title/instruction/who:"owner"/card_id/done_button:true`` (и в детали
  ``blocked_waiting``, и в «Сегодня» через ``waiting_items``);
* остановка по лимиту/биллингу (rate_limited, exit_code 75, HTTP 402, Billing or
  credits exhausted, quota wall) → ``kind:"limit"`` с человеческим текстом,
  ``title`` «<профиль> остановлен: кончился лимит провайдера <провайдер>»,
  ``model/provider/change_model:true``;
* ``needs_you_count`` включает всё (лимиты — в ``blocked``), форма ключей прежняя;
* внешние действия (push/установка/удаление) — только по видимому «да» владельца
  (текст правила в модуле и docs/AUTORUN.md).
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

from server import autorun_policy as policy_mod  # noqa: E402
from server import routes_today as today_routes  # noqa: E402
from server import stale as stale_mod             # noqa: E402
from tests.helpers import Sandbox, SimAgents      # noqa: E402

ROOM_ID = "cafe"


class LimitDetectTest(unittest.TestCase):
    def _node(self, message, **over):
        node = {"id": "t_limit01", "title": "Тестер: прогон", "assignee": "tester",
                "status": "failed", "model_sent": {"provider": "openrouter",
                                                   "model": "anthropic/claude-haiku-5.5"},
                "error": {"code": "failed", "message": message},
                "runs": [{"error": message, "outcome": "failed"}], "model_label": ""}
        node.update(over)
        return node

    def test_http_402_gives_human_limit_item(self):
        detail = {"tree": [self._node(
            "HTTP 402: Prompt tokens limit exceeded: 18315 > 3304", runs=[])]}
        items = today_routes.detect_limits(detail)
        self.assertEqual(len(items), 1)
        item = items[0]
        self.assertEqual(item["kind"], "limit")
        self.assertTrue(item["change_model"])
        self.assertEqual(item["provider"], "OpenRouter")
        self.assertEqual(item["model"], "anthropic/claude-haiku-5.5")
        self.assertIn("tester остановлен: кончился лимит провайдера OpenRouter", item["title"])
        self.assertIn("Смените модель", item["text"])
        self.assertIn("Prompt tokens limit exceeded", item["text"])

    def test_other_limit_markers_detected(self):
        for message in ("rate_limited: retry later", "exit_code 75",
                        "Billing or credits exhausted", "quota wall",
                        "HTTP 402"):
            detail = {"tree": [self._node(message)]}
            self.assertEqual(len(today_routes.detect_limits(detail)), 1, message)

    def test_plain_error_is_not_limit_and_done_is_ignored(self):
        self.assertEqual(today_routes.detect_limits(
            {"tree": [self._node("ValueError: boom")]}), [])
        self.assertEqual(today_routes.detect_limits(
            {"tree": [self._node("HTTP 402", status="done")]}), [])

    def test_counts_include_limits_and_keep_shape(self):
        detail = {"open_questions": [], "decisions": [], "approvals": [], "next_steps": [],
                  "tree": [], "limits": [{"id": "limit:t1", "kind": "limit"}, {"id": "limit:t2"}]}
        counter = stale_mod.counts(detail)
        self.assertEqual(set(counter), {"questions", "decisions", "approvals", "steps",
                                        "blocked", "total"})
        self.assertEqual(counter["blocked"], 2)
        self.assertEqual(counter["total"], 2)


class NeedsYouSandboxTest(unittest.TestCase):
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
        cls.root = cls.sa.card("Проект: установка", "team-director", status="running",
                               tenant="room:cafe", created_by="Комната команды")
        cls.rec = {"root_id": cls.root, "title": "Проект: установка", "text": "Установить",
                   "created_at": 1793000000, "kind": "root", "extra_cards": [], "critic": False}
        registry.add_request(cls.cfg, ROOM_ID, cls.rec)
        cls.blocked = cls.sa.card("E-1 Окружение ПК: UAC", "coder", status="todo",
                                  tenant="room:cafe", parent=cls.root)
        cls.limited = cls.sa.card("3.2-a Прогон тестов", "tester", status="todo",
                                  tenant="room:cafe", parent=cls.root)
        cls._sql("UPDATE tasks SET status='blocked', block_kind='needs_input', "
                 "last_failure_error=? WHERE id=?",
                 ("Нужно окно UAC и перезагрузка", cls.blocked))
        cls._sql("UPDATE tasks SET status='failed', model_override=?, provider_override=? WHERE id=?",
                 ("anthropic/claude-haiku-5.5", "openrouter", cls.limited))
        now = int(time.time())
        con = cls.sa.connect()
        try:
            con.execute("INSERT INTO task_runs (task_id, profile, status, outcome, started_at, "
                        "ended_at, error) VALUES (?,?,?,?,?,?,?)",
                        (cls.limited, "tester", "failed", "failed", now, now,
                         "HTTP 402: Prompt tokens limit exceeded: 18315 > 3304"))
            con.commit()
        finally:
            con.close()

    @classmethod
    def _sql(cls, sql, params=()):
        con = cls.sa.connect()
        try:
            con.execute(sql, params)
            con.commit()
        finally:
            con.close()

    def test_detail_has_limit_and_action_items(self):
        status, detail, _headers = self.app.h_request_get({}, {}, self.root)
        self.assertEqual(status, 200)
        self.assertEqual(len(detail["limits"]), 1)
        limit = detail["limits"][0]
        self.assertEqual(limit["card_id"], self.limited)
        self.assertEqual(limit["kind"], "limit")
        self.assertEqual(limit["provider"], "OpenRouter")
        self.assertTrue(limit["change_model"])
        self.assertIn("кончился лимит провайдера OpenRouter", limit["title"])
        # заблокированная карточка — действие владельцу с инструкцией
        waiting = {item["id"]: item for item in detail["blocked_waiting"]}
        self.assertIn(self.blocked, waiting)
        action = waiting[self.blocked]
        self.assertEqual(action["kind"], "action")
        self.assertEqual(action["who"], "owner")
        self.assertTrue(action["done_button"])
        self.assertIn("UAC", action["instruction"])
        self.assertEqual(detail["needs_you_count"]["blocked"], 2)
        self.assertEqual(detail["waiting_you"], 2)

    def test_waiting_items_gives_action_and_limit_kinds(self):
        items = today_routes.waiting_items(self.app, self.room, self.rec)
        kinds = {item["kind"] for item in items}
        self.assertIn("action", kinds)
        self.assertIn("limit", kinds)
        action = next(i for i in items if i["kind"] == "action")
        self.assertEqual(action["card_id"], self.blocked)
        self.assertTrue(action["done_button"])
        self.assertEqual(action["who"], "owner")
        limit = next(i for i in items if i["kind"] == "limit")
        self.assertEqual(limit["card_id"], self.limited)
        self.assertTrue(limit["change_model"])
        self.assertIn("OpenRouter", limit["title"])

    def test_external_actions_rule_wording(self):
        text = policy_mod.EXTERNAL_ACTION_RULE
        for word in ("push", "установк", "удален", "«да»"):
            self.assertIn(word, text)
        doc = (ROOT / "docs" / "AUTORUN.md").read_text(encoding="utf-8")
        self.assertIn("видимого «да»", doc)
        self.assertIn("push", doc)


if __name__ == "__main__":
    unittest.main()
