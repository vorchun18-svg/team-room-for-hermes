# -*- coding: utf-8 -*-
"""Волна 38: счётчики «ждёт вас / заблокировано» без тупиков (tools/check_dead_ends.py).

Боевой случай 1 ([razrabotka] t_61c42d44): заблокированная подзадача-сирота K2
считалась в ``needs_you_count.blocked``/``blocked_waiting``, но её не было в
``detail.tree`` — старая проверка считала только дерево и видела расхождение.

Боевой случай 2 ([cafe] t_65238442): задача принята (заморожена) — счётчик и список
уже 0, а ``tree`` всё ещё нёс blocked-узел с кнопками; клиент рисовал «Сделано»,
которое сервер отклонял 409 ``request_accepted``.

Проверяем:
* проверка считает blocked-карточки из дерева, подзадач проекта (K2) и лимитов (K5),
  требует рабочее действие у каждого вида и сверяет счётчик со списком;
* у замороженной (принятой/архивной) задачи заблокированные карточки не «ждут»;
* серверная деталь K2-сироты и замороженной задачи проходит проверку без проблем.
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
if str(ROOT / "tools") not in sys.path:
    sys.path.insert(0, str(ROOT / "tools"))

import check_dead_ends as cde          # noqa: E402
from server import passports            # noqa: E402
from server import read_cache as cache_mod  # noqa: E402
from server import registry             # noqa: E402
from server import routes_today         # noqa: E402
from tests.helpers import Sandbox, SimAgents  # noqa: E402

ROOM_ID = "cafe"


def _counter(blocked=0, total=None, **extra):
    out = {"questions": 0, "decisions": 0, "approvals": 0, "steps": 0,
           "blocked": blocked}
    out.update(extra)
    out["total"] = (blocked + out["questions"] + out["decisions"]
                    + out["approvals"] + out["steps"]) if total is None else total
    return out


def _blocked_waiting(card_id, *, done_button=True, actions=None, kind="action"):
    item = {"id": card_id, "card_id": card_id, "kind": kind,
            "title": "Карточка ждёт ответа", "instruction": "Ответьте, что делать дальше",
            "who": "owner"}
    if done_button is not None:
        item["done_button"] = done_button
    if actions is not None:
        item["actions"] = actions
    return item


class CheckerBlockedSourcesTest(unittest.TestCase):
    """Проверка понимает K2-подзадачи и K5-лимиты и требует действие."""

    def _subtask_detail(self, **over):
        detail = {
            "id": "t_root1", "status": "done",
            "subtasks": [{"id": "t_sub1", "title": "1.5 Копия и git bundle",
                          "status": "blocked",
                          "blocked": {"kind": "needs_input", "reason": "ждёт вашего ответа",
                                      "who_unblocks": "owner"}}],
            "blocked_waiting": [_blocked_waiting("t_sub1")],
            "needs_you_blocked": 1,
            "needs_you_count": _counter(blocked=1),
        }
        detail.update(over)
        return detail

    def test_healthy_subtask_blocked_passes_and_is_counted(self):
        self.assertEqual(cde.check_detail(self._subtask_detail(), "t_root1"), [])

    def test_subtask_blocked_without_action_is_dead_end(self):
        detail = self._subtask_detail(blocked_waiting=[])
        found = cde.check_detail(detail, "t_root2")
        self.assertTrue([p for p in found if p["kind"] == "action"
                         and "подзадача" in p["why"]], found)
        self.assertTrue([p for p in found if p["kind"] == "blocked-counter"], found)

    def test_subtask_blocked_not_counted_is_counter_problem(self):
        detail = self._subtask_detail(needs_you_count=_counter(blocked=0),
                                      needs_you_blocked=1)
        found = cde.check_detail(detail, "t_root3")
        self.assertTrue([p for p in found if p["kind"] == "counter"
                         and "blocked" in p["why"]], found)
        self.assertTrue([p for p in found if p["kind"] == "counter"
                         and "итог счётчика" in p["why"]], found)

    def test_limit_item_requires_change_model_action(self):
        base = {"id": "t_limroot", "status": "working",
                "limits": [{"id": "limit:t_lim1", "card_id": "t_lim1", "kind": "limit",
                            "title": "tester остановлен: кончился лимит провайдера OpenRouter",
                            "change_model": True}],
                "needs_you_count": _counter(blocked=1)}
        self.assertEqual(cde.check_detail(base, "t_limroot"), [])
        dead = dict(base, limits=[dict(base["limits"][0], change_model=False)])
        found = cde.check_detail(dead, "t_limdead")
        self.assertTrue([p for p in found if p["kind"] == "limit"
                         and "Сменить модель" in p["why"]], found)
        no_card = dict(base, limits=[dict(base["limits"][0], card_id="")])
        found = cde.check_detail(no_card, "t_limnocard")
        self.assertTrue([p for p in found if p["kind"] == "limit"
                         and "карточки" in p["why"]], found)

    def test_limit_and_blocked_same_card_counted_once(self):
        detail = {
            "id": "t_mix", "status": "working",
            "tree": [{"id": "t_lim1", "status": "blocked", "title": "Прогон тестов",
                      "actions": [{"id": "resume"}, {"id": "instruct"},
                                  {"id": "model"}, {"id": "dismiss"}]}],
            "limits": [{"id": "limit:t_lim1", "card_id": "t_lim1", "kind": "limit",
                        "title": "tester остановлен", "change_model": True}],
            "blocked_waiting": [],
            "needs_you_blocked": 0,
            "needs_you_count": _counter(blocked=1),
        }
        self.assertEqual(cde.check_detail(detail, "t_mix"), [])

    def test_mixed_tree_subtask_limit_are_all_three(self):
        detail = {
            "id": "t_all", "status": "working",
            "tree": [{"id": "t_card1", "status": "blocked", "title": "Карточка дерева",
                      "needs_you": True,
                      "actions": [{"id": "resume"}, {"id": "instruct"},
                                  {"id": "model"}, {"id": "reassign"}, {"id": "dismiss"}]}],
            "subtasks": [{"id": "t_sub1", "title": "Подзадача-сирота", "status": "blocked",
                          "blocked": {"kind": "needs_input", "reason": "UAC",
                                      "who_unblocks": "owner"}}],
            "limits": [{"id": "limit:t_lim1", "card_id": "t_lim1", "kind": "limit",
                        "title": "tester остановлен", "change_model": True}],
            "blocked_waiting": [_blocked_waiting("t_card1"), _blocked_waiting("t_sub1")],
            "needs_you_blocked": 2,
            "needs_you_count": _counter(blocked=3),
        }
        self.assertEqual(cde.check_detail(detail, "t_all"), [])

    def test_accepted_frozen_with_waiting_blocked_is_caught(self):
        detail = {
            "id": "t_acc1", "status": "done", "accepted": True,
            "tree": [{"id": "t_card1", "status": "blocked", "title": "Сверка",
                      "needs_you": True,
                      "actions": [{"id": "resume"}, {"id": "instruct"}]}],
            "blocked_waiting": [_blocked_waiting("t_card1")],
            "needs_you_blocked": 1,
            "needs_you_count": _counter(blocked=0),
        }
        found = cde.check_detail(detail, "t_acc1")
        self.assertTrue([p for p in found if p["kind"] == "blocked"
                         and "заморожена" in p["why"]], found)
        self.assertTrue([p for p in found if p["kind"] == "blocked-counter"], found)

    def test_accepted_frozen_cleared_passes(self):
        detail = {
            "id": "t_acc2", "status": "done", "accepted": True, "needs_you": False,
            "tree": [{"id": "t_card1", "status": "blocked", "title": "Сверка",
                      "needs_you": False, "actions": []}],
            "blocked_waiting": [], "limits": [],
            "needs_you_blocked": 0,
            "needs_you_count": _counter(blocked=0),
        }
        self.assertEqual(cde.check_detail(detail, "t_acc2"), [])


class SandboxCase(unittest.TestCase):
    """Песочница: настоящая деталь из приложения."""

    @classmethod
    def setUpClass(cls):
        cls._stack = contextlib.ExitStack()
        cls.sb = cls._stack.enter_context(Sandbox())
        cls.cfg = cls.sb.cfg
        from server import app as app_mod
        cls.app = app_mod.App(cls.cfg, port=0)
        cls.app.call("rooms", "seed_defaults", ((cls.cfg,), {}))
        cls.room = cls.app._room(ROOM_ID)
        cls.sa = SimAgents(cls.sb)

    @classmethod
    def tearDownClass(cls):
        cls._stack.close()


class OrphanBlockedDetailTest(SandboxCase):
    """K2-сирота: blocked-подзадача вне дерева, но в счётчике и с действием."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.root = cls.sa.card("Проект: установка", "team-director", status="done",
                               tenant="room:cafe", created_by="Комната команды")
        cls.rec = {"root_id": cls.root, "title": "Проект: установка", "text": "Поставить",
                   "created_at": 1793000000, "kind": "root", "extra_cards": [],
                   "critic": False, "answers": {}}
        registry.add_request(cls.cfg, ROOM_ID, cls.rec)
        cls.blocked = cls.sa.card("E-1 Окружение: UAC", "coder", status="todo",
                                  tenant="room:cafe", created_by="team-director")
        con = cls.sa.connect()
        try:
            con.execute("UPDATE tasks SET status='blocked', block_kind='needs_input', "
                        "last_failure_error=? WHERE id=?",
                        ("Нужно окно UAC и перезагрузка", cls.blocked))
            con.commit()
        finally:
            con.close()

    def setUp(self):
        cache_mod.invalidate()

    def test_detail_counts_orphan_blocked_and_passes_checker(self):
        status, detail, _headers = self.app.h_request_get({}, {}, self.root)
        self.assertEqual(status, 200)
        self.assertEqual(detail["needs_you_count"]["blocked"], 1)
        self.assertEqual(detail["waiting_you"], 1)
        waiting = {x["card_id"]: x for x in detail["blocked_waiting"]}
        self.assertIn(self.blocked, waiting)
        self.assertEqual(waiting[self.blocked]["kind"], "action")
        self.assertTrue(waiting[self.blocked]["done_button"])
        self.assertEqual(detail["tree"] and [
            n for n in detail["tree"] if n.get("id") == self.blocked], [],
            "сирота не в дереве — проверка обязана видеть её из blocked_waiting/subtasks")
        self.assertEqual(cde.check_detail(detail, self.root), [])
        items = routes_today.waiting_items(self.app, self.room, self.rec)
        action = next(i for i in items if i.get("card_id") == self.blocked)
        self.assertEqual(action["kind"], "action")
        self.assertTrue(action["done_button"])
        # действие «Сделано» ведёт в unblock и карточка принадлежит задаче
        owned = self.app._tree_ids(self.room, self.rec, self.root)
        self.assertIn(self.blocked, owned)


class AcceptedFreezeDetailTest(SandboxCase):
    """Принятая задача: blocked-карточка больше не «ждёт вас» ни в дереве, ни в списке."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.root = cls.sa.card("Проект: доставка", "team-director", status="done",
                               tenant="room:cafe", created_by="Комната команды")
        cls.rec = {"root_id": cls.root, "title": "Проект: доставка", "text": "Доставить",
                   "created_at": 1793000000, "kind": "root", "extra_cards": [],
                   "critic": False, "answers": {}}
        registry.add_request(cls.cfg, ROOM_ID, cls.rec)
        cls.card = cls.sa.card("1.2 Упаковка", "coder", status="blocked",
                               tenant="room:cafe", created_by="team-director",
                               parent=cls.root)
        con = cls.sa.connect()
        try:
            con.execute("UPDATE tasks SET block_kind='needs_input', last_failure_error=? "
                        "WHERE id=?", ("Ждём «да» на удаление старых файлов", cls.card))
            con.commit()
        finally:
            con.close()

    def setUp(self):
        cache_mod.invalidate()

    def test_before_accept_blocked_waits_then_after_accept_frozen(self):
        _st, before, _h = self.app.h_request_get({}, {}, self.root)
        self.assertFalse(before.get("accepted"))
        self.assertEqual(before["needs_you_count"]["blocked"], 1)
        self.assertEqual(cde.check_detail(before, self.root), [])
        passports.accept(self.cfg, self.room, self.rec, self.root,
                         by="mikhail", passport={"title": "Проект: доставка"})
        cache_mod.invalidate()
        _st, after, _h = self.app.h_request_get({}, {}, self.root)
        self.assertTrue(after.get("accepted"))
        self.assertFalse(after.get("needs_you"))
        self.assertEqual(after["needs_you_count"]["blocked"], 0)
        self.assertEqual(after["needs_you_count"]["total"], 0)
        self.assertEqual(after["needs_you_blocked"], 0)
        self.assertEqual(after["blocked_waiting"], [])
        self.assertEqual(after["limits"], [])
        node = next(n for n in after["tree"] if n.get("id") == self.card)
        self.assertEqual(node["status"], "blocked")
        self.assertFalse(node.get("needs_you"))
        self.assertEqual(node.get("actions"), [])
        self.assertEqual(cde.check_detail(after, self.root), [])
        self.assertEqual(routes_today.waiting_items(self.app, self.room, self.rec), [])


if __name__ == "__main__":
    unittest.main()
