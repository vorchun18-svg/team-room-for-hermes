# -*- coding: utf-8 -*-
"""W33-M — карта задачи: раскладка на сервере, отпечаток, кеш, ETag (K4).

Почему именно эти проверки (дефекты 61–63, 69-клик)
---------------------------------------------------
Пользователь: карта «постоянно перерисовывается, колесо не масштабирует, в полном
экране нет крестика». Перерисовка начиналась с того, что клиент каждый раз
считал раскладку заново и получал новый отпечаток. Поэтому тест держит:

* координаты ``x/y/w/h`` и ``canvas`` приходят с сервера (клиент не считает);
* одинаковые данные → одинаковый ``fingerprint`` и одинаковый ETag (304);
* изменённые данные → другой отпечаток (карта обязана обновиться);
* раскладка кешируется по отпечатку: второй вызов не плодит записи;
* ``summary`` узла ≤ 300 знаков;
* есть ``picture.blocks`` → узлы ``kind: block``, id узла = id блока (якорь K3),
  источник ``picture``; нет картины → ``tree``, старые задачи работают;
* старый контракт (узлы/связи/счётчики) не сломан.

Данные вымышленные (кофейня, химчистка, грузоперевозки). Модели не вызываются.

    python -m unittest tests.test_w33_map -v
"""
from __future__ import annotations

import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from server import routes_map, task_map  # noqa: E402

RID = "t_a1b2c3d4"


def detail(**kwargs) -> dict:
    base = {
        "id": RID,
        "title_short": "Проверить канал доставки",
        "status": "working",
        "next_steps": [
            {"id": "ns_1", "text": "Свести котировки перевозчиков", "state": "open"},
            {"id": "ns_2", "text": "Согласовать окно доставки", "state": "done"},
        ],
        "open_questions": [{"id": "q_1", "text": "Какой канал берём первым?"}],
        "decisions": [{"id": "d_1", "text": "Работаем с двумя перевозчиками",
                       "status": "accepted"}],
        "artifacts": [{"title": "quotes.md", "path": "data/materials/cafe/quotes.md",
                       "state": "ok"}],
    }
    base.update(kwargs)
    return base


def picture(**kwargs) -> dict:
    base = {
        "present": True,
        "version": 3,
        "result_kind": "research",
        "blocks": [
            {"id": "b1", "title": "Смета перевозчиков",
             "function": "Сводит цены двух перевозчиков и считает срочность",
             "status": "done",
             "links": [{"kind": "file", "title": "estimate.xlsx",
                        "path": "data/materials/cafe/estimate.xlsx"}]},
            {"id": "b2", "title": "Окна доставки",
             "function": "Показывает, в какие окна кофейня принимает товар",
             "status": "partial"},
            {"id": "b3", "title": "Страховка", "function": "Что покрыто", "status": "open"},
        ],
        "edges": [{"from": "b1", "to": "b2", "label": "основа"}],
    }
    base.update(kwargs)
    return base


class TestServerLayout(unittest.TestCase):
    """Раскладка считается на сервере: координаты, холст, размеры."""

    def setUp(self):
        task_map.clear_cache()

    def test_every_node_has_coordinates_and_size(self):
        card = task_map.build_map(detail(), rid=RID)
        for node in card["nodes"]:
            for key in ("x", "y", "w", "h"):
                self.assertIsInstance(node[key], int, key)
            self.assertGreater(node["w"], 0)
            self.assertGreater(node["h"], 0)
            self.assertGreaterEqual(node["x"], 0)
            self.assertGreaterEqual(node["y"], 0)

    def test_canvas_covers_every_node(self):
        card = task_map.build_map(detail(), rid=RID)
        for node in card["nodes"]:
            self.assertLessEqual(node["x"] + node["w"], card["canvas"]["w"])
            self.assertLessEqual(node["y"] + node["h"], card["canvas"]["h"])

    def test_columns_do_not_overlap(self):
        card = task_map.build_map(detail(), rid=RID)
        boxes = {}
        for node in card["nodes"]:
            boxes.setdefault(node["x"], []).append(node["y"])
        ys = sorted(boxes)
        self.assertGreater(len(ys), 1)
        for x in ys:
            column = sorted(boxes[x])
            for first, second in zip(column, column[1:]):
                self.assertGreater(second - first, 0)

    def test_summary_limited(self):
        data = detail()
        data["decisions"][0]["text"] = "Решение " + "я" * 500
        card = task_map.build_map(data, rid=RID)
        for node in card["nodes"]:
            self.assertLessEqual(len(node["summary"]), task_map.MAX_SUMMARY)

    def test_old_contract_fields_intact(self):
        card = task_map.build_map(detail(), rid=RID)
        for node in card["nodes"]:
            for key in ("id", "kind", "title", "status", "ref"):
                self.assertIn(key, node)
        for edge in card["edges"]:
            self.assertEqual(set(edge), {"from", "to", "kind"})
        for key in ("counts", "total", "empty", "task"):
            self.assertIn(key, card)
        self.assertNotIn("generated_at", card)   # иначе ETag «дрожит» каждую секунду


class TestFingerprintAndCache(unittest.TestCase):
    """Одинаковые данные → один отпечаток; раскладка кешируется."""

    def setUp(self):
        task_map.clear_cache()

    def test_same_data_same_fingerprint(self):
        first = task_map.build_map(detail(), rid=RID)
        second = task_map.build_map(detail(), rid=RID)
        self.assertEqual(first["fingerprint"], second["fingerprint"])
        self.assertEqual(first["nodes"], second["nodes"])

    def test_changed_data_changes_fingerprint(self):
        first = task_map.build_map(detail(), rid=RID)
        data = detail()
        data["next_steps"][0]["state"] = "done"
        second = task_map.build_map(data, rid=RID)
        self.assertNotEqual(first["fingerprint"], second["fingerprint"])

    def test_layout_is_cached_once(self):
        task_map.build_map(detail(), rid=RID)
        size = task_map.cache_size()
        for _ in range(5):
            task_map.build_map(detail(), rid=RID)
        self.assertEqual(task_map.cache_size(), size)
        self.assertEqual(size, 1)

    def test_cache_returns_a_copy(self):
        first = task_map.build_map(detail(), rid=RID)
        first["nodes"][0]["title"] = "испорчено"
        second = task_map.build_map(detail(), rid=RID)
        self.assertNotEqual(second["nodes"][0]["title"], "испорчено")


class TestPictureSource(unittest.TestCase):
    """Картина результата (K2/K4): блоки и якоря замечаний."""

    def setUp(self):
        task_map.clear_cache()

    def test_blocks_become_nodes(self):
        card = task_map.build_map(detail(), rid=RID, picture=picture())
        self.assertEqual(card["source"], "picture")
        self.assertEqual([n["id"] for n in card["nodes"]], ["b1", "b2", "b3"])
        self.assertEqual({n["kind"] for n in card["nodes"]}, {"block"})
        self.assertEqual(card["counts"]["block"], 3)

    def test_block_summary_is_function_and_anchor_is_node_id(self):
        card = task_map.build_map(detail(), rid=RID, picture=picture())
        first = card["nodes"][0]
        self.assertIn("Сводит цены", first["summary"])
        self.assertEqual(first["ref"]["type"], "block")
        self.assertEqual(first["ref"]["id"], first["id"])   # якорь = id узла
        self.assertEqual(first["ref"]["links"][0]["kind"], "file")

    def test_picture_edges_and_layers(self):
        card = task_map.build_map(detail(), rid=RID, picture=picture())
        self.assertEqual(card["edges"], [{"from": "b1", "to": "b2", "kind": "parent"}])
        boxes = {n["id"]: n for n in card["nodes"]}
        self.assertLess(boxes["b1"]["x"], boxes["b2"]["x"])

    def test_picture_without_edges_is_a_grid(self):
        pic = picture(edges=[])
        card = task_map.build_map(detail(), rid=RID, picture=pic)
        xs = {n["x"] for n in card["nodes"]}
        self.assertGreater(len(xs), 1)     # не одна бесконечная колонка

    def test_no_picture_falls_back_to_tree(self):
        card = task_map.build_map(detail(), rid=RID)
        self.assertEqual(card["source"], "tree")
        self.assertTrue(any(n["kind"] == "task" for n in card["nodes"]))

    def test_empty_picture_is_not_a_map(self):
        card = task_map.build_map(detail(), rid=RID, picture={"blocks": []})
        self.assertEqual(card["source"], "tree")

    def test_broken_blocks_do_not_raise(self):
        pic = {"blocks": [None, {}, {"id": "b1", "title": ""}, {"id": "b2", "title": "Окна"}]}
        card = task_map.build_map(detail(), rid=RID, picture=pic)
        self.assertEqual([n["id"] for n in card["nodes"]], ["b2"])

    def test_picture_fingerprint_is_stable(self):
        first = task_map.build_map(detail(), rid=RID, picture=picture())
        second = task_map.build_map(detail(), rid=RID, picture=picture())
        self.assertEqual(first["fingerprint"], second["fingerprint"])
        self.assertNotEqual(first["fingerprint"],
                            task_map.build_map(detail(), rid=RID)["fingerprint"])


class TestRouteEtag(unittest.TestCase):
    """Маршрут: ETag по телу, при повторе — тот же (значит, возможен 304)."""

    class Stub(routes_map.MapRoutes):
        def __init__(self, payload):
            self.cfg = None
            self.payload = payload
            self.log = type("L", (), {"error": lambda *a: None,
                                      "warning": lambda *a: None})()

        def _find_record(self, rid):
            return {"id": "cafe"}, {"root_id": rid, "extra_cards": [], "critic": None,
                                    "answers": None}

        def _detail(self, room, rid, extra=None, critic=None, answers=None, **kw):
            return self.payload

        def _has_mod(self, name):
            return False

        def mod(self, name):
            return task_map

    def setUp(self):
        task_map.clear_cache()

    def test_headers_have_etag_and_no_cache(self):
        status, payload, headers = self.Stub(detail()).h_task_map({}, None, RID)
        self.assertEqual(status, 200)
        self.assertTrue(headers["ETag"].startswith("W/"))
        self.assertEqual(headers["Cache-Control"], "no-cache")
        self.assertIn("fingerprint", payload)

    def test_etag_does_not_drift_between_identical_responses(self):
        first = self.Stub(detail()).h_task_map({}, None, RID)[2]["ETag"]
        second = self.Stub(detail()).h_task_map({}, None, RID)[2]["ETag"]
        self.assertEqual(first, second)

    def test_etag_changes_when_data_changes(self):
        first = self.Stub(detail()).h_task_map({}, None, RID)[2]["ETag"]
        data = detail()
        data["decisions"][0]["status"] = "rejected"
        second = self.Stub(data).h_task_map({}, None, RID)[2]["ETag"]
        self.assertNotEqual(first, second)

    def test_picture_in_detail_is_used_without_module(self):
        data = detail(picture=picture())
        status, payload, _headers = self.Stub(data).h_task_map({}, None, RID)
        self.assertEqual(payload["source"], "picture")
        self.assertEqual(len(payload["nodes"]), 3)


class TestNoForbiddenWords(unittest.TestCase):
    """Видимый текст сервера — без слова «запрос» и без имён автора."""

    def test_source_has_no_forbidden_visible_word(self):
        path = os.path.join(ROOT, "server", "task_map.py")
        with open(path, encoding="utf-8") as fh:
            text = fh.read()
        self.assertNotIn("запрос", text.lower())


if __name__ == "__main__":
    unittest.main()
