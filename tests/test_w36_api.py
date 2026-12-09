# -*- coding: utf-8 -*-
"""W36-P2: HTTP K1/K3/K4 на живом сервере песочницы.

Проверяется:

* ``POST /api/requests/<rid>/messages`` с ``anchor``: метка «[к пункту: …]» первой
  строкой текста руководителю и в ленте; кривая метка → 400 по-русски, без записи;
* старые действия ``spec_comment`` и ``svod_feedback`` остаются рабочими;
* ``GET /api/team/capabilities``: участники, enabled/disabled и причина;
* в детали задачи у сообщения человека есть ``reaction`` (K1), ``last_reaction_at``.

    python -m unittest tests.test_w36_api -v

# SHIM-OK: CLI Hermes подменён CliShim; агенты не запускаются.
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import server.app as app_mod                 # noqa: E402
import server.engine_cli as engine_cli       # noqa: E402
import server.engine_write as ew             # noqa: E402
import server.registry as registry           # noqa: E402
import server.thread as thread_mod           # noqa: E402
from server.http_util import ApiError        # noqa: E402
from tests.helpers import Sandbox, SimAgents  # noqa: E402
from tests.test_thread import CliShim         # noqa: E402

ROOM = "cafe"
ANCHOR = {"kind": "spec", "ref": "i2", "label": "Свод · блок «Витрина»"}

ENABLED_CONFIG = """model:
  provider: ollama-cloud
  default: test-model
platform_toolsets:
  cli:
    - file
    - delegation
delegation:
  provider: ollama-cloud
  model: sub-model
"""

DISABLED_CONFIG = """model:
  provider: llamacpp
  default: local-model
platform_toolsets:
  cli:
    - file
delegation:
  max_concurrent_children: 0
"""


class _Base(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.sb = Sandbox().__enter__()
        cls.cfg = cls.sb.cfg
        cls.real_before = cls.sb.snapshot_real()
        cls.sa = SimAgents(cls.sb)
        cls.shim = CliShim()
        cls._real_sub = engine_cli.subprocess
        engine_cli.subprocess = cls.shim
        ew.subprocess = cls.shim
        cls.app = app_mod.App(cls.cfg, port=0)
        cls.app.call("rooms", "seed_defaults", ((cls.cfg,), {}))
        profiles = Path(cls.cfg.hermes_home) / "profiles"
        (profiles / "team-ops" / "config.yaml").write_text(ENABLED_CONFIG, encoding="utf-8")
        (profiles / "team-lawyer" / "config.yaml").write_text(DISABLED_CONFIG, encoding="utf-8")

    @classmethod
    def tearDownClass(cls):
        engine_cli.subprocess = cls._real_sub
        try:
            del ew.subprocess
        except AttributeError:
            pass
        try:
            cls.sb.assert_real_untouched(cls.real_before)
        finally:
            cls.sb.__exit__(None, None, None)

    def setUp(self):
        self.shim.calls.clear()
        self.shim.bodies.clear()

    def rid(self, tree: str = "done_modern") -> str:
        root = self.sb.state(tree)["root_id"]
        registry.add_request(self.cfg, ROOM, {
            "root_id": root, "slug": "r-20261209-w36", "title": "Учёт заказов кофейни",
            "text": "Собрать заказы кофейни", "created_at": 1765224000, "critic": False,
            "mode": "auto", "adopted": False, "extra_cards": [], "ingested": {},
            "retargeted": False})
        return root

    def post(self, rid: str, text: str, **body):
        payload = {"text": text}
        payload.update(body)
        try:
            return self.app.dispatch("POST", "/api/requests/%s/messages" % rid, {}, payload)
        except ApiError as exc:
            return exc.status, exc.payload(), {}

    def action(self, rid: str, **body):
        try:
            return self.app.dispatch("POST", "/api/requests/%s/actions" % rid, {}, body)
        except ApiError as exc:
            return exc.status, exc.payload(), {}

    def get(self, path: str, query=None):
        try:
            return self.app.dispatch("GET", path, dict(query or {}), {})
        except ApiError as exc:
            return exc.status, exc.payload(), {}


class AnchorTest(_Base):
    """K4: метка «к этому пункту» — только необязательное поле, старые клиенты целы."""

    def test_anchor_prepends_line(self):
        rid = self.rid("working")
        status, payload, _ = self.post(rid, "Уточните блок витрины", anchor=ANCHOR)
        self.assertEqual(status, 201, payload)
        text = payload["message"]["text"]
        self.assertTrue(text.startswith("[к пункту: Свод · блок «Витрина»]"), text)
        self.assertIn(thread_mod.NOTE_MARK, text)
        self.assertEqual(payload["anchor"], ANCHOR)
        # та же метка ушла руководителю в комментарии
        comment = [call for call in self.shim.calls if "comment" in call][0]
        self.assertIn("Свод · блок «Витрина»", " ".join(comment))
        # и видна в ленте задачи (метка у сообщения человека)
        self.assertEqual(thread_mod._anchor_label_of(text), "Свод · блок «Витрина»")

    def test_without_anchor_unchanged(self):
        rid = self.rid("working")
        status, payload, _ = self.post(rid, "Обычное сообщение")
        self.assertEqual(status, 201, payload)
        self.assertFalse(payload["message"]["text"].startswith("[к пункту:"))
        self.assertIsNone(payload["anchor"])

    def test_bad_kind_is_400_russian(self):
        rid = self.rid("working")
        status, payload, _ = self.post(rid, "Текст", anchor={"kind": "document",
                                                            "ref": "i1", "label": "Пункт"})
        self.assertEqual(status, 400, payload)
        message = payload["error"]["message"]
        self.assertIn("к пункту", message)
        self.assertIn("Допустимо", message)
        self.assertEqual(self.shim.calls, [], "кривая метка не должна ничего писать")

    def test_bad_shape_is_400(self):
        rid = self.rid("working")
        for anchor in ("spec:i1", {"kind": "spec", "ref": "", "label": "x"},
                       {"kind": "spec", "ref": "i1", "label": "  "}):
            status, payload, _ = self.post(rid, "Текст", anchor=anchor)
            self.assertEqual(status, 400, (anchor, payload))
            self.assertIn("к пункту", payload["error"]["message"])
        self.assertEqual(self.shim.calls, [])

    def test_legacy_actions_still_work(self):
        rid = self.rid("working")
        status, payload, _ = self.action(rid, action="spec_comment", text="Правка пункта")
        self.assertNotEqual(status, 400, payload)
        self.assertNotEqual(payload.get("error", {}).get("message"), "Неизвестное действие")
        status, payload, _ = self.action(rid, action="svod_feedback", text="Замечание к своду")
        self.assertNotEqual(status, 400, payload)
        self.assertNotEqual(payload.get("error", {}).get("message"), "Неизвестное действие")


class CapabilitiesHttpTest(_Base):
    def test_members_and_reasons(self):
        status, payload, _ = self.get("/api/team/capabilities", {"room": ROOM})
        self.assertEqual(status, 200, payload)
        members = {member["profile"]: member for member in payload["members"]}
        self.assertIn("team-ops", members)
        self.assertIn("team-lawyer", members)
        self.assertTrue(members["team-ops"]["subagents"]["enabled"])
        self.assertFalse(members["team-lawyer"]["subagents"]["enabled"])
        self.assertIn("delegation", members["team-lawyer"]["subagents"]["reason"])

    def test_unknown_room_is_empty_not_crash(self):
        status, payload, _ = self.get("/api/team/capabilities", {"room": "nope"})
        self.assertEqual(status, 200, payload)
        self.assertEqual(payload["members"], [])


class ReactionDetailTest(_Base):
    def test_detail_has_reaction(self):
        rid = self.rid("done_modern")
        self.sa.comment(rid, "mikhail",
                        thread_mod.NOTE_MARK + " Добавьте срок поставки в ТЗ.")
        self.sa.comment(rid, "team-director",
                        "[Руководитель · свод] Учтено в версии 2. Срок поставки добавлен в ТЗ.")
        status, payload, _ = self.get("/api/requests/%s" % rid)
        self.assertEqual(status, 200, payload)
        humans = [item for item in payload["thread"] if item.get("author_kind") == "mikhail"]
        self.assertTrue(humans)
        self.assertIn("reaction", humans[-1])
        self.assertEqual(humans[-1]["reaction"]["state"], "accounted")
        self.assertEqual(humans[-1]["reaction"]["version"], 2)
        self.assertIn("last_reaction_at", payload)
        self.assertTrue(payload["last_reaction_at"])


if __name__ == "__main__":
    unittest.main()
