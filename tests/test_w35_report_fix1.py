# -*- coding: utf-8 -*-
"""Волна 35, доводчик P1-1…P1-3 и P2: отчёт по результату.

Тесты красные на старом коде и зелёные после правок:
* P1-1 — чистота файла вычисляется при выборе источника, чистые впереди, грязный
  помечается ``clean=false`` и «в файле есть черновые пометки» (``built_from.clean``);
* P1-2 — «Связи» строятся ТОЛЬКО по явным маркерам (стрелки, «зависит от»,
  «после»), «параллельно»/«или» — не рёбра; номера строк точные;
* P1-3 — шаблон ответа не выдумывает «Варианты»/«Риски», вкладка только с опорой;
* P2-a…h — служебные файлы, открытые вопросы, «Что затронуто», ведущий `---`,
  дубли рёбер, обрывы и `ns_…`, тип результата.

Данные вымышленные (кофейня, химчистка, грузоперевозки). Модели не вызываются.

    python -m unittest tests.test_w35_report_fix1 -v
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import server.picture as picture_mod                # noqa: E402
import server.report_from_result as builder         # noqa: E402
import server.result_source as result_source        # noqa: E402
import server.routes_report_task as routes_mod      # noqa: E402

RID = "t_cafe1001"


def cfg_of(base: str):
    data = os.path.join(base, "data")
    return SimpleNamespace(data_dir=data, vault_dir=os.path.join(base, "vault"),
                           state_dir=os.path.join(data, "state"),
                           reports_dir=os.path.join(data, "reports"),
                           allowed_roots=[data])


def write_file(base: str, rel: str, text: str) -> str:
    path = Path(base) / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return str(path)


def build(text: str, kind: str = "document") -> dict:
    return builder.build_from_result({"text": text, "kind": kind, "hash": "x",
                                      "source": {"kind": "file", "label": "Проба",
                                                 "path": ""}})


def tabs_of(spec: dict) -> list:
    return [str(block.get("text") or "") for block in spec.get("blocks") or []
            if block.get("type") == "heading" and block.get("level") == 2]


def items_of(spec: dict, title: str) -> list:
    """Пункты вкладки: (текст, source_ref) из checklist/table."""
    out, take = [], False
    for block in spec.get("blocks") or []:
        if block.get("type") == "heading" and block.get("level") == 2:
            take = block.get("text") == title
            continue
        if not take:
            continue
        if block.get("type") == "checklist":
            out += [(item.get("text"), item.get("source_ref")) for item in block.get("items") or []]
        elif block.get("type") == "table":
            out += [({k: v for k, v in row.items() if k != "source_ref"}, row.get("source_ref"))
                    for row in block.get("rows") or []]
    return out


def walk_refs(value, out, path=""):
    if isinstance(value, dict):
        if isinstance(value.get("source_ref"), dict):
            out.append((path, value["source_ref"]))
        for key, item in value.items():
            if key != "source_ref":
                walk_refs(item, out, path + "/" + str(key))
    elif isinstance(value, list):
        for index, item in enumerate(value):
            walk_refs(item, out, path + "[%d]" % index)


def norm_line(raw: str) -> str:
    text = str(raw or "").replace("\r", "")
    if text.strip().startswith("|"):
        cells = text.strip().strip("|").split("|")
        return " · ".join(cell for cell in (builder._clean(x) for x in cells) if cell)
    return builder._clean(text)


def bad_refs(spec: dict, text: str) -> list:
    lines = text.replace("\r\n", "\n").split("\n")
    refs = []
    walk_refs(spec, refs)
    out = []
    for path, ref in refs:
        quote = str(ref.get("quote") or "")
        core = quote[:-1].rstrip() if quote.endswith("…") else quote
        line = int(ref.get("line") or 0)
        raw = lines[line - 1] if 1 <= line <= len(lines) else ""
        if not core or core not in norm_line(raw):
            out.append((path, line, quote[:70]))
    return out


class TestCleanSource(unittest.TestCase):
    """P1-1: чистота файла при выборе источника."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = self.tmp.name
        self.cfg = cfg_of(self.base)
        self.dirty = write_file(self.base, "data/reports/проба-грязный.md",
                                "# Результат\n\nTODO: дописать раздел.\n")
        self.clean = write_file(self.base, "data/reports/проба-чистый.md",
                                "# Результат\n\nГотовый текст результата без пометок.\n")

    def tearDown(self):
        self.tmp.cleanup()

    def detail(self, *files):
        return {"id": RID, "room": "cafe", "spec": {}, "synthesis": {"text_md": ""},
                "picture": {"key_files": [{"title": title, "path": path, "kind": "file"}
                                          for title, path in files]}}

    def test_clean_file_preferred_over_dirty(self):
        res = result_source.resolve(self.detail(("Грязный", self.dirty),
                                                ("Чистый", self.clean)), self.cfg, "cafe", RID)
        self.assertEqual(res["source"]["label"], "Чистый")
        self.assertIs(res["source"]["clean"], True)
        spec = builder.build_from_result(res)
        self.assertIs(spec["built_from"]["clean"], True)

    def test_only_dirty_takes_least_dirty_and_marks_it(self):
        one = write_file(self.base, "data/reports/грязный-1.md",
                         "# Результат\n\nTODO: раз. TODO: два. черновик.\n")
        two = write_file(self.base, "data/reports/грязный-2.md",
                         "# Результат\n\nTODO: раз.\n")
        res = result_source.resolve(self.detail(("Первый", one), ("Второй", two)),
                                    self.cfg, "cafe", RID)
        self.assertEqual(res["state"], "ready")
        self.assertEqual(res["source"]["label"], "Второй")   # меньше пометок
        self.assertIs(res["source"]["clean"], False)
        self.assertIn("черновые", res["warning"])
        spec = builder.build_from_result(res)
        self.assertIs(spec["built_from"]["clean"], False)
        self.assertIn("черновые", spec["built_from"]["clean_note"])

    def test_route_marks_key_files_before_resolve(self):
        """Маршрут отчёта обязан вычислить clean (picture.view сам его не считает)."""
        stub = SimpleNamespace(cfg=self.cfg,
                               log=SimpleNamespace(warning=lambda *a, **k: None,
                                                   error=lambda *a, **k: None))
        detail = {"id": RID, "room": "cafe", "thread": [],
                  "metadata": {"picture": {"headline": "Витрина",
                                           "key_files": [{"title": "Итог", "path": self.dirty,
                                                          "kind": "file"}]}}}
        out = routes_mod.ReportTaskRoutes._result_detail(stub, {"id": "cafe"}, RID, detail)
        self.assertIs(out["picture"]["key_files"][0]["clean"], False)
        self.assertTrue(out["picture"]["key_files"][0]["issues"])


class TestEdges(unittest.TestCase):
    """P1-2: рёбра только по явным маркерам, точные строки."""

    SCHEMA = ("# План\n\n## Порядок работ\n\n```\n"
              "Э1 Данные ─► Э2 Витрина ─► Э3 Заказы\n"
              "        └──────────────► Э4 Сайт (параллельно Э2–Э3)\n"
              "```\n\n## Этапы\n\n### Э1. Данные\nТекст этапа один.\n\n"
              "### Э2. Витрина\nТекст этапа два.\n\n### Э3. Заказы\nТекст этапа три.\n\n"
              "### Э4. Сайт\nТекст этапа четыре.\n")

    def test_parallel_branch_is_not_an_edge(self):
        spec = build(self.SCHEMA)
        links = [row.get("link") for block in spec["blocks"] if block.get("type") == "table"
                 for row in block.get("rows") or []]
        self.assertFalse(any("Э3 → Э4" in str(link) for link in links),
                         "ветка «параллельно» не должна становиться шагом")
        self.assertIn("порядок: Э1 → Э2", links)
        self.assertIn("порядок: Э2 → Э3", links)

    def test_arrow_edges_point_to_the_schema_line(self):
        spec = build(self.SCHEMA)
        rows = [row for block in spec["blocks"] if block.get("type") == "table"
                for row in block.get("rows") or [] if str(row.get("link", "")).startswith("порядок:")]
        self.assertTrue(rows)
        for row in rows:
            self.assertEqual(row["source_ref"]["line"], 6)  # строка схемы, не ограждение ``` (5)

    def test_all_refs_are_on_their_lines(self):
        spec = build(self.SCHEMA)
        self.assertEqual(bad_refs(spec, self.SCHEMA), [])

    def test_parallel_section_not_edge(self):
        text = ("# План\n\n## Этапы\n\n### Э1. Данные\nТекст.\n\n### Э2. Витрина\nТекст.\n\n"
                "## Связи\n\n- Э2 идёт параллельно с Э1 или после него.\n")
        spec = build(text)
        rows = [row for block in spec["blocks"] if block.get("type") == "table"
                for row in block.get("rows") or [] if row.get("from") is not None]
        self.assertEqual(rows, [])


class TestAnswerTabs(unittest.TestCase):
    """P1-3: шаблон ответа не выдумывает вкладки."""

    def test_mentions_do_not_create_variants_or_risks(self):
        text = ("# Итог\n\nКомната готова, доступы проверены, открытых вопросов нет.\n\n"
                "## Что изменилось в этой версии\n\nВ свод больше не входят решения про "
                "вариант А для задач агентам: сняли как неактуальные.\n\n"
                "| Участник | Зона |\n|---|---|\n"
                "| lawyer | договоры, правовые риски, лицензии |\n")
        spec = build(text, "answer")
        names = tabs_of(spec)
        self.assertNotIn("Варианты и сравнение", names)
        self.assertNotIn("Риски", names)

    def test_why_tab_only_from_explicit_section(self):
        text = ("# Ответ\n\nКоротко: берём бота, это дешевле.\n\n"
                "Почему-то в тексте слово «почему» есть, но раздела причины нет.\n")
        spec = build(text, "answer")
        self.assertNotIn("Почему выбран", tabs_of(spec))

    def test_real_variants_and_risks_stay(self):
        text = ("# Ответ\n\nКоротко: берём первый вариант, он дешевле.\n\n"
                "## Варианты\n\n- Вариант А — быстро и дорого\n- Вариант Б — дешево и долго\n\n"
                "## Риски\n\n- Риск: подрядчик может сорвать срок.\n")
        spec = build(text, "answer")
        names = tabs_of(spec)
        self.assertIn("Варианты и сравнение", names)
        self.assertIn("Риски", names)
        self.assertEqual(len(items_of(spec, "Варианты и сравнение")), 2)


class TestQuestions(unittest.TestCase):
    """P2-b: открытые вопросы не помечаются закрытыми."""

    def test_open_question_is_not_closed(self):
        text = "# Документ\n\nКоротко: работа идёт.\n\n## Открытые вопросы\n- Нужно ли X?\n"
        spec = build(text)
        self.assertEqual(items_of(spec, "Какие вопросы закрывает"), [])
        opened = items_of(spec, "Что открыто")
        self.assertTrue(any("Нужно ли X" in str(text) for text, _ref in opened))

    def test_explicitly_closed_question_is_closed(self):
        text = "# Документ\n\n## Какие вопросы закрывает\n- Нужно ли X? — решено.\n"
        spec = build(text)
        closed = items_of(spec, "Какие вопросы закрывает")
        self.assertTrue(any("Нужно ли X" in str(item) for item, _ref in closed))
        self.assertFalse(any("Нужно ли X" in str(item) for item, _ref in items_of(spec, "Что открыто")))

    def test_question_without_marker_is_not_closed_even_in_closed_section(self):
        text = "# Документ\n\n## Какие вопросы закрывает\n- Нужно ли X?\n"
        spec = build(text)
        self.assertEqual(items_of(spec, "Какие вопросы закрывает"), [])

    def test_scheduled_close_is_not_a_closed_question(self):
        text = "# Документ\n\nОкно плана закрывается 22.12, работаем дальше.\n"
        spec = build(text)
        self.assertEqual(items_of(spec, "Какие вопросы закрывает"), [])


class TestP2(unittest.TestCase):
    """Остальные пункты P2."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = self.tmp.name
        self.cfg = cfg_of(self.base)

    def tearDown(self):
        self.tmp.cleanup()

    def test_service_files_are_not_results(self):
        guard = write_file(self.base, "data/state/guard.json", '{"incidents": 1}')
        journal = write_file(self.base, "data/state/cafe/journal.jsonl", '{"actor": "x"}\n')
        log = write_file(self.base, "data/logs/app.log", "start\n")
        for path in (guard, journal, log):
            text, _found, err = result_source.read_text(self.cfg, path)
            self.assertEqual(text, "")
            self.assertIn("служебн", err)
            with self.assertRaises(ValueError):
                result_source.check_choice({"id": RID}, self.cfg, "file", path)
        detail = {"id": RID, "room": "cafe", "picture": {"key_files": [
            {"title": "Журнал", "path": journal, "kind": "file"}]},
            "spec": {}, "synthesis": {"text_md": ""}}
        self.assertEqual(result_source.candidates(detail, self.cfg, "cafe"), [])

    def test_touched_links_real_lines(self):
        text = ("# Изменения\n\nВступление без путей, просто текст абзаца подлиннее.\n\n"
                "## Что затронуто\n\nИзменён файл `C:/cafe/src/server/app.py`.\n")
        spec = build(text, "changes")
        refs = [ref for _row, ref in items_of(spec, "Что затронуто") if ref]
        self.assertTrue(refs)
        self.assertNotIn(1, [ref.get("line") for ref in refs])

    def test_leading_rule_without_yaml_keeps_document(self):
        text = "---\n# Итог\nТекст результата, который нельзя терять.\n---\n"
        spec = build(text)
        self.assertTrue(tabs_of(spec))
        self.assertIn("нельзя терять", json.dumps(spec, ensure_ascii=False))

    def test_real_frontmatter_is_skipped(self):
        text = "---\ntitle: Итог\ntags: [cafe]\n---\n# Итог\nТекст результата.\n"
        spec = build(text)
        self.assertIn("Текст результата", json.dumps(spec, ensure_ascii=False))

    def test_graph_has_no_duplicate_edges(self):
        text = ("# Схема\n\n## Этапы\n\n### Э1. Данные\nТекст.\n\n### Э2. Витрина\nТекст.\n\n"
                "### Э3. Заказы\nТекст.\n\n## Порядок работ\n\n```\nЭ1 ─► Э2 ─► Э3\n```\n")
        spec = build(text)
        edges = [(edge["from"], edge["to"]) for block in spec["blocks"]
                 if block.get("type") == "graph" for edge in block.get("edges") or []]
        self.assertTrue(edges)
        self.assertEqual(len(edges), len(set(edges)))

    def test_abbreviations_and_internal_ids(self):
        text = ("# Свод\n\n## Что изменилось\n- В ред. 15 убраны лишние слова.\n\n"
                "## Что дальше\n- ns_ddf91e2a: Михаилу прочитать ред. 15 и сказать, что править.\n")
        spec = build(text)
        blob = json.dumps(spec, ensure_ascii=False)
        rows = [row for block in spec["blocks"] if block.get("type") == "table"
                for row in block.get("rows") or []]
        abouts = [row.get("about") for row in rows]
        self.assertNotIn("ns_ddf91e2a", blob)
        self.assertNotIn("В ред.", abouts)
        self.assertTrue(any("В ред. 15 убраны" in str(about) for about in abouts))

    def test_kind_is_never_empty_for_human_answer(self):
        from server.task_spec import RESULT_KINDS
        self.assertIn(result_source.kind_of("Нужно ответить клиенту письмом"), RESULT_KINDS)
        self.assertIn("document", RESULT_KINDS)


class TestPictureMarks(unittest.TestCase):
    """P1-1: picture.mark_key_files — те же правила чистоты, что у отчёта."""

    def test_mark_key_files_sets_clean(self):
        with tempfile.TemporaryDirectory() as base:
            cfg = cfg_of(base)
            path = write_file(base, "data/reports/проба.md", "# Итог\n\nTODO: дописать.\n")
            picture = {"key_files": [{"title": "Проба", "path": path, "kind": "file"}]}
            picture_mod.mark_key_files(cfg, {"id": "cafe"}, picture)
            self.assertIs(picture["key_files"][0]["clean"], False)
            self.assertTrue(picture["key_files"][0]["issues"])


if __name__ == "__main__":
    unittest.main()
