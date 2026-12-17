# -*- coding: utf-8 -*-
"""Волна 38, критик: сквозные регрессии, найденные при приёмке (клиент+сервер).

Проверяем исправленные дефекты:
* открытие подзадачи не заводит её в реестр как корень (граф и счётчики целы);
* связи task_links между сиротами не сплющиваются; подзадача показывает свои
  подзадачи, а не чужих сирот комнаты;
* K5: заблокированные/лимитные подзадачи-сироты видны владельцу и принадлежат
  задаче для действия «Сделано» (unblock);
* привратник K3: скрытые вопросы не считаются в questions_summary/needs_you_count/
  stage_hint, доска и страница показывают одно число и причину;
* K1: ручной перевод в «На проверке» без ложного предупреждения, принятие с
  подтверждением, непринятая задача остаётся «В работе»;
* подзадачи: done → колонка «Готово» (как в контракте мока P3), blocked — причина
  «ждёт вашего ответа», а не «ТЗ не согласовано».

Данные нейтральные (кофейня/химчистка), песочница ``tests.helpers.Sandbox``.
"""
from __future__ import annotations

import contextlib
import json
import sys
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from server import engine_write_guard as guard_mod   # noqa: E402
from server import projects as projects_mod          # noqa: E402
from server import registry                          # noqa: E402
from server import routes_today                      # noqa: E402
from server import read_cache as cache_mod           # noqa: E402
from server import task_spec                         # noqa: E402
from tests.helpers import Sandbox, SimAgents         # noqa: E402

ROOM_ID = "cafe"
GOOD_Q = "Доставка на старте: самовывоз или сразу курьер по городу?"
GOOD_WHY = "От этого зависит цена доставки в прайсе."


def _app_with_sandbox(test_cls):
    test_cls._stack = contextlib.ExitStack()
    test_cls.sb = test_cls._stack.enter_context(Sandbox())
    test_cls.cfg = test_cls.sb.cfg
    from server import app as app_mod
    test_cls.app = app_mod.App(test_cls.cfg, port=0)
    test_cls.app.call("rooms", "seed_defaults", ((test_cls.cfg,), {}))
    test_cls.room = test_cls.app._room(ROOM_ID)
    test_cls.sa = SimAgents(test_cls.sb)


def _approve_spec(cfg, rid):
    store = task_spec.load(cfg, rid) or {"rid": rid}
    store.update({"version": 1, "title": "ТЗ", "items": [{"id": "i1", "text": "Пункт"}],
                  "approved_at": int(time.time()), "source_sig": "test"})
    task_spec.save(cfg, store)


class SubtaskGraphTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        _app_with_sandbox(cls)
        cls.root = cls.sa.card("Проект: меню кофейни", "team-director", status="done",
                               tenant="room:cafe", created_by="Комната команды")
        registry.add_request(cls.cfg, ROOM_ID, {
            "root_id": cls.root, "title": "Проект: меню кофейни", "text": "Собрать меню",
            "created_at": 1793000000, "kind": "root"})
        # Потерянная ветка: A (сирота) → B (связана с A через task_links).
        cls.a = cls.sa.card("1.1 Рецептура", "coder", status="done",
                            tenant="room:cafe", created_by="team-director")
        cls.b = cls.sa.card("1.1.1 Сироп", "coder", status="done",
                            tenant="room:cafe", created_by="team-director", parent=cls.a)
        # Ещё одна независимая сирота.
        cls.c = cls.sa.card("1.2 Витрина", "coder", status="todo",
                            tenant="room:cafe", created_by="team-director")

    def setUp(self):
        cache_mod.invalidate()

    def test_01_subtask_open_does_not_register_root_and_keeps_graph(self):
        before = len(registry.list_requests(self.cfg, ROOM_ID, limit=500) or [])
        status, sub_detail, _headers = self.app.h_request_get({}, {}, self.b)
        self.assertEqual(status, 200)
        self.assertEqual(sub_detail["parent"]["id"], self.a, "родитель B — A по task_links")
        self.assertEqual(sub_detail["subtasks"], [], "у B нет своих подзадач")
        self.assertEqual(sub_detail["kind"], "subtask")
        after = len(registry.list_requests(self.cfg, ROOM_ID, limit=500) or [])
        self.assertEqual(after, before, "открытие подзадачи не добавляет запись в реестр")
        _st, detail, _h = self.app.h_request_get({}, {}, self.root)
        by_id = {s["id"]: s for s in detail["subtasks"]}
        self.assertEqual(set(by_id), {self.a, self.b, self.c})
        self.assertEqual(by_id[self.b]["parent_id"], self.a, "иерархия task_links сохранена")
        self.assertEqual(by_id[self.a]["parent_id"], self.root)
        self.assertEqual(by_id[self.c]["parent_id"], self.root)
        self.assertEqual(detail["subtasks_summary"]["total"], 3)

    def test_02_subtask_page_shows_only_own_children(self):
        status, a_detail, _h = self.app.h_request_get({}, {}, self.a)
        self.assertEqual(status, 200)
        self.assertEqual(a_detail["parent"]["id"], self.root)
        self.assertEqual({s["id"] for s in a_detail["subtasks"]}, {self.b})
        self.assertEqual(a_detail["subtasks_summary"]["total"], 1)

    def test_03_orphan_candidates_report_all_but_attach_only_roots(self):
        res = projects_mod.adopt_orphans(self.cfg, self.room, self.root, dry_run=True)
        by_id = {x["id"]: x for x in res["candidates"]}
        self.assertEqual(set(by_id), {self.a, self.b, self.c})
        self.assertTrue(by_id[self.a]["attach"])
        self.assertTrue(by_id[self.c]["attach"])
        self.assertFalse(by_id[self.b]["attach"], "B приедет через родителя A")
        self.assertEqual(res["count"], 3)


class ReversedLinksTest(unittest.TestCase):
    """Старые доски (cafe/fn): task_links записаны child→root — граф не ломается."""

    @classmethod
    def setUpClass(cls):
        _app_with_sandbox(cls)
        cls.root = cls.sa.card("Проект: старая доска", "team-director", status="done",
                               tenant="room:cafe", created_by="Комната команды")
        registry.add_request(cls.cfg, ROOM_ID, {
            "root_id": cls.root, "title": "Проект: старая доска", "text": "Старые связи",
            "created_at": 1793000000, "kind": "root"})
        cls.k1 = cls.sa.card("1.1 Старый ребёнок", "coder", status="done",
                             tenant="room:cafe", created_by="team-director")
        cls.k2 = cls.sa.card("1.2 Второй ребёнок", "coder", status="done",
                             tenant="room:cafe", created_by="team-director")
        import sqlite3
        con = sqlite3.connect(str(cls.sb.db), timeout=15)
        try:
            # Обратный порядок колонок, как в старых демо-данных: (ребёнок, корень).
            con.execute("INSERT OR IGNORE INTO task_links (parent_id, child_id) VALUES (?,?)",
                        (cls.k1, cls.root))
            con.execute("INSERT OR IGNORE INTO task_links (parent_id, child_id) VALUES (?,?)",
                        (cls.root, cls.k2))
            con.commit()
        finally:
            con.close()

    def test_01_root_stays_root_and_children_visible(self):
        cache_mod.invalidate()
        status, detail, _h = self.app.h_request_get({}, {}, self.root)
        self.assertEqual(status, 200)
        self.assertEqual(detail["kind"], "root")
        self.assertIsNone(detail["parent_id"])
        self.assertEqual({s["id"] for s in detail["subtasks"]}, {self.k1, self.k2})
        _st, k1, _h = self.app.h_request_get({}, {}, self.k1)
        self.assertEqual(k1["kind"], "subtask")
        self.assertEqual(k1["parent"]["id"], self.root)


class GateCountsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        _app_with_sandbox(cls)

    def setUp(self):
        cache_mod.invalidate()

    def _root_with_questions(self, questions):
        rid = self.sa.card("Задача: меню", "team-director", status="running",
                           tenant="room:cafe")
        registry.add_request(self.cfg, ROOM_ID, {
            "root_id": rid, "title": "Задача: меню", "text": "Собрать меню",
            "created_at": 1793000000, "kind": "root"})
        metadata = {"open_questions": questions, "next_steps": [], "stage": {"phases": []}}
        self.sa.finish(rid, "Нужны ответы.", metadata)
        return rid

    def test_01_unclear_hidden_question_not_counted_anywhere(self):
        rid = self._root_with_questions([
            {"text": "Как в п. 3 делаем доставку?"},                 # нет why → returned
            {"text": GOOD_Q, "why": GOOD_WHY, "blocking": True},    # видимый
        ])
        _st, detail, _h = self.app.h_request_get({}, {}, rid)
        self.assertEqual(len(detail["questions_open"]), 1)
        self.assertEqual(detail["questions_summary"]["open"], 1)
        self.assertEqual(detail["questions_summary"]["blocking"], 1)
        self.assertEqual(detail["needs_you_count"]["questions"], 1)
        old_hidden = [q for q in detail["open_questions"] if q.get("gate_hidden")]
        self.assertEqual(len(old_hidden), 1)
        self.assertFalse(old_hidden[0].get("needs_you"))
        self.assertNotIn("ждёт вашего ответа", detail["stage_hint"] or "")
        _st, board, _h = self.app.h_room_tasks({}, {}, ROOM_ID)
        row = {t["id"]: t for t in board["tasks"]}[rid]
        self.assertEqual(row["stage_reason"], detail["stage_reason"])
        self.assertEqual(row["waiting_count"], detail["waiting_you"])
        self.assertEqual(row["waiting_count"], 1)

    def test_02_only_unclear_question_does_not_block_review(self):
        rid = self._root_with_questions([{"text": "Как в п. 3 делаем доставку?"}])
        _approve_spec(self.cfg, rid)
        _st, detail, _h = self.app.h_request_get({}, {}, rid)
        self.assertEqual(detail["questions_open"], [])
        self.assertEqual(detail["questions_summary"]["open"], 0)
        self.assertEqual(detail["questions_summary"]["blocking"], 0)
        self.assertEqual(detail["needs_you_count"]["questions"], 0)
        self.assertEqual(detail["board_column"], "review")
        self.assertEqual(detail["stage_hint"], "")
        _st, board, _h = self.app.h_room_tasks({}, {}, ROOM_ID)
        row = {t["id"]: t for t in board["tasks"]}[rid]
        self.assertEqual(row["column"], "review")
        self.assertEqual(row["stage_reason"], detail["stage_reason"])


class SubtaskK5Test(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        _app_with_sandbox(cls)
        cls.root = cls.sa.card("Проект: установка", "team-director", status="running",
                               tenant="room:cafe", created_by="Комната команды")
        cls.rec = {"root_id": cls.root, "title": "Проект: установка", "text": "Поставить",
                   "created_at": 1793000000, "kind": "root", "extra_cards": [],
                   "critic": False, "answers": {}}
        registry.add_request(cls.cfg, ROOM_ID, cls.rec)
        # Сироты (без task_links к корню): блокировка UAC и остановка по лимиту.
        cls.blocked = cls.sa.card("E-1 Окружение: UAC", "coder", status="todo",
                                  tenant="room:cafe", created_by="team-director")
        cls.limited = cls.sa.card("3.2-a Прогон тестов", "tester", status="todo",
                                  tenant="room:cafe", created_by="team-director")
        con = cls.sa.connect()
        try:
            con.execute("UPDATE tasks SET status='blocked', block_kind='needs_input', "
                        "last_failure_error=? WHERE id=?",
                        ("Нужно окно UAC и перезагрузка", cls.blocked))
            con.execute("UPDATE tasks SET status='failed', model_override=?, "
                        "provider_override=? WHERE id=?",
                        ("anthropic/claude-haiku-5.5", "openrouter", cls.limited))
            now = int(time.time())
            con.execute("INSERT INTO task_runs (task_id, profile, status, outcome, started_at, "
                        "ended_at, error) VALUES (?,?,?,?,?,?,?)",
                        (cls.limited, "tester", "failed", "failed", now, now,
                         "HTTP 402: Prompt tokens limit exceeded: 18315 > 3304"))
            con.commit()
        finally:
            con.close()

    def test_01_orphan_blocked_and_limit_visible_in_detail_and_waiting(self):
        _st, detail, _h = self.app.h_request_get({}, {}, self.root)
        waiting = {x["card_id"]: x for x in detail["blocked_waiting"]}
        self.assertIn(self.blocked, waiting)
        self.assertTrue(waiting[self.blocked]["done_button"])
        self.assertIn("UAC", waiting[self.blocked]["instruction"])
        limits = {x["card_id"]: x for x in detail["limits"]}
        self.assertIn(self.limited, limits)
        self.assertEqual(limits[self.limited]["kind"], "limit")
        self.assertEqual(limits[self.limited]["provider"], "OpenRouter")
        self.assertTrue(limits[self.limited]["change_model"])
        self.assertEqual(detail["needs_you_count"]["blocked"], 2, "без двойного счёта")
        self.assertEqual(detail["waiting_you"], 2)
        items = routes_today.waiting_items(self.app, self.room, self.rec)
        self.assertEqual({i["kind"] for i in items}, {"action", "limit"})

    def test_02_blocked_subtask_owned_for_unblock_action(self):
        owned = self.app._tree_ids(self.room, self.rec, self.root)
        self.assertIn(self.blocked, owned)
        self.assertEqual(self.app._check_task_owned(self.room, self.rec, self.root, self.blocked),
                         self.blocked)
        self.assertTrue(guard_mod._project_owned(self.cfg, "team", self.root, self.blocked))
        self.assertTrue(guard_mod._project_owned(self.cfg, "team", self.root, self.limited))


class SubtaskLifecycleTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        _app_with_sandbox(cls)
        cls.root = cls.sa.card("Проект: доставка", "team-director", status="done",
                               tenant="room:cafe", created_by="Комната команды")
        registry.add_request(cls.cfg, ROOM_ID, {
            "root_id": cls.root, "title": "Проект: доставка", "text": "Запуск",
            "created_at": 1793000000, "kind": "root"})
        _approve_spec(cls.cfg, cls.root)
        cls.done_sub = cls.sa.card("1.1 Меню", "coder", status="done", tenant="room:cafe",
                                   created_by="team-director")
        cls.blocked_sub = cls.sa.card("1.2 Упаковка", "coder", status="blocked",
                                      tenant="room:cafe", created_by="team-director")
        con = cls.sa.connect()
        try:
            con.execute("UPDATE tasks SET block_kind='needs_input', last_failure_error=? "
                        "WHERE id=?", ("Ждём «да» на удаление старых файлов", cls.blocked_sub))
            con.commit()
        finally:
            con.close()

    def setUp(self):
        cache_mod.invalidate()

    def test_01_subtask_columns_and_reason_not_spec(self):
        _st, board, _h = self.app.h_room_tasks({}, {}, ROOM_ID)
        rows = {t["id"]: t for t in board["tasks"]}
        self.assertEqual(rows[self.done_sub]["column"], "done")
        self.assertEqual(rows[self.done_sub]["stage_reason"], "")
        self.assertEqual(rows[self.blocked_sub]["column"], "working")
        self.assertEqual(rows[self.blocked_sub]["stage_reason"], "ждёт вашего ответа: 1")
        self.assertNotIn("ТЗ не согласовано", rows[self.blocked_sub]["stage_reason"])
        # Корень проекта не принят человеком — остаётся «В работе» с причиной.
        self.assertEqual(rows[self.root]["column"], "working")
        self.assertIn("ждёт вашего ответа", rows[self.root]["stage_reason"])


class ManualReviewAcceptTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        _app_with_sandbox(cls)

    def setUp(self):
        cache_mod.invalidate()

    def test_01_manual_review_back_and_accept_with_confirm(self):
        rid = self.sa.card("Задача: срочно", "team-director", status="done",
                           tenant="room:cafe")
        registry.add_request(self.cfg, ROOM_ID, {
            "root_id": rid, "title": "Задача: срочно", "text": "Сделать",
            "created_at": 1793000000, "kind": "root", "answers": {}})
        _approve_spec(self.cfg, rid)
        self.sa.finish(rid, "Готово", {
            "open_questions": [{"text": GOOD_Q, "why": GOOD_WHY, "blocking": True}],
            "next_steps": [], "stage": {"phases": []}})
        # Не принятая задача — «В работе» (открытый вопрос блокирует проверку).
        _st, detail, _h = self.app.h_request_get({}, {}, rid)
        self.assertEqual(detail["board_column"], "working")
        cache_mod.invalidate()
        # Ручной перевод в «На проверке» — без ложного «доска не переставлена».
        status, res, _h = self.app.h_request_actions(
            {}, {"action": "move", "to": "review", "comment": "посмотрю сам"}, rid)
        self.assertEqual(status, 200, res)
        self.assertEqual(res.get("warnings") or [], [])
        self.assertEqual(res["board_column"], "review")
        cache_mod.invalidate()
        # Назад в работу — тоже без предупреждений.
        status, res2, _h = self.app.h_request_actions(
            {}, {"action": "move", "to": "working"}, rid)
        self.assertEqual(status, 200, res2)
        self.assertEqual(res2.get("warnings") or [], [])
        self.assertEqual(res2["board_column"], "working")
        # Снова на проверку; принятие с открытым вопросом — только с confirm.
        self.app.h_request_actions({}, {"action": "move", "to": "review"}, rid)
        from server.http_util import ApiError
        with self.assertRaises(ApiError) as ctx:
            self.app.h_request_actions({}, {"action": "move", "to": "done"}, rid)
        self.assertEqual(ctx.exception.status, 409)
        self.assertIn("needs_confirm", json.dumps(ctx.exception.payload(), ensure_ascii=False))
        status, acc, _h = self.app.h_request_actions(
            {}, {"action": "move", "to": "done", "confirm": True}, rid)
        self.assertEqual(status, 200, acc)
        self.assertTrue(acc.get("accepted"))
        self.assertEqual(acc.get("board_column"), "done")
        _st, detail2, _h = self.app.h_request_get({}, {}, rid)
        self.assertTrue(detail2["accepted"])
        self.assertEqual(detail2["board_column"], "done")
        self.assertEqual(detail2["needs_you_count"]["total"], 0)
        self.assertEqual(detail2["questions_open"], [])


if __name__ == "__main__":
    unittest.main()
