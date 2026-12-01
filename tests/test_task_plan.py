# -*- coding: utf-8 -*-
"""«План задачи» (волна 32, пакет B1; дефекты 36, 42, 45).

Проверяем на ПЕСОЧНИЦЕ (своя доска, поддельный дом Hermes; реальные файлы Hermes
только читаются):

* источник пунктов — блок `plan_items` в metadata руководителя (JSON в тексте
  комментария), повторное чтение идемпотентно и НЕ теряет ответы человека;
* ответ по пункту: согласен / не согласен / нужен материал / обсудить — тред
  привязан к ПУНКТУ, у руководителя ОДНО сообщение на нажатие, отметка «ждёт
  руководителя»;
* «не согласен» → `disputed`, после ответа руководителя по пункту — «обсуждается»;
* утвердить нельзя, пока есть спорные, кроме явного `allow_disputed`; `plan_reopen`
  возвращает план в работу; после согласования пункты не меняются;
* ветка («Да / Нет / Свой вариант») идёт через «Предложение руководителя»;
* раздел «этапы» в уставе комнаты; действия в ACTION_ALLOWED; маршрут подключён;
* живой HTTP песочницы (порт 8865): `GET …/plan`, поле `plan` в деталях задачи,
  действия через `POST …/actions`.

    python -m unittest tests.test_task_plan -v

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
import server.contract as contract_mod           # noqa: E402
import server.registry as registry_mod           # noqa: E402
import server.task_plan as plan_mod              # noqa: E402
from tests.helpers import Sandbox, SimAgents     # noqa: E402

ROOM = {"id": "cafe", "title": "Кофейня у парка", "board": "team",
        "tenant": "room:cafe", "orchestrator": "team-director",
        "critic": "team-critic", "critic_pass": True,
        "members": [{"profile": "team-director", "role": "orchestrator"},
                    {"profile": "team-ops", "role": "worker"},
                    {"profile": "team-critic", "role": "critic"}]}

ITEMS = [
    {"id": "pi_1", "text": "Свести меню к четырём напиткам", "kind": "step"},
    {"id": "pi_2", "text": "Посчитать закупку зерна на месяц", "kind": "decision"},
    {"id": "pi_3", "text": "Проверить сроки у поставщика", "kind": "risk"},
]

PLAN_COMMENT = ("[Руководитель · оценка задачи]\n"
                "Предварительная карта: что сделано, что нет, шаги и вопросы.\n"
                "```json\n%s\n```" % json.dumps(
                    {"task_kind": "single", "summary": "Карта по кофейне.",
                     "plan_items": ITEMS}, ensure_ascii=False))

BRANCH_COMMENT = (("[Руководитель · оценка задачи]\nЗадача объёмная: две ветки.\n"
                   "```json\n%s\n```") % json.dumps(
                       {"task_kind": "big", "summary": "Две ветки.",
                        "branches": [{"id": "b1", "title": "Витрина", "goal": "Переделать витрину"},
                                     {"id": "b2", "title": "Вывеска", "goal": "Новая вывеска"}]},
                       ensure_ascii=False))


class TaskPlanTest(unittest.TestCase):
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
    def _root(self, title: str = "Собрать карту по кофейне") -> str:
        root_id = self.sim.card(title, "team-director", status="todo", tenant="room:cafe",
                                body="Собрать карту по кофейне")
        registry_mod.add_request(self.cfg, "cafe", {
            "root_id": root_id, "slug": "r-plan-%s" % root_id[2:], "title": title,
            "text": "Собрать карту по кофейне", "created_at": 1,
            "critic": False, "mode": "auto", "extra_cards": [],
        })
        return root_id

    def _plan_comment(self, root_id: str, items: list | None = None) -> None:
        body = PLAN_COMMENT
        if items is not None:
            body = ("[Руководитель · оценка задачи]\nКарта обновлена.\n```json\n%s\n```"
                    % json.dumps({"task_kind": "single", "plan_items": items},
                                 ensure_ascii=False))
        self.sim.comment(root_id, "team-director", body)

    def _lead_comments(self, root_id: str, needle: str = "") -> int:
        rows = self.sb.rows("SELECT body FROM task_comments WHERE task_id=? AND author='mikhail'",
                            (root_id,))
        bodies = [str(row["body"] or "") for row in rows]
        return len([b for b in bodies if needle in b]) if needle else len(bodies)

    def _reply_later(self, root_id: str, text: str, at: int) -> None:
        """Ответ руководителя по пункту — комментарий ПОЗЖЕ ответа человека."""
        con = self.sim.connect()
        try:
            con.execute("INSERT INTO task_comments (task_id, author, body, created_at) "
                        "VALUES (?,?,?,?)", (root_id, "team-director", text, at))
            con.commit()
        finally:
            con.close()

    # --- источник --------------------------------------------------------
    def test_01_source_items_and_none_state(self):
        empty = self._root("Задача без карты")
        plan = plan_mod.view(self.cfg, ROOM, empty)
        self.assertEqual(plan["state"], "none")
        self.assertEqual(plan["total"], 0)
        self.assertEqual(plan["items"], [])

        root_id = self._root()
        self._plan_comment(root_id)
        plan = plan_mod.view(self.cfg, ROOM, root_id)
        self.assertEqual(plan["state"], "draft")
        self.assertEqual(plan["total"], 3)
        self.assertEqual([i["id"] for i in plan["items"]], ["pi_1", "pi_2", "pi_3"])
        self.assertEqual([i["kind"] for i in plan["items"]], ["step", "decision", "risk"])
        self.assertTrue(all(i["status"] == "proposed" for i in plan["items"]))
        self.assertTrue(plan_mod.plan_path(self.cfg, "cafe", root_id).is_file())

    def test_02_sync_is_idempotent_and_keeps_human_thread(self):
        root_id = self._root("Повторное чтение")
        self._plan_comment(root_id)
        first = plan_mod.view(self.cfg, ROOM, root_id)
        plan_mod.item_response(self.cfg, ROOM, root_id, "pi_1", "agree")
        again = plan_mod.view(self.cfg, ROOM, root_id)
        self.assertEqual(again["version"], first["version"])
        self.assertEqual(again["agreed"], 1)
        item = again["items"][0]
        self.assertEqual(item["status"], "agreed")
        self.assertEqual(len(item["thread"]), 1)
        self.assertEqual(item["thread"][0]["kind"], "agree")
        self.assertEqual(item["thread"][0]["by"], "human")
        # руководитель переписал пункты — ответ человека цел
        updated = [dict(ITEMS[0], text="Свести меню к трём напиткам"), ITEMS[1], ITEMS[2]]
        self._plan_comment(root_id, updated)
        third = plan_mod.view(self.cfg, ROOM, root_id)
        self.assertEqual(third["total"], 3)
        self.assertEqual(third["agreed"], 1)
        self.assertTrue(third["items"][0]["text"].endswith("трём напиткам"))
        self.assertEqual(len(third["items"][0]["thread"]), 1)

    # --- ответы по пункту ------------------------------------------------
    def test_03_item_responses_change_status_and_thread(self):
        root_id = self._root("Ответы по пунктам")
        self._plan_comment(root_id)

        disagree = plan_mod.item_response(self.cfg, ROOM, root_id, "pi_1",
                                          "disagree", "Оставим шесть напитков")
        self.assertEqual(disagree["plan"]["items"][0]["status"], "disputed")
        self.assertTrue(disagree["plan"]["items"][0]["discussing"])
        self.assertIn("обсуждается", disagree["message"].lower())

        material = plan_mod.item_response(self.cfg, ROOM, root_id, "pi_2", "material",
                                          "Вот счёт за сентябрь",
                                          attachments=["C:/TeamRoom/Team/w32-b1/invoice.csv"])
        self.assertTrue(material["plan"]["items"][1]["needs_material"])
        self.assertEqual(material["plan"]["items"][1]["status"], "proposed")
        self.assertEqual(material["plan"]["items"][1]["thread"][0]["attachments"],
                         ["C:/TeamRoom/Team/w32-b1/invoice.csv"])

        discuss = plan_mod.item_response(self.cfg, ROOM, root_id, "pi_3", "discuss",
                                         "Сроки меня волнуют")
        self.assertTrue(discuss["plan"]["items"][2]["discussing"])

        plan = plan_mod.view(self.cfg, ROOM, root_id)
        self.assertEqual(plan["state"], "discussing")
        self.assertEqual(plan["disputed"], 1)
        self.assertEqual(plan["agreed"], 0)

    def test_04_disagree_without_variant_is_refused(self):
        root_id = self._root("Отказ без варианта")
        self._plan_comment(root_id)
        with self.assertRaises(plan_mod.PlansError) as ctx:
            plan_mod.item_response(self.cfg, ROOM, root_id, "pi_1", "disagree", "")
        self.assertEqual(ctx.exception.code, "text_required")
        with self.assertRaises(plan_mod.PlansError) as ctx:
            plan_mod.item_response(self.cfg, ROOM, root_id, "pi_1", "praise", "ок")
        self.assertEqual(ctx.exception.code, "bad_response")
        with self.assertRaises(plan_mod.PlansError) as ctx:
            plan_mod.item_response(self.cfg, ROOM, root_id, "pi_99", "agree")
        self.assertEqual(ctx.exception.code, "item_not_found")
        self.assertEqual(ctx.exception.http, 404)

    def test_05_one_message_to_lead_and_waiting_flag(self):
        root_id = self._root("Одно сообщение")
        self._plan_comment(root_id)
        plan_mod.item_response(self.cfg, ROOM, root_id, "pi_1", "agree")
        self.assertEqual(self._lead_comments(root_id, "согласен с пунктом"), 1)
        again = plan_mod.item_response(self.cfg, ROOM, root_id, "pi_1", "agree")
        self.assertEqual(self._lead_comments(root_id, "согласен с пунктом"), 1,
                         "повтор того же нажатия не пишет руководителю второй раз")
        self.assertTrue(again["plan"]["lead_waiting"]["duplicate"])
        self.assertEqual(again["plan"]["lead_waiting"]["item_id"], "pi_1")

    def test_06_leader_reply_marks_item_discussing(self):
        root_id = self._root("Ответ руководителя по пункту")
        self._plan_comment(root_id)
        result = plan_mod.item_response(self.cfg, ROOM, root_id, "pi_1",
                                        "disagree", "Четыре напитка — слишком мало")
        entry_at = result["plan"]["items"][0]["thread"][-1]["at"]
        self._reply_later(root_id,
                          "По пункту «Свести меню к четырём напиткам»: согласен, оставим шесть.",
                          entry_at + 5)
        plan = plan_mod.view(self.cfg, ROOM, root_id)
        item = plan["items"][0]
        self.assertEqual(item["status"], "disputed")
        self.assertTrue(item["discussing"])
        self.assertEqual(item["thread"][-1]["kind"], "reply")
        self.assertEqual(item["thread"][-1]["by"], "team-director")

    # --- согласование ----------------------------------------------------
    def test_07_approve_refused_while_items_open(self):
        root_id = self._root("Согласование со спорными")
        self._plan_comment(root_id)
        with self.assertRaises(plan_mod.PlansError) as ctx:
            plan_mod.approve(self.cfg, ROOM, root_id)
        self.assertEqual(ctx.exception.code, "disputed_items")
        self.assertEqual(ctx.exception.detail["count"], 3)

        plan_mod.item_response(self.cfg, ROOM, root_id, "pi_1", "agree")
        plan_mod.item_response(self.cfg, ROOM, root_id, "pi_2", "agree")
        plan_mod.item_response(self.cfg, ROOM, root_id, "pi_3", "disagree", "Сроки другие")
        with self.assertRaises(plan_mod.PlansError) as ctx:
            plan_mod.approve(self.cfg, ROOM, root_id)
        self.assertEqual(ctx.exception.detail["count"], 1)

        approved = plan_mod.approve(self.cfg, ROOM, root_id, allow_disputed=True)
        self.assertEqual(approved["plan"]["state"], "approved")
        self.assertEqual(approved["plan"]["agreed"], 2)
        self.assertEqual(self._lead_comments(root_id, "план согласован"), 1)

        # после согласования пункты не меняются без «открыть заново»
        with self.assertRaises(plan_mod.PlansError) as ctx:
            plan_mod.item_response(self.cfg, ROOM, root_id, "pi_1", "disagree", "Передумал")
        self.assertEqual(ctx.exception.http, 409)
        self.assertEqual(ctx.exception.code, "plan_approved")

        reopened = plan_mod.reopen(self.cfg, ROOM, root_id, "Уточним пункт про сроки")
        self.assertEqual(reopened["plan"]["state"], "discussing")
        self.assertFalse(reopened["plan"]["approved_at"])
        self.assertGreater(reopened["plan"]["version"], approved["plan"]["version"])
        plan_mod.item_response(self.cfg, ROOM, root_id, "pi_3", "agree")
        final = plan_mod.approve(self.cfg, ROOM, root_id)
        self.assertEqual(final["plan"]["agreed"], 3)

    def test_08_approve_duplicate_is_honest(self):
        root_id = self._root("Повторное согласование")
        self._plan_comment(root_id)
        for item in ITEMS:
            plan_mod.item_response(self.cfg, ROOM, root_id, item["id"], "agree")
        first = plan_mod.approve(self.cfg, ROOM, root_id)
        self.assertFalse(first["duplicate"])
        second = plan_mod.approve(self.cfg, ROOM, root_id)
        self.assertTrue(second["duplicate"])

    def test_09_no_plan_actions_are_russian(self):
        root_id = self._root("Без плана")
        with self.assertRaises(plan_mod.PlansError) as ctx:
            plan_mod.approve(self.cfg, ROOM, root_id)
        self.assertEqual(ctx.exception.code, "no_plan")
        with self.assertRaises(plan_mod.PlansError) as ctx:
            plan_mod.item_response(self.cfg, ROOM, root_id, "pi_1", "agree")
        self.assertEqual(ctx.exception.code, "no_plan")
        with self.assertRaises(plan_mod.PlansError) as ctx:
            plan_mod.branch_decide(self.cfg, ROOM, root_id, "", "yes")
        self.assertEqual(ctx.exception.code, "branch_required")

    # --- ветки -----------------------------------------------------------
    def test_10_branch_decision_goes_through_proposal(self):
        root_id = self._root("Ветки предложением")
        self.sim.comment(root_id, "team-director", BRANCH_COMMENT)
        plan = plan_mod.view(self.cfg, ROOM, root_id)
        self.assertEqual([b["status"] for b in plan["branches"]], ["proposed", "proposed"])
        self.assertEqual(plan["state"], "draft")

        result = plan_mod.branch_decide(self.cfg, ROOM, root_id, "b1", "yes")
        self.assertEqual(result["plan"]["branches"][0]["status"], "accepted")
        self.assertEqual(self._lead_comments(root_id, "решение по ветке"), 1)
        with self.assertRaises(plan_mod.PlansError) as ctx:
            plan_mod.branch_decide(self.cfg, ROOM, root_id, "b2", "custom", "")
        self.assertEqual(ctx.exception.code, "text_required")
        with self.assertRaises(plan_mod.PlansError) as ctx:
            plan_mod.branch_decide(self.cfg, ROOM, root_id, "zz", "yes")
        self.assertEqual(ctx.exception.http, 404)

    def test_11_handover_requires_approved_plan(self):
        root_id = self._root("Передача дальше")
        self._plan_comment(root_id)
        with self.assertRaises(plan_mod.PlansError) as ctx:
            plan_mod.mark_handed_over(self.cfg, ROOM, root_id, room_to="freight")
        self.assertEqual(ctx.exception.code, "plan_not_approved")
        for item in ITEMS:
            plan_mod.item_response(self.cfg, ROOM, root_id, item["id"], "agree")
        plan_mod.approve(self.cfg, ROOM, root_id)
        store = plan_mod.mark_handed_over(self.cfg, ROOM, root_id, room_to="freight",
                                         doc="C:/TeamRoom/Team/w32-b1/package.md")
        self.assertTrue(store["handed_over"]["room_id"] == "freight")
        self.assertEqual(plan_mod.view(self.cfg, ROOM, root_id)["state"], "handed_over")

    # --- устав, действия, маршруты ---------------------------------------
    def test_12_contract_has_stages_section(self):
        """Раздел «этапы» — в уставе комнаты (файл и короткая часть карточки).

        Короткая часть идёт приоритетом 2: когда карточка упирается в бюджет, она
        ужимается первой (так же, как правило вопросов) — раздел тогда остаётся в
        полном уставе. Проверяем текст правила и полный устав, а не конкретную сборку.
        """
        short = contract_mod.stages_rule(short=True)
        full = contract_mod.full_contract_text(dict(ROOM), "request", self.cfg)
        self.assertIn("План задачи (этапы работы)", short)
        self.assertIn("предварительная карта", short.lower())
        self.assertIn("исполнителей", short.lower())
        self.assertIn("plan_items", short)
        self.assertLessEqual(len(short), 900)
        self.assertIn("plan_items", contract_mod.stages_rule())
        self.assertIn("предварительная карта", full.lower())
        self.assertNotIn("запрос", short.lower())

    def test_13_actions_and_routes_registered(self):
        from server.app_common import ACTION_ALLOWED
        for action in ("plan_item", "plan_approve", "plan_reopen", "branch_decide"):
            self.assertIn(action, ACTION_ALLOWED)
        pairs = [(method, pattern.pattern) for method, pattern, _handler in app_mod.ROUTES]
        self.assertEqual(len(pairs), len(set(pairs)), "дубли маршрутов")
        self.assertIn(("GET", r"/api/requests/(?P<rid>t_[A-Za-z0-9_]+)/plan"), pairs)
        self.assertTrue(hasattr(app_mod.App, "_plan_action"))
        self.assertTrue(hasattr(app_mod.App, "h_task_plan_get"))
        self.assertTrue(hasattr(app_mod.App, "_plan_view"))


# ---------------------------------------------------------------- живой HTTP
PORT = 8865


def _port_free(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.6)
        return sock.connect_ex(("127.0.0.1", port)) != 0


class LiveTaskPlanHttpTest(unittest.TestCase):
    """Живой сервер песочницы (порт 8865): ручка плана, поле `plan`, действия."""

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
                                body="Собрать карту по кофейне")
        registry_mod.add_request(self.cfg, self.room_id, {
            "root_id": root_id, "slug": "r-live-%s" % root_id[2:], "title": title,
            "text": "Собрать карту по кофейне", "created_at": 1,
            "critic": False, "mode": "auto", "extra_cards": [],
        })
        return root_id

    def test_01_plan_route_and_detail_field(self):
        root_id = self._root("Живая проба плана")
        self.sim.comment(root_id, "team-director", PLAN_COMMENT)

        status, payload = self.http("GET", "/api/requests/%s/plan" % root_id)
        self.assertEqual(status, 200, payload)
        self.assertEqual(payload["plan"]["total"], 3)
        self.assertEqual(payload["plan"]["state"], "draft")

        status, detail = self.http("GET", "/api/requests/%s" % root_id)
        self.assertEqual(status, 200, detail)
        self.assertIn("plan", detail, "в деталях нет ключа plan")
        self.assertEqual(detail["plan"]["total"], 3)

    def test_02_item_action_over_http(self):
        root_id = self._root("Действие по пункту")
        self.sim.comment(root_id, "team-director", PLAN_COMMENT)

        status, payload = self.http("POST", "/api/requests/%s/actions" % root_id,
                                    {"action": "plan_item", "item_id": "pi_1",
                                     "response": "disagree", "text": "Оставим шесть напитков"})
        self.assertEqual(status, 200, payload)
        self.assertEqual(payload["plan"]["items"][0]["status"], "disputed")

        status, payload = self.http("POST", "/api/requests/%s/actions" % root_id,
                                    {"action": "plan_item", "item_id": "pi_9", "response": "agree"})
        self.assertEqual(status, 404, payload)
        self.assertEqual(payload["error"]["code"], "item_not_found")

        status, payload = self.http("POST", "/api/requests/%s/actions" % root_id,
                                    {"action": "plan_item"})
        self.assertEqual(status, 400, payload)

        status, payload = self.http("POST", "/api/requests/%s/actions" % root_id,
                                    {"action": "plan_approve"})
        self.assertEqual(status, 409, payload)
        self.assertEqual(payload["error"]["code"], "disputed_items")

        for item in ("pi_2", "pi_3"):
            status, payload = self.http("POST", "/api/requests/%s/actions" % root_id,
                                        {"action": "plan_item", "item_id": item,
                                         "response": "agree"})
            self.assertEqual(status, 200, payload)

        status, payload = self.http("POST", "/api/requests/%s/actions" % root_id,
                                    {"action": "plan_approve", "allow_disputed": True})
        self.assertEqual(status, 200, payload)
        self.assertEqual(payload["plan"]["state"], "approved")

        status, payload = self.http("POST", "/api/requests/%s/actions" % root_id,
                                    {"action": "plan_reopen", "text": "Уточним ещё"})
        self.assertEqual(status, 200, payload)
        self.assertNotEqual(payload["plan"]["state"], "approved")


if __name__ == "__main__":
    unittest.main()
