# -*- coding: utf-8 -*-
"""W36-P2 (K2): «что изменилось в ТЗ» между версиями сохранённых файлов.

Проверяется:

* разбор Markdown ТЗ на пункты (элемент списка/абзац под заголовком, без строки
  «Версия: N»);
* построчное сопоставление пунктов: changed / added / removed, unchanged_count,
  before/after и якорь;
* reason — только из необязательного блока руководителя ``changes``;
* версия 1 и отсутствие файлов → ``changes: null``;
* в детали задачи поле появляется в блоке ``spec``.

    python -m unittest tests.test_w36_spec_changes -v
"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import server.spec_changes as changes_mod     # noqa: E402
import server.task_spec as spec_mod           # noqa: E402

RID = "t_2b3c4d5e"

V1 = """# ТЗ: Учёт заказов кофейни

Версия: 1.

## Цель

Собрать заказы кофейни в одном месте.

## Результаты

- Таблица заказов
- Журнал истории

## Пункты-критерии готовности

- [ ] Заказы принимаются из Telegram.
- [ ] История хранится отдельным файлом.
"""

V2 = """# ТЗ: Учёт заказов кофейни

Версия: 2.

## Цель

Собрать заказы кофейни и химчистки в одном месте.

## Результаты

- Таблица заказов
- Таблица химчистки
- Журнал истории

## Пункты-критерии готовности

- [ ] Заказы принимаются из Telegram и с сайта.
- [ ] История хранится отдельным файлом.
- [ ] Отчёт по дням выгружается в CSV.
"""


def _cfg(tmp: str):
    from types import SimpleNamespace
    return SimpleNamespace(data_dir=Path(tmp), state_dir=Path(tmp) / "state")


class ParseItemsTest(unittest.TestCase):
    def test_lists_and_paragraphs(self):
        items = changes_mod.parse_items(V2)
        texts = [item["text"] for item in items]
        self.assertIn("Собрать заказы кофейни и химчистки в одном месте.", texts)
        self.assertIn("Таблица химчистки", texts)
        self.assertIn("Отчёт по дням выгружается в CSV.", texts)
        self.assertFalse(any(text.startswith("Версия:") for text in texts))
        self.assertFalse(any(text.startswith("##") for text in texts))


class DiffTest(unittest.TestCase):
    def setUp(self):
        self.data = changes_mod.diff_versions(V1, V2)

    def test_counts_and_kinds(self):
        self.assertEqual(self.data["unchanged_count"], 3)   # заказы, журнал, история
        kinds = [item["kind"] for item in self.data["items"]]
        self.assertIn("changed", kinds)
        self.assertIn("added", kinds)
        self.assertNotIn("removed", kinds)

    def test_changed_before_after(self):
        goal = next(item for item in self.data["items"] if item["id"] == "goal")
        self.assertEqual(goal["kind"], "changed")
        self.assertIn("кофейни", goal["before"])
        self.assertIn("химчистки", goal["after"])
        self.assertEqual(goal["anchor"]["kind"], "spec")

    def test_criteria_ids(self):
        changed = next(item for item in self.data["items"] if item["id"] == "i1")
        self.assertEqual(changed["before"], "Заказы принимаются из Telegram.")
        self.assertEqual(changed["after"], "Заказы принимаются из Telegram и с сайта.")
        added = next(item for item in self.data["items"]
                     if item["kind"] == "added" and item["id"] == "i3")
        self.assertIn("CSV", added["after"])

    def test_reason_only_from_block(self):
        plain = changes_mod.diff_versions(V1, V2)
        self.assertTrue(all(item["reason"] == "" for item in plain["items"]))
        with_reason = changes_mod.diff_versions(
            V1, V2, {"i1": "расширили канал приёма", "result-2": "добавили химчистку"})
        changed = next(item for item in with_reason["items"] if item["id"] == "i1")
        self.assertEqual(changed["reason"], "расширили канал приёма")

    def test_removed_item(self):
        data = changes_mod.diff_versions(V2, V1)
        removed = [item for item in data["items"] if item["kind"] == "removed"]
        self.assertTrue(removed)
        self.assertTrue(any(item["id"].startswith("old-") for item in removed))


class ChangesForTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="w36k2-")
        self.cfg = _cfg(self.tmp)
        folder = Path(self.tmp) / "state" / "specs" / RID
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "v1.md").write_text(V1, encoding="utf-8")
        (folder / "v2.md").write_text(V2, encoding="utf-8")
        # Хранилище версии (в бою его пишет sync): без него summary знает v0.
        store = {"rid": RID, "version": 2, "title": "Учёт заказов кофейни",
                 "goal": "Собрать заказы кофейни и химчистки в одном месте.",
                 "results": ["Таблица заказов", "Таблица химчистки", "Журнал истории"],
                 "items": [{"id": "i1", "text": "Заказы принимаются из Telegram и с сайта."},
                           {"id": "i2", "text": "История хранится отдельным файлом."},
                           {"id": "i3", "text": "Отчёт по дням выгружается в CSV."}],
                 "source_sig": "sig", "created_at": 1, "updated_at": 1}
        (Path(self.tmp) / "state" / "specs" / ("%s.json" % RID)).write_text(
            json.dumps(store, ensure_ascii=False), encoding="utf-8")

    def test_version_one_is_null(self):
        self.assertIsNone(changes_mod.changes_for(self.cfg, RID, 1))
        self.assertIsNone(changes_mod.changes_for(self.cfg, RID, 0))

    def test_version_two(self):
        data = changes_mod.changes_for(self.cfg, RID, 2, {"i3": "новая выгрузка"})
        self.assertEqual((data["from_version"], data["to_version"]), (1, 2))
        self.assertGreater(data["unchanged_count"], 0)
        added = next(item for item in data["items"] if item["id"] == "i3")
        self.assertEqual(added["reason"], "новая выгрузка")

    def test_missing_files_are_null(self):
        self.assertIsNone(changes_mod.changes_for(self.cfg, RID, 9))

    def test_summary_has_changes(self):
        summary = spec_mod.summary(self.cfg, {"id": "cafe", "board": "team"}, RID)
        self.assertIn("changes", summary)
        self.assertEqual(summary["changes"]["to_version"], 2)


class LeaderReasonsTest(unittest.TestCase):
    def test_block_items(self):
        block = {"items": [{"id": "i2", "reason": "  правка  формулировки "},
                           {"title": "Таблица химчистки", "reason": "новая секция"}]}
        normal = changes_mod._norm_reasons(block)      # noqa: SLF001 - чистая функция
        self.assertEqual(normal["i2"], "правка формулировки")
        self.assertIn(changes_mod._norm("Таблица химчистки"), normal)  # noqa: SLF001

    def test_block_list_and_map(self):
        self.assertEqual(changes_mod._norm_reasons([{"id": "i1", "reason": "r"}])["i1"], "r")
        self.assertEqual(changes_mod._norm_reasons({"i4": "причина"})["i4"], "причина")


class LiveCopySpecTest(unittest.TestCase):
    """Эталон K2 на копии боевых данных (пропускается, если копии нет)."""

    @classmethod
    def setUpClass(cls):
        import dataclasses
        import os

        import server.config as config_mod

        base = Path(os.environ.get("TEAMROOM_W36_DATA") or "C:/TeamRoom/Team/w36-p2/data")
        if not (base / "rooms.json").is_file():
            raise unittest.SkipTest("нет копии боевых данных: %s" % base)
        cls.cfg = dataclasses.replace(config_mod.load(), data_dir=base,
                                      vault_dir=base / "Vault", vault_enabled=False)
        home = config_mod.real_hermes_home()
        cls.cfg = dataclasses.replace(cls.cfg, hermes_home=home, kanban_home=home,
                                      sandbox=False)

    def test_v1_v2_of_task(self):
        data = changes_mod.changes_for(self.cfg, "t_65238442", 2)
        self.assertIsNotNone(data)
        self.assertEqual((data["from_version"], data["to_version"]), (1, 2))
        self.assertEqual(data["unchanged_count"], 2)
        kinds = {item["kind"] for item in data["items"]}
        self.assertEqual(kinds, {"changed", "added"})
        ids = {item["id"] for item in data["items"]}
        self.assertIn("i1", ids)
        self.assertIn("i5", ids)
        self.assertIsNone(changes_mod.changes_for(self.cfg, "t_65238442", 1))


if __name__ == "__main__":
    unittest.main()
