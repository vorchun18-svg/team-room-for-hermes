# -*- coding: utf-8 -*-
"""Швы волны 33: моки пакетов и НАСТОЯЩИЙ сервер отвечают одной формой (K1–K5).

Зачем этот тест
---------------
Десять пакетов волны писались параллельно: клиенты строили моки по контракту
(`tools/mock_w33spec.py`, `mock_w33svod.py`, `mock_w33report.py`), серверные
пакеты — настоящие ручки (`server/task_spec.py`, `picture.py`, `svod_feedback.py`,
`task_map.py`, `routes_report_task.py`). Каждый проверял себя сам, поэтому шов
между ними до сих пор держался на честном слове. Здесь один живой сервер
песочницы отвечает на те же запросы, что моки, и его ответ СРАВНИВАЕТСЯ С МОКОМ:

* поля, которые объявил мок, обязаны быть в ответе сервера (обратное неверно:
  сервер вправе добавлять поля — правило волны «новые поля только добавлением»);
* перечисления и подписи (`state`, `result_kind`, `labels`, `limits`, `status`,
  `verdict`, `intent`) обязаны совпадать по смыслу, а не только по имени ключа;
* действия, которые шлёт интерфейс, обязаны быть в `ACTION_ALLOWED` и работать
  по HTTP: `spec_comment`, `spec_approve`, `spec_reopen`, `svod_feedback`,
  `picture_request`, `report_build`, `report_import`.

Отдельно проверяются швы, ради которых волна и делалась:

* `picture_request` (S2) уходит ЧЕРЕЗ `svod_feedback.send_to_lead` (S3) — без
  «запасного пути» обычным комментарием;
* якорь из карты (M) — id блока картины (S2) — принимается `svod_feedback` (S3);
* `GET /api/requests/<id>` с `If-None-Match` отвечает 304, а после решения или
  замечания человека — НЕ 304 (отпечаток обязан включать файлы состояния).

    python -m unittest tests.test_w33_contract -v

Данные вымышленные (кофейня, химчистка, грузоперевозки), модели не вызываются,
боевая доска не трогается (`board_guard` песочницы).
"""
from __future__ import annotations

import contextlib
import json
import socket
import sys
import threading
import time
import types
import unittest
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for path in (str(ROOT), str(ROOT / "tools")):
    if path not in sys.path:
        sys.path.insert(0, path)

import server.app as app_mod                       # noqa: E402
import server.registry as registry_mod             # noqa: E402
import mock_w33report as mock_report               # noqa: E402
import mock_w33spec as mock_spec                   # noqa: E402
import mock_w33svod as mock_svod                   # noqa: E402
from tests.helpers import Sandbox, SimAgents       # noqa: E402

PORT = 8961
RID_MOCK_SPEC = "t_9f3c2a10"        # учебная задача мока C1: ТЗ v2, сверка 2 из 4
RID_MOCK_PICTURE = "t_a1b2c3d4"    # учебная задача мока C2: картина-стратегия v3

#: Допустимые значения перечислений K1–K5 (общие для мока и сервера).
SPEC_STATES = {"none", "draft", "discussing", "approved"}
ITEM_STATES = {"open", "done", "partial", "missing"}
CHECK_STATES = {"none", "queued", "passed", "partial", "failed"}
VERDICTS = {"ok", "no", "partial"}
RESULT_KINDS = {"code", "strategy", "research", "document", "outreach", "other"}
BLOCK_STATES = {"done", "partial", "open"}
ANCHOR_KINDS = {"block", "paragraph", "decision", "file"}
FEEDBACK_INTENTS = {"feedback", "build_picture"}
FEEDBACK_STATUSES = {"sent", "answered"}
REPORT_STATES = {"ready", "ask", "none"}
REPORT_KINDS = {"simple", "complex"}
#: Поля контракта, которые можно не отдавать (K2: «label?»); если отданы — сверяем.
OPTIONAL_FIELDS = {"label"}

MAP_KINDS = {"task", "step", "question", "decision", "child", "file", "plan_item",
             "block", "artifact", "stream"}

TZ = {"title": "Заказы кофейни и химчистки", "goal": "Свести заказы в один список и посчитать доставку",
      "results": ["Список заказов на неделю", "Расчёт доставки по адресам"],
      # W35-B (Д85): строка «Что будет результатом» — отчёт строится по ней.
      "result": {"kind": "document", "what": "Список заказов и расчёт доставки по адресам",
                 "path": ""},
      "items": [{"id": "i1", "text": "Список заказов с окнами времени"},
                {"id": "i2", "text": "Расчёт доставки на два адреса"},
                {"id": "i3", "text": "Смета закупки зерна"}],
      "plan_items": [{"id": "p1", "text": "Собрать заявки — оператор"},
                     {"id": "p2", "text": "Посчитать маршруты — логист"}],
      "reason": ""}

PICTURE = {
    "version": 2,
    "result_kind": "code",
    "headline": "Заказы кофейни и химчистки в одном списке, доставка посчитана",
    "summary_md": "Один список заказов на неделю; маршруты на два адреса; смета зерна на месяц.",
    "blocks": [
        {"id": "b1", "title": "Приём заказов", "status": "done",
         "function": "Заявки попадают в один список с окнами времени",
         "links": [{"kind": "file", "title": "Список заказов", "path": "data/plan/zayavki.md"}]},
        {"id": "b2", "title": "Доставка", "status": "partial",
         "function": "Маршруты на два адреса, окна по два часа",
         "links": [{"kind": "block", "title": "Приём заказов", "ref": "b1"}]},
        {"id": "b3", "title": "Смета зерна", "status": "open",
         "function": "Считаем закупку на месяц по цене за килограмм", "links": []},
    ],
    "edges": [{"from": "b1", "to": "b2", "label": "заказы"},
              {"from": "b2", "to": "b3"}],
    "decisions": [{"id": "d1", "text": "Считаем по цене за килограмм с пересчётом на месяц"}],
    "key_files": [{"title": "Список заказов", "path": "data/plan/zayavki.md", "kind": "file"}],
    "source": "lead",
}

FINAL_CHECK = {"items": [{"id": "i1", "verdict": "ok", "where": "список заказов"},
                         {"id": "i2", "verdict": "partial", "where": "маршруты",
                          "note": "нет второго адреса"},
                         {"id": "i3", "verdict": "no", "note": "сметы нет"}]}


def lead_comment() -> str:
    body = {"tz": TZ, "plan_items": TZ["plan_items"], "picture": PICTURE}
    return ("[Руководитель · ТЗ и картина]\nКороткое пояснение.\n```json\n%s\n```"
            % json.dumps(body, ensure_ascii=False))


def critic_comment() -> str:
    return ("[Критик · итоговая сверка с ТЗ]\nСверка по пунктам.\n```json\n%s\n```"
            % json.dumps({"final_check": FINAL_CHECK}, ensure_ascii=False))


def _kind(value) -> str:
    """Вид значения в JSON-терминах (int и float — одно и то же «число»)."""
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "bool"
    if isinstance(value, (int, float)):
        return "number"
    if isinstance(value, str):
        return "str"
    if isinstance(value, dict):
        return "dict"
    if isinstance(value, (list, tuple)):
        return "list"
    return type(value).__name__


class ContractMixin:
    """Сравнение ответа сервера с моком: «мок объявил — сервер обязан отдать»."""

    def conform(self, mock, real, where: str = "ответ") -> None:
        """Поля мока есть в ответе сервера; лишние поля сервера — можно."""
        kind = _kind(mock)
        if kind == "null":
            return
        if kind in ("dict", "list"):
            self.assertIsNotNone(real, "%s: сервер не отдал значения" % where)
        if kind == "dict":
            self.assertIsInstance(real, dict, "%s: ждали объект" % where)
            for key, value in mock.items():
                if key in OPTIONAL_FIELDS and key not in real:
                    continue
                self.assertIn(key, real, "%s: нет поля %r (мок его объявил)" % (where, key))
                self.conform(value, real[key], "%s.%s" % (where, key))
            return
        if kind == "list":
            self.assertIsInstance(real, list, "%s: ждали список" % where)
            if mock:
                sample = mock[0]
                known = {x.get("kind") for x in mock if isinstance(x, dict)}
                for index, item in enumerate(real):
                    ref = sample
                    if isinstance(sample, dict) and isinstance(item, dict)                             and item.get("kind") != sample.get("kind")                             and item.get("kind") not in known:
                        continue          # другой вид ссылки: у него свои поля (path|ref)
                    if isinstance(sample, dict) and isinstance(item, dict)                             and item.get("kind") in known:
                        ref = next((x for x in mock if isinstance(x, dict)
                                    and x.get("kind") == item.get("kind")), sample)
                    self.conform(ref, item, "%s[%d]" % (where, index))
            return
        # скаляр: сервер вправе отдать None там, где мок показал значение
        # (например `clean: null` — «файл не проверялся»), но не другой вид.
        if real is None:
            return
        self.assertEqual(_kind(real), kind, "%s: вид значения %r ≠ %r" % (where, _kind(real), kind))

    def enum_in(self, value, allowed, where: str) -> None:
        self.assertIn(value, allowed, "%s: неизвестное значение %r" % (where, value))


class W33ContractTest(ContractMixin, unittest.TestCase):
    """Живой сервер песочницы (порт 8961): формы K1–K5 и швы между пакетами."""

    @classmethod
    def setUpClass(cls):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.settimeout(0.6)
            if sock.connect_ex(("127.0.0.1", PORT)) == 0:
                raise unittest.SkipTest("порт %d занят — живая проба не запускается" % PORT)
        cls._stack = contextlib.ExitStack()
        cls.sb = cls._stack.enter_context(Sandbox())
        cls.cfg = cls.sb.cfg
        cls.cfg.port = PORT
        cls.real_before = cls.sb.snapshot_real()
        cls.sim = SimAgents(cls.sb)
        import server.rooms as rooms_mod
        cls.room = rooms_mod.create_room(cls.cfg, {
            "title": "Кофейня у парка",
            "orchestrator": "team-director",
            "critic": "team-critic",
            "members": [{"profile": "team-ops", "role": "worker", "label": "Оператор"}]})
        cls.room_id = str(cls.room.get("id"))
        cls.server = app_mod.create_app(cls.cfg, start_watcher=False, port=PORT)
        cls.thread = threading.Thread(target=cls.server.serve_forever,
                                      kwargs={"poll_interval": 0.1}, daemon=True)
        cls.thread.start()
        deadline = time.time() + 20
        while time.time() < deadline:
            try:
                cls.http("GET", "/api/health")
                break
            except (urllib.error.URLError, OSError):
                time.sleep(0.2)
        cls.rid = cls._make_task()

    @classmethod
    def tearDownClass(cls):
        try:
            cls.server.shutdown()
            cls.server.server_close()
        except Exception:                      # noqa: BLE001
            pass
        try:
            cls.sb.assert_real_untouched(cls.real_before)
        finally:
            cls._stack.close()

    # --- стенд -----------------------------------------------------------
    @classmethod
    def http(cls, method: str, path: str, payload=None, headers: dict | None = None) -> tuple:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
        request = urllib.request.Request(
            "http://127.0.0.1:%d%s" % (PORT, path), data=data, method=method,
            headers={"Content-Type": "application/json", **(headers or {})})
        try:
            with urllib.request.urlopen(request, timeout=40) as response:
                raw = response.read()
                body = json.loads(raw.decode("utf-8")) if raw.strip() else None
                return response.status, body, dict(response.headers)
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode("utf-8", "replace")
            try:
                return exc.code, json.loads(raw), dict(exc.headers)
            except ValueError:
                return exc.code, ({"raw": raw} if raw.strip() else None), dict(exc.headers)

    @classmethod
    def _make_task(cls) -> str:
        root_id = cls.sim.card("Свести заказы", "team-director", status="todo",
                               tenant="room:%s" % cls.room_id,
                               body="Свести заказы кофейни и химчистки")
        registry_mod.add_request(cls.cfg, cls.room_id, {
            "root_id": root_id, "slug": "r-w33-contract-%s" % root_id[2:],
            "title": "Свести заказы", "text": "Свести заказы кофейни и химчистки",
            "created_at": 1, "critic": False, "mode": "auto", "extra_cards": [],
        })
        cls.sim.comment(root_id, "team-director", lead_comment())
        cls.sim.comment(root_id, "team-critic", critic_comment())
        return root_id

    def _comment_at(self, rid: str, author: str, text: str, at: int) -> None:
        con = self.sim.connect()
        try:
            con.execute("INSERT INTO task_comments (task_id, author, body, created_at) "
                        "VALUES (?,?,?,?)", (rid, author, text, int(at)))
            con.commit()
        finally:
            con.close()

    # --- K1: ТЗ ----------------------------------------------------------
    def test_01_spec_route_conforms_to_mock(self):
        status, payload, _ = self.http("GET", "/api/requests/%s/spec" % self.rid)
        self.assertEqual(status, 200, payload)
        mock = mock_spec.spec_for(None, RID_MOCK_SPEC)
        self.conform(mock, payload["spec"], "GET …/spec")
        for key in ("root_id", "at"):
            self.assertIn(key, payload, "обёртка маршрута: %s" % key)
        spec = payload["spec"]
        self.enum_in(spec["state"], SPEC_STATES, "spec.state")
        for item in spec["items"]:
            self.enum_in(item["status"], ITEM_STATES, "spec.items[].status")
        self.enum_in(spec["final_check"]["state"], CHECK_STATES, "spec.final_check.state")
        for row in spec["final_check"]["items"]:
            self.enum_in(row["verdict"], VERDICTS, "final_check.items[].verdict")
        self.assertEqual(spec["title"], TZ["title"])
        self.assertEqual(spec["version"], 1)
        self.assertEqual(spec["final_check"]["state"], "failed")
        self.assertEqual((spec["final_check"]["passed"], spec["final_check"]["total"]), (1, 3))

    def test_02_detail_spec_summary_conforms_to_mock(self):
        status, detail, _ = self.http("GET", "/api/requests/%s" % self.rid)
        self.assertEqual(status, 200, detail)
        self.conform(mock_spec.summary_for(None, RID_MOCK_SPEC), detail["spec"], "detail.spec")
        # W34-C1 (K3): четыре прежних поля обязательны, рядом — открытые пункты и флаг
        # согласования; «новые поля только добавлением» — лишние ключи допустимы.
        self.assertEqual(set(detail["spec"]) & {"state", "version", "passed", "total"},
                         {"state", "version", "passed", "total"})
        self.assertIn("open_items", detail["spec"])
        self.assertIn("can_approve", detail["spec"])

    # --- K2: картина -----------------------------------------------------
    def test_03_picture_route_and_detail_conform_to_mock(self):
        status, payload, _ = self.http("GET", "/api/requests/%s/picture" % self.rid)
        self.assertEqual(status, 200, payload)
        mock = mock_svod.picture_of(RID_MOCK_PICTURE)
        self.conform(mock, payload["picture"], "GET …/picture")
        self.conform(mock, self.http("GET", "/api/requests/%s" % self.rid)[1]["picture"],
                     "detail.picture")
        picture = payload["picture"]
        self.assertTrue(picture["present"])
        self.enum_in(picture["result_kind"], RESULT_KINDS, "picture.result_kind")
        self.assertEqual(set(picture["labels"]), {"block", "blocks"})
        for key, value in mock["limits"].items():
            self.assertEqual(picture["limits"][key], value, "потолок %s как в моке" % key)
        self.assertEqual([b["id"] for b in picture["blocks"]], ["b1", "b2", "b3"])
        for block in picture["blocks"]:
            self.enum_in(block["status"], BLOCK_STATES, "picture.blocks[].status")
            for link in block["links"]:
                self.assertIn(link["kind"], {"file", "folder", "block"}, "вид ссылки")

    # --- K3: обсуждение внутри свода -------------------------------------
    def test_04_svod_feedback_conforms_to_mock(self):
        status, detail, _ = self.http("GET", "/api/requests/%s" % self.rid)
        self.assertEqual(status, 200, detail)
        block = detail.get("svod_feedback")
        self.assertIsInstance(block, dict, "поле svod_feedback в детали (K3)")
        for key in ("open", "items"):
            self.assertIn(key, block)
        self.assertIsInstance(block["items"], list)

        # пустое замечание — 400 с человеческим текстом, а не 500 и не 200
        status, payload, _ = self.http("POST", "/api/requests/%s/actions" % self.rid,
                                       {"action": "svod_feedback", "text": "   "})
        self.assertEqual(status, 400, payload)
        self.assertIn("напишите", json.dumps(payload, ensure_ascii=False).lower())

        anchor = {"kind": "block", "id": "b2", "title": "Доставка"}
        status, payload, _ = self.http("POST", "/api/requests/%s/actions" % self.rid,
                                       {"action": "svod_feedback", "text": "Уточните окна",
                                        "anchor": anchor})
        self.assertEqual(status, 200, payload)
        self.assertEqual(payload.get("action"), "svod_feedback")
        self.conform({"ok": True, "action": "svod_feedback", "message": "…",
                      "svod_feedback": mock_svod.feedback_block(RID_MOCK_PICTURE)},
                     payload, "ответ svod_feedback")

        status, detail, _ = self.http("GET", "/api/requests/%s" % self.rid)
        items = detail["svod_feedback"]["items"]
        self.assertTrue(items, "замечание видно в детали задачи")
        last = items[-1]
        self.assertEqual(last["text"], "Уточните окна")
        self.assertEqual(last["anchor"]["kind"], "block")
        self.assertEqual(last["anchor"]["id"], "b2", "якорь принят тем же id, что у блока картины")
        self.enum_in(last["status"], FEEDBACK_STATUSES, "svod_feedback.items[].status")
        self.enum_in(last["intent"], FEEDBACK_INTENTS, "svod_feedback.items[].intent")
        self.assertTrue(detail["svod_feedback"]["open"], "замечание ждёт руководителя")

    def test_05_picture_request_goes_through_send_to_lead(self):
        """Шов S2 → S3: просьба собрать картину уходит механизмом K3, не комментарием."""
        status, payload, _ = self.http("POST", "/api/requests/%s/actions" % self.rid,
                                       {"action": "picture_request"})
        self.assertEqual(status, 200, payload)
        self.assertEqual(payload.get("via"), "svod_feedback",
                         "отправка через send_to_lead (S3), а не запасным комментарием: %r" % payload)
        self.assertTrue(payload.get("sent"), payload)

        status, detail, _ = self.http("GET", "/api/requests/%s" % self.rid)
        rows = [item for item in detail["svod_feedback"]["items"] if item["intent"] == "build_picture"]
        self.assertTrue(rows, "просьба записана в svod_feedback (intent build_picture)")
        self.assertIn("картину", rows[-1]["text"].lower())
        # повтор в окне 60 с — без второго сообщения
        status, again, _ = self.http("POST", "/api/requests/%s/actions" % self.rid,
                                     {"action": "picture_request"})
        self.assertEqual(status, 200, again)
        self.assertTrue(again.get("duplicate"), again)

    # --- K4: карта --------------------------------------------------------
    def test_06_map_nodes_come_from_picture_and_anchors_are_accepted(self):
        status, card, headers = self.http("GET", "/api/requests/%s/map" % self.rid)
        self.assertEqual(status, 200, card)
        for key in ("nodes", "edges", "canvas", "fingerprint", "source"):
            self.assertIn(key, card, "K4: поле %s" % key)
        self.assertEqual(card["source"], "picture", "узлы берутся из картины (K2)")
        self.assertIn("ETag", headers, "карта отдаёт ETag (304)")
        self.assertEqual(set(card["canvas"]), {"w", "h"})
        by_id = {node["id"]: node for node in card["nodes"]}
        for block in PICTURE["blocks"]:
            self.assertIn(block["id"], by_id, "id узла = id блока картины (якорь K3)")
            node = by_id[block["id"]]
            for key in ("id", "kind", "title", "status", "ref", "summary", "x", "y", "w", "h"):
                self.assertIn(key, node, "узел карты: поле %s" % key)
            self.enum_in(node["kind"], MAP_KINDS, "узел карты kind")
            self.assertIsInstance(node["x"], int)
            self.assertIsInstance(node["y"], int)
            self.assertLessEqual(len(node["summary"]), 300, "описание узла ≤ 300 знаков")
        # 304 по отпечатку
        etag = headers["ETag"]
        status, body, again = self.http("GET", "/api/requests/%s/map" % self.rid,
                                        headers={"If-None-Match": etag})
        self.assertEqual(status, 304, "карта: повтор по ETag → 304")
        self.assertIsNone(body)
        self.assertEqual(again["ETag"], etag)

    # --- K5: отчёт --------------------------------------------------------
    def test_07_report_state_conforms_to_mock_and_builds(self):
        status, payload, _ = self.http("GET", "/api/requests/%s/report" % self.rid)
        self.assertEqual(status, 200, "для существующей задачи отчёт — всегда 200")
        mock = mock_report.report_state(types.SimpleNamespace(), "t_zzz00000")
        self.conform(mock, payload, "GET …/report")
        self.enum_in(payload["state"], REPORT_STATES, "report.state")
        self.enum_in(payload["kind_hint"], REPORT_KINDS, "report.kind_hint")
        self.assertIn("Интерактивный отчёт", payload["explain"])
        self.assertEqual(payload["state"], "none")
        self.assertTrue(payload["can_build"])

        status, built, _ = self.http("POST", "/api/requests/%s/actions" % self.rid,
                                     {"action": "report_build"})
        self.assertEqual(status, 200, built)
        self.assertEqual(built.get("state"), "ready", built.get("message"))
        status, payload, _ = self.http("GET", "/api/requests/%s/report" % self.rid)
        self.assertEqual(status, 200, payload)
        self.assertEqual(payload["state"], "ready")
        report = payload["report"]
        self.assertIsInstance(report, dict)
        for key in ("id", "title", "tabs"):
            self.assertIn(key, report, "отчёт K5: поле %s" % key)
        self.assertTrue(report["tabs"], "у отчёта есть вкладки")
        for tab in report["tabs"]:
            self.assertForTab(tab)

        # импорт Markdown: пустой путь — понятный отказ, не 500
        status, bad, _ = self.http("POST", "/api/requests/%s/actions" % self.rid,
                                   {"action": "report_import", "path": ""})
        self.assertEqual(status, 400, bad)

        status, missing, _ = self.http("GET", "/api/requests/t_ffff0000/report")
        self.assertEqual(status, 404, "несуществующая задача — 404")
        self.assertIn("не найдена", json.dumps(missing, ensure_ascii=False).lower())

    def assertForTab(self, tab):
        self.assertIn("title", tab, "вкладка отчёта: заголовок")
        self.assertIn("blocks", tab, "вкладка отчёта: блоки")
        self.assertTrue(tab["blocks"], "во вкладке есть блоки")

    # --- действия ---------------------------------------------------------
    def test_08_actions_of_clients_are_allowed_and_work(self):
        from server.app_common import ACTION_ALLOWED
        for action in ("spec_comment", "spec_approve", "spec_reopen", "svod_feedback",
                       "picture_request", "report_build", "report_import"):
            self.assertIn(action, ACTION_ALLOWED, "действие интерфейса без разрешения: %s" % action)
        # маршруты на месте и без дублей
        pairs = [(method, pattern.pattern) for method, pattern, _handler in app_mod.ROUTES]
        self.assertEqual(len(pairs), len(set(pairs)), "дубли маршрутов")
        for path in (r"/api/requests/(?P<rid>t_[A-Za-z0-9_]+)/spec",
                     r"/api/requests/(?P<rid>t_[A-Za-z0-9_]+)/picture",
                     r"/api/requests/(?P<rid>t_[0-9a-f]{8})/map",
                     r"/api/requests/(?P<rid>t_[A-Za-z0-9_]+)/report"):
            self.assertIn(("GET", path), pairs, path)

        status, comment, _ = self.http("POST", "/api/requests/%s/actions" % self.rid,
                                       {"action": "spec_comment", "text": "Уточните смету"})
        self.assertEqual(status, 200, comment)
        status, approved, _ = self.http("POST", "/api/requests/%s/actions" % self.rid,
                                        {"action": "spec_approve", "allow_disputed": True})
        self.assertEqual(status, 200, approved)
        status, reopened, _ = self.http("POST", "/api/requests/%s/actions" % self.rid,
                                        {"action": "spec_reopen", "text": "Ещё правка"})
        self.assertEqual(status, 200, reopened)
        self.assertNotEqual(reopened.get("spec", {}).get("state"), "approved")

    # --- скорость: ETag детали и его честность ---------------------------
    def test_09_detail_etag_304_and_changes_are_not_304(self):
        status, detail, headers = self.http("GET", "/api/requests/%s" % self.rid)
        self.assertEqual(status, 200, detail)
        etag = headers.get("ETag")
        self.assertTrue(etag and etag.startswith('W/"'), "у детали есть ETag: %r" % etag)
        status, body, again = self.http("GET", "/api/requests/%s" % self.rid,
                                        headers={"If-None-Match": etag})
        self.assertEqual(status, 304, "повтор без изменений — 304 (тело не гоняем)")
        self.assertIsNone(body)

        # решение/замечание человека меняют файлы состояния — отпечаток обязан это увидеть
        status, payload, _ = self.http("POST", "/api/requests/%s/actions" % self.rid,
                                       {"action": "svod_feedback", "text": "Видно ли это сразу?"})
        self.assertEqual(status, 200, payload)
        status, detail, headers = self.http("GET", "/api/requests/%s" % self.rid,
                                            headers={"If-None-Match": etag})
        self.assertEqual(status, 200, "после замечания ответ НЕ 304 — человек видит своё действие")
        self.assertNotEqual(headers.get("ETag"), etag)
        self.assertTrue(detail["svod_feedback"]["items"], "замечание видно в ответе")

        # и после одобрения ТЗ — тоже новое тело
        old = headers["ETag"]
        status, payload, _ = self.http("POST", "/api/requests/%s/actions" % self.rid,
                                       {"action": "spec_approve", "allow_disputed": True})
        self.assertEqual(status, 200, payload)
        status, detail, headers = self.http("GET", "/api/requests/%s" % self.rid,
                                            headers={"If-None-Match": old})
        self.assertEqual(status, 200, "после одобрения ТЗ ответ НЕ 304")
        self.assertNotEqual(headers.get("ETag"), old)

    # --- P0-1: настоящая форма карточки ---------------------------------
    def test_10_card_metadata_is_read_by_spec_picture_and_plan(self):
        """Карточка завершена `kanban_complete(metadata=…)`: блоки в metadata, не в ленте.

        Критик волны 33 нашёл, что `request_detail` не отдавал metadata, а `normalize`
        кладёт `tz`/`picture` в `canon.extra` — поэтому у послушного руководителя
        ТЗ и картины не было. Здесь проверяется НАСТОЯЩАЯ форма: карточка, run с
        metadata, пустая лента комментариев.
        """
        root_id = self.sim.card("Метаданные карточки", "team-director", status="todo",
                               tenant="room:%s" % self.room_id, body="Свести заказы недели")
        registry_mod.add_request(self.cfg, self.room_id, {
            "root_id": root_id, "slug": "r-w33-meta-%s" % root_id[2:],
            "title": "Метаданные карточки", "text": "Свести заказы недели",
            "created_at": 1, "critic": False, "mode": "auto", "extra_cards": [],
        })
        self.sim.finish(root_id, "Готово: заказы и доставка сведены", metadata={
            "tz": TZ, "plan_items": TZ["plan_items"], "picture": PICTURE})
        con = self.sim.connect()
        try:
            rows = con.execute("SELECT COUNT(*) AS n FROM task_comments WHERE task_id=?",
                               (root_id,)).fetchone()
        finally:
            con.close()
        self.assertEqual(int(rows["n"]), 0, "в ленте нет JSON-комментария — источник только metadata")

        status, detail, _ = self.http("GET", "/api/requests/%s" % root_id)
        self.assertEqual(status, 200, detail)
        self.assertIn("metadata", detail, "деталь отдаёт metadata карточки (P0-1)")
        self.assertIn("picture", detail["metadata"], "normalize положил картину в extra")

        status, spec, _ = self.http("GET", "/api/requests/%s/spec" % root_id)
        self.assertEqual(status, 200, spec)
        self.assertNotEqual(spec["spec"]["state"], "none", "ТЗ из metadata карточки прочитано")
        self.assertEqual([i["id"] for i in spec["spec"]["items"]], ["i1", "i2", "i3"])

        status, picture, _ = self.http("GET", "/api/requests/%s/picture" % root_id)
        self.assertEqual(status, 200, picture)
        self.assertTrue(picture["picture"]["present"], "картина из metadata карточки прочитана")
        self.assertEqual([b["id"] for b in picture["picture"]["blocks"]], ["b1", "b2", "b3"])

        # волна 32: план «кто что» — тот же источник (`plan_items`), та же дыра
        status, plan, _ = self.http("GET", "/api/requests/%s/plan" % root_id)
        self.assertEqual(status, 200, plan)
        self.assertEqual([i["id"] for i in plan["plan"]["items"]], ["p1", "p2"],
                         "план из metadata карточки прочитан (волна 32)")

        # и карта берёт узлы из этой картины
        status, card, _ = self.http("GET", "/api/requests/%s/map" % root_id)
        self.assertEqual(status, 200, card)
        self.assertEqual(card["source"], "picture")
        self.assertIn("b2", {node["id"] for node in card["nodes"]})

    # --- P1-3: смена версии ТЗ сбрасывает сверку -------------------------
    def test_11_new_spec_version_resets_final_check(self):
        root_id = self.sim.card("Версии и сверка", "team-director", status="todo",
                               tenant="room:%s" % self.room_id, body="Свести заказы")
        registry_mod.add_request(self.cfg, self.room_id, {
            "root_id": root_id, "slug": "r-w33-reset-%s" % root_id[2:],
            "title": "Версии и сверка", "text": "Свести заказы", "created_at": 1,
            "critic": False, "mode": "auto", "extra_cards": [],
        })
        first = {"title": "Заказы", "goal": "Свести заказы", "results": ["Список"],
                 "items": [{"id": "i1", "text": "Список заказов"},
                           {"id": "i2", "text": "Смета зерна"}]}
        self.sim.finish(root_id, "Готово", metadata={"tz": first})
        self._comment_at(root_id, "team-critic", critic_comment(), int(time.time()) - 120)
        status, spec, _ = self.http("GET", "/api/requests/%s/spec" % root_id)
        self.assertEqual(status, 200, spec)
        self.assertIn(spec["spec"]["final_check"]["state"], {"partial", "failed", "passed"})

        second = {"title": "Заказы", "goal": "Свести заказы и доставку",
                  "results": ["Список", "Доставка"], "reason": "добавили доставку",
                  "items": [{"id": "i1", "text": "Список заказов"},
                            {"id": "i2", "text": "Смета зерна"},
                            {"id": "i3", "text": "Маршруты доставки"}]}
        self.sim.finish(root_id, "Готово, версия 2", metadata={"tz": second})
        status, spec, _ = self.http("GET", "/api/requests/%s/spec" % root_id)
        self.assertEqual(status, 200, spec)
        self.assertEqual(spec["spec"]["version"], 2)
        check = spec["spec"]["final_check"]
        self.assertEqual(check["state"], "none", "сверка прошлой версии не переносится")
        self.assertEqual(check["items"], [], "вердиктов по исчезнувшим пунктам нет")
        self.assertEqual(check["passed"], 0)


if __name__ == "__main__":
    unittest.main()
