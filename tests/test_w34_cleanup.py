# -*- coding: utf-8 -*-
"""Пакет F волны 34: уборка и остатки (Д81, P3-2, дешёвое metadata, ложный «повреждён»).

Проверяем поведением, а не заявлением:
* markdown-отчёт пользователя НЕ читается как JSON-состояние и не даёт
  `state_corrupt` в `/api/health` (ложное «файл повреждён» на боевом);
* metadata для `/spec|/picture|/plan` читается точечно, без сборки всей детали;
* «пакет»/«Передать в комнату» убраны из интерфейса, серверный код сохранён;
* «Согласовать» — своя кнопка блока ТЗ (P3-2) — проверено Node-тестом
  `tests/task-spec.test.mjs`.

Данные вымышленные (кофейня, химчистка), боевая доска не трогается.
"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from server import config, engine_read, ingest, rooms, statefiles  # noqa: E402
from server import app_common  # noqa: E402
from tests.helpers import BOARD, Sandbox, SimAgents  # noqa: E402


def _clear_problems() -> None:
    for item in statefiles.problems():
        statefiles.clear_problem(item.get("path") or "")


class _TmpApp(unittest.TestCase):
    """Временные каталоги данных/Vault; боевые не трогаются."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="tr-w34f-")
        self.tmp = Path(self._tmp.name)
        self._env = mock.patch.dict(os.environ, {
            "TEAMROOM_DATA": str(self.tmp / "data"),
            "TEAMROOM_VAULT_DIR": str(self.tmp / "vault"),
            "TEAMROOM_HERMES_HOME": str(self.tmp / "hermes"),
        })
        self._env.start()
        self.cfg = config.load()
        self.cfg.ensure_dirs()
        rooms.seed_defaults(self.cfg)
        self.cafe = rooms.get_room(self.cfg, "cafe")
        _clear_problems()

    def tearDown(self):
        _clear_problems()
        self._env.stop()
        self._tmp.cleanup()


class MarkdownReportIsNotState(_TmpApp):
    """Д60-хвост: отчёт-файл пользователя — не файл состояния приложения."""

    def _detail(self, rid: str, title: str, report: dict) -> dict:
        return {"id": rid, "title": title, "text": "Свести заказы кофейни",
                "created_at": 1793165000, "finished_at": 1793165400, "mode": "auto",
                "critic": False,
                "synthesis": {"state": "ready", "text_md": "Готовый ответ.",
                              "author": "team-director", "at": 1793165400,
                              "version": 1, "source_task": rid},
                "next_steps": [], "open_questions": [], "decisions": [],
                "future_questions": [], "stage": {}, "artifacts": [],
                "report": report, "warnings": []}

    def test_markdown_report_is_md_not_json_state(self):
        md = self.tmp / "Отчёт — фактическое состояние.md"
        md.write_text("# Отчёт\n\nОбычный текст, а не JSON.\n", encoding="utf-8")
        ingest.ingest_request(self.cfg, self.cafe, self._detail(
            "t_f001", "Отчёт по кофейне", {"path": str(md), "title": "Отчёт по кофейне"}))
        reports = ingest.load_state(self.cfg, "cafe").get("reports") or []
        item = next(r for r in reports if r.get("title") == "Отчёт по кофейне")
        self.assertEqual(item["kind"], "md", "markdown-отчёт — текст, не spec")
        self.assertEqual(item["blocks"], 0)
        self.assertEqual(statefiles.problems(), [], "чужой markdown не попадает в проблемы health")

    def test_even_explicit_kind_spec_does_not_read_markdown_as_json(self):
        md = self.tmp / "План — состояние.md"
        md.write_text("# План\n\n1. Сверить остатки\n2. Заказать зерно\n", encoding="utf-8")
        ingest.ingest_request(self.cfg, self.cafe, self._detail(
            "t_f002", "План кофейни",
            {"path": str(md), "title": "План кофейни", "kind": "spec"}))
        reports = ingest.load_state(self.cfg, "cafe").get("reports") or []
        item = next(r for r in reports if r.get("title") == "План кофейни")
        self.assertEqual(item["kind"], "md", "вид по файлу сильнее старого kind=spec")
        self.assertEqual(statefiles.problems(), [], "ни одного state_corrupt на markdown")


class CheapMetadata(unittest.TestCase):
    """`/spec|/picture|/plan` читают metadata точечно, а не всю деталь."""

    def test_card_metadata_returns_blocks_without_full_detail(self):
        with Sandbox() as sb:
            sim = SimAgents(sb)
            rid = sim.card("Метаданные задачи", "team-director", tenant="room:cafe")
            sim.finish(rid, "Готово: заказы сведены", metadata={
                "tz": {"title": "Заказы кофейни", "goal": "Свести заказы",
                       "items": [{"id": "i1", "text": "Список заказов"}]},
                "picture": {"version": 1, "headline": "Заказы сведены",
                            "blocks": [{"id": "b1", "title": "Заказы", "function": "список"}]},
            })
            meta = engine_read.card_metadata(sb.cfg, BOARD, rid)
            self.assertIn("tz", meta)
            self.assertEqual(meta["tz"]["items"][0]["id"], "i1")
            self.assertIn("picture", meta)
            self.assertEqual(meta["picture"]["blocks"][0]["id"], "b1")

    def test_app_common_uses_cheap_read_and_not_detail(self):
        class FakeApp:
            board = BOARD
            cfg = object()

            def __init__(self):
                self.calls = []

            def call(self, name, attr, *attempts):
                self.calls.append((name, attr))
                return {"tz": {"items": [{"id": "i1", "text": "Список"}]}}

            def _detail(self, *args, **kwargs):  # pragma: no cover - не должен зваться
                raise AssertionError("полная деталь для metadata не нужна")

        app = FakeApp()
        meta = app_common.card_metadata(app, {"id": "cafe", "board": BOARD}, "t_f003")
        self.assertEqual(meta["tz"]["items"][0]["id"], "i1")
        self.assertEqual(app.calls, [("engine_read", "card_metadata")])


class PackageRemovedFromUi(unittest.TestCase):
    """Д81: слов пакета в интерфейсе нет, серверный код пакета цел."""

    def test_plan_view_has_no_package_words_or_handlers(self):
        src = (ROOT / "web/js/views/task-plan.js").read_text(encoding="utf-8")
        for word in ("Утверждённый пакет", "Пакет ещё не собран", "Собрать пакет",
                     "Передать в комнату", "plan-package-build", "plan-package-handover"):
            self.assertNotIn(word, src, "в интерфейсе задачи слова пакета нет: %s" % word)
        self.assertTrue((ROOT / "server/package_export.py").is_file(),
                        "серверный код пакета сохранён для старых данных")


if __name__ == "__main__":
    unittest.main()
