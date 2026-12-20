# -*- coding: utf-8 -*-
"""ТЗ и итоговая сверка (волна 33, пакет S1; дефекты 66, 67, 73).

Проверяем на ПЕСОЧНИЦЕ (своя доска, поддельный дом Hermes; живое только читается):

* источник ТЗ — блок `tz` в JSON-комментарии руководителя; валидация: id
  уникальны, ≤30 пунктов, текст ≤300 знаков, `simple: true` — цель одной строкой;
* версии: новая редакция блока — новая версия с `reason` и списком добавленных
  пунктов, `v<N>.md` рядом; старая задача без `tz` → `state: none`;
* замечание человека (`spec_comment`) — одно сообщение руководителю, «ждёт
  руководителя», повтор в окне 60 с без дубля;
* `spec_approve` = `plan_approve` (одно одобрение ТЗ и плана), `spec_reopen` =
  `plan_reopen`; одобрение блока «План» согласует и ТЗ;
* итоговая сверка критика по пунктам: ok / partial / failed, `passed/total`,
  статусы пунктов и «где лежит»;
* автоматика (фейк движка): grace, только события после включения, ключ
  (rid, версия свода, версия ТЗ), не чаще 1 раза за 30 мин, нет пунктов — нет
  карточки, свои карточки не события, результат сверки ничего не создаёт;
* действия в ACTION_ALLOWED, маршрут подключён, раздел контракта агентов.

    python -m unittest tests.test_w33_spec -v

Данные вымышленные (кофейня, химчистка, грузоперевозки). Модели не запускаются,
на боевую доску ничего не пишется (`board_guard`).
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
import server.contract_w33_spec as contract_mod  # noqa: E402
import server.final_check as auto_mod            # noqa: E402
import server.registry as registry_mod           # noqa: E402
import server.task_plan as plan_mod              # noqa: E402
import server.task_spec as spec_mod              # noqa: E402
from tests.helpers import Sandbox, SimAgents     # noqa: E402

ROOM = {"id": "cafe", "title": "Кофейня у парка", "board": "team",
        "tenant": "room:cafe", "orchestrator": "team-director",
        "critic": "team-critic", "critic_pass": True,
        "members": [{"profile": "team-director", "role": "orchestrator"},
                    {"profile": "team-ops", "role": "worker"},
                    {"profile": "team-critic", "role": "critic"}]}

PLAN_ITEMS = [
    {"id": "p1", "text": "Свести меню к четырём напиткам"},
    {"id": "p2", "text": "Посчитать закупку зерна на месяц"},
]

TZ = {"title": "Меню кофейни", "goal": "Новое меню из четырёх напитков и смета зерна",
      "results": ["Меню на одну страницу", "Смета закупки"],
      "items": [{"id": "i1", "text": "Меню из четырёх напитков"},
                {"id": "i2", "text": "Смета закупки зерна на месяц"},
                {"id": "i3", "text": "Сроки поставки у поставщика"}],
      "reason": ""}


def tz_comment(tz: dict, items: list | None = None) -> str:
    body = {"tz": tz}
    if items is not None:
        body["plan_items"] = items
    return ("[Руководитель · ТЗ и план]\nКороткое пояснение по-русски.\n```json\n%s\n```"
            % json.dumps(body, ensure_ascii=False))


def check_comment(items: list, author: str = "team-critic") -> str:
    return ("[Критик · итоговая сверка с ТЗ]\nСверка по пунктам.\n```json\n%s\n```"
            % json.dumps({"final_check": {"items": items}}, ensure_ascii=False))


class TaskSpecTest(unittest.TestCase):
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

    # --- помощники -------------------------------------------------------
    def _root(self, title: str = "Собрать меню кофейни") -> str:
        root_id = self.sim.card(title, "team-director", status="todo", tenant="room:cafe",
                                body="Собрать меню кофейни")
        registry_mod.add_request(self.cfg, "cafe", {
            "root_id": root_id, "slug": "r-spec-%s" % root_id[2:], "title": title,
            "text": "Собрать меню кофейни", "created_at": 1,
            "critic": False, "mode": "auto", "extra_cards": [],
        })
        return root_id

    def _comment_at(self, root_id: str, author: str, text: str, at: int) -> None:
        con = self.sim.connect()
        try:
            con.execute("INSERT INTO task_comments (task_id, author, body, created_at) "
                        "VALUES (?,?,?,?)", (root_id, author, text, at))
            con.commit()
        finally:
            con.close()

    def _lead_comments(self, root_id: str, needle: str = "") -> int:
        rows = self.sb.rows("SELECT body FROM task_comments WHERE task_id=? AND author='mikhail'",
                            (root_id,))
        bodies = [str(row["body"] or "") for row in rows]
        return len([b for b in bodies if needle in b]) if needle else len(bodies)

    # --- источник и валидация -------------------------------------------
    def test_01_no_tz_is_none_and_no_file(self):
        root_id = self._root("Старая задача без ТЗ")
        spec = spec_mod.view(self.cfg, ROOM, root_id)
        self.assertEqual(spec["state"], "none")
        self.assertEqual(spec["version"], 0)
        self.assertEqual(spec["items"], [])
        self.assertEqual(spec["final_check"]["state"], "none")
        self.assertFalse(spec_mod.spec_path(self.cfg, root_id).exists(),
                         "старой задаче пустой файл ТЗ не заводим")
        summary = spec_mod.summary(self.cfg, ROOM, root_id)
        self.assertEqual({key: summary[key] for key in ("state", "version", "passed", "total")},
                         {"state": "none", "version": 0, "passed": 0, "total": 0})
        self.assertEqual(summary["open_items"], [])       # W34-C1 (K3)

    def test_02_validation_unique_ids_limit_and_text(self):
        root_id = self._root("Валидация пунктов")
        items = [{"id": "i1", "text": "Пункт %d" % n} for n in range(1, 36)]
        items[0] = {"id": "i1", "text": "д" * 400}
        tz = dict(TZ, items=items)
        self.sim.comment(root_id, "team-director", tz_comment(tz))
        spec = spec_mod.view(self.cfg, ROOM, root_id)
        self.assertEqual(spec["state"], "draft")
        self.assertEqual(spec["version"], 1)
        self.assertEqual(len(spec["items"]), spec_mod.MAX_ITEMS)
        ids = [i["id"] for i in spec["items"]]
        self.assertEqual(len(ids), len(set(ids)), "id пунктов уникальны")
        self.assertLessEqual(len(spec["items"][0]["text"]), spec_mod.MAX_ITEM_TEXT)
        self.assertTrue(spec["items"][0]["text"].endswith("…"))
        self.assertTrue(all(i["status"] == "open" for i in spec["items"]))
        self.assertTrue(spec_mod.version_path(self.cfg, root_id, 1).is_file())

        dup = [{"id": "i1", "text": "Первый"}, {"id": "i1", "text": "Второй"}]
        root2 = self._root("Повторы id")
        self.sim.comment(root2, "team-director", tz_comment(dict(TZ, items=dup)))
        spec2 = spec_mod.view(self.cfg, ROOM, root2)
        self.assertEqual([i["id"] for i in spec2["items"]], ["i1", "i1-2"])

    def test_03_new_version_reason_and_added(self):
        root_id = self._root("Версии ТЗ")
        self.sim.comment(root_id, "team-director", tz_comment(TZ))
        first = spec_mod.view(self.cfg, ROOM, root_id)
        self.assertEqual(first["version"], 1)
        self.assertEqual(first["history"][0]["added"], ["i1", "i2", "i3"])

        updated = dict(TZ, reason="Добавили сроки поставки по вашей просьбе",
                       items=TZ["items"] + [{"id": "i4", "text": "План поставки на месяц"}])
        self.sim.comment(root_id, "team-director", tz_comment(updated))
        second = spec_mod.view(self.cfg, ROOM, root_id)
        self.assertEqual(second["version"], 2)
        self.assertEqual(second["history"][-1]["reason"],
                         "Добавили сроки поставки по вашей просьбе")
        self.assertEqual(second["history"][-1]["added"], ["i4"])
        self.assertIn("i4", [i["id"] for i in second["items"]])
        self.assertTrue(spec_mod.version_path(self.cfg, root_id, 2).is_file())

    def test_04_simple_task_one_line_no_items(self):
        root_id = self._root("Простая задача")
        tz = {"title": "Химчистка", "goal": "Позвонить в химчистку и узнать цену",
              "results": ["Цена известна"], "simple": True,
              "items": [{"id": "i1", "text": "Лишний пункт"}]}
        self.sim.comment(root_id, "team-director", tz_comment(tz))
        spec = spec_mod.view(self.cfg, ROOM, root_id)
        self.assertTrue(spec["simple"])
        self.assertEqual(spec["items"], [])
        self.assertEqual(spec["results"], [])
        approved = spec_mod.approve(self.cfg, ROOM, root_id)
        self.assertEqual(approved["spec"]["state"], "approved")

    # --- замечание и одобрение ------------------------------------------
    def test_05_comment_one_message_and_waiting(self):
        root_id = self._root("Замечание к ТЗ")
        self.sim.comment(root_id, "team-director", tz_comment(TZ))
        result = spec_mod.comment(self.cfg, ROOM, root_id, "Добавьте сроки поставки")
        self.assertFalse(result["duplicate"])
        self.assertEqual(self._lead_comments(root_id, "обсуждение v1"), 1)
        self.assertEqual(result["spec"]["state"], "discussing")
        again = spec_mod.comment(self.cfg, ROOM, root_id, "Добавьте сроки поставки")
        self.assertTrue(again["duplicate"])
        self.assertEqual(self._lead_comments(root_id, "обсуждение v1"), 1,
                         "повтор того же замечания не пишет второй раз")
        self.assertTrue(again["spec"]["lead_waiting"]["duplicate"])
        with self.assertRaises(spec_mod.SpecError) as ctx:
            spec_mod.comment(self.cfg, ROOM, root_id, "   ")
        self.assertEqual(ctx.exception.code, "text_required")
        empty = self._root("Без ТЗ")
        with self.assertRaises(spec_mod.SpecError) as ctx:
            spec_mod.comment(self.cfg, ROOM, empty, "Замечание")
        self.assertEqual(ctx.exception.code, "no_spec")
        self.assertEqual(ctx.exception.http, 409)

    def test_06_approve_is_plan_approve_and_reopen(self):
        root_id = self._root("Одно одобрение")
        self.sim.comment(root_id, "team-director", tz_comment(TZ, PLAN_ITEMS))
        with self.assertRaises(spec_mod.SpecError) as ctx:
            spec_mod.approve(self.cfg, ROOM, root_id)
        # W34-C1 (K3, Д77 г): отказ теперь называет СПИСОК открытых пунктов
        # (`open_items` с якорями), а не безымянное «есть несогласованные».
        self.assertEqual(ctx.exception.code, "open_items",
                         "пока пункты плана не отвечены, одобрять нельзя")
        self.assertTrue(ctx.exception.detail.get("open_items"),
                        "в отказе обязан быть список пунктов")
        for item in PLAN_ITEMS:
            plan_mod.item_response(self.cfg, ROOM, root_id, item["id"], "agree")
        approved = spec_mod.approve(self.cfg, ROOM, root_id)
        self.assertEqual(approved["spec"]["state"], "approved")
        self.assertEqual(approved["plan"]["state"], "approved")
        duplicate = spec_mod.approve(self.cfg, ROOM, root_id)
        self.assertTrue(duplicate["duplicate"])

        reopened = spec_mod.reopen(self.cfg, ROOM, root_id, "Уточним меню")
        self.assertEqual(reopened["spec"]["state"], "discussing")
        self.assertNotEqual(reopened["plan"]["state"], "approved")

    def test_07_plan_approve_marks_spec_approved(self):
        root_id = self._root("Одобрение блоком плана")
        self.sim.comment(root_id, "team-director", tz_comment(TZ, PLAN_ITEMS))
        for item in PLAN_ITEMS:
            plan_mod.item_response(self.cfg, ROOM, root_id, item["id"], "agree")
        plan_mod.approve(self.cfg, ROOM, root_id)
        self.assertEqual(spec_mod.view(self.cfg, ROOM, root_id)["state"], "approved")
        plan_mod.reopen(self.cfg, ROOM, root_id, "Ещё раз")
        self.assertNotEqual(spec_mod.view(self.cfg, ROOM, root_id)["state"], "approved")

    # --- итоговая сверка ------------------------------------------------
    def test_08_final_check_partial_passed_failed(self):
        root_id = self._root("Сверка по пунктам")
        self.sim.comment(root_id, "team-director", tz_comment(TZ))
        self.sim.comment(root_id, "team-critic", check_comment([
            {"id": "i1", "verdict": "ok", "where": "menu.md, раздел «Напитки»"},
            {"id": "i2", "verdict": "ok", "where": "costs.md, таблица закупки"},
            {"id": "i3", "verdict": "partial", "where": "supplier.md, сроки не полные",
             "note": "Нет даты второй поставки"}]))
        spec = spec_mod.view(self.cfg, ROOM, root_id)
        check = spec["final_check"]
        self.assertEqual(check["state"], "partial")
        self.assertEqual((check["passed"], check["total"]), (2, 3))
        self.assertEqual([i["status"] for i in spec["items"]],
                         ["done", "done", "partial"])
        self.assertEqual(spec["items"][2]["where"], "supplier.md, сроки не полные")

        self.sim.comment(root_id, "team-critic", check_comment([
            {"id": "i1", "verdict": "ok"}, {"id": "i2", "verdict": "ok"},
            {"id": "i3", "verdict": "ok", "where": "supplier.md"}]))
        passed = spec_mod.view(self.cfg, ROOM, root_id)
        self.assertEqual(passed["final_check"]["state"], "passed")
        self.assertEqual((passed["final_check"]["passed"],
                          passed["final_check"]["total"]), (3, 3))

        self.sim.comment(root_id, "team-critic", check_comment([
            {"id": "i1", "verdict": "ok"}, {"id": "i2", "verdict": "no",
                                          "note": "сметы нет"},
            {"id": "i3", "verdict": "ok"}]))
        failed = spec_mod.view(self.cfg, ROOM, root_id)
        self.assertEqual(failed["final_check"]["state"], "failed")
        self.assertEqual(failed["items"][1]["status"], "missing")

    def test_09_check_unknown_ids_are_ignored(self):
        root_id = self._root("Чужие id в сверке")
        self.sim.comment(root_id, "team-director", tz_comment(TZ))
        self.sim.comment(root_id, "team-critic", check_comment([
            {"id": "i1", "verdict": "ok"}, {"id": "zz", "verdict": "ok"}]))
        check = spec_mod.view(self.cfg, ROOM, root_id)["final_check"]
        self.assertEqual([i["id"] for i in check["items"]], ["i1"])
        self.assertEqual(check["state"], "partial")

    # --- автоматика ------------------------------------------------------
    def _auto_task(self, title: str) -> str:
        root_id = self._root(title)
        self.sim.comment(root_id, "team-director", tz_comment(TZ))
        spec_mod.view(self.cfg, ROOM, root_id)
        return root_id

    def test_10_automation_grace_events_rate_and_idempotency(self):
        root_id = self._auto_task("Автоматика сверки")
        base = int(time.time())
        calls: list = []

        def fake_engine(cfg, room, rid, body, key):
            calls.append((rid, key, body))
            return "t_fc%02d" % len(calls)

        first = auto_mod.tick(self.cfg, ROOM, root_id, engine=fake_engine, now=base)
        self.assertFalse(first["scheduled"])
        self.assertEqual(first["reason"], "grace")
        self.assertEqual(calls, [], "на старых событиях сверка не стартует")

        # 1.18.0: комментарий без смены ТЗ сверку не запускает.
        self._comment_at(root_id, "team-ops", "Меню готово, смета в работе", base + 1)
        skipped = auto_mod.tick(self.cfg, ROOM, root_id, engine=fake_engine, now=base + 10)
        self.assertFalse(skipped["scheduled"])
        self.assertEqual(skipped["reason"], "duplicate")
        self.assertEqual(calls, [], "то же ТЗ — сверку не ставим")

        # новая версия ТЗ — новый ключ (rid, версия ТЗ, hash(пунктов))
        self.sim.comment(root_id, "team-director", tz_comment(
            dict(TZ, reason="Добавили сроки", items=TZ["items"] +
                 [{"id": "i4", "text": "План поставки"}])))
        spec_mod.view(self.cfg, ROOM, root_id)
        second = auto_mod.tick(self.cfg, ROOM, root_id, engine=fake_engine, now=base + 20)
        self.assertTrue(second["scheduled"], second)
        self.assertEqual(len(calls), 1)
        self.assertIn("i1", calls[0][2])
        self.assertIn("final_check", calls[0][2])
        self.assertEqual(spec_mod.view(self.cfg, ROOM, root_id)["final_check"]["state"],
                         "queued")

        third = auto_mod.tick(self.cfg, ROOM, root_id, engine=fake_engine, now=base + 30)
        self.assertFalse(third["scheduled"])
        self.assertEqual(third["reason"], "duplicate")
        self.assertEqual(len(calls), 1, "та же версия ТЗ второй карточки не делает")

        # ещё одна версия ТЗ — новый ключ, но частота держит 30 минут
        self.sim.comment(root_id, "team-director", tz_comment(
            dict(TZ, reason="Ещё сроки", items=TZ["items"] +
                 [{"id": "i4", "text": "План поставки"}, {"id": "i5", "text": "Упаковка"}])))
        spec_mod.view(self.cfg, ROOM, root_id)
        limited = auto_mod.tick(self.cfg, ROOM, root_id, engine=fake_engine, now=base + 40)
        self.assertEqual(limited["reason"], "rate_limited", limited)
        later = auto_mod.tick(self.cfg, ROOM, root_id, engine=fake_engine, now=base + 1900)
        self.assertTrue(later["scheduled"], later)
        self.assertEqual(len(calls), 2)

        # своя карточка сверки — не событие
        self._comment_at(root_id, "team-critic",
                         auto_mod.MARK + "\nПроверил, всё на месте", base + 1901)
        own = auto_mod.tick(self.cfg, ROOM, root_id, engine=fake_engine, now=base + 1902)
        self.assertEqual(own["reason"], "duplicate", own)

    def test_11_automation_skips_without_items_critic_or_disabled(self):
        empty = self._root("Без пунктов ТЗ")
        self.sim.comment(empty, "team-director", tz_comment(
            {"title": "Химчистка", "goal": "Узнать цену", "simple": True}))
        spec_mod.view(self.cfg, ROOM, empty)
        result = auto_mod.tick(self.cfg, ROOM, empty, engine=lambda *a: "t_x",
                               now=int(time.time()))
        self.assertEqual(result["reason"], "no_items")

        root_id = self._auto_task("Без критика")
        base = int(time.time())
        auto_mod.tick(self.cfg, ROOM, root_id, engine=lambda *a: "t_x", now=base)
        self._comment_at(root_id, "team-ops", "Готово", base + 1)
        no_critic = dict(ROOM, critic=None)
        result = auto_mod.tick(self.cfg, no_critic, root_id,
                               engine=auto_mod._default_engine, now=base + 10, force=True)
        self.assertEqual(result["reason"], "engine_error", result)
        self.assertIn("критик", result["error"])

        root2 = self._auto_task("Выключено")
        disabled = dict(ROOM, final_check_auto=False)
        result = auto_mod.tick(self.cfg, disabled, root2, engine=lambda *a: "t_x",
                               now=base)
        self.assertEqual(result["reason"], "disabled")

    def test_12_check_result_creates_nothing(self):
        root_id = self._auto_task("Сверка ничего не создаёт")
        before = len(self.sb.rows("SELECT id FROM task_comments WHERE task_id=?", (root_id,)))
        calls: list = []
        auto_mod.tick(self.cfg, ROOM, root_id, engine=lambda *a: calls.append(a) or "t_fc",
                      now=int(time.time()))
        self.sim.comment(root_id, "team-critic", check_comment(
            [{"id": "i1", "verdict": "ok"}, {"id": "i2", "verdict": "ok"},
             {"id": "i3", "verdict": "ok"}]))
        after = len(self.sb.rows("SELECT id FROM task_comments WHERE task_id=?", (root_id,)))
        self.assertEqual(after, before + 1, "сверка пишет только свой блок, без решений")
        spec = spec_mod.view(self.cfg, ROOM, root_id)
        for forbidden in ("decisions", "questions", "next_steps"):
            self.assertNotIn(forbidden, spec)

    # --- действия, маршруты, контракт -----------------------------------
    def test_13_actions_routes_and_contract(self):
        from server.app_common import ACTION_ALLOWED
        for action in ("spec_comment", "spec_approve", "spec_reopen"):
            self.assertIn(action, ACTION_ALLOWED)
        pairs = [(method, pattern.pattern) for method, pattern, _handler in app_mod.ROUTES]
        self.assertEqual(len(pairs), len(set(pairs)), "дубли маршрутов")
        self.assertIn(("GET", r"/api/requests/(?P<rid>t_[A-Za-z0-9_]+)/spec"), pairs)
        self.assertTrue(hasattr(app_mod.App, "h_task_spec_get"))
        self.assertTrue(hasattr(app_mod.App, "_spec_action"))
        self.assertTrue(hasattr(app_mod.App, "_spec_view"))

        text = contract_mod.SECTION_TEXT
        for needle in ("ТЗ", "план", "одобр", "final_check", "ничего молча",
                       "Невозможно".lower(), "версией"):
            self.assertIn(needle.lower(), text.lower(), needle)
        self.assertLessEqual(len(text), 4000)
        self.assertNotIn("запрос", text.lower())
        self.assertLessEqual(len(contract_mod.SECTION_SHORT), 700)


# ---------------------------------------------------------------- живой HTTP
PORT = 8900


def _port_free(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.6)
        return sock.connect_ex(("127.0.0.1", port)) != 0


class LiveTaskSpecHttpTest(unittest.TestCase):
    """Живой сервер песочницы (порт 8900): ручка ТЗ, поле `spec`, действия."""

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

    @classmethod
    def tearDownClass(cls):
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
                                tenant="room:%s" % self.room_id,
                                body="Собрать меню кофейни")
        registry_mod.add_request(self.cfg, self.room_id, {
            "root_id": root_id, "slug": "r-live-spec-%s" % root_id[2:], "title": title,
            "text": "Собрать меню кофейни", "created_at": 1,
            "critic": False, "mode": "auto", "extra_cards": [],
        })
        return root_id

    def test_01_spec_route_and_detail_field(self):
        root_id = self._root("Живая проба ТЗ")
        self.sim.comment(root_id, "team-director", tz_comment(TZ, PLAN_ITEMS))

        status, payload = self.http("GET", "/api/requests/%s/spec" % root_id)
        self.assertEqual(status, 200, payload)
        self.assertEqual(payload["spec"]["version"], 1)
        self.assertEqual(payload["spec"]["state"], "draft")
        self.assertEqual(len(payload["spec"]["items"]), 3)

        status, detail = self.http("GET", "/api/requests/%s" % root_id)
        self.assertEqual(status, 200, detail)
        self.assertEqual(detail["spec"]["state"], "draft")
        self.assertEqual(detail["spec"]["version"], 1)
        self.assertEqual(detail["spec"]["passed"], 0)
        self.assertEqual(detail["spec"]["total"], 3)
        # W34-C1 (K3): рядом появились открытые пункты и флаг согласования — они
        # не отменяют прежних полей, а добавляются к ним.
        self.assertIn("open_items", detail["spec"])
        self.assertIn("can_approve", detail["spec"])

    def test_02_actions_over_http(self):
        root_id = self._root("Действия ТЗ")
        tz = {"title": "Химчистка", "goal": "Узнать цену чистки пальто", "simple": True}
        self.sim.comment(root_id, "team-director", tz_comment(tz))

        status, payload = self.http("POST", "/api/requests/%s/actions" % root_id,
                                    {"action": "spec_comment", "text": "Уточните срок"})
        self.assertEqual(status, 200, payload)
        self.assertEqual(payload["spec"]["state"], "discussing")

        status, payload = self.http("POST", "/api/requests/%s/actions" % root_id,
                                    {"action": "spec_comment", "text": ""})
        self.assertEqual(status, 400, payload)
        self.assertEqual(payload["error"]["code"], "text_required")

        status, payload = self.http("POST", "/api/requests/%s/actions" % root_id,
                                    {"action": "spec_approve"})
        self.assertEqual(status, 200, payload)
        self.assertEqual(payload["spec"]["state"], "approved")

        status, payload = self.http("POST", "/api/requests/%s/actions" % root_id,
                                    {"action": "spec_reopen", "text": "Ещё правка"})
        self.assertEqual(status, 200, payload)
        self.assertNotEqual(payload["spec"]["state"], "approved")


if __name__ == "__main__":
    unittest.main()
