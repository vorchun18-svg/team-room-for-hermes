# -*- coding: utf-8 -*-
"""Волна 35, пакет B (Д85): результат задачи и отчёт ПО РЕЗУЛЬТАТУ.

Что держим
----------
1. K1: строка «Что будет результатом» в ТЗ (`tz.result`): ``{kind, what, path}``,
   статус предложена/согласована, правка человеком, ``spec.result_missing``.
   Старые ТЗ без строки отпечаток НЕ меняют (версия не растёт на пустом месте).
2. ``server/result_source.resolve``: порядок «строка ТЗ → чистый ключевой файл
   картины → итоговый свод»; файл читается ТОЛЬКО из разрешённых папок; нет
   результата — ``state='ask'`` с вопросом и кандидатами. Решения, этапы,
   вопросы, карточки и расход результатом не считаются никогда.
3. ``server/report_from_result.build_from_result``: детерминированные вкладки по
   виду результата (документ/ответ/изменения/действие), КАЖДЫЙ пункт и каждая
   вкладка со ссылкой ``source_ref {line, quote}``, вверху «Построен по: …»,
   в спецификации ``built_from``. Вкладок о ходе работы нет вообще.
4. Маршруты: GET ``{state: ready|ask|none, source, report, question, built_from}``;
   действия ``report_build`` (при ask НЕ строит), ``report_set_source`` (выбор
   человека + пересборка, путь вне папок отвергается), ``report_ask_answer``
   (человек сказал, что считать результатом → в ТЗ и в отчёт).

Данные вымышленные (кофейня, химчистка, грузоперевозки). Модели не вызываются.

    python -m unittest tests.test_w35_report_result -v
"""
from __future__ import annotations

import contextlib
import hashlib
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

import server.contract as contract_mod              # noqa: E402
import server.contract_w33_spec as contract_spec    # noqa: E402
import server.registry as registry_mod              # noqa: E402
import server.report_from_result as result_builder  # noqa: E402
import server.result_source as result_source        # noqa: E402
import server.routes_report_task as routes_mod      # noqa: E402
import server.task_spec as spec_mod                 # noqa: E402
from server.http_util import ApiError               # noqa: E402
from tests.helpers import Sandbox, SimAgents        # noqa: E402

RID = "t_cafe0001"
FORBIDDEN = ("Ход работы", "Решения", "Кто чем занят", "Вопросы", "Этапы",
             "Как делали", "Файлы")


# ---------------------------------------------------------------- фикстуры
CAFE_DOC = """# ТЗ: Витрина кофейни

Документ описывает витрину кофейни, заказы и работу смен. Цель — чтобы новый сотрудник вышел на смену без обучения «на ходу».

## 1. Витрина

Витрина показывает напитки дня и выпечку с ценами. Сотрудник видит остаток и может скрыть позицию, которой нет.

## 2. Заказы

Раздел 2 опирается на раздел 1: заказ собирается из позиций витрины. Заказ закрывается только после оплаты.

## 3. Смены

Раздел 3 описывает открытие и закрытие смены. Смена закрывается только старшим сотрудником.

## Связи

- Заказы (раздел 2) используют позиции витрины (раздел 1).
- Смены (раздел 3) включают отчёт по заказам за смену.

## Требования

- Интерфейс должен быть удобен для сенсорного использования — крупные кнопки под планшет.
- Только сотрудник с ролью «старший» может закрыть смену.
- Время отклика экрана — не более 1 секунды.

## Какие вопросы закрывает

- Какие напитки показывать утром.
- Кто имеет право закрыть смену.

## На что обратить внимание

Важно: интерфейс под сенсорное использование — крупные кнопки под планшет.
Риск: если витрина не обновилась, сотрудник продаст то, чего нет.

## Что открыто

- Открыт вопрос доставки заказов.
- Не решено, как показывать стоп-лист в часы пик.
"""

LAUNDRY_ANSWER = """Вывод: принимаем заказы через Telegram-бота, WhatsApp — каркасом на потом.

## Варианты

- Telegram-бот — быстрый запуск, готовые платежи.
- WhatsApp — шире охват, но модерация и шаблоны.
- Сайт с формой — долго и дорого на старте.

## Почему выбран Telegram

- Выбран потому что запуск за две недели и низкая стоимость.
- Потому что у клиентов уже есть Telegram.

## Риски

- Риск: ограничение Telegram на рассылки.
- Ограничение: нет корзины в один клик.
"""

FREIGHT_CHANGES = """# Изменения в расчёте доставки грузов

## Что сделано

- Добавили расчёт доставки по зонам.
- Убрали ручную ставку.

## Как проверить

- Открыть заказ и нажать «Рассчитать доставку».
- Запустить тест delivery_test.py.

## Что затронуто

- Файл src/delivery.py
- Экран оформления заказа
"""

FREIGHT_ACTION = """# Письмо перевозчику

Отправили письмо перевозчику с новым объёмом партии.

## Кому

- Кому: перевозчик «Груз-Сервис», Мария.

## Когда

- Когда: 05.12.2026, до 12:00.

## Ответ

- Ответ: подтвердили 05.12, срок 3 дня.
"""


def cfg_of(base: str):
    """Настройки как у приложения: данные, Vault, состояние."""
    data = os.path.join(base, "data")
    return SimpleNamespace(data_dir=data, vault_dir=os.path.join(base, "vault"),
                           state_dir=os.path.join(data, "state"),
                           reports_dir=os.path.join(data, "reports"))


def write_file(base: str, rel: str, text: str) -> str:
    path = Path(base) / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return str(path)


def spec_detail(result=None, **kwargs) -> dict:
    spec = {"state": "draft", "version": 1, "title": "ТЗ", "goal": "",
            "results": [], "items": [], "result": result, "result_missing": result is None}
    detail = {"id": RID, "room": "cafe", "title": "Витрина кофейни",
              "title_short": "Витрина", "status": "working", "spec": spec,
              "picture": {}, "synthesis": {"state": "none", "text_md": "", "version": 0},
              "decisions": [], "next_steps": [], "open_questions": [], "tree": [],
              "artifacts": []}
    detail.update(kwargs)
    return detail


def walk_items(spec: dict):
    """Все пункты отчёта: (блок, ключ, элемент) для проверки source_ref."""
    out = []

    def visit(items):
        for block in items if isinstance(items, list) else []:
            if not isinstance(block, dict):
                continue
            for key in ("items", "rows"):
                for element in block.get(key) or []:
                    if isinstance(element, dict):
                        out.append((block.get("type"), key, element))
            for key in ("tabs", "blocks"):
                visit(block.get(key))

    visit(spec.get("blocks"))
    return out


def tab_titles(report: dict) -> list:
    return [str(tab.get("title") or "") for tab in report.get("tabs") or []]


def headings(spec: dict) -> list:
    return [str(block.get("text") or "") for block in spec.get("blocks") or []
            if isinstance(block, dict) and block.get("type") == "heading"]


class Stub(routes_mod.ReportTaskRoutes):
    """App-подобная заглушка: ручка отчёта без живого сервера."""

    def __init__(self, cfg, detail_data=None, error=None):
        self.cfg = cfg
        self.log = SimpleNamespace(error=lambda *a, **k: None,
                                   warning=lambda *a, **k: None)
        self._detail_data = detail_data if detail_data is not None else spec_detail()
        self._error = error

    def call(self, name, attr, *attempts):
        func = getattr(__import__("server.reports", fromlist=["x"]), attr)
        args = attempts[0][0] if attempts else ()
        return func(*args)

    def _find_record(self, rid):
        if self._error:
            raise self._error
        return {"id": "cafe"}, {"root_id": rid, "extra_cards": [], "critic": None,
                                "answers": None}

    def _detail(self, room, rid, extra=None, critic=None, answers=None, **kw):
        return self._detail_data

    def _result_detail(self, room, rid, detail):
        # В тесте деталь — это готовый вход контракта; живое приложение дополняет
        # её чтением ТЗ/картины (проверяется отдельным классом на песочнице).
        return detail


# ---------------------------------------------------------------- источник
class TestResolve(unittest.TestCase):
    """Что считать результатом: порядок, разрешённые папки, вопрос человеку."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = self.tmp.name
        self.cfg = cfg_of(self.base)
        self.doc = write_file(self.base, "data/materials/cafe/tz.md", CAFE_DOC)

    def tearDown(self):
        self.tmp.cleanup()

    def test_spec_what_plus_svod(self):
        detail = spec_detail({"kind": "answer", "what": "Вывод: берём бота.",
                              "path": "", "status": "agreed"},
                             synthesis={"state": "ready", "text_md": "Свод: бот выбран.",
                                        "version": 2})
        res = result_source.resolve(detail, self.cfg, "cafe", RID)
        self.assertEqual(res["state"], "ready")
        self.assertEqual(res["source"]["kind"], "spec")
        self.assertEqual(res["kind"], "answer")
        self.assertIn("берём бота", res["text"])
        self.assertIn("бот выбран", res["text"])

    def test_spec_path_reads_allowed_file(self):
        detail = spec_detail({"kind": "document", "what": "ТЗ витрины",
                              "path": self.doc, "status": "proposed"})
        res = result_source.resolve(detail, self.cfg, "cafe", RID)
        self.assertEqual(res["state"], "ready")
        self.assertEqual(res["source"]["kind"], "spec")
        self.assertEqual(res["kind"], "document")
        self.assertIn("Витрина кофейни", res["text"])
        self.assertEqual(res["source"]["path"], str(Path(self.doc).resolve()))

    def test_path_outside_allowed_folders_falls_back(self):
        outside = write_file(tempfile.mkdtemp(prefix="w35-outside-"), "secret.md", "чужой")
        detail = spec_detail({"kind": "document", "what": "ТЗ витрины", "path": outside},
                             synthesis={"state": "ready", "text_md": "Свод: готово.",
                                        "version": 1})
        res = result_source.resolve(detail, self.cfg, "cafe", RID)
        self.assertEqual(res["state"], "ready")
        self.assertIn("ТЗ витрины", res["text"])
        self.assertEqual(res["source"]["path"], None)
        self.assertIn("вне разрешённых", res["warning"])

    def test_clean_key_file_and_dirty_skipped(self):
        dirty = write_file(self.base, "data/materials/cafe/журнал.md", "ход обсуждения")
        clean = write_file(self.base, "data/reports/cafe/svod.md",
                           "# Свод\n\nЗаказы сведены за неделю.")
        detail = spec_detail(picture={"present": True, "key_files": [
            {"title": "Журнал", "path": dirty, "kind": "file", "clean": False},
            {"title": "Свод", "path": clean, "kind": "file", "clean": True}]})
        res = result_source.resolve(detail, self.cfg, "cafe", RID)
        self.assertEqual(res["source"]["kind"], "file")
        self.assertEqual(res["source"]["label"], "Свод")
        self.assertIn("сведены за неделю", res["text"])

    def test_no_result_asks_and_never_uses_process(self):
        detail = spec_detail(
            decisions=[{"text": "Работаем с двумя перевозчиками", "status": "accepted"}],
            next_steps=[{"text": "Сверить остатки", "state": "open"}],
            open_questions=[{"text": "Какой канал первым?"}],
            tree=[{"id": RID, "title": "Корень", "status": "working"}])
        res = result_source.resolve(detail, self.cfg, "cafe", RID)
        self.assertEqual(res["state"], "ask")
        self.assertEqual(res["text"], "")
        self.assertEqual(res["question"]["text"], "Что считать результатом этой задачи?")
        self.assertEqual(res["question"]["candidates"], [])

    def test_candidates_are_files_and_svod_only(self):
        art = write_file(self.base, "data/materials/freight/nakladnaya.csv", "a,b\n1,2\n")
        detail = spec_detail(
            artifacts=[{"kind": "file", "title": "Накладная", "path": art}],
            decisions=[{"text": "Решение, а не результат"}])
        res = result_source.resolve(detail, self.cfg, "freight", RID)
        self.assertEqual(res["state"], "ask")
        labels = [item["label"] for item in res["question"]["candidates"]]
        self.assertEqual(labels, ["Накладная"])
        # Свод — тоже кандидат, когда он есть; решения/этапы — никогда.
        detail["synthesis"] = {"state": "ready", "text_md": "Свод: партия ушла.",
                               "version": 1}
        labels = [item["label"] for item in result_source.candidates(detail)]
        self.assertIn("Накладная", labels)
        self.assertIn("Итоговый свод задачи", labels)
        self.assertNotIn("Решение, а не результат", labels)
        kinds = {item["kind"] for item in result_source.candidates(detail)}
        self.assertEqual(kinds, {"file", "svod"})

    def test_override_wins_and_is_kept(self):
        svod = "Свод: заказы сведены."
        detail = spec_detail({"kind": "document", "what": "ТЗ", "path": ""},
                             synthesis={"state": "ready", "text_md": svod, "version": 1})
        result_source.save_override(self.cfg, "cafe", RID, "file", self.doc, "ТЗ файлом")
        res = result_source.resolve(detail, self.cfg, "cafe", RID)
        self.assertEqual(res["source"]["kind"], "file")
        self.assertEqual(res["by"], "human")
        self.assertTrue((Path(self.cfg.state_dir) / "reports-built" / "cafe"
                         / (RID + ".source.json")).is_file())
        # Без override снова обычный порядок.
        res2 = result_source.resolve(detail, self.cfg, "cafe", RID, override={})
        self.assertEqual(res2["source"]["kind"], "spec")

    def test_choice_outside_rejected_by_check(self):
        outside = write_file(tempfile.mkdtemp(prefix="w35-outside2-"), "x.md", "чужой")
        detail = spec_detail()
        with self.assertRaises(ValueError) as ctx:
            result_source.check_choice(detail, self.cfg, "file", outside)
        self.assertIn("вне разрешённых", str(ctx.exception))

    def test_kind_heuristic(self):
        self.assertEqual(result_source.kind_of("## Что сделано\n- добавили\n## Как проверить\n- тест"),
                         "changes")
        self.assertEqual(result_source.kind_of(LAUNDRY_ANSWER), "answer")
        self.assertEqual(result_source.kind_of(CAFE_DOC), "document")
        self.assertEqual(result_source.kind_of("что-то", "action"), "action")


# ---------------------------------------------------------------- сборка
class TestBuildFromResult(unittest.TestCase):
    """Отчёт по результату: вкладки по виду, ссылки на текст, без процесса."""

    def build(self, text: str, kind: str, label: str = "Результат задачи", path=""):
        resolved = {"state": "ready", "text": text, "kind": kind, "hash": "abc123",
                    "source": {"kind": "spec", "label": label, "path": path}}
        spec = result_builder.build_from_result(resolved)
        _norm, errors, warnings = result_builder.validate_spec(spec)
        self.assertEqual(errors, [])
        self.assertEqual(warnings, [])
        return spec

    def test_document_tabs(self):
        spec = self.build(CAFE_DOC, "document", "ТЗ «Витрина кофейни»")
        report = __import__("server.report_from_task", fromlist=["x"]).report_object(
            spec, RID, "built")
        titles = tab_titles(report)
        for expected in ("Состав", "Связи", "Существенные условия и требования",
                         "На что обратить внимание", "Что открыто"):
            self.assertIn(expected, titles, titles)
        self.assertNotIn("Решения", titles)

    def test_tablet_example_in_attention(self):
        spec = self.build(CAFE_DOC, "document")
        rows = [row for block in spec["blocks"] if block.get("type") == "table"
                for row in block.get("rows") or []
                if "планшет" in str(row.get("what") or "").lower()]
        self.assertTrue(rows, "пример про крупные кнопки под планшет не попал в отчёт")
        self.assertTrue(any(row.get("source_ref", {}).get("line") for row in rows))
        self.assertIn("сенсорное", rows[0]["why"])

    def test_every_item_and_tab_has_source_ref(self):
        for text, kind in ((CAFE_DOC, "document"), (LAUNDRY_ANSWER, "answer"),
                           (FREIGHT_CHANGES, "changes"), (FREIGHT_ACTION, "action")):
            spec = self.build(text, kind)
            report = __import__("server.report_from_task", fromlist=["x"]).report_object(
                spec, RID, "built")
            for tab in report["tabs"]:
                self.assertTrue(tab.get("source_ref"), "вкладка без ссылки: %s" % tab["title"])
            for block, key, element in walk_items(spec):
                if block == "stats":
                    continue
                self.assertTrue(element.get("source_ref"),
                                "пункт без ссылки: %s %s" % (block, element))
                ref = element["source_ref"]
                self.assertGreaterEqual(int(ref.get("line") or 0), 1)
                self.assertTrue(ref.get("quote"))
                self.assertLessEqual(len(ref["quote"]), 120)

    def test_answer_tabs(self):
        titles = tab_titles(__import__("server.report_from_task", fromlist=["x"]).report_object(
            self.build(LAUNDRY_ANSWER, "answer"), RID, "built"))
        for expected in ("Вывод", "Варианты и сравнение", "Почему выбран", "Риски"):
            self.assertIn(expected, titles)

    def test_changes_and_action_tabs(self):
        changes = tab_titles(__import__("server.report_from_task", fromlist=["x"]).report_object(
            self.build(FREIGHT_CHANGES, "changes"), RID, "built"))
        for expected in ("Что умеет", "Как проверить", "Что затронуто"):
            self.assertIn(expected, changes)
        action = tab_titles(__import__("server.report_from_task", fromlist=["x"]).report_object(
            self.build(FREIGHT_ACTION, "action"), RID, "built"))
        for expected in ("Что сделано", "Кому", "Когда", "Ответ"):
            self.assertIn(expected, action)

    def test_top_callout_and_built_from(self):
        spec = self.build(CAFE_DOC, "document", "ТЗ «Витрина кофейни»", path="C:/x/tz.md")
        first = spec["blocks"][0]
        self.assertEqual(first["type"], "callout")
        self.assertIn("Построен по: ТЗ «Витрина кофейни»", first["title"])
        self.assertEqual(spec["built_from"]["kind"], "spec")
        self.assertEqual(spec["built_from"]["label"], "ТЗ «Витрина кофейни»")
        self.assertEqual(spec["built_from"]["hash"], "abc123")
        self.assertIn("не тот результат", first["md"])

    def test_no_process_tabs_anywhere(self):
        svod = "Итог: собрали смету. Решения: работаем с двумя перевозчиками."
        cases = [(CAFE_DOC, "document"), (LAUNDRY_ANSWER, "answer"),
                 (FREIGHT_CHANGES, "changes"), (FREIGHT_ACTION, "action"),
                 (svod, "answer"), ("Короткий ответ одной строкой.", "answer")]
        for text, kind in cases:
            spec = self.build(text, kind)
            report = __import__("server.report_from_task", fromlist=["x"]).report_object(
                spec, RID, "built")
            for title in tab_titles(report) + headings(spec):
                for forbidden in FORBIDDEN:
                    self.assertNotEqual(title.strip().lower(), forbidden.lower(),
                                        "вкладка о процессе: %s" % title)

    def test_refs_point_to_real_lines(self):
        spec = self.build(CAFE_DOC, "document")
        lines = CAFE_DOC.split("\n")
        for block, key, element in walk_items(spec):
            ref = element.get("source_ref") or {}
            if not ref:
                continue
            number = int(ref["line"])
            self.assertTrue(1 <= number <= len(lines))
            quote = ref["quote"].rstrip("…")
            self.assertIn(quote[:40].lower(), lines[number - 1].lower())


# ---------------------------------------------------------------- маршруты
class TestRoutes(unittest.TestCase):
    """GET и действия: 200 без тупиков, вопрос вместо отчёта, выбор источника."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = self.tmp.name
        self.cfg = cfg_of(self.base)
        self.doc = write_file(self.base, "data/materials/cafe/tz.md", CAFE_DOC)
        self.built = Path(self.cfg.state_dir) / "reports-built" / "cafe" / (RID + ".json")

    def tearDown(self):
        self.tmp.cleanup()

    def test_get_source_found_is_none_with_label(self):
        detail = spec_detail({"kind": "document", "what": "ТЗ", "path": self.doc})
        status, payload, _headers = Stub(self.cfg, detail_data=detail).h_task_report({}, None, RID)
        self.assertEqual(status, 200)
        self.assertEqual(payload["state"], "none")
        self.assertTrue(payload["can_build"])
        self.assertEqual(payload["source"]["kind"], "spec")
        self.assertEqual(payload["result_kind"], "document")
        self.assertIsNone(payload["report"])

    def test_get_without_result_asks(self):
        detail = spec_detail()
        status, payload, _headers = Stub(self.cfg, detail_data=detail).h_task_report({}, None, RID)
        self.assertEqual(status, 200)
        self.assertEqual(payload["state"], "ask")
        self.assertEqual(payload["question"]["text"], "Что считать результатом этой задачи?")
        self.assertIsNone(payload["report"])
        self.assertIn("результат", payload["why"].lower())

    def test_routes_do_not_call_legacy_build(self):
        """Маршруты отчёта не зовут старый `report_from_task.build` (Д85).

        Старая сборка — снимок процесса; она остаётся только внутренней
        (from_markdown/validate/report_object). Если маршрут снова начнёт её
        звать, тест упадёт.
        """
        from server import report_from_task as legacy
        detail = spec_detail({"kind": "document", "what": "ТЗ витрины", "path": self.doc})
        stub = Stub(self.cfg, detail_data=detail)
        room, rec = stub._find_record(RID)
        calls = []
        original = legacy.build

        def forbidden(*args, **kwargs):
            calls.append(1)
            raise AssertionError("старый report_from_task.build вызван из маршрута")

        legacy.build = forbidden
        try:
            status, payload, _headers = stub._report_action(room, rec, RID, {}, "report_build")
        finally:
            legacy.build = original
        self.assertEqual(calls, [])
        self.assertEqual(status, 200)
        self.assertEqual(payload["state"], "ready")

    def test_markdown_in_card_report_field_is_not_a_registry_report(self):
        """Обычный документ в metadata.report — не отчёт реестра.

        На боевых данных у задачи в поле `report` лежит «Платформа —
        фактическое состояние.md». Его нельзя читать как JSON-отчёт: страница
        получала ложное «некорректный JSON» в причине.
        """
        md = write_file(self.base, "data/materials/cafe/фактическое состояние.md",
                        "# Фактическое состояние\n\nЭто документ человека, не отчёт.\n")
        detail = spec_detail(report={"available": True, "kind": "spec", "path": md,
                                     "title": "Фактическое состояние"})
        status, payload, _headers = Stub(self.cfg, detail_data=detail).h_task_report({}, None, RID)
        self.assertEqual(status, 200)
        self.assertNotIn("некорректный JSON", payload.get("why") or "")
        self.assertEqual(payload["state"], "ask")

    def test_build_when_ask_does_not_create_report(self):
        stub = Stub(self.cfg, detail_data=spec_detail())
        room, rec = stub._find_record(RID)
        status, payload, _headers = stub._report_action(room, rec, RID, {}, "report_build")
        self.assertEqual(status, 200)
        self.assertEqual(payload["state"], "ask")
        self.assertIsNone(payload["report"])
        self.assertTrue(payload.get("question"))
        self.assertFalse(self.built.exists())

    def test_build_ready_then_get_ready(self):
        detail = spec_detail({"kind": "document", "what": "ТЗ витрины", "path": self.doc})
        stub = Stub(self.cfg, detail_data=detail)
        room, rec = stub._find_record(RID)
        status, payload, _headers = stub._report_action(room, rec, RID, {}, "report_build")
        self.assertEqual(status, 200)
        self.assertEqual(payload["state"], "ready")
        self.assertTrue(payload["report"]["tabs"])
        self.assertEqual(payload["built_from"]["kind"], "spec")
        self.assertTrue(self.built.is_file())
        _status, view, _headers = stub.h_task_report({}, None, RID)
        self.assertEqual(view["state"], "ready")
        self.assertEqual(view["source"]["kind"], "spec")
        self.assertEqual(view["report"]["source"], "built")
        self.assertIn("Состав", tab_titles(view["report"]))
        # Реестр отчётов не тронут.
        self.assertFalse((Path(self.cfg.data_dir) / "reports").exists())

    def test_set_source_file_and_persist(self):
        detail = spec_detail()
        stub = Stub(self.cfg, detail_data=detail)
        room, rec = stub._find_record(RID)
        status, payload, _headers = stub._report_action(
            room, rec, RID, {"kind": "file", "path": self.doc, "label": "ТЗ из папки"},
            "report_set_source")
        self.assertEqual(status, 200)
        self.assertEqual(payload["state"], "ready")
        self.assertEqual(payload["built_from"]["kind"], "file")
        override = Path(self.cfg.state_dir) / "reports-built" / "cafe" / (RID + ".source.json")
        self.assertTrue(override.is_file())
        self.assertEqual(json.loads(override.read_text(encoding="utf-8"))["kind"], "file")
        # Новый запрос (другая деталь без результата) — выбор человека помнится.
        _s, view, _h = Stub(self.cfg, detail_data=spec_detail()).h_task_report({}, None, RID)
        self.assertEqual(view["state"], "ready")
        self.assertEqual(view["source"]["label"], "ТЗ из папки")

    def test_set_source_outside_rejected(self):
        outside = write_file(tempfile.mkdtemp(prefix="w35-outside3-"), "x.md", "чужой")
        stub = Stub(self.cfg, detail_data=spec_detail())
        room, rec = stub._find_record(RID)
        with self.assertRaises(ApiError) as ctx:
            stub._report_action(room, rec, RID, {"kind": "file", "path": outside},
                                "report_set_source")
        self.assertEqual(ctx.exception.status, 400)
        self.assertIn("вне разрешённых", ctx.exception.message)
        self.assertFalse((Path(self.cfg.state_dir) / "reports-built" / "cafe"
                          / (RID + ".source.json")).exists())

    def test_set_source_svod_without_svod_rejected(self):
        stub = Stub(self.cfg, detail_data=spec_detail())
        room, rec = stub._find_record(RID)
        with self.assertRaises(ApiError) as ctx:
            stub._report_action(room, rec, RID, {"kind": "svod"}, "report_set_source")
        self.assertEqual(ctx.exception.status, 400)
        self.assertIn("свода", ctx.exception.message.lower())

    def test_ask_answer_saves_result_and_builds(self):
        detail = spec_detail()
        stub = Stub(self.cfg, detail_data=detail)
        room, rec = stub._find_record(RID)
        text = "## Варианты\n\n- Бот — быстро\n- Сайт — долго\n\n## Почему выбран\n\n- Выбран бот потому что быстро."
        status, payload, _headers = stub._report_action(
            room, rec, RID, {"text": text, "kind": "answer"}, "report_ask_answer")
        self.assertEqual(status, 200)
        self.assertEqual(payload["state"], "ready")
        self.assertEqual(payload["result"]["status"], "agreed")
        self.assertEqual(payload["result"]["source"], "human")
        stored = json.loads((Path(self.cfg.state_dir) / "specs" / (RID + ".json"))
                            .read_text(encoding="utf-8"))
        self.assertEqual(stored["result"]["source"], "human")
        self.assertEqual(payload["built_from"]["kind"], "spec")
        self.assertIn("Варианты и сравнение", tab_titles(payload["report"]))

    def test_ask_answer_empty_is_clear_400(self):
        stub = Stub(self.cfg, detail_data=spec_detail())
        room, rec = stub._find_record(RID)
        with self.assertRaises(ApiError) as ctx:
            stub._report_action(room, rec, RID, {"text": "   "}, "report_ask_answer")
        self.assertEqual(ctx.exception.status, 400)
        self.assertIn("Напишите", ctx.exception.message)

    def test_registry_report_stays_main(self):
        folder = Path(self.cfg.data_dir) / "reports" / "cafe" / "r-20261201-1010-abcd"
        folder.mkdir(parents=True)
        (folder / "report.json").write_text(json.dumps({
            "version": 1, "title": "Отчёт команды",
            "blocks": [{"type": "heading", "text": "Часть", "level": 2},
                       {"type": "text", "md": "Готовый отчёт."}]}, ensure_ascii=False),
            encoding="utf-8")
        ref = {"available": True, "kind": "spec", "path": str(folder / "report.json"),
               "title": "Отчёт команды"}
        stub = Stub(self.cfg, detail_data=spec_detail(report=ref))
        room, rec = stub._find_record(RID)
        _s, payload, _h = stub._report_action(room, rec, RID, {}, "report_build")
        self.assertTrue(payload.get("already"))
        _s, view, _h = stub.h_task_report({}, None, RID)
        self.assertEqual(view["state"], "ready")
        self.assertEqual(view["report"]["title"], "Отчёт команды")

    def test_legacy_process_report_not_shown(self):
        """Старый отчёт-снимок процесса (волна 33) не показываем: строим по результату."""
        self.built.parent.mkdir(parents=True, exist_ok=True)
        self.built.write_text(json.dumps({
            "rid": RID, "room": "cafe", "built_at": 1796354236,
            "spec": {"version": 1, "title": "Отчёт по задаче",
                     "blocks": [{"type": "heading", "text": "Ход работы", "level": 2},
                                {"type": "text", "md": "Снимок процесса."}]}},
            ensure_ascii=False), encoding="utf-8")
        detail = spec_detail({"kind": "document", "what": "ТЗ витрины", "path": self.doc})
        stub = Stub(self.cfg, detail_data=detail)
        _s, view, _h = stub.h_task_report({}, None, RID)
        self.assertEqual(view["state"], "none")
        self.assertIsNone(view["report"])
        self.assertTrue(view.get("legacy_report"))
        room, rec = stub._find_record(RID)
        _s, built, _h = stub._report_action(room, rec, RID, {}, "report_build")
        self.assertEqual(built["state"], "ready")
        self.assertEqual(built["built_from"]["kind"], "spec")
        _s, view, _h = stub.h_task_report({}, None, RID)
        self.assertEqual(view["state"], "ready")
        self.assertNotIn("Ход работы", tab_titles(view["report"]))

    def test_actions_and_routes_registered(self):
        for name in ("report_build", "report_set_source", "report_ask_answer", "report_import"):
            self.assertIn(name, routes_mod.REPORT_ACTIONS)
        from server import app_common
        for name in ("report_build", "report_set_source", "report_ask_answer"):
            self.assertIn(name, app_common.ACTION_ALLOWED)
        self.assertEqual(routes_mod.STATES, ("ready", "ask", "none"))


# ---------------------------------------------------------------- ТЗ (K1)
class TestSpecResult(unittest.TestCase):
    """Строка «Что будет результатом» в ТЗ: разбор, статусы, правка человеком."""

    @classmethod
    def setUpClass(cls):
        cls._stack = contextlib.ExitStack()
        cls.sb = cls._stack.enter_context(Sandbox())
        cls.cfg = cls.sb.cfg
        cls.sim = SimAgents(cls.sb)
        cls.room = {"id": "cafe", "title": "Кофейня", "board": "team",
                    "tenant": "room:cafe", "orchestrator": "team-director",
                    "critic": "team-critic",
                    "members": [{"profile": "team-director", "role": "orchestrator"},
                                {"profile": "team-ops", "role": "worker"}]}
        cls.real_before = cls.sb.snapshot_real()

    @classmethod
    def tearDownClass(cls):
        try:
            cls.sb.assert_real_untouched(cls.real_before)
        finally:
            cls._stack.close()

    def _root(self, title: str = "Собрать витрину кофейни") -> str:
        root_id = self.sim.card(title, "team-director", status="todo", tenant="room:cafe",
                                body=title)
        registry_mod.add_request(self.cfg, "cafe", {
            "root_id": root_id, "slug": "r-w35-%s" % root_id[2:], "title": title,
            "text": title, "created_at": 1, "critic": False, "mode": "auto",
            "extra_cards": [],
        })
        return root_id

    def test_01_result_parsed_and_agreed(self):
        tz = {"title": "Витрина", "goal": "Описать витрину",
              "results": ["ТЗ витрины"],
              "result": {"kind": "document", "what": "ТЗ витрины одним файлом",
                         "path": "C:/data/materials/cafe/tz.md"},
              "items": [{"id": "i1", "text": "Витрина описана"}]}
        root = self._root()
        self.sim.comment(root, "team-director",
                         "[ТЗ]\n```json\n%s\n```" % json.dumps({"tz": tz}, ensure_ascii=False))
        view = spec_mod.view(self.cfg, self.room, root)
        self.assertEqual(view["result"]["kind"], "document")
        self.assertEqual(view["result"]["what"], "ТЗ витрины одним файлом")
        self.assertEqual(view["result"]["path"], "C:/data/materials/cafe/tz.md")
        self.assertEqual(view["result"]["status"], "proposed")
        self.assertFalse(view["result_missing"])
        self.assertIn("Что будет результатом", view["text_md"])
        summary = spec_mod.summary(self.cfg, self.room, root)
        self.assertFalse(summary["result_missing"])
        self.assertEqual(summary["result"]["status"], "proposed")

        spec_mod.approve(self.cfg, self.room, root)
        self.assertEqual(spec_mod.view(self.cfg, self.room, root)["result"]["status"], "agreed")

        spec_mod.reopen(self.cfg, self.room, root)
        self.assertEqual(spec_mod.view(self.cfg, self.room, root)["result"]["status"], "proposed")

    def test_02_result_missing_is_signal_not_error(self):
        tz = {"title": "Меню", "goal": "Свести меню",
              "items": [{"id": "i1", "text": "Меню из четырёх напитков"}]}
        root = self._root("Свести меню")
        self.sim.comment(root, "team-director",
                         "[ТЗ]\n```json\n%s\n```" % json.dumps({"tz": tz}, ensure_ascii=False))
        view = spec_mod.view(self.cfg, self.room, root)
        self.assertIsNone(view["result"])
        self.assertTrue(view["result_missing"])
        summary = spec_mod.summary(self.cfg, self.room, root)
        self.assertTrue(summary["result_missing"])

    def test_03_human_result_overrides(self):
        tz = {"title": "Смета", "goal": "Посчитать смету",
              "result": {"kind": "document", "what": "Смета закупки"},
              "items": [{"id": "i1", "text": "Смета готова"}]}
        root = self._root("Посчитать смету")
        self.sim.comment(root, "team-director",
                         "[ТЗ]\n```json\n%s\n```" % json.dumps({"tz": tz}, ensure_ascii=False))
        saved = spec_mod.set_result(self.cfg, self.room, root,
                                    "Таблица закупок в xlsx", "document")
        self.assertEqual(saved["source"], "human")
        self.assertEqual(saved["status"], "agreed")
        view = spec_mod.view(self.cfg, self.room, root)
        self.assertEqual(view["result"]["source"], "human")
        self.assertEqual(view["result"]["what"], "Таблица закупок в xlsx")
        self.assertFalse(view["result_missing"])

    def test_04_old_tz_signature_not_changed(self):
        """Старое ТЗ без `result` не получает новую версию на пустом месте."""
        tz = {"title": "Старое", "goal": "Старое ТЗ", "results": ["a"],
              "items": [{"id": "i1", "text": "b"}], "simple": False}
        payload = {"title": tz["title"], "goal": tz["goal"], "results": tz["results"],
                   "items": [{"id": "i1", "text": "b"}], "simple": False}
        expected = hashlib.sha1(json.dumps(payload, ensure_ascii=False, sort_keys=True)
                                .encode("utf-8")).hexdigest()[:12]
        self.assertEqual(spec_mod._signature(spec_mod._norm_tz(tz)), expected)
        tz_new = dict(tz, result={"kind": "document", "what": "файл"})
        self.assertNotEqual(spec_mod._signature(spec_mod._norm_tz(tz_new)), expected)


# ---------------------------------------------------------------- устав
class TestContractRule(unittest.TestCase):
    """Устав руководителя: строка результата обязательна."""

    def test_full_and_short_mention_result(self):
        full = contract_spec.SECTION_TEXT
        self.assertIn("Что будет результатом", full)
        self.assertIn("\"result\"", full)
        for kind in ("document", "answer", "changes", "action"):
            self.assertIn(kind, full)
        self.assertIn("Что будет результатом", contract_spec.SECTION_SHORT)
        self.assertIn("Что будет результатом", contract_mod.W33_CARD_RULES)
        self.assertIn("result", contract_mod.W33_CARD_RULES)


if __name__ == "__main__":
    unittest.main()
