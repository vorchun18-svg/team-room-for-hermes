# -*- coding: utf-8 -*-
"""Волна 38, K6 / Д105, Д118 — «замри» и политика автозапусков.

Проверяем:
* ``autorun_policy.may_autorun(cfg, room, rid, kind)`` → ``(bool, reason)`` для всех
  видов (svod_update, critic_round, final_check, clarification, summary);
* в review/done/archived — отказ; лимит частоты, отпечаток материала, ожидание без
  нового материала, лимит служебных карточек на реплику;
* все места автозапусков спрашивают политику: ``svod_live.tick``,
  ``critic_loop.run_step``, ``final_check.tick``, ``thread.post_message``;
* ``docs/AUTORUN.md`` и read-only ``GET /api/autorun`` отдают список правил.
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
from server import final_check as final_mod      # noqa: E402
from server import tasks_board as board_mod     # noqa: E402
from tests.helpers import Sandbox, SimAgents     # noqa: E402

ROOM_ID = "cafe"


def _detail(status="running", text="Ответ", **over):
    detail = {"id": "t_w38k6aa", "status": status, "spec": {"state": "approved"},
              "synthesis": {"version": 1, "at": 100, "text_md": text},
              "open_questions": [], "decisions": [], "next_steps": [], "thread": [],
              "tree": [{"id": "t_w38k6aa", "status": status, "role": "root"}]}
    detail.update(over)
    return detail


class AutorunPolicyTest(unittest.TestCase):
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
        cls.root = cls.sa.card("Проект: замри", "team-director", status="done",
                               tenant="room:cafe", created_by="Комната команды")
        registry.add_request(cls.cfg, ROOM_ID, {
            "root_id": cls.root, "title": "Проект: замри", "text": "Проверка",
            "created_at": 1793000000, "kind": "root"})

    def test_frozen_columns_deny_all_kinds(self):
        for status, accepted, archived, reason in (
                ("done", False, False, "frozen_review"),
                ("done", True, False, "frozen_done"),
                ("archived", False, False, "frozen_archived")):
            detail = _detail(status=status, id=self.root, accepted=accepted, archived=archived)
            for kind in policy_mod.KINDS:
                ok, why = policy_mod.may_autorun(self.cfg, self.room, self.root, kind,
                                                 detail=detail)
                self.assertFalse(ok, (kind, status))
                self.assertEqual(why, reason, (kind, status))

    def test_working_task_allows_and_respects_gap_and_hash(self):
        rid = "t_w38gap1"
        detail = _detail(status="running", text="Первый материал")
        self.assertEqual(policy_mod.may_autorun(self.cfg, self.room, rid, "svod_update",
                                                detail=detail, now=1000), (True, "ok"))
        policy_mod.record(self.cfg, self.room, rid, "svod_update", detail=detail, now=1000)
        ok, why = policy_mod.may_autorun(self.cfg, self.room, rid, "svod_update",
                                         detail=detail, now=1010)
        self.assertFalse(ok)
        self.assertEqual(why, "no_new_material")
        changed = _detail(status="running", text="Новый материал после ответа")
        ok, why = policy_mod.may_autorun(self.cfg, self.room, rid, "svod_update",
                                         detail=changed, now=1010)
        self.assertFalse(ok)
        self.assertEqual(why, "min_gap")
        ok, why = policy_mod.may_autorun(self.cfg, self.room, rid, "svod_update",
                                         detail=changed, now=1000 + 1801)
        self.assertTrue(ok)
        self.assertEqual(why, "ok")

    def test_waiting_answer_without_new_material_denied(self):
        rid = "t_w38wait1"
        detail = _detail(status="running",
                         open_questions=[{"id": "q1", "for": "mikhail", "text": "Срок?",
                                          "answered": False}])
        policy_mod.record(self.cfg, self.room, rid, "svod_update", detail=detail, now=2000)
        ok, why = policy_mod.may_autorun(self.cfg, self.room, rid, "svod_update",
                                         detail=detail, now=2100)
        self.assertFalse(ok)
        self.assertEqual(why, "waiting_answer_no_new_material")

    def test_reply_limit_and_final_check_material(self):
        rid = "t_w38rep1"
        detail = _detail(status="running", thread=[
            {"id": "c1", "author_kind": "mikhail", "author": "mikhail", "at": 500,
             "text": "Сделай меню"}])
        for _ in range(policy_mod.MAX_PER_REPLY):
            ok, _why = policy_mod.may_autorun(self.cfg, self.room, rid, "clarification",
                                              detail=detail, now=500)
            self.assertTrue(ok)
            policy_mod.record(self.cfg, self.room, rid, "clarification", detail=detail, now=500)
        ok, why = policy_mod.may_autorun(self.cfg, self.room, rid, "clarification",
                                         detail=detail, now=501)
        self.assertFalse(ok)
        self.assertEqual(why, "reply_limit")

        rid2 = "t_w38fc1"
        d2 = _detail(status="running", text="Свод v1")
        self.assertTrue(policy_mod.may_autorun(self.cfg, self.room, rid2, "final_check",
                                               detail=d2, now=100)[0])
        policy_mod.record(self.cfg, self.room, rid2, "final_check", detail=d2, now=100)
        ok, why = policy_mod.may_autorun(self.cfg, self.room, rid2, "final_check",
                                         detail=d2, now=100)
        self.assertFalse(ok)
        self.assertEqual(why, "no_spec_or_svod_change")

    def test_unknown_kind_and_summary_supported(self):
        self.assertEqual(policy_mod.may_autorun(self.cfg, self.room, "t_x", "nope",
                                                detail=_detail()), (False, "unknown_kind"))
        self.assertIn("summary", policy_mod.KINDS)
        ok, _why = policy_mod.may_autorun(self.cfg, self.room, "t_sum1", "summary",
                                          detail=_detail(status="running"))
        self.assertTrue(ok)


class AutorunIntegrationTest(unittest.TestCase):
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
        cls.root = cls.sa.card("Проект: не будить", "team-director", status="done",
                               tenant="room:cafe", created_by="Комната команды")
        registry.add_request(cls.cfg, ROOM_ID, {
            "root_id": cls.root, "title": "Проект: не будить", "text": "Проверка",
            "created_at": 1793000000, "kind": "root"})
        # согласованное ТЗ, нет открытых пунктов и подзадач → колонка review (замри)
        from server import task_spec
        store = task_spec.load(cls.cfg, cls.root) or {"rid": cls.root}
        store.update({"version": 1, "title": "ТЗ", "items": [{"id": "i1", "text": "Пункт"}],
                      "approved_at": int(time.time()), "source_sig": "test"})
        task_spec.save(cls.cfg, store)

    def _detail(self, **over):
        d = {"id": self.root, "status": "done", "spec": {"state": "approved"},
             "synthesis": {"state": "ready", "version": 1, "at": 100, "text_md": "Ответ"},
             "open_questions": [], "decisions": [], "next_steps": [], "thread": [],
             "tree": [{"id": self.root, "status": "done", "role": "root",
                       "title": "Проект", "finished_at": 100, "metadata": {}, "runs": []}]}
        d.update(over)
        return d

    def test_frozen_svod_critic_final_check_do_not_create(self):
        from server import critic_loop, svod_live
        fake_engine = type("E", (), {
            "create_child_card": lambda *a, **k: self.fail("автокарточка не должна создаваться"),
            "create_subtask_request": lambda *a, **k: self.fail("не должна"),
        })()
        orig = svod_live._engine
        svod_live._engine = lambda: fake_engine
        try:
            res = svod_live.tick(self.cfg, self.room, {"root_id": self.root},
                                 self._detail(), now=int(time.time()), since=0)
            self.assertEqual(res["action"], "none")
            self.assertEqual(res["reason"], "policy_frozen_review")
        finally:
            svod_live._engine = orig
        record = {"root_id": self.root, "critic": True, "adopted": False,
                  "extra_cards": [], "retargeted": True}
        critic_room = dict(self.room, orchestrator="team-director", critic="team-critic")
        steps = critic_loop.run_step(self.cfg, critic_room, record, self._detail())
        self.assertEqual(steps[0]["action"], "none")
        self.assertEqual(steps[0]["reason"], "policy_frozen_review")
        fc = final_mod.tick(self.cfg, self.room, self.root, detail=self._detail(),
                            engine=lambda *a: self.fail("не должна"), now=int(time.time()))
        self.assertFalse(fc["scheduled"])
        self.assertEqual(fc["reason"], "policy_frozen_review")

    def test_frozen_thread_message_does_not_create_note(self):
        from server import thread as thread_mod
        calls = []
        orig = (thread_mod.card_row, thread_mod._comment, thread_mod._create_note,
                thread_mod._lead, thread_mod.get_thread, thread_mod._last_comment_text,
                thread_mod._sync_vault)
        thread_mod.card_row = lambda cfg, board, rid: {"status": "done", "assignee": "team-director"}
        thread_mod._comment = lambda cfg, board, root, text: calls.append(("comment", root)) or 1
        thread_mod._create_note = lambda *a, **k: self.fail("карточка не создаётся в «замри»")
        thread_mod._lead = lambda room, row: "team-director"
        thread_mod.get_thread = lambda *a, **k: []
        thread_mod._last_comment_text = lambda *a, **k: {}
        thread_mod._sync_vault = lambda *a, **k: None
        try:
            res = thread_mod.post_message(self.cfg, self.room, self.root, "Новое сообщение")
            self.assertEqual(res.get("policy_blocked"), "frozen_review")
            self.assertIsNone(res.get("task_id"))
            self.assertIn("замерла", res.get("warning") or "")
            self.assertEqual(calls, [("comment", self.root)])
        finally:
            (thread_mod.card_row, thread_mod._comment, thread_mod._create_note,
             thread_mod._lead, thread_mod.get_thread, thread_mod._last_comment_text,
             thread_mod._sync_vault) = orig

    def test_autorun_docs_and_routes_read_only(self):
        self.assertTrue((ROOT / "docs" / "AUTORUN.md").is_file())
        status, payload, _headers = self.app.h_autorun({}, {})
        self.assertEqual(status, 200)
        kinds = {rule["kind"] for rule in payload["rules"]}
        self.assertEqual(kinds, set(policy_mod.KINDS))
        self.assertEqual(payload["max_per_reply"], policy_mod.MAX_PER_REPLY)
        self.assertIn("«да»", payload["external_action_rule"])
        status, room_payload, _headers = self.app.h_room_autorun({}, {}, ROOM_ID)
        self.assertEqual(status, 200)
        self.assertEqual(room_payload["room"], ROOM_ID)
        self.assertTrue(room_payload["rules"])


if __name__ == "__main__":
    unittest.main()
