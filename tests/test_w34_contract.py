# -*- coding: utf-8 -*-
"""Швы волны 34: живой сервер песочницы против моков пакетов (K1–K5).

Зачем этот тест
---------------
Десять пакетов писались параллельно. Клиенты строили моки по контракту
(`tools/mock_w34delivery.py` — K3, `tools/mock_w34usage.py` — K1), серверные
пакеты — настоящие ручки (`server/delivery.py`, `server/thread_usage.py`,
`server/task_spec.py`, `server/questions.py`, `server/attachments_paste.py`).
Каждый проверял себя сам; здесь один живой сервер песочницы отвечает на те же
запросы, и его ответ СРАВНИВАЕТСЯ С МОКОМ:

* поля, которые объявил мок, обязаны быть в ответе сервера (обратное неверно:
  сервер вправе добавлять поля — правило волны «новые поля только добавлением»);
* перечисления (`delivery.state`, `activity.state`, `verdict`) и типы обязаны
  совпадать по смыслу, а не только по имени ключа;
* цифры K1 обязаны сходиться внутри ответа: итог = сумма строк, счётчик
  `wrong_model.count` = числу карточек с вердиктом ≠ `label_only`;
* ETag детали обязан включать `viewer`, `delivery`, `activity`: после сообщения
  и после смены имени владельца ответ всегда 200, без изменений — 304.

Проверяются швы:

* K1 — `usage`/`wrong_model` в детали (A1 → E), мок `mock_w34usage`;
* K2 — `questions_repeat` в детали (B);
* K3 — `delivery` у сообщений человека, `activity`, `viewer`,
  `spec.open_items/can_approve/block_reason` (C1 → C2), мок `mock_w34delivery`;
* K4 — `POST /api/attachments/paste` (D2): успех и человеческие ошибки;
* K5 — общий helper поля сам вызывает вставку лениво (`dictation.js` →
  `paste-attach.js`), без копий.

    python -m unittest tests.test_w34_contract -v

Данные вымышленные (кофейня, химчистка, грузоперевозки), модели не вызываются,
боевая доска не трогается (`board_guard` песочницы).
"""
from __future__ import annotations

import base64
import contextlib
import json
import re
import socket
import sys
import threading
import time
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
import mock_w34delivery as mock_delivery           # noqa: E402
import mock_w34usage as mock_usage                 # noqa: E402
from tests.helpers import Sandbox, SimAgents       # noqa: E402

PORT = 9095

DELIVERY_STATES = set(mock_delivery.STATES)
ACTIVITY_STATES = {"idle", "working", "waiting_human"}
WRONG_VERDICTS = {"wrong", "label_only", "restart_waste"}
OPEN_ITEM_KINDS = {"question", "plan_item"}

#: 1×1 PNG — настоящие байты, чтобы проверка типа картинки была не на слово.
PNG_BYTES = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==")


def _kind(value) -> str:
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
        kind = _kind(mock)
        if kind == "null":
            return
        if kind in ("dict", "list"):
            self.assertIsNotNone(real, "%s: сервер не отдал значения" % where)
        if kind == "dict":
            self.assertIsInstance(real, dict, "%s: ждали объект" % where)
            for key, value in mock.items():
                self.assertIn(key, real, "%s: нет поля %r (мок его объявил)" % (where, key))
                self.conform(value, real[key], "%s.%s" % (where, key))
            return
        if kind == "list":
            self.assertIsInstance(real, list, "%s: ждали список" % where)
            if mock:
                sample = mock[0]
                for index, item in enumerate(real):
                    self.conform(sample, item, "%s[%d]" % (where, index))
            return
        if real is None:
            return
        self.assertEqual(_kind(real), kind, "%s: вид значения %r ≠ %r" % (where, _kind(real), kind))

    def enum_in(self, value, allowed, where: str) -> None:
        self.assertIn(value, allowed, "%s: неизвестное значение %r" % (where, value))


class W34ContractTest(ContractMixin, unittest.TestCase):
    """Живой сервер песочницы (порт 9095): формы K1–K5 и швы между пакетами."""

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
        deadline = time.time() + 25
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
            with urllib.request.urlopen(request, timeout=60) as response:
                raw = response.read()
                body = json.loads(raw.decode("utf-8")) if raw.strip() else None
                return response.status, body, dict(response.headers)
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode("utf-8", "replace")
            try:
                return exc.code, json.loads(raw), dict(exc.headers)
            except ValueError:
                return exc.code, ({"raw": raw} if raw.strip() else None), dict(exc.headers)

    @staticmethod
    def header(headers: dict, name: str) -> str:
        for key, value in (headers or {}).items():
            if key.lower() == name.lower():
                return value
        return ""

    @classmethod
    def _make_task(cls) -> str:
        root_id = cls.sim.card("Свести заказы", "team-director", status="todo",
                               tenant="room:%s" % cls.room_id,
                               body="Свести заказы кофейни и химчистки")
        registry_mod.add_request(cls.cfg, cls.room_id, {
            "root_id": root_id, "slug": "r-w34-contract-%s" % root_id[2:],
            "title": "Свести заказы", "text": "Свести заказы кофейни и химчистки",
            "created_at": 1, "critic": False, "mode": "auto", "extra_cards": [],
        })
        return root_id

    def detail(self, rid: str | None = None) -> dict:
        status, payload, _ = self.http("GET", "/api/requests/%s" % (rid or self.rid))
        self.assertEqual(status, 200, payload)
        return payload

    # --- K1: расход и «не та модель» (A1 → E) -----------------------------
    def test_01_usage_conforms_to_mock(self):
        detail = self.detail()
        self.assertIn("usage", detail, "K1: в детали нет блока usage")
        self.assertIn("wrong_model", detail, "K1: в детали нет блока wrong_model")
        mock_use = mock_usage.usage_of(mock_usage.MODELS_FULL, mock_usage.CARDS_FULL)
        mock_wrong = mock_usage.wrong_model_of(mock_usage.WRONG_FULL)
        self.conform(mock_use, detail["usage"], "detail.usage")
        self.conform(mock_wrong, detail["wrong_model"], "detail.wrong_model")

        usage = detail["usage"]
        total = usage["total"]
        for key in ("calls", "input_tokens", "output_tokens", "cache_read_tokens",
                    "cache_write_tokens"):
            self.assertEqual(sum(int(row.get(key) or 0) for row in usage["by_model"]),
                             int(total.get(key) or 0),
                             "K1: итог %s ≠ сумме строк — таблица врёт" % key)
        self.assertAlmostEqual(float(total["cost_usd"]),
                               round(sum(float(row.get("cost_usd") or 0)
                                         for row in usage["by_model"]), 2), places=2)
        for row in usage["by_model"]:
            share = float(row.get("share") or 0)
            self.assertGreaterEqual(share, 0.0, "K1: share < 0")
            self.assertLessEqual(share, 1.0, "K1: share > 1")
        self.assertLessEqual(len(usage["by_card"]), 10, "K1: by_card — топ-10, а не всё")

        wrong = detail["wrong_model"]
        counted = [item for item in wrong["items"]
                   if str(item.get("verdict")) != "label_only"]
        self.assertEqual(int(wrong["count"]), len(counted),
                         "K1: счётчик считается без label_only — count ≠ число карточек")
        self.assertEqual(int(wrong["tokens"]), sum(int(item.get("tokens") or 0)
                                                   for item in counted))
        for item in wrong["items"]:
            self.enum_in(str(item.get("verdict")), WRONG_VERDICTS, "wrong_model.items[].verdict")
        self.assertIsInstance(wrong.get("text"), str)

    def test_02_usage_fields_route(self):
        path = "/api/requests/%s?fields=usage" % self.rid
        status, payload, _ = self.http("GET", path)
        self.assertEqual(status, 200, payload)
        self.assertIn("usage", payload, "?fields=usage не отдал блок usage")

    # --- K3: доставка, работа, владелец, ТЗ (C1 → C2) ---------------------
    def test_03_detail_delivery_conforms_to_mock(self):
        # Человеческое сообщение через живую ручку — так же, как его шлёт интерфейс.
        text = "Проверьте окна доставки на пятницу, пожалуйста. " * 6
        status, payload, _ = self.http("POST", "/api/requests/%s/messages" % self.rid,
                                       {"text": text})
        self.assertEqual(status, 201, payload)
        detail = self.detail()
        human = [item for item in detail.get("thread") or []
                 if str(item.get("author_kind") or "") == "mikhail"]
        self.assertTrue(human, "K3: сообщение человека не появилось в ленте")
        item = human[-1]
        self.assertIn("delivery", item, "K3: у сообщения человека нет delivery")
        mock_item = {"text": text}
        self.conform(mock_delivery.delivery_of(self.rid, mock_item, 0, 1),
                     item["delivery"], "thread[].delivery")
        self.enum_in(str(item["delivery"].get("state")), DELIVERY_STATES, "delivery.state")
        # chars — длина сообщения, как его видит лента (с меткой автора), и оно
        # доставлено целиком: срез 4000/1200 снят, длинный текст не потерян.
        self.assertEqual(int(item["delivery"].get("chars") or 0), len(item.get("text") or ""),
                         "K3: chars ≠ длине сообщения в ленте")
        self.assertEqual(int(item["delivery"].get("chars_delivered") or 0),
                         int(item["delivery"].get("chars") or 0),
                         "K3: длинное сообщение потеряло знаки (срез должен быть снят)")
        self.assertFalse(item["delivery"].get("truncated"),
                         "K3: truncated=true у сообщения без среза")
        self.assertIn(text.strip(), str(item.get("text") or ""),
                      "K3: текст сообщения потерян при записи")

    def test_04_activity_conforms_to_mock(self):
        status, detail, _ = self.http("GET", "/api/requests/%s" % self.rid)
        self.assertEqual(status, 200, detail)
        self.assertIn("activity", detail, "K3: в детали нет activity")
        mock_activity = mock_delivery.activity_of(
            {"tree": [{"id": "t_0001", "title": "Шаг", "status": "running", "started_at": 100}],
             "open_questions": [], "created_at": 100})
        self.conform(mock_activity, detail["activity"], "detail.activity")
        self.enum_in(str(detail["activity"].get("state")), ACTIVITY_STATES, "activity.state")
        self.assertIsInstance(detail["activity"].get("label"), str)
        for card in detail["activity"].get("cards") or []:
            for key in ("id", "title", "status"):
                self.assertIn(key, card, "activity.cards[]: нет %s" % key)

    def test_05_viewer_conforms_and_changes(self):
        status, detail, _ = self.http("GET", "/api/requests/%s" % self.rid)
        self.assertEqual(status, 200, detail)
        self.assertIn("viewer", detail, "K3: в детали нет viewer")
        self.conform(mock_delivery.owner_payload()["viewer"], detail["viewer"], "detail.viewer")
        self.assertEqual(detail["viewer"]["id"], "mikhail", "K3: внутренний id не меняется")
        status, owner, _ = self.http("GET", "/api/settings/owner")
        self.assertEqual(status, 200, owner)
        self.conform(mock_delivery.owner_payload(), owner, "GET /api/settings/owner")
        status, saved, _ = self.http("POST", "/api/settings/owner", {"name": "  Мария   Петровна "})
        self.assertEqual(status, 200, saved)
        self.assertEqual(saved["viewer"]["name"], "Мария Петровна")
        self.assertEqual(saved["viewer"]["id"], "mikhail")
        self.assertEqual(self.detail()["viewer"]["name"], "Мария Петровна",
                         "K3: смена имени не видна в детали")
        status, bad, _ = self.http("POST", "/api/settings/owner", {"name": "   "})
        self.assertEqual(status, 400, bad)
        self.assertEqual((bad.get("error") or {}).get("code"), "bad_name", bad)
        self.http("POST", "/api/settings/owner", {"name": "Вы"})

    def test_06_spec_fields_conform_to_mock(self):
        detail = self.detail()
        spec = detail.get("spec") or {}
        self.assertIn("open_items", spec, "K3: spec.open_items нет в детали")
        self.assertIn("can_approve", spec, "K3: spec.can_approve нет в детали")
        self.assertIn("block_reason", spec, "K3: spec.block_reason нет в детали")
        mock_detail = {"open_questions": [{"id": "q_1", "state": "open", "text": "Срок?"}],
                       "plan": {"items": [{"id": "p_1", "status": "proposed", "text": "Маршрут"}]}}
        mock_items = mock_delivery.open_items_of(None, self.rid, mock_detail)
        self.assertTrue(mock_items)
        self.assertIsInstance(spec["open_items"], list)
        for item in spec["open_items"]:
            self.conform(mock_items[0], item, "spec.open_items[]")
            self.enum_in(str(item.get("kind")), OPEN_ITEM_KINDS, "spec.open_items[].kind")
            anchor = item.get("anchor")
            self.assertIsInstance(anchor, dict, "spec.open_items[].anchor — объект-якорь")
            for key in ("kind", "id"):
                self.assertIn(key, anchor, "якорь: нет %s" % key)
        self.assertIsInstance(spec["can_approve"], bool)
        self.assertIsInstance(spec["block_reason"], str)
        if spec["open_items"]:
            self.assertFalse(spec["can_approve"])
            self.assertTrue(spec["block_reason"])
            status, refused, _ = self.http("POST", "/api/requests/%s/actions" % self.rid,
                                           {"action": "spec_approve"})
            self.assertEqual(status, 400, refused)
            error = refused.get("error") or {}
            self.assertEqual(error.get("code"), "open_items")
            self.assertIn("open_items", refused, "отказ без списка — клиенту нечего показать")
            self.assertIn("open_items", error.get("detail") or {})
        else:
            self.assertTrue(spec["block_reason"],
                            "open_items пуст, а согласовать нельзя БЕЗ причины — молчание запрещено")

    # --- K2: повторные вопросы (B) ---------------------------------------
    def test_07_questions_repeat_conforms(self):
        detail = self.detail()
        self.assertIn("questions_repeat", detail, "K2: в детали нет questions_repeat")
        repeats = detail["questions_repeat"]
        self.assertIsInstance(repeats.get("hidden_count"), int)
        self.assertIsInstance(repeats.get("items"), list)
        self.assertEqual(repeats["hidden_count"], len(repeats["items"]),
                         "K2: hidden_count ≠ длине списка скрытых")
        for item in repeats["items"]:
            for key in ("id", "text", "answered_ref", "answered_at"):
                self.assertIn(key, item, "questions_repeat.items[]: нет %s" % key)
            self.assertNotIn(item["id"], [q.get("id") for q in detail.get("open_questions") or []],
                             "K2: скрытый повтор попал в открытые вопросы")
        status, backlog, _ = self.http("GET", "/api/rooms/%s/backlog" % self.room_id)
        self.assertEqual(status, 200, backlog)
        self.assertIn("questions_repeat", backlog, "K2: backlog без questions_repeat")

    # --- K4: вставка из буфера (D2) --------------------------------------
    def test_08_paste_image_and_errors(self):
        status, saved, _ = self.http("POST", "/api/attachments/paste", {
            "room": self.room_id, "rid": self.rid, "mime": "image/png",
            "data_base64": "data:image/png;base64," + base64.b64encode(PNG_BYTES).decode("ascii"),
        })
        self.assertEqual(status, 200, saved)
        for key in ("ok", "path", "name", "size", "mime", "kind"):
            self.assertIn(key, saved, "K4: нет поля %s" % key)
        self.assertTrue(saved["ok"])
        self.assertEqual(saved["kind"], "image")
        self.assertEqual(saved["size"], len(PNG_BYTES))
        self.assertEqual(saved["mime"], "image/png")
        self.assertRegex(saved["name"], r"^скриншот-\d{4}-\d{2}-\d{2}-\d{6}\.png$")
        self.assertTrue(Path(saved["path"]).is_file(), "K4: файл не записан")
        self.assertIn("attachments", saved["path"].replace("\\", "/"))

        status, bad, _ = self.http("POST", "/api/attachments/paste",
                                   {"room": self.room_id, "data_base64": "%%%не base64%%%"})
        self.assertEqual(status, 400, bad)
        code = ((bad.get("error") or {}).get("detail") or {}).get("code")
        self.assertIn(code, {"bad_base64", "bad_data", "empty"}, bad)
        message = (bad.get("error") or {}).get("message") or ""
        self.assertTrue(message, "K4: ошибка без человеческого текста")

        status, refused, _ = self.http("POST", "/api/attachments/paste", {
            "room": self.room_id, "name": "письмо.html",
            "data_base64": base64.b64encode(b"<html><script>x()</script></html>").decode("ascii")})
        self.assertEqual(status, 415, refused)
        self.assertEqual(((refused.get("error") or {}).get("detail") or {}).get("code"),
                         "blocked_type", refused)

        status, no_room, _ = self.http("POST", "/api/attachments/paste",
                                       {"data_base64": base64.b64encode(PNG_BYTES).decode("ascii")})
        self.assertEqual(status, 400, no_room)
        self.assertEqual((no_room.get("error") or {}).get("code"), "room_required", no_room)

    # --- ETag: viewer, delivery, activity в отпечатке ---------------------
    def test_09_etag_stable_without_changes(self):
        status, first, headers = self.http("GET", "/api/requests/%s" % self.rid)
        self.assertEqual(status, 200, first)
        etag = self.header(headers, "ETag")
        self.assertTrue(etag, "деталь без ETag")
        status, _, headers2 = self.http("GET", "/api/requests/%s" % self.rid,
                                       headers={"If-None-Match": etag})
        self.assertEqual(status, 304, "без изменений деталь обязана отвечать 304")
        self.assertEqual(self.header(headers2, "ETag"), etag)

    def test_10_etag_changes_on_message_and_owner_name(self):
        status, _, headers = self.http("GET", "/api/requests/%s" % self.rid)
        self.assertEqual(status, 200)
        old = self.header(headers, "ETag")
        self.assertTrue(old)

        # 1) Сообщение человека меняет delivery/activity — не 304.
        status, payload, _ = self.http("POST", "/api/requests/%s/messages" % self.rid,
                                       {"text": "Ещё одна правка: добавьте окна на субботу."})
        self.assertEqual(status, 201, payload)
        status, after_msg, headers_msg = self.http("GET", "/api/requests/%s" % self.rid,
                                                   headers={"If-None-Match": old})
        self.assertEqual(status, 200, "после сообщения старая отметка обязана дать 200")
        new = self.header(headers_msg, "ETag")
        self.assertNotEqual(new, old, "ETag не изменился после сообщения")
        status, _, _ = self.http("GET", "/api/requests/%s" % self.rid,
                                 headers={"If-None-Match": new})
        self.assertEqual(status, 304, "после стабилизации — снова 304")

        # 2) Смена имени владельца обязана менять ETag (viewer в отпечатке).
        status, saved, _ = self.http("POST", "/api/settings/owner", {"name": "Анна"})
        self.assertEqual(status, 200, saved)
        status, renamed, headers_renamed = self.http("GET", "/api/requests/%s" % self.rid,
                                                     headers={"If-None-Match": new})
        self.assertEqual(status, 200, "после смены имени владельца ответ обязан быть 200")
        self.assertEqual(renamed["viewer"]["name"], "Анна")
        self.assertNotEqual(self.header(headers_renamed, "ETag"), new,
                            "ETag не изменился после смены имени — viewer не в отпечатке")
        status, _, headers3 = self.http("GET", "/api/requests/%s" % self.rid)
        self.assertEqual(status, 200)
        status, _, _ = self.http("GET", "/api/requests/%s" % self.rid,
                                 headers={"If-None-Match": self.header(headers3, "ETag")})
        self.assertEqual(status, 304, "без изменений после переименования — 304")
        self.http("POST", "/api/settings/owner", {"name": "Вы"})

    # --- K5: общий helper поля сам ставит вставку -------------------------
    def test_11_shared_field_calls_paste_lazily(self):
        web = ROOT / "web" / "js"
        dictation = (web / "dictation.js").read_text(encoding="utf-8")
        paste = (web / "paste-attach.js").read_text(encoding="utf-8")
        self.assertIn("paste-attach.js", dictation,
                      "K5: общий helper не подключает вставку D2")
        self.assertRegex(dictation, r"await\s+import\(['\"]\./paste-attach\.js['\"]\)",
                         "K5: вставка ставится не лениво")
        self.assertRegex(paste, r"export\s+function\s+installPasteAttach\s*\(",
                         "K4: нет публичной installPasteAttach(field, ctl)")
        self.assertRegex(paste, r"installPasteAttach\s*\(\s*field\s*,\s*ctl",
                         "K4: helper не передаёт ctl в вставку")


if __name__ == "__main__":
    unittest.main()
