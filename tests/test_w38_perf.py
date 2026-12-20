# -*- coding: utf-8 -*-
"""Волна 38, производительность: кэши сравнения вопросов, графа и привратника.

Проверяется без сети и без моделей:
* кэшированные чистые функции вопросов/привратника возвращают то же значение
  и не портятся, если вызывающий изменил копию результата;
* ``question_gate.attach`` не переписывает ``question_gate.json`` на каждом
  чтении и пересчитывает ответ, когда входы изменились;
* ``projects.task_board_entries`` читает доску (tasks/task_links) один раз на
  все корни, граф кэшируется и сбрасывается при изменении файлов состояния.
"""
from __future__ import annotations

import copy
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import server.answers as answers_mod          # noqa: E402
import server.projects as projects_mod        # noqa: E402
import server.question_gate as gate           # noqa: E402
import server.questions as questions_mod      # noqa: E402

GOOD_Q = "Доставка на старте: только самовывоз или сразу курьер по городу?"
GOOD_WHY = "От этого зависит цена доставки в прайсе."
UNCLEAR_Q = "Как в п. 3 доставляем на старте?"


class _TempCfg:
    """Минимальный конфиг для чистых модулей: только каталоги состояния."""

    def __init__(self, base: Path):
        self.root = base
        self.state_dir = base / "state"
        self.data_dir = base / "data"
        self.sandbox = True

    def kanban_db(self, board: str) -> Path:
        return self.root / "kanban" / "boards" / str(board or "team") / "kanban.db"


class QuestionCacheTest(unittest.TestCase):
    def test_stems_ids_and_polarity_are_cached_and_safe_to_mutate(self):
        text = "Доставка на старте бесплатная или платная, 210?"
        first_stems = questions_mod.stems(text)
        self.assertEqual(first_stems, questions_mod.stems(text))
        first_stems.add("чужое")
        self.assertNotIn("чужое", questions_mod.stems(text))

        first_ids = questions_mod.ids(text)
        self.assertEqual(first_ids, questions_mod.ids(text))
        first_ids.add("чужое")
        self.assertNotIn("чужое", questions_mod.ids(text))

        first_pol = questions_mod.polarity(text)
        first_pol["выдумка"] = frozenset(("x",))
        again = questions_mod.polarity(text)
        self.assertNotIn("выдумка", again)
        self.assertEqual(again, questions_mod.polarity(text))
        self.assertTrue(questions_mod.polarity_conflict(
            "Доставка на старте бесплатная?", "Доставка на старте платная?"))
        self.assertFalse(questions_mod.polarity_conflict(
            "Доставка на старте бесплатная?", "Доставка на старте — как?"))
        self.assertEqual(questions_mod.topic_key(text), questions_mod.topic_key(text))

    def test_answers_text_key_cached_and_equivalent(self):
        text = "  Доставка на старте: самовывоз или курьер?  "
        self.assertEqual(answers_mod.text_key(text), answers_mod.text_key(text))
        self.assertEqual(answers_mod.text_key(text), answers_mod._text_key_raw(text))
        self.assertEqual(answers_mod.stems("Доставка курьером"), {"достав", "курьер"})
        self.assertEqual(answers_mod.norm("  а   б  "), "а б")

    def test_gate_terms_and_normalize_cached_copy(self):
        first = gate.terms("Доставка на старте: курьер по городу?")
        self.assertEqual(first, gate.terms("Доставка на старте: курьер по городу?"))
        first.add("чужое")
        self.assertNotIn("чужое", gate.terms("Доставка на старте: курьер по городу?"))
        self.assertEqual(gate.normalize("  Ёлка, ДОМ!  "), gate.normalize("  Ёлка, ДОМ!  "))


class GateWriteAndCacheTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="w38perf-")
        self.cfg = _TempCfg(Path(self.tmp))
        self.room = "perfroom"

    def _detail(self, questions):
        return {"id": "t_a1b2c3d4", "title": "Доставка", "open_questions": list(questions),
                "thread": [], "tree": []}

    def test_attach_does_not_rewrite_state_on_second_read(self):
        gate._ATTACH_CACHE.clear()
        detail = self._detail([{"id": "q_1", "text": UNCLEAR_Q, "why": ""}])
        gate.attach(detail, room_id=self.room, cfg=self.cfg)
        path = gate.state_path(self.cfg, self.room)
        first = path.stat()
        self.assertEqual([row["id"] for row in detail["questions_returned"]], ["q_1"])
        time.sleep(0.02)
        second_detail = self._detail([{"id": "q_1", "text": UNCLEAR_Q, "why": ""}])
        gate.attach(second_detail, room_id=self.room, cfg=self.cfg)
        second = path.stat()
        self.assertEqual(first.st_mtime_ns, second.st_mtime_ns)
        self.assertEqual(first.st_size, second.st_size)
        self.assertEqual([row["id"] for row in detail["questions_returned"]],
                         [row["id"] for row in second_detail["questions_returned"]])

    def test_attach_recomputes_when_question_changes(self):
        gate._ATTACH_CACHE.clear()
        detail = self._detail([{"id": "q_2", "text": UNCLEAR_Q, "why": ""}])
        gate.attach(detail, room_id=self.room, cfg=self.cfg)
        self.assertEqual(len(detail["questions_returned"]), 1)
        self.assertEqual(detail["questions_open"], [])
        fixed = self._detail([{"id": "q_2", "text": GOOD_Q, "why": GOOD_WHY}])
        gate.attach(fixed, room_id=self.room, cfg=self.cfg)
        self.assertEqual(fixed["questions_returned"], [])
        self.assertEqual([row["id"] for row in fixed["questions_open"]], ["q_2"])

    def test_write_state_skips_unchanged_and_writes_changed(self):
        state = {"version": 1, "settings": {"threshold": 0.45}, "requests": {}}
        gate.read_state(self.cfg, self.room)
        gate.write_state(self.cfg, self.room, state)
        path = gate.state_path(self.cfg, self.room)
        first = path.stat()
        gate.read_state(self.cfg, self.room)
        gate.write_state(self.cfg, self.room, copy.deepcopy(state))
        self.assertEqual(path.stat().st_mtime_ns, first.st_mtime_ns)
        state["settings"]["threshold"] = 0.7
        time.sleep(0.02)                     # Windows: mtime пишется с шагом ~15 мс
        gate.write_state(self.cfg, self.room, state)
        self.assertNotEqual(path.stat().st_mtime_ns, first.st_mtime_ns)


class _FakeReader:
    def __init__(self, tasks, links):
        self.tasks = list(tasks)
        self.links = list(links)
        self.tasks_calls = 0
        self.links_calls = 0

    def tasks_of_tenant(self, cfg, board, tenant, limit=1000):
        self.tasks_calls += 1
        return [dict(t) for t in self.tasks]

    def board_links(self, cfg, board, ids=None):
        self.links_calls += 1
        return [dict(x) for x in self.links]

    def task_facts(self, cfg, board, ids):
        return {}


class GraphCacheTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="w38graph-")
        self.cfg = _TempCfg(Path(self.tmp))
        self.room = {"id": "perfroom", "board": "team", "tenant": "room:perfroom",
                     "orchestrator": "lead"}
        projects_mod._GRAPH_CACHE.clear()
        projects_mod._GRAPH_INPUTS_CACHE.clear()

    def _task(self, tid, title, created, *, created_by="lead", body=""):
        return {"id": tid, "title": title, "body": body, "assignee": "lead",
                "status": "done", "created_by": created_by, "created_at": created,
                "workspace_path": "", "idempotency_key": "", "block_kind": "",
                "last_failure_error": ""}

    def test_task_board_entries_reads_board_once_for_all_roots(self):
        tasks = [self._task("t_a1b2c3d4", "Корень A", 100),
                 self._task("t_b1b2c3d4", "Корень B", 110),
                 self._task("t_c1b2c3d4", "Корень C", 120)]
        reader = _FakeReader(tasks, [])
        with mock.patch.object(projects_mod, "_reader", return_value=reader), \
                mock.patch.object(projects_mod, "_room_records", return_value=[]), \
                mock.patch.object(projects_mod, "load_projects", return_value={}):
            entries = projects_mod.task_board_entries(self.cfg, self.room,
                                                      ["t_a1b2c3d4", "t_b1b2c3d4", "t_c1b2c3d4"])
        self.assertEqual(set(entries["roots"]), {"t_a1b2c3d4", "t_b1b2c3d4", "t_c1b2c3d4"})
        self.assertEqual(reader.tasks_calls, 1)
        self.assertEqual(reader.links_calls, 1)

    def test_graph_cache_invalidates_when_projects_file_changes(self):
        tasks = [self._task("t_a1b2c3d4", "Корень", 100, body="Проект t_a1b2c3d4"),
                 self._task("t_b1b2c3d4", "Рабочая карточка", 200,
                            body="Проект t_a1b2c3d4: сделать меню"),
                 self._task("t_c1b2c3d4", "Вторая карточка", 300,
                            body="Проект t_a1b2c3d4: сделать прайс")]
        reader = _FakeReader(tasks, [])
        with mock.patch.object(projects_mod, "_reader", return_value=reader), \
                mock.patch.object(projects_mod, "_room_records", return_value=[]):
            first = projects_mod._graph(self.cfg, self.room, "t_a1b2c3d4")
            self.assertEqual(len([t for t in first["orphans"]
                                  if t in ("t_b1b2c3d4", "t_c1b2c3d4")]), 2)
            projects_mod.save_projects(self.cfg, "perfroom",
                                       {"t_a1b2c3d4": {"children": ["t_c1b2c3d4"],
                                                       "parent": None}})
            second = projects_mod._graph(self.cfg, self.room, "t_a1b2c3d4")
        self.assertEqual(second["parents"].get("t_c1b2c3d4"), "t_a1b2c3d4")
        self.assertNotIn("t_c1b2c3d4", second["orphans"])


if __name__ == "__main__":
    unittest.main()
