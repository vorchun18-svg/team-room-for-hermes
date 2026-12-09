# -*- coding: utf-8 -*-
"""Волна 36, P1: проверка «у каждого видимого поля есть подпись» (tools/check_field_labels.py).

Тест проверяет САМУ ПРОВЕРКУ без браузера: чистые функции ловят поле без подписи,
пустую рамку микрофона, правку названия без подписи и старый адрес «Входящих»
без перенаправления. Живой обход всех маршрутов в Chromium — отдельный запуск:

    python tools/check_field_labels.py --base http://127.0.0.1:9401

    python -m unittest tests.test_w36_field_labels -v
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

import check_field_labels as cfl  # noqa: E402


GOOD = {
    "tag": "textarea", "type": "", "id": "good", "name": "", "cls": "input",
    "placeholder": "", "label": "Сообщение по задаче", "source": "aria-label",
    "w": 320, "h": 44,
}
BAD = {
    "tag": "input", "type": "text", "id": "bad", "name": "", "cls": "input",
    "placeholder": "", "label": "", "source": "", "w": 180, "h": 30,
}


class FieldLabelCheckTest(unittest.TestCase):
    def test_selfcheck_passes(self):
        self.assertEqual(cfl.selftest(), [])

    def test_labeled_field_is_clean(self):
        route = {"hash": "#/room/cafe/tasks", "title": "cafe · tasks"}
        self.assertEqual(cfl.audit_rows([GOOD], route), [])

    def test_unlabeled_field_is_caught(self):
        route = {"hash": "#/room/cafe/tasks", "title": "cafe · tasks"}
        problems = cfl.audit_rows([GOOD, BAD], route)
        self.assertEqual(len(problems), 1)
        self.assertEqual(problems[0]["kind"], "field-label")
        self.assertEqual(problems[0]["route"], "#/room/cafe/tasks")
        self.assertEqual(problems[0]["field"]["id"], "bad")
        self.assertIn("нет подписи", problems[0]["why"])

    def test_orphan_mic_wrapper_is_caught(self):
        route = {"hash": "#/room/cafe/request/t_1", "title": "cafe · задача"}
        self.assertEqual(cfl.orphan_rows([], route), [])
        problems = cfl.orphan_rows([{"cls": "mic-field", "w": 48, "h": 38,
                                     "fieldHidden": True}], route)
        self.assertEqual(len(problems), 1)
        self.assertEqual(problems[0]["kind"], "mic-orphan")
        self.assertEqual(problems[0]["wrap"]["w"], 48)

    def test_title_edit_requires_label_and_hidden_after_cancel(self):
        route = {"hash": "#/room/cafe/request/t_1", "title": "cafe · задача"}
        ok = {"opened": {"inputVisible": True, "wrapVisible": True,
                         "labelVisible": True, "labelText": "Новое название задачи",
                         "mic": True},
              "closed": {"inputVisible": False, "wrapVisible": False}}
        self.assertEqual(cfl.title_problems(ok, route), [])
        bad = {"opened": {"inputVisible": True, "wrapVisible": True,
                          "labelVisible": False, "labelText": "", "mic": False},
               "closed": {"inputVisible": True, "wrapVisible": True}}
        problems = cfl.title_problems(bad, route)
        self.assertGreaterEqual(len(problems), 3)
        self.assertTrue(all(p["kind"] == "title-edit" for p in problems))

    def test_legacy_inbox_must_redirect_to_room(self):
        self.assertEqual(cfl.legacy_problems(
            {"hash": "#/room/cafe/tasks", "notfound": False, "loading": False}, "cafe"), [])
        problems = cfl.legacy_problems(
            {"hash": "#/room/cafe/inbox", "notfound": True, "loading": False}, "cafe")
        self.assertEqual(len(problems), 2)
        self.assertTrue(all(p["kind"] == "legacy-inbox" for p in problems))

    def test_message_page_has_exactly_one_field_and_mic(self):
        route = {"hash": "#/room/cafe/request/t_1", "title": "cafe · задача"}
        ok = {"archived": False, "hasBar": True, "main": 1, "extra": 0, "mic": True}
        self.assertEqual(cfl.message_problems(ok, route), [])
        bad = {"archived": False, "hasBar": True, "main": 2, "extra": 1, "mic": False}
        problems = cfl.message_problems(bad, route)
        self.assertEqual(len(problems), 3)
        self.assertTrue(all(p["kind"] == "message-field" for p in problems))
        # у архивной задачи поля нет по замыслу — не нарушение
        self.assertEqual(cfl.message_problems({"archived": True, "hasBar": False}, route), [])

    def test_routes_cover_all_tabs_and_requests_but_not_inbox(self):
        rooms = [{"id": "cafe", "title": "Кофейня"}]
        items = {"cafe": [{"id": "t_1"}, {"id": "t_1"}, {"id": ""}]}
        routes = cfl.build_routes(rooms, items)
        hashes = [r["hash"] for r in routes]
        self.assertEqual(len(hashes), len(set(hashes)), "маршруты не должны повторяться")
        for tab in cfl.ROOM_TABS:
            self.assertIn("#/room/cafe/" + tab, hashes)
        self.assertIn("#/room/cafe/request/t_1", hashes)
        self.assertNotIn("#/room/cafe/inbox", hashes)
        self.assertEqual(hashes.count("#/room/cafe/request/t_1"), 1, "страница задачи — один раз")


if __name__ == "__main__":
    unittest.main()
