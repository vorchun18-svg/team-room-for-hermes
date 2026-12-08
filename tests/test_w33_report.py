# -*- coding: utf-8 -*-
"""W33-R (Д60, Д70) — интерактивный отчёт задачи: сборка, K5, реестр не ломаем.

Что держим
----------
* ``GET /api/requests/{id}/report`` — 200 для существующей задачи даже без
  отчёта: ``{state: none, can_build: true, kind_hint, why, explain, report: null}``.
  404 — только когда задачи нет («Задача не найдена»), а не «отчёта нет».
* ``report_build`` строит отчёт из данных задачи (картина K2, ТЗ K1, решения,
  ход работы, файлы) БЕЗ вызова модели; отчёт валиден по reportkit и живёт
  отдельно (``data/state/reports-built``).
* ``report_import`` превращает Markdown из разрешённой папки во вкладки:
  ``##`` — вкладка, таблицы, списки, код; путь вне разрешённых папок — отказ.
* Готовый отчёт команды в реестре (``data/reports``) остаётся главным и не
  перезаписывается.
* ``kind_hint = complex`` при блоках картины ≥ 4, пунктах ТЗ ≥ 6 или файлах ≥ 3.

Данные вымышленные (кофейня, химчистка, грузоперевозки). Модели не вызываются.

    python -m unittest tests.test_w33_report -v
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from server import app_common, report_from_task as builder, reports, routes_report_task  # noqa: E402
from server.http_util import ApiError  # noqa: E402

RID = "t_a1b2c3d4"


def picture(count: int = 2) -> dict:
    return {
        "present": True,
        "headline": "Свод заказов кофейни и химчистки",
        "summary_md": "Собрали заказы за неделю и смету доставки.",
        "labels": {"block": "блок", "blocks": "блоки"},
        "result_kind": "document",
        "blocks": [{"id": "b%d" % i, "title": "Часть %d" % i,
                    "function": "что делает часть %d" % i,
                    "status": "done" if i % 2 else "partial"} for i in range(1, count + 1)],
        "key_files": [{"title": "Свод", "path": "C:/data/materials/cafe/svod.md",
                       "kind": "file", "clean": True}],
        "decisions": [{"id": "d1", "text": "Работаем с двумя перевозчиками"}],
    }


def detail(**kwargs) -> dict:
    base = {
        "id": RID,
        "room": "cafe",
        "title": "Свести заказы кофейни и химчистки",
        "title_short": "Свести заказы",
        "status": "working",
        # W35-B: отчёт строится по РЕЗУЛЬТАТУ — у задачи есть итоговый свод.
        "synthesis": {"state": "ready", "version": 2,
                      "text_md": "Итог: заказы сведены за неделю, смета доставки готова."},
        "picture": picture(2),
        "spec": {"state": "approved", "version": 2, "title": "ТЗ на свод",
                 "goal": "Свести заказы за неделю",
                 "results": ["Список заказов", "Смета доставки"],
                 "items": [{"id": "i1", "text": "Список заказов собран", "status": "done",
                            "where": "svod.md"}]},
        "decisions": [{"id": "d1", "text": "Работаем с двумя перевозчиками",
                       "status": "accepted"},
                      {"id": "d2", "text": "Своя доставка", "status": "rejected"}],
        "next_steps": [{"id": "s1", "text": "Сверить остатки на складе", "state": "open",
                        "owner": "team-a"}],
        "open_questions": [{"id": "q1", "text": "Какой канал берём первым?"}],
        "tree": [{"id": RID, "title": "Корень", "role": "orchestrator", "status": "working"},
                 {"id": "t_bb000001", "title": "Сверка остатков", "role": "worker",
                  "status": "done"}],
        "artifacts": [{"kind": "md", "title": "svod.md", "path": "C:/data/materials/cafe/svod.md",
                       "exists": True}],
    }
    base.update(kwargs)
    return base


class TestBuild(unittest.TestCase):
    """Сборка отчёта из данных задачи: валидно, с вкладками, без моделей."""

    def test_build_is_valid_and_has_tabs(self):
        spec = builder.build(detail())
        _norm, errors, _warnings = builder.validate_spec(spec)
        self.assertEqual(errors, [])
        titles = [tab["title"] for tab in builder.tabs_from_blocks(spec["blocks"])]
        self.assertEqual(titles[0], "Обзор")
        for expected in ("Картина результата", "ТЗ", "Решения", "Ход работы", "Файлы"):
            self.assertIn(expected, titles)
        self.assertGreaterEqual(len(spec["blocks"]), 8)

    def test_report_object_follows_k5(self):
        spec = builder.build(detail())
        report = builder.report_object(spec, RID, "built")
        self.assertEqual(report["id"], RID)
        self.assertTrue(report["title"])
        self.assertEqual(report["source"], "built")
        self.assertTrue(report["tabs"])
        for tab in report["tabs"]:
            self.assertTrue(tab["id"] and tab["title"])
            self.assertIsInstance(tab["blocks"], list)
        self.assertEqual(report["spec"]["version"], 1)

    def test_no_data_is_honest_report_not_error(self):
        spec = builder.build({"id": RID, "title": "Пустая задача"})
        _norm, errors, _warnings = builder.validate_spec(spec)
        self.assertEqual(errors, [])
        kinds = [block["type"] for block in spec["blocks"]]
        self.assertIn("callout", kinds)
        self.assertIn("stats", kinds)
        self.assertTrue(any("почти нечего" in str(block.get("title") or "").lower()
                            for block in spec["blocks"] if block.get("type") == "callout"))

    def test_rejected_decisions_not_in_report(self):
        blocks = builder._decisions_blocks(detail())
        rows = [row for block in blocks if block["type"] == "table" for row in block["rows"]]
        self.assertTrue(rows)
        self.assertFalse(any("Своя доставка" in row["decision"] for row in rows))

    def test_old_task_without_picture_does_not_fail(self):
        spec = builder.build({"id": RID, "title": "Старая задача",
                              "next_steps": [{"text": "Шаг", "state": "open"}]})
        _norm, errors, _warnings = builder.validate_spec(spec)
        self.assertEqual(errors, [])

    def test_broken_values_are_skipped(self):
        spec = builder.build({"id": RID, "title": "Битые данные",
                              "decisions": [None, 5, {"text": None}],
                              "tree": ["строка", {"id": RID}]})
        _norm, errors, _warnings = builder.validate_spec(spec)
        self.assertEqual(errors, [])


class TestKindHint(unittest.TestCase):
    """kind_hint: complex при ≥4 блоках картины, ≥6 пунктах ТЗ или ≥3 файлах."""

    def test_simple_task(self):
        hint, why = builder.kind_hint(detail(artifacts=[], picture=picture(2)))
        self.assertEqual(hint, "simple")
        self.assertIn("отчёт не обязателен", why)

    def test_complex_by_picture_blocks(self):
        hint, _why = builder.kind_hint(detail(picture=picture(4)))
        self.assertEqual(hint, "complex")

    def test_complex_by_spec_items(self):
        spec = dict(detail()["spec"])
        spec["items"] = [{"id": "i%d" % i, "text": "Пункт %d" % i} for i in range(6)]
        hint, _why = builder.kind_hint(detail(spec=spec))
        self.assertEqual(hint, "complex")

    def test_complex_by_files(self):
        files = [{"kind": "md", "title": "f%d.md" % i, "path": "C:/data/f%d.md" % i}
                 for i in range(3)]
        hint, _why = builder.kind_hint(detail(artifacts=files, picture=picture(1)))
        self.assertEqual(hint, "complex")

    def test_explain_is_human(self):
        text = builder.explain()
        self.assertIn("Интерактивный отчёт", text)
        self.assertNotIn("запрос", text.lower())


MARKDOWN = """# Свод по кофейне

Короткое вступление для человека.

## Заказы

| Заказ | Сумма | Статус |
|---|---|---|
| Утро | 1200 | сделан |
| День | 800 | ждёт |

- [x] Сверить склад
- Смета доставки

## Итог

```python
print(1)
```

> Работа принята человеком.
"""


class TestMarkdown(unittest.TestCase):
    """Markdown → вкладки: без модели, без новых типов блоков."""

    def test_headings_become_tabs(self):
        spec = builder.from_markdown(MARKDOWN, "Файл")
        _norm, errors, _warnings = builder.validate_spec(spec)
        self.assertEqual(errors, [])
        titles = [tab["title"] for tab in builder.tabs_from_blocks(spec["blocks"])]
        self.assertEqual(titles, ["Свод по кофейне", "Заказы", "Итог"])

    def test_table_and_list_and_code(self):
        spec = builder.from_markdown(MARKDOWN)
        types = [block["type"] for block in spec["blocks"]]
        self.assertIn("table", types)
        self.assertIn("checklist", types)
        self.assertIn("code", types)
        table = next(block for block in spec["blocks"] if block["type"] == "table")
        self.assertEqual(len(table["columns"]), 3)
        self.assertEqual(table["rows"][0]["c1"], "Утро")
        checklist = next(block for block in spec["blocks"] if block["type"] == "checklist")
        self.assertTrue(checklist["items"][0]["done"])
        self.assertFalse(checklist["items"][1]["done"])

    def test_empty_file_is_explained(self):
        spec = builder.from_markdown("   \n\n", "Пустой")
        _norm, errors, _warnings = builder.validate_spec(spec)
        self.assertEqual(errors, [])
        self.assertEqual(spec["blocks"][0]["type"], "callout")

    def test_title_from_first_heading(self):
        spec = builder.from_markdown("# Отчёт по доставке\n\nТекст.")
        self.assertEqual(spec["title"], "Отчёт по доставке")


class Stub(routes_report_task.ReportTaskRoutes):
    """App-подобная заглушка: только то, что нужно ручке отчёта."""

    def __init__(self, data_dir: str, vault_dir: str, detail_data=None, error=None):
        self.cfg = SimpleNamespace(data_dir=data_dir, vault_dir=vault_dir,
                                   state_dir=os.path.join(data_dir, "state"),
                                   reports_dir=os.path.join(data_dir, "reports"))
        self.log = SimpleNamespace(error=lambda *a, **k: None,
                                   warning=lambda *a, **k: None)
        self._detail_data = detail_data if detail_data is not None else detail()
        self._error = error

    def call(self, name, attr, *attempts):
        func = getattr(reports, attr)
        args = attempts[0][0] if attempts else ()
        return func(*args)

    def _find_record(self, rid):
        if self._error:
            raise self._error
        return {"id": "cafe"}, {"root_id": rid, "extra_cards": [], "critic": None,
                                "answers": None}

    def _detail(self, room, rid, extra=None, critic=None, answers=None, **kw):
        return self._detail_data


class TestGetRoute(unittest.TestCase):
    """GET /api/requests/{id}/report: 200 без отчёта, 404 только без задачи."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.data = self.tmp.name
        self.vault = os.path.join(self.data, "vault")
        Path(self.vault).mkdir(parents=True, exist_ok=True)

    def tearDown(self):
        self.tmp.cleanup()

    def test_task_without_report_is_none_not_404(self):
        status, payload, headers = Stub(self.data, self.vault).h_task_report({}, None, RID)
        self.assertEqual(status, 200)
        self.assertEqual(payload["state"], "none")
        self.assertTrue(payload["can_build"])
        self.assertIsNone(payload["report"])
        self.assertIn("Интерактивный отчёт", payload["explain"])
        self.assertTrue(payload["why"])
        self.assertIn(payload["kind_hint"], ("simple", "complex"))
        self.assertEqual(headers["Cache-Control"], "no-cache")

    def test_unknown_task_is_404_with_honest_text(self):
        stub = Stub(self.data, self.vault,
                    error=ApiError(404, "Задача не найдена", detail={"rid": "t_ffffffff"}))
        with self.assertRaises(ApiError) as ctx:
            stub.h_task_report({}, None, "t_ffffffff")
        self.assertEqual(ctx.exception.status, 404)
        self.assertIn("Задача не найдена", ctx.exception.message)

    def test_engine_failure_is_502(self):
        class Broken(Stub):
            def _detail(self, *a, **k):
                raise RuntimeError("движок лёг")
        with self.assertRaises(ApiError) as ctx:
            Broken(self.data, self.vault).h_task_report({}, None, RID)
        self.assertEqual(ctx.exception.status, 502)

    def test_registry_report_stays_main(self):
        folder = Path(self.data) / "reports" / "cafe" / "r-20261201-1010-abcd"
        folder.mkdir(parents=True)
        (folder / "report.json").write_text(json.dumps({
            "version": 1, "title": "Отчёт команды",
            "blocks": [{"type": "heading", "text": "Часть", "level": 2},
                       {"type": "text", "md": "Готовый отчёт."}]}, ensure_ascii=False),
            encoding="utf-8")
        ref = {"available": True, "kind": "spec", "path": str(folder / "report.json"),
               "title": "Отчёт команды"}
        status, payload, _headers = Stub(self.data, self.vault,
                                         detail_data=detail(report=ref)).h_task_report({}, None, RID)
        self.assertEqual(status, 200)
        self.assertEqual(payload["state"], "ready")
        self.assertEqual(payload["source"], "registry")
        self.assertFalse(payload["can_build"])
        self.assertEqual(payload["report"]["title"], "Отчёт команды")

    def test_empty_registry_report_builds(self):
        folder = Path(self.data) / "reports" / "cafe" / "r-20261201-1011-abcd"
        folder.mkdir(parents=True)
        (folder / "report.json").write_text(json.dumps({
            "version": 1, "title": "Пустой", "blocks": []}, ensure_ascii=False), encoding="utf-8")
        ref = {"available": True, "kind": "spec", "path": str(folder / "report.json"),
               "title": "Пустой"}
        _status, payload, _headers = Stub(self.data, self.vault,
                                          detail_data=detail(report=ref)).h_task_report({}, None, RID)
        self.assertEqual(payload["state"], "none")
        self.assertTrue(payload["can_build"])
        self.assertIn("ноль блоков", payload["why"])


class TestActions(unittest.TestCase):
    """report_build / report_import: результат виден, реестр не тронут."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.data = self.tmp.name
        self.vault = os.path.join(self.data, "vault")
        Path(self.vault).mkdir(parents=True, exist_ok=True)

    def tearDown(self):
        self.tmp.cleanup()

    def test_build_then_get_ready(self):
        stub = Stub(self.data, self.vault)
        room, rec = stub._find_record(RID)
        status, payload, _headers = stub._report_action(room, rec, RID, {}, "report_build")
        self.assertEqual(status, 200)
        self.assertEqual(payload["state"], "ready")
        self.assertTrue(payload["report"]["tabs"])
        built = Path(self.data) / "state" / "reports-built" / "cafe" / (RID + ".json")
        self.assertTrue(built.is_file())
        self.assertEqual(list((Path(self.data) / "reports").glob("**/*")) if
                         (Path(self.data) / "reports").exists() else [], [])
        _status, view, _headers = stub.h_task_report({}, None, RID)
        self.assertEqual(view["state"], "ready")
        # W35-B: источник — сам результат (у фикстуры это итоговый свод), а не «built».
        self.assertEqual((view["source"] or {}).get("kind"), "svod")
        self.assertEqual(view["report"]["source"], "built")

    def test_build_does_not_touch_registry(self):
        folder = Path(self.data) / "reports" / "cafe" / "r-20261201-1010-abcd"
        folder.mkdir(parents=True)
        path = folder / "report.json"
        path.write_text(json.dumps({"version": 1, "title": "Отчёт команды",
                                    "blocks": [{"type": "text", "md": "Готово."}]},
                                   ensure_ascii=False), encoding="utf-8")
        before = path.read_bytes()
        ref = {"available": True, "kind": "spec", "path": str(path), "title": "Отчёт команды"}
        stub = Stub(self.data, self.vault, detail_data=detail(report=ref))
        room, rec = stub._find_record(RID)
        _status, payload, _headers = stub._report_action(room, rec, RID, {}, "report_build")
        self.assertTrue(payload.get("already"))
        self.assertEqual(path.read_bytes(), before)
        self.assertFalse((Path(self.data) / "state" / "reports-built").exists())

    def test_import_markdown(self):
        source = Path(self.data) / "materials" / "cafe" / "svod.md"
        source.parent.mkdir(parents=True)
        source.write_text(MARKDOWN, encoding="utf-8")
        stub = Stub(self.data, self.vault)
        room, rec = stub._find_record(RID)
        status, payload, _headers = stub._report_action(room, rec, RID,
                                                        {"path": str(source)}, "report_import")
        self.assertEqual(status, 200)
        self.assertEqual(payload["state"], "ready")
        self.assertEqual(payload["report"]["source"], "import")
        self.assertGreaterEqual(len(payload["report"]["tabs"]), 2)

    def test_import_outside_folder_rejected(self):
        outside = Path(tempfile.gettempdir()) / "w33r-outside.md"
        outside.write_text("# Чужой файл\n\nТекст.", encoding="utf-8")
        stub = Stub(self.data, self.vault)
        room, rec = stub._find_record(RID)
        with self.assertRaises(ApiError) as ctx:
            stub._report_action(room, rec, RID, {"path": str(outside)}, "report_import")
        self.assertEqual(ctx.exception.status, 400)
        self.assertIn("вне разрешённых", ctx.exception.message)

    def test_import_rejects_non_markdown(self):
        source = Path(self.data) / "materials" / "cafe" / "data.json"
        source.parent.mkdir(parents=True)
        source.write_text("{}", encoding="utf-8")
        stub = Stub(self.data, self.vault)
        room, rec = stub._find_record(RID)
        with self.assertRaises(ApiError) as ctx:
            stub._report_action(room, rec, RID, {"path": str(source)}, "report_import")
        self.assertEqual(ctx.exception.status, 400)

    def test_import_without_path_rejected(self):
        stub = Stub(self.data, self.vault)
        room, rec = stub._find_record(RID)
        with self.assertRaises(ApiError) as ctx:
            stub._report_action(room, rec, RID, {}, "report_import")
        self.assertEqual(ctx.exception.status, 400)
        self.assertIn("path", ctx.exception.message)

    def test_actions_are_allowed_and_routed(self):
        self.assertIn("report_build", app_common.ACTION_ALLOWED)
        self.assertIn("report_import", app_common.ACTION_ALLOWED)
        routes = []
        routes_report_task.install_report_task_routes(type("App", (), {}), routes)
        routes_report_task.install_report_task_routes(type("App", (), {}), routes)
        self.assertEqual(len(routes), len(routes_report_task.ROUTES))
        self.assertTrue(routes[0][1].pattern.endswith("/report"))

    def test_app_registers_route_once(self):
        from server import app as app_mod
        patterns = [p.pattern for _m, p, _h in app_mod.ROUTES]
        self.assertEqual(sum(1 for p in patterns if p.endswith("/report")), 1)


if __name__ == "__main__":
    unittest.main()
