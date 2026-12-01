# -*- coding: utf-8 -*-
"""Мок плана задачи (W32-C1): формы ответов совпадают с контрактом волны 32.

Проверяем не «мок отвечает 200», а то, что клиентский блок «План» видит правду:
план приходит в детали задачи и по `GET …/plan`; ответ по пункту меняет статус
и добавляет событие обсуждения; согласовать план со спорными пунктами можно
только с явным `allow_disputed`; решение по ветке сохраняется; пакет отдаётся
той же формой, что у B2 (`{package, approved, rid}` и `files {approved, journal}`),
а передача возвращает задачу целевой комнаты.
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import mock_server          # noqa: E402
import mock_w32plan         # noqa: E402

#: Задача песочницы с планом-черновиком и спорным пунктом.
RID_DRAFT = "t_9f3c2a10"
#: Задача песочницы с согласованным планом и собранным пакетом.
RID_APPROVED = "t_5c8e4a02"


class PlanMockTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = mock_server.create_server(port=0, phase_scale=0.01)
        cls.app = cls.server.app

    @classmethod
    def tearDownClass(cls):
        cls.server.server_close()

    def setUp(self):
        # Состояние плана живёт в памяти мока: каждый тест начинает с умолчаний,
        # иначе согласование в одном тесте меняет состояние в другом.
        mock_w32plan._STATE.clear()
        mock_w32plan._PACKAGES.clear()

    def get(self, path):
        status, payload = self.app.get(path, {})
        self.assertEqual(status, 200, payload)
        return payload

    def post(self, path, body):
        return self.app.post(path, {}, body)

    # --- чтение -----------------------------------------------------------

    def test_plan_comes_with_task_and_by_its_own_route(self):
        detail = self.get("/api/requests/%s" % RID_DRAFT)
        plan = detail.get("plan")
        self.assertIsInstance(plan, dict, "поле plan — часть детали задачи")
        self.assertEqual(plan["state"], "draft")
        self.assertEqual(plan["total"], len(plan["items"]))
        self.assertTrue([it for it in plan["items"] if it["status"] == "disputed"],
                        "в демо есть спорный пункт — иначе проверять нечего")

        wrapped = self.get("/api/requests/%s/plan" % RID_DRAFT)
        self.assertEqual(wrapped["root_id"], RID_DRAFT)
        self.assertEqual(wrapped["plan"]["state"], "draft")

    def test_task_without_plan_says_none(self):
        detail = self.get("/api/requests/t_c4d2e118")
        self.assertEqual(detail["plan"]["state"], "none")
        self.assertEqual(detail["plan"]["items"], [])

    # --- ответы по пункту -------------------------------------------------

    def test_item_answer_changes_status_and_keeps_the_thread(self):
        status, res = self.post("/api/requests/%s/actions" % RID_DRAFT,
                                {"action": "plan_item", "item_id": "p2", "response": "agree"})
        self.assertEqual(status, 200, res)
        self.assertEqual(res["item_status"], "agreed")
        item = next(i for i in res["plan"]["items"] if i["id"] == "p2")
        self.assertEqual(item["thread"][-1]["kind"], "agree")
        self.assertEqual(item["thread"][-1]["by"], "вы")

        status, res = self.post("/api/requests/%s/actions" % RID_DRAFT,
                                {"action": "plan_item", "item_id": "p3", "response": "discuss",
                                 "text": "Прайс общий — у химчистки те же позиции"})
        self.assertEqual(status, 200, res)
        item = next(i for i in res["plan"]["items"] if i["id"] == "p3")
        self.assertEqual(item["thread"][-1]["text"], "Прайс общий — у химчистки те же позиции")

        status, res = self.post("/api/requests/%s/actions" % RID_DRAFT,
                                {"action": "plan_item", "item_id": "p5", "response": "material",
                                 "attachments": ["C:/Проекты/Кофейня/сроки.xlsx"]})
        self.assertEqual(status, 200)
        item = next(i for i in res["plan"]["items"] if i["id"] == "p5")
        self.assertTrue(item["needs_material"])
        self.assertEqual(item["thread"][-1]["attachments"], ["C:/Проекты/Кофейня/сроки.xlsx"])

    def test_unknown_item_or_response_is_a_human_refusal(self):
        from mock_core import ApiError
        with self.assertRaises(ApiError) as ctx:
            self.post("/api/requests/%s/actions" % RID_DRAFT,
                      {"action": "plan_item", "item_id": "nope", "response": "agree"})
        self.assertIn("пункта", str(ctx.exception))

    # --- согласование -----------------------------------------------------

    def test_approve_with_disputed_needs_explicit_permission(self):
        from mock_core import ApiError
        with self.assertRaises(ApiError) as ctx:
            self.post("/api/requests/%s/actions" % RID_DRAFT, {"action": "plan_approve"})
        self.assertEqual(ctx.exception.status, 409)
        self.assertIn("спорные", str(ctx.exception))

        status, res = self.post("/api/requests/%s/actions" % RID_DRAFT,
                                {"action": "plan_approve", "allow_disputed": True})
        self.assertEqual(status, 200, res)
        self.assertEqual(res["state"], "approved")
        self.assertTrue(res["plan"]["confirmed"])

        status, res = self.post("/api/requests/%s/actions" % RID_DRAFT, {"action": "plan_reopen"})
        self.assertEqual(status, 200)
        self.assertEqual(res["state"], "discussing")

    def test_branch_decision(self):
        status, res = self.post("/api/requests/%s/actions" % RID_APPROVED,
                                {"action": "branch_decide", "branch_id": "b1",
                                 "decision": "custom", "text": "Смены отдать химчистке"})
        self.assertEqual(status, 200, res)
        branch = res["plan"]["branches"][0]
        self.assertEqual(branch["status"], "custom")
        self.assertEqual(branch["custom_text"], "Смены отдать химчистке")

    # --- пакет и передача (B2) -------------------------------------------

    def test_package_view_has_b2_shape(self):
        data = self.get("/api/requests/%s/package" % RID_APPROVED)
        self.assertIn("package", data)
        self.assertTrue(data["approved"])
        files = data["package"]["files"]
        self.assertTrue(files["approved"], "утверждённый пакет — путь к файлу")
        self.assertTrue(files["journal"], "журнал обсуждения — отдельный файл")

    def test_package_is_empty_before_approval(self):
        data = self.get("/api/requests/%s/package" % RID_DRAFT)
        self.assertEqual(data["package"]["state"], "none")
        self.assertEqual(data["package"]["files"]["approved"], "")

    def test_build_and_handover_return_target_task(self):
        status, res = self.post("/api/requests/%s/actions" % RID_APPROVED,
                                {"action": "package_build"})
        self.assertEqual(status, 200, res)
        self.assertTrue(res["package"]["files"]["journal"])

        status, res = self.post("/api/requests/%s/actions" % RID_APPROVED,
                                {"action": "package_handover", "room_id": "laundry"})
        self.assertEqual(status, 200, res)
        self.assertEqual(res["room_id"], "laundry")
        self.assertTrue(str(res["task_id"]).startswith("t_"), "ссылка на задачу целевой комнаты")
        self.assertEqual(res["state"], "handed_over")


if __name__ == "__main__":
    unittest.main()
