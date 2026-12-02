# -*- coding: utf-8 -*-
"""W32-D — карта задачи (Д39): граф из данных, ручка API и пустой отчёт.

Почему именно эти проверки
--------------------------
Дефект 39: у задачи не было схемы — только «пустой отчёт», который выглядел как
ошибка «задача не найдена». Тест держит правила сборки карты (она строится
КОДОМ из данных задачи, без вызова модели) и оба признака готовности:

* узлы: задача, этапы, пункты плана, ветки, вопросы, решения, карточки, файлы;
* связи: родитель, зависимость, ответ, результат — все четыре вида;
* контракт: `{nodes: [{id, kind, title, status, ref}], edges: [{from, to, kind}]}`;
* пустая и битая деталь дают карту из одной задачи и `empty: True` (клиент
  объяснит, а не покажет пустоту);
* маршрут `GET /api/requests/{id}/map` объявлен ровно один раз и отвечает 200;
* пустой отчёт (0 блоков) — свой код `report_empty` и точная причина, а не
  общая «задача не найдена».

Данные вымышленные (кофейня, химчистка). Модели не вызываются, доска не
трогается.

    python -m unittest tests.test_task_map -v
"""
from __future__ import annotations

import contextlib
import os
import sys
import unittest
from pathlib import Path

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from server import reports, task_map  # noqa: E402
from server.http_util import ApiError  # noqa: E402

RID = "t_a1b2c3d4"


def detail(**kwargs) -> dict:
    base = {
        "id": RID,
        "title": "Проверить канал доставки и смету",
        "title_short": "Проверить канал доставки",
        "status": "working",
        "next_steps": [
            {"id": "ns_1", "text": "Свести котировки двух перевозчиков", "state": "open",
             "owner": "team-a"},
            {"id": "ns_2", "text": "Согласовать окно доставки", "state": "done"},
        ],
        "open_questions": [
            {"id": "q_1", "text": "Какой канал берём первым?", "for": "human"},
            {"id": "q_2", "text": "Кто платит за срочность?", "answered": True,
             "answer": "Считаем в смете"},
        ],
        "decisions": [
            {"id": "d_1", "text": "Работаем с двумя перевозчиками", "status": "accepted"},
            {"id": "d_2", "text": "Своя доставка", "status": "rejected"},
        ],
        "tree": [
            {"id": RID, "title": "Корень", "role": "orchestrator", "status": "working"},
            {"id": "t_bb000001", "title": "Свести котировки", "role": "worker", "status": "done",
             "parent_ids": [RID]},
            {"id": "t_bb000002", "title": "Смета срочности", "role": "worker", "status": "running",
             "parent_ids": ["t_bb000001"]},
        ],
        "artifacts": [
            {"kind": "md", "title": "quotes.md", "path": "data/materials/cafe/quotes.md",
             "state": "ok", "exists": True},
            {"kind": "folder", "title": "Сметы", "items": [
                {"kind": "xlsx", "title": "estimate.xlsx",
                 "path": "data/materials/cafe/estimate.xlsx", "state": "missing", "exists": False},
            ]},
        ],
    }
    base.update(kwargs)
    return base


def plan() -> dict:
    return {
        "state": "discussing",
        "items": [
            {"id": "p1", "text": "Свести котировки", "kind": "step", "status": "agreed"},
            {"id": "p2", "text": "Проверить страховку", "kind": "risk", "status": "disputed",
             "needs_material": True},
        ],
        "branches": [
            {"id": "b1", "title": "Своя доставка", "status": "accepted", "task_id": "t_bb000002"},
            {"id": "b2", "title": "Подрядчик на срочность", "status": "proposed"},
        ],
    }


class TestNodes(unittest.TestCase):
    """Узлы: все части задачи попадают на карту, дублей нет."""

    def test_all_kinds_present(self):
        card = task_map.build_map(detail(), rid=RID, plan=plan())
        kinds = {n["kind"] for n in card["nodes"]}
        self.assertEqual(kinds, {"task", "step", "plan_item", "branch", "question",
                                 "decision", "child", "file"})

    def test_contract_fields(self):
        card = task_map.build_map(detail(), rid=RID)
        for node in card["nodes"]:
            # W33-M (K4): к контракту волны 32 добавлены summary и координаты
            # серверной раскладки; старые ключи остаются на месте.
            self.assertTrue({"id", "kind", "title", "status", "ref",
                             "summary", "x", "y", "w", "h"} <= set(node))
            self.assertTrue(node["id"] and node["kind"] and node["title"])
            self.assertIsInstance(node["ref"], dict)
            self.assertIsInstance(node["summary"], str)
            self.assertIsInstance(node["x"], int)
            self.assertIsInstance(node["y"], int)
        for edge in card["edges"]:
            self.assertEqual(set(edge), {"from", "to", "kind"})
            self.assertIn(edge["kind"], task_map.EDGE_KINDS)

    def test_root_node_first_and_titled(self):
        card = task_map.build_map(detail(), rid=RID)
        root = card["nodes"][0]
        self.assertEqual(root["kind"], "task")
        self.assertEqual(root["id"], "task:" + RID)
        self.assertEqual(root["status"], "working")
        self.assertEqual(root["ref"]["type"], "request")

    def test_ids_are_unique_and_svg_safe(self):
        data = detail()
        data["next_steps"].append({"id": "ns 1/../x", "text": "Странный шаг"})
        card = task_map.build_map(data, rid=RID)
        ids = [n["id"] for n in card["nodes"]]
        self.assertEqual(len(ids), len(set(ids)))
        for nid in ids:
            self.assertNotIn("/", nid)
            self.assertNotIn(" ", nid)
            self.assertNotIn("..", nid)

    def test_plan_nodes_follow_contract(self):
        card = task_map.build_map(detail(), rid=RID, plan=plan())
        items = [n for n in card["nodes"] if n["kind"] == "plan_item"]
        self.assertEqual({n["status"] for n in items}, {"agreed", "disputed"})
        self.assertEqual([n["ref"]["item_kind"] for n in items], ["step", "risk"])
        need = next(n for n in items if n["ref"]["id"] == "p2")
        self.assertTrue(need["ref"].get("needs_material"))
        branches = [n for n in card["nodes"] if n["kind"] == "branch"]
        self.assertEqual({n["status"] for n in branches}, {"accepted", "proposed"})

    def test_plan_absent_is_not_an_error(self):
        card = task_map.build_map(detail(), rid=RID)
        self.assertFalse([n for n in card["nodes"] if n["kind"] in ("plan_item", "branch")])
        self.assertFalse(card["empty"])

    def test_file_ids_do_not_repeat_paths(self):
        card = task_map.build_map(detail(), rid=RID)
        files = [n for n in card["nodes"] if n["kind"] == "file"]
        self.assertEqual(len(files), 2)               # папка раскрыта, не потеряна
        for node in files:
            self.assertTrue(node["id"].startswith("file:"))
            self.assertNotIn("/", node["id"])
        self.assertEqual({n["status"] for n in files}, {"ok", "missing"})

    def test_file_limit(self):
        data = detail()
        data["artifacts"] = [{"title": "f%d.md" % i, "path": "data/m/%d.md" % i, "state": "ok"}
                             for i in range(10)]
        card = task_map.build_map(data, rid=RID, file_limit=3)
        self.assertEqual(len([n for n in card["nodes"] if n["kind"] == "file"]), 3)


class TestEdges(unittest.TestCase):
    """Связи: родитель, зависимость, ответ, результат."""

    def test_all_edge_kinds(self):
        card = task_map.build_map(detail(), rid=RID, plan=plan())
        kinds = {e["kind"] for e in card["edges"]}
        self.assertEqual(kinds, {"parent", "depends", "answer", "result"})

    def test_parent_links_to_root(self):
        card = task_map.build_map(detail(), rid=RID)
        root = "task:" + RID
        parents = [e for e in card["edges"] if e["kind"] == "parent"]
        self.assertEqual({e["from"] for e in parents}, {root})

    def test_answered_question_gives_answer_edge(self):
        card = task_map.build_map(detail(), rid=RID)
        answers = [e for e in card["edges"] if e["kind"] == "answer"]
        self.assertEqual(len(answers), 1)
        self.assertEqual(answers[0]["from"], "question:q_2")
        self.assertEqual(answers[0]["to"], "task:" + RID)

    def test_child_depends_on_child(self):
        card = task_map.build_map(detail(), rid=RID)
        depends = [e for e in card["edges"] if e["kind"] == "depends"]
        self.assertEqual(depends, [{"from": "child:t_bb000001", "to": "child:t_bb000002",
                                    "kind": "depends"}])

    def test_branch_becomes_card_is_result(self):
        card = task_map.build_map(detail(), rid=RID, plan=plan())
        results = [e for e in card["edges"] if e["kind"] == "result"]
        self.assertEqual(results, [{"from": "branch:b1", "to": "child:t_bb000002",
                                    "kind": "result"}])

    def test_edges_never_dangle(self):
        card = task_map.build_map(detail(), rid=RID, plan=plan())
        ids = {n["id"] for n in card["nodes"]}
        for edge in card["edges"]:
            self.assertIn(edge["from"], ids)
            self.assertIn(edge["to"], ids)
            self.assertNotEqual(edge["from"], edge["to"])


class TestEmpty(unittest.TestCase):
    """Пустое и битое: карта честно объясняет, а не падает."""

    def test_empty_detail_gives_one_task_node(self):
        card = task_map.build_map({"id": RID, "title": "Задача", "status": "queued"})
        self.assertEqual(len(card["nodes"]), 1)
        self.assertTrue(card["empty"])
        self.assertEqual(card["edges"], [])
        self.assertEqual(card["counts"]["task"], 1)

    def test_none_and_garbage_do_not_raise(self):
        for value in (None, {}, [], "текст", 42, {"nodes": "мусор"}):
            card = task_map.build_map(value, rid=RID)
            self.assertTrue(card["empty"], value)
            self.assertEqual(card["nodes"][0]["kind"], "task")

    def test_items_without_text_are_skipped(self):
        card = task_map.build_map({"id": RID, "title": "Задача",
                                   "next_steps": [{"id": "ns_1", "text": "   "}, "  ", "Дело"],
                                   "open_questions": [None, {"text": ""}]})
        titles = [n["title"] for n in card["nodes"]]
        self.assertIn("Дело", titles)
        self.assertEqual(len([n for n in card["nodes"] if n["kind"] == "question"]), 0)

    def test_long_titles_are_trimmed(self):
        card = task_map.build_map({"id": RID, "title": "я" * 400})
        self.assertLessEqual(len(card["nodes"][0]["title"]), task_map.MAX_TITLE)
        self.assertTrue(card["nodes"][0]["title"].endswith("…"))


class TestRoute(unittest.TestCase):
    """Маршрут и хендлер."""

    def test_route_declared_once(self):
        from server import routes_map
        routes = []
        routes_map.install_map_routes(type("App", (), {}), routes)
        routes_map.install_map_routes(type("App", (), {}), routes)
        self.assertEqual(len(routes), len(routes_map.ROUTES))
        self.assertIn("/map", routes[0][1].pattern)

    def test_handler_returns_map(self):
        from server import routes_map

        class Stub(routes_map.MapRoutes):
            def __init__(self):
                self.cfg = None
                self.log = type("L", (), {"error": lambda *a: None,
                                          "warning": lambda *a: None})()

            def _find_record(self, rid):
                return {"id": "cafe"}, {"root_id": rid, "extra_cards": [], "critic": None,
                                        "answers": None}

            def _detail(self, room, rid, extra=None, critic=None, answers=None, **kw):
                return detail()

            def _has_mod(self, name):
                return False

            def mod(self, name):
                return task_map

        status, payload, headers = Stub().h_task_map({}, None, RID)
        self.assertEqual(status, 200)
        self.assertEqual(payload["nodes"][0]["kind"], "task")
        self.assertTrue(payload["edges"])
        self.assertEqual(headers["Cache-Control"], "no-cache")

    def test_handler_keeps_404_for_unknown_task(self):
        from server import routes_map

        class Stub(routes_map.MapRoutes):
            def __init__(self):
                self.cfg = None
                self.log = type("L", (), {"error": lambda *a: None,
                                          "warning": lambda *a: None})()

            def _find_record(self, rid):
                raise ApiError(404, "Задача не найдена", detail={"rid": rid})

            def mod(self, name):
                return task_map

        with self.assertRaises(ApiError) as ctx:
            Stub().h_task_map({}, None, "t_ffffffff")
        self.assertEqual(ctx.exception.status, 404)
        self.assertIn("не найдена", ctx.exception.message)

    def test_app_registers_route(self):
        from server import app as app_mod
        patterns = [p.pattern for _m, p, _h in app_mod.ROUTES]
        self.assertEqual(sum(1 for p in patterns if p.endswith("/map")), 1)


class TestPlanHook(unittest.TestCase):
    """План от пакета B1: деталь или модуль — оба пути поддержаны."""

    def test_plan_from_detail_key(self):
        from server import routes_map

        class Stub(routes_map.MapRoutes):
            def __init__(self):
                self.cfg = None
                self.log = type("L", (), {"error": lambda *a: None,
                                          "warning": lambda *a: None})()

            def _has_mod(self, name):
                return False

        got = Stub()._map_plan({"id": "cafe"}, RID, {"plan": plan()})
        self.assertEqual(len(got["items"]), 2)

    def test_plan_from_module(self):
        from server import routes_map
        plan_mod = type("P", (), {"load": staticmethod(lambda cfg, room, rid: {"plan": plan()})})

        class Stub(routes_map.MapRoutes):
            def __init__(self):
                self.cfg = None
                self.log = type("L", (), {"error": lambda *a: None,
                                          "warning": lambda *a: None})()

            def _has_mod(self, name):
                return name == "task_plan"

            def mod(self, name):
                return plan_mod

        got = Stub()._map_plan({"id": "cafe"}, RID, {})
        self.assertEqual(got["branches"][0]["id"], "b1")

    def test_broken_plan_module_is_ignored(self):
        from server import routes_map

        def boom(*a, **k):
            raise RuntimeError("пакет плана ещё пишется")

        plan_mod = type("P", (), {"load": staticmethod(boom)})

        class Stub(routes_map.MapRoutes):
            def __init__(self):
                self.cfg = None
                self.log = type("L", (), {"error": lambda *a: None,
                                          "warning": lambda *a: None})()

            def _has_mod(self, name):
                return True

            def mod(self, name):
                return plan_mod

        self.assertIsNone(Stub()._map_plan({"id": "cafe"}, RID, {}))


class TestEmptyReport(unittest.TestCase):
    """Дефект 39, вторая часть: пустой отчёт — объяснение, а точная причина."""

    def test_empty_state_detects_zero_blocks(self):
        empty, reason = reports.empty_state({"version": 1, "title": "Отчёт", "blocks": []},
                                            Path("C:/data/reports/cafe/x/report.json"))
        self.assertTrue(empty)
        self.assertIn("report.json", reason)
        self.assertIn("ноль блоков", reason)

    def test_non_empty_report_is_not_empty(self):
        empty, reason = reports.empty_state({"blocks": [{"type": "text", "md": "ок"}]})
        self.assertFalse(empty)
        self.assertEqual(reason, "")

    def test_load_report_marks_empty_file(self):
        import tempfile
        with tempfile.TemporaryDirectory(prefix="tr-map-") as tmp:
            data = Path(tmp)
            room = data / "reports" / "cafe" / "x"
            room.mkdir(parents=True)
            (room / "report.json").write_text('{"version": 1, "title": "Пустой", "blocks": []}',
                                              encoding="utf-8")
            cfg = type("C", (), {"data_dir": str(data), "vault_dir": str(data / "vault")})()
            loaded = reports.load_report(cfg, str(room / "report.json"))
            self.assertTrue(loaded.get("empty"))
            self.assertIn("ноль блоков", loaded.get("reason") or "")

    def test_route_uses_report_empty_code(self):
        from server import routes_read

        class Stub(routes_read.ReadRoutes):
            def __init__(self):
                self.cfg = None
                self.log = type("L", (), {"error": lambda *a: None,
                                          "warning": lambda *a: None})()

            def _room(self, room_id):
                return {"id": room_id}

            def engine(self):
                return contextlib.nullcontext()

            def call(self, name, attr, *args, **kwargs):
                if attr == "find_report":
                    return {"key": "x", "path": "C:/data/reports/cafe/x/report.json",
                            "kind": "spec", "title": "Пустой"}
                return {"kind": "spec", "spec": {"title": "Пустой", "blocks": []},
                        "errors": ["blocks: нужен непустой список блоков"],
                        "empty": True, "reason": "в файле report.json ноль блоков",
                        "path": "C:/data/reports/cafe/x/report.json"}

        with self.assertRaises(ApiError) as ctx:
            Stub().h_report_get({}, None, "cafe", "x")
        err = ctx.exception
        self.assertEqual(err.code, "report_empty")
        self.assertIn("ноль блоков", err.detail.get("reason"))
        self.assertEqual(err.detail.get("blocks"), 0)
        self.assertNotIn("не найдена", err.message)

    def test_route_keeps_exact_reason_for_broken_spec(self):
        from server import routes_read

        class Stub(routes_read.ReadRoutes):
            def __init__(self):
                self.cfg = None
                self.log = type("L", (), {"error": lambda *a: None,
                                          "warning": lambda *a: None})()

            def _room(self, room_id):
                return {"id": room_id}

            def engine(self):
                return contextlib.nullcontext()

            def call(self, name, attr, *args, **kwargs):
                if attr == "find_report":
                    return {"key": "x", "path": "C:/data/reports/cafe/x/report.json", "kind": "spec"}
                return {"kind": "spec", "spec": {}, "empty": False,
                        "errors": ["файл: некорректный JSON — строка 3, позиция 7: Expecting ','"],
                        "path": "C:/data/reports/cafe/x/report.json"}

        with self.assertRaises(ApiError) as ctx:
            Stub().h_report_get({}, None, "cafe", "x")
        self.assertEqual(ctx.exception.status, 502)
        self.assertIn("строка 3", ctx.exception.message)


if __name__ == "__main__":
    unittest.main()
