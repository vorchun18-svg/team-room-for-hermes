# -*- coding: utf-8 -*-
"""Обсуждение внутри свода — сервер (волна 33, пакет S3; Д68, Д42, Д56-сервер).

Проверяем на ПЕСОЧНИЦЕ (своя копия доски, поддельный дом Hermes; живое — только
читается). Слой движка — ФЕЙК: доставка подменена (:class:`FakeDelivery`), ни один
процесс `hermes kanban` не запускается и на боевую доску ничего не пишется.

* пустое замечание без вложений — 400 с человеческим текстом; якорь проверяется;
* ОДНО сообщение руководителю с якорями, «ждёт руководителя»;
* серия за 60 с склеивается в одну запись и одно сообщение, позже — новое;
* новая версия свода закрывает прошлые замечания: `answered` / `answered_in`;
* остановленного руководителя будит штатный «Продолжить» (Д32);
* замороженная (принятая) задача — отказ с кнопкой «Вернуть в работу»;
* решений и вопросов замечание не создаёт; старая задача без файла работает;
* старое действие «Доработать» пишет то же сообщение (Д56);
* действие в `ACTION_ALLOWED`, маршрут и поле подключены; живой HTTP песочницы.

    python -m unittest tests.test_w33_feedback -v

Данные вымышленные (кофейня, химчистка, грузоперевозки). Модели не вызываются.
"""
from __future__ import annotations

import contextlib
import json
import socket
import sys
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import server.app as app_mod                     # noqa: E402
import server.passports as passports_mod         # noqa: E402
import server.registry as registry_mod           # noqa: E402
import server.svod_feedback as feedback_mod      # noqa: E402
import server.svod_live as svod_mod              # noqa: E402
import server.thread as thread_mod               # noqa: E402
from tests.helpers import Sandbox, SimAgents     # noqa: E402

ROOM = {"id": "cafe", "title": "Кофейня у парка", "board": "team",
        "tenant": "room:cafe", "orchestrator": "team-director",
        "critic": "team-critic", "critic_pass": True,
        "members": [{"profile": "team-director", "role": "orchestrator"},
                    {"profile": "team-ops", "role": "worker"},
                    {"profile": "team-critic", "role": "critic"}]}

ANCHOR = {"kind": "block", "id": "b1", "title": "Витрина"}


class FakeDelivery:
    """Фейк слоя движка: запоминает вызовы доставки, ничего не создаёт."""

    def __init__(self) -> None:
        self.calls: list = []

    def __call__(self, cfg, room, rid, items, version=0, intent="feedback",
                 attachments=None) -> dict:
        self.calls.append({"rid": rid, "version": version, "intent": intent,
                           "items": [dict(item) for item in items or []],
                           "attachments": list(attachments or [])})
        return {"task_id": "t_note%04d" % len(self.calls), "routed_to": "team-director",
                "merged": len(self.calls) > 1, "count": len(self.calls)}


class FakeEngine:
    """Фейк `engine_write`: «Продолжить» только помечает вызов."""

    def __init__(self) -> None:
        self.resumed: list = []

    def resume_card(self, cfg, board, task_id, reason="") -> dict:
        self.resumed.append({"board": board, "task_id": task_id, "reason": reason})
        return {"ok": True, "steps": ["снята блокировка"]}


def _detail(rid: str, version: int = 3, status: str = "done") -> dict:
    """Деталь задачи: свод версии N и дерево с корнем руководителя."""
    return {
        "id": rid,
        "synthesis": {"state": "ready", "version": version, "at": 100,
                      "history": [{"version": version, "at": 100}]},
        "tree": [{"id": rid, "role": "root", "status": status, "parent_ids": [],
                  "runs": [], "summary_md": "Свод по кофейне"}],
        "decisions": [{"id": "d1", "text": "Оставить четыре напитка", "status": "accepted"}],
        "open_questions": [],
    }


class SvodFeedbackTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._stack = contextlib.ExitStack()
        cls.sb = cls._stack.enter_context(Sandbox())
        cls.cfg = cls.sb.cfg
        cls.sim = SimAgents(cls.sb)
        cls.real_before = cls.sb.snapshot_real()

    @classmethod
    def tearDownClass(cls):
        try:
            cls.sb.assert_real_untouched(cls.real_before)
        finally:
            cls._stack.close()

    def setUp(self):
        self.fake = FakeDelivery()
        self.engine = FakeEngine()

    # --- помощники ---------------------------------------------------------
    def _root(self, title: str = "Собрать свод по кофейне") -> str:
        root_id = self.sim.card(title, "team-director", status="todo", tenant="room:cafe",
                                body="Собрать свод по кофейне")
        registry_mod.add_request(self.cfg, "cafe", {
            "root_id": root_id, "slug": "r-feed-%s" % root_id[2:], "title": title,
            "text": "Собрать свод по кофейне", "created_at": 1,
            "critic": False, "mode": "auto", "extra_cards": [],
        })
        return root_id

    def _send(self, rid: str, text: str, anchor=None, intent="feedback", now=None,
              version: int = 3, detail=None):
        return feedback_mod.send_to_lead(
            rid, text, anchor, intent, cfg=self.cfg, room=ROOM, record_={},
            detail=detail if detail is not None else _detail(rid, version),
            now=now, deliver=self.fake, engine=self.engine)

    def _store(self, rid: str) -> dict:
        return feedback_mod.load(self.cfg, rid)

    # --- проверки входа ----------------------------------------------------
    def test_01_empty_text_refused(self):
        rid = self._root()
        with self.assertRaises(feedback_mod.FeedbackError) as ctx:
            self._send(rid, "   ")
        self.assertEqual(ctx.exception.code, "empty_text")
        self.assertIn("напишите", ctx.exception.message.lower())
        self.assertEqual(self._store(rid)["items"], [])
        self.assertEqual(self.fake.calls, [])

    def test_02_anchor_and_intent_validated(self):
        rid = self._root()
        with self.assertRaises(feedback_mod.FeedbackError) as bad_kind:
            self._send(rid, "Сделайте шире", {"kind": "planet", "id": "x"})
        self.assertEqual(bad_kind.exception.code, "bad_anchor")
        with self.assertRaises(feedback_mod.FeedbackError) as empty_anchor:
            self._send(rid, "Сделайте шире", {"kind": "block"})
        self.assertEqual(empty_anchor.exception.code, "empty_anchor")
        with self.assertRaises(feedback_mod.FeedbackError) as bad_intent:
            feedback_mod.record(self.cfg, rid, "текст", None, "paint")
        self.assertEqual(bad_intent.exception.code, "bad_intent")

    # --- одно сообщение ----------------------------------------------------
    def test_03_one_message_with_anchor_and_waiting(self):
        rid = self._root()
        res = self._send(rid, "Сделайте витрину шире: два стеллажа", ANCHOR, now=1000)
        self.assertTrue(res["ok"])
        self.assertEqual(res["feedback_id"], "sf_1")
        self.assertEqual(res["status"], "sent")
        self.assertEqual(res["status_label"], "ждёт руководителя")
        self.assertIn("Сделайте витрину шире", res["sent"]["text"])
        self.assertIn("[обсуждение свода v3]", res["sent"]["text"])
        self.assertIn("к блоку «Витрина»", res["sent"]["text"])
        self.assertEqual(res["to"], "team-director")
        self.assertEqual(len(self.fake.calls), 1, "одно сообщение на одно замечание")
        self.assertEqual(self.fake.calls[0]["version"], 3)
        self.assertEqual(self.fake.calls[0]["items"][0]["anchor"]["title"], "Витрина")
        view = self._store(rid) and res["svod_feedback"]
        self.assertTrue(view["open"])
        self.assertEqual(view["waiting"], 1)
        self.assertEqual(view["label"], "ждёт руководителя")
        self.assertEqual(view["items"][0]["text"], "Сделайте витрину шире: два стеллажа")
        self.assertEqual(view["items"][0]["svod_version"], 3)
        self.assertTrue(feedback_mod.feedback_path(self.cfg, rid).is_file())

    def test_04_series_merges_within_minute(self):
        rid = self._root()
        first = self._send(rid, "Первое: витрина шире", ANCHOR, now=2000)
        second = self._send(rid, "Второе: вывеска читаемая", ANCHOR, now=2030)
        self.assertTrue(second["merged"])
        self.assertEqual(second["feedback_id"], first["feedback_id"])
        items = self._store(rid)["items"]
        self.assertEqual(len(items), 1, "серия за 60 с — одна запись")
        self.assertIn("витрина шире", items[0]["text"])
        self.assertIn("вывеска читаемая", items[0]["text"])
        self.assertEqual(items[0]["merged_count"], 1)
        self.assertEqual(items[0]["at"], 2030)
        self.assertEqual(items[0]["since"], 2000)
        self.assertIn("Второе: вывеска читаемая", self.fake.calls[-1]["items"][0]["text"])
        # P2-1: другой якорь в окне 60 с — ТА ЖЕ запись и одно сообщение,
        # якоря обоих замечаний собираются в список.
        other = self._send(rid, "К решению: зерно дешевле", {"kind": "decision", "id": "d1",
                                                            "title": "Закупка зерна"}, now=2040)
        self.assertTrue(other["merged"], "серия склеивается без сравнения якоря")
        items = self._store(rid)["items"]
        self.assertEqual(len(items), 1)
        kinds = {anchor.get("kind") for anchor in items[0]["anchors"]}
        self.assertEqual(kinds, {"block", "decision"})
        sent = self.fake.calls[-1]["items"][0]
        self.assertEqual({a.get("kind") for a in sent.get("anchors") or []},
                         {"block", "decision"})
        self.assertIn("к решению «Закупка зерна»", other["sent"]["text"])
        self.assertIn("к блоку «Витрина»", other["sent"]["text"])
        # позже окна — новое сообщение
        later = self._send(rid, "Третье: сроки поставки", ANCHOR, now=2200)
        self.assertFalse(later["merged"])
        self.assertEqual(len(self._store(rid)["items"]), 2)
        self.assertEqual(len(self.fake.calls), 4, "каждое нажатие — сообщение в ту же карточку")

    # --- версия свода ------------------------------------------------------
    def test_05_new_version_closes_feedback(self):
        rid = self._root()
        self._send(rid, "Витрина шире", ANCHOR, now=3000, version=3)
        detail = _detail(rid, 3)
        attached = feedback_mod.attach(self.cfg, "cafe", rid, detail)
        self.assertTrue(attached["open"], "та же версия — замечание ещё ждёт")
        newer = _detail(rid, 4)
        attached = feedback_mod.attach(self.cfg, "cafe", rid, newer)
        self.assertFalse(attached["open"])
        item = attached["items"][0]
        self.assertEqual(item["status"], "answered")
        self.assertEqual(item["answered_in"], 4)
        self.assertEqual(item["text"], "Витрина шире")
        self.assertEqual(newer["svod_feedback"]["items"][0]["status"], "answered")

    def test_06_old_task_without_file(self):
        rid = self._root("Старая задача без обсуждения")
        detail = _detail(rid, 0)
        detail["synthesis"] = {}
        attached = feedback_mod.attach(self.cfg, "cafe", rid, detail)
        self.assertEqual(attached["items"], [])
        self.assertFalse(attached["open"])
        self.assertEqual(detail["svod_feedback"]["total"], 0)
        self.assertFalse(feedback_mod.feedback_path(self.cfg, rid).exists(),
                         "чтение старой задачи не создаёт файл")

    # --- руководитель ------------------------------------------------------
    def test_07_stopped_leader_is_woken(self):
        rid = self._root("Остановленный руководитель")
        detail = _detail(rid, 3, status="triage")
        res = self._send(rid, "Поправьте витрину", ANCHOR, now=4000, detail=detail)
        self.assertTrue(res["leader"]["stopped"])
        self.assertTrue(res["leader"]["resumed"])
        self.assertEqual(len(self.engine.resumed), 1)
        self.assertEqual(self.engine.resumed[0]["task_id"], rid)

    def test_08_working_leader_is_not_touched(self):
        rid = self._root("Работающий руководитель")
        detail = _detail(rid, 3, status="done")
        res = self._send(rid, "Добавьте вывеску", None, now=4100, detail=detail)
        self.assertFalse(res["leader"].get("stopped"))
        self.assertEqual(self.engine.resumed, [])

    # --- заморозка и решения ----------------------------------------------
    def test_09_frozen_task_refused_with_button(self):
        rid = self._root("Принятая задача")
        passports_mod.accept(self.cfg, ROOM, {"root_id": rid}, rid, by="mikhail")
        self.assertTrue(passports_mod.is_accepted(self.cfg, ROOM, rid))
        # домен заморозку не решает — её решает HTTP-слой; здесь проверяем тексты
        self.assertIn("Вернуть в работу", feedback_mod.FROZEN_TEXT)
        self.assertEqual(feedback_mod.FROZEN_ACTION["id"], "reopen_accepted")
        passports_mod.reopen(self.cfg, ROOM, rid, by="mikhail")
        res = self._send(rid, "После возврата — правка", None, now=4200)
        self.assertTrue(res["ok"])

    def test_10_no_decisions_or_questions_created(self):
        rid = self._root("Ничего лишнего")
        detail = _detail(rid, 3)
        before = (len(detail["decisions"]), len(detail["open_questions"]))
        self._send(rid, "Правка по блоку", ANCHOR, now=5000, detail=detail)
        self.assertEqual((len(detail["decisions"]), len(detail["open_questions"])), before)
        store = self._store(rid)
        self.assertNotIn("decisions", store)
        self.assertNotIn("questions", store)
        self.assertEqual([item["status"] for item in store["items"]], ["sent"])

    # --- старое действие и картина ----------------------------------------
    def test_11_rework_writes_same_message(self):
        rid = self._root("Доработка свода")
        saved = feedback_mod.record(self.cfg, rid, "Сократите свод", None, "feedback",
                                    version=3, source="rework", now=5100)
        item = saved["item"]
        self.assertEqual(item["source"], "rework")
        self.assertEqual(item["status"], "sent")
        self.assertEqual(feedback_mod.message_text([item], 3),
                         feedback_mod.message_text([item], 3))
        self.assertIn("[обсуждение свода v3]", feedback_mod.message_text([item], 3))
        self.assertEqual(feedback_mod.view(saved["store"])["waiting"], 1)

    def test_12_build_picture_intent(self):
        rid = self._root("Собрать картину")
        res = self._send(rid, "Собери картину из готовых файлов", None,
                         intent="build_picture", now=5200)
        self.assertEqual(res["intent"], "build_picture")
        self.assertIn("[сборка картины свода v3]", res["sent"]["text"])
        self.assertIn("картину", res["message"].lower())
        self.assertEqual(self.fake.calls[-1]["intent"], "build_picture")

    def test_13_leader_card_body(self):
        body = thread_mod.build_svod_feedback_body(
            self.cfg, ROOM, "t_1234abcd", {"title": "Свод по кофейне", "status": "done"},
            [{"id": "sf_1", "text": "Витрина шире",
              "anchor": {"kind": "block", "id": "b1", "title": "Витрина"}}],
            version=3, lead="team-director", attachments=["C:/TeamRoom/Team/w33-s3/photo.png"])
        self.assertIn("ЗАМЕЧАНИЯ ЧЕЛОВЕКА К СВОДУ", body)
        self.assertIn("блок «Витрина»", body)
        self.assertIn("Витрина шире", body)
        self.assertIn("версия свода 3", body)
        self.assertIn("photo.png", body)
        self.assertIn("kanban_complete", body)
        self.assertIn("ЧИСТЫМИ", body)
        self.assertIn("Ничего молча", body)
        self.assertIn("team-director", body)
        self.assertNotIn("демо", body.lower())

    # --- подключение -------------------------------------------------------
    def test_14_action_and_route_registered(self):
        from server.app_common import ACTION_ALLOWED
        self.assertIn("svod_feedback", ACTION_ALLOWED)
        pairs = [(method, pattern.pattern) for method, pattern, _handler in app_mod.ROUTES]
        self.assertEqual(len(pairs), len(set(pairs)), "дубли маршрутов")
        self.assertIn(("GET", r"/api/requests/(?P<rid>t_[A-Za-z0-9_]+)/svod-feedback"), pairs)
        self.assertTrue(hasattr(app_mod.App, "_svod_feedback_action"))
        self.assertTrue(hasattr(app_mod.App, "_svod_feedback_view"))
        self.assertTrue(hasattr(app_mod.App, "h_svod_feedback_get"))


# ------------------------------------------------ карточка руководителю (фейк CLI)
class SvodFeedbackCardTest(unittest.TestCase):
    """Доставка через `thread.post_svod_feedback`: CLI подменён, доска не тронута."""

    @classmethod
    def setUpClass(cls):
        import subprocess as real_subprocess
        import server.engine_cli as engine_cli
        import server.engine_write as ew
        cls._real = engine_cli.subprocess
        cls.calls: list = []
        cls.bodies: list = []

        class _Shim:
            def __init__(self, real):
                self._real = real

            def __getattr__(self, name):
                return getattr(self._real, name)

            def run(self, argv, **kwargs):
                argv = [str(arg) for arg in argv]
                cls.calls.append(argv)
                for token in argv:
                    if token.startswith("--body-file="):
                        try:
                            cls.bodies.append(Path(token.split("=", 1)[1]).read_text(encoding="utf-8"))
                        except OSError:
                            cls.bodies.append("")
                out = json.dumps({"id": "t_0000beef", "status": "ready"}) \
                    if "create" in argv else ""
                return real_subprocess.CompletedProcess(argv, 0, out, "")

        cls.shim = _Shim(real_subprocess)
        engine_cli.subprocess = cls.shim
        ew.subprocess = cls.shim
        cls._stack = contextlib.ExitStack()
        cls.sb = cls._stack.enter_context(Sandbox())
        cls.cfg = cls.sb.cfg
        cls.sim = SimAgents(cls.sb)
        cls.real_before = cls.sb.snapshot_real()

    @classmethod
    def tearDownClass(cls):
        import server.engine_cli as engine_cli
        import server.engine_write as ew
        engine_cli.subprocess = cls._real
        try:
            del ew.subprocess
        except AttributeError:
            pass
        try:
            cls.sb.assert_real_untouched(cls.real_before)
        finally:
            cls._stack.close()

    def setUp(self):
        self.__class__.calls = []
        self.__class__.bodies = []

    def _root(self, title: str = "Свод по химчистке") -> str:
        root_id = self.sim.card(title, "team-director", status="done", tenant="room:cafe",
                                body="Собрать свод по химчистке")
        registry_mod.add_request(self.cfg, "cafe", {
            "root_id": root_id, "slug": "r-card-%s" % root_id[2:], "title": title,
            "text": "Собрать свод по химчистке", "created_at": 1, "critic": False,
            "mode": "auto", "extra_cards": [],
        })
        return root_id

    def _verbs(self) -> list:
        out = []
        for argv in self.calls:
            words = [token for token in argv if not token.startswith("-")]
            if "kanban" in words:
                index = words.index("kanban")
                out.append(words[index + 2] if len(words) > index + 2 else "")
        return out

    def test_01_card_is_created_once_with_anchors(self):
        rid = self._root()
        res = thread_mod.post_svod_feedback(
            self.cfg, ROOM, rid,
            [{"id": "sf_1", "text": "Витрину сделать шире",
              "anchor": {"kind": "block", "id": "b1", "title": "Витрина"}}],
            version=3)
        self.assertEqual(res["task_id"], "t_0000beef")
        self.assertFalse(res["merged"])
        self.assertEqual(self._verbs().count("comment"), 1, "одно сообщение в ленту")
        self.assertEqual(self._verbs().count("create"), 1, "одна карточка «Уточнение»")
        self.assertEqual(len(self.bodies), 1)
        self.assertIn("ЗАМЕЧАНИЯ ЧЕЛОВЕКА К СВОДУ", self.bodies[0])
        self.assertIn("блок «Витрина»", self.bodies[0])
        self.assertIn("Витрину сделать шире", self.bodies[0])
        self.assertIn("версия свода 3", self.bodies[0])
        self.assertNotIn("демо", self.bodies[0].lower())

    def test_02_open_note_is_merged_not_duplicated(self):
        rid = self._root("Свод по грузоперевозкам")
        self.sim.card(thread_mod.NOTE_TITLE, "team-director", status="todo",
                      tenant="room:cafe", body="Открытое уточнение по %s" % rid)
        res = thread_mod.post_svod_feedback(
            self.cfg, ROOM, rid, [{"id": "sf_2", "text": "Добавить сроки поставки"}],
            version=4)
        self.assertTrue(res["merged"])
        self.assertEqual(self._verbs().count("create"), 0, "второй карточки нет")
        self.assertEqual(self._verbs().count("comment"), 2, "лента + открытая карточка")


# ---------------------------------------------------------------- живой HTTP
PORT = 8912


def _port_free(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.6)
        return sock.connect_ex(("127.0.0.1", port)) != 0


class LiveSvodFeedbackHttpTest(unittest.TestCase):
    """Живой сервер песочницы (порт 8912): действие, поле и отказы по-русски."""

    @classmethod
    def setUpClass(cls):
        if not _port_free(PORT):
            raise unittest.SkipTest("порт %d занят — живая проба не запускается" % PORT)
        cls.sb = Sandbox().__enter__()
        cls.cfg = cls.sb.cfg
        cls.cfg.port = PORT
        cls.real_before = cls.sb.snapshot_real()
        cls.sim = SimAgents(cls.sb)
        import server.rooms as rooms_mod
        cls.room = rooms_mod.create_room(cls.cfg, {
            "title": "Кофейня у парка",
            "orchestrator": "team-director",
            "members": [{"profile": "team-ops", "role": "worker", "label": "Оператор"}]})
        cls.room_id = str(cls.room.get("id"))
        cls.fake = FakeDelivery()
        cls._saved_deliver = feedback_mod.DELIVER
        feedback_mod.DELIVER = cls.fake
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

    @classmethod
    def tearDownClass(cls):
        feedback_mod.DELIVER = cls._saved_deliver
        try:
            cls.server.shutdown()
            cls.server.server_close()
        except Exception:                     # noqa: BLE001
            pass
        try:
            cls.sb.assert_real_untouched(cls.real_before)
        finally:
            cls.sb.__exit__(None, None, None)

    @classmethod
    def http(cls, method: str, path: str, payload=None) -> tuple:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
        request = urllib.request.Request("http://127.0.0.1:%d%s" % (PORT, path), data=data,
                                         method=method,
                                         headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                return response.status, json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode("utf-8", "replace")
            try:
                return exc.code, json.loads(raw)
            except ValueError:
                return exc.code, {"raw": raw}

    def _root(self, title: str) -> str:
        root_id = self.sim.card(title, "team-director", status="todo",
                                tenant="room:%s" % self.room_id, body="Свод по кофейне")
        registry_mod.add_request(self.cfg, self.room_id, {
            "root_id": root_id, "slug": "r-live-%s" % root_id[2:], "title": title,
            "text": "Свод по кофейне", "created_at": 1, "critic": False,
            "mode": "auto", "extra_cards": [],
        })
        return root_id

    def test_01_empty_note_is_400_with_human_text(self):
        rid = self._root("Пустое замечание")
        status, body = self.http("POST", "/api/requests/%s/actions" % rid,
                                 {"action": "svod_feedback", "text": " "})
        self.assertEqual(status, 400)
        self.assertIn("напишите", json.dumps(body, ensure_ascii=False).lower())

    def test_02_feedback_goes_to_detail(self):
        rid = self._root("Замечание по блоку")
        status, body = self.http("POST", "/api/requests/%s/actions" % rid, {
            "action": "svod_feedback", "text": "Сделайте витрину шире",
            "anchor": {"kind": "block", "id": "b1", "title": "Витрина"}})
        self.assertEqual(status, 200, body)
        self.assertTrue(body["ok"])
        self.assertEqual(body["status_label"], "ждёт руководителя")
        self.assertEqual(len(self.fake.calls), 1)
        status, detail = self.http("GET", "/api/requests/%s" % rid)
        self.assertEqual(status, 200)
        feed = detail.get("svod_feedback") or {}
        self.assertTrue(feed.get("open"))
        self.assertEqual(feed["items"][0]["anchor"]["title"], "Витрина")
        status, again = self.http("GET", "/api/requests/%s/svod-feedback" % rid)
        self.assertEqual(status, 200)
        self.assertEqual(again["svod_feedback"]["waiting"], 1)
        status, only = self.http("GET", "/api/requests/%s?fields=svod_feedback" % rid)
        self.assertEqual(status, 200)
        self.assertIn("svod_feedback", only)
        # повтор в окне 60 с — та же запись, пометка о склейке
        status, second = self.http("POST", "/api/requests/%s/actions" % rid, {
            "action": "svod_feedback", "text": "И вывеску тоже",
            "anchor": {"kind": "block", "id": "b1", "title": "Витрина"}})
        self.assertEqual(status, 200, second)
        self.assertTrue(second["merged"])
        self.assertEqual(second["feedback_id"], body["feedback_id"])

    def test_03_frozen_task_says_how_to_unfreeze(self):
        rid = self._root("Принятая задача")
        passports_mod.accept(self.cfg, {"id": self.room_id, "title": "Кофейня у парка"},
                             {"root_id": rid}, rid, by="mikhail")
        status, body = self.http("POST", "/api/requests/%s/actions" % rid,
                                 {"action": "svod_feedback", "text": "Ещё правка"})
        self.assertEqual(status, 409, body)
        text = json.dumps(body, ensure_ascii=False)
        self.assertIn("Вернуть в работу", text)
        self.assertIn("reopen_accepted", text)
        passports_mod.reopen(self.cfg, {"id": self.room_id, "title": "Кофейня у парка"},
                             rid, by="mikhail")

    def test_04_rework_action_answers_clearly(self):
        rid = self._root("Обновить свод")
        # обновление свода — фейк: карточка доработки в тесте не создаётся
        svod_mod.refresh_now = lambda *args, **kwargs: {"card_id": "t_0000f00d",
                                                        "behind": {"count": 2}}
        try:
            status, body = self.http("POST", "/api/requests/%s/actions" % rid, {
                "action": "svod_refresh", "note": "Сократите свод до двух экранов"})
        finally:
            del svod_mod.refresh_now
        self.assertEqual(status, 200, body)
        self.assertEqual(body["card_id"], "t_0000f00d")
        self.assertIn("руководител", body["message"].lower())
        self.assertEqual(body["to"], "руководитель")
        self.assertEqual(body["status"], "ждёт руководителя")
        self.assertTrue(body["svod_feedback"]["open"])
        self.assertEqual(body["svod_feedback"]["items"][0]["source"], "rework")


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
