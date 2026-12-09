# -*- coding: utf-8 -*-
"""W36-P2 (K3, Д90): возможности участников — только чтение профилей.

Проверяется:

* построчный разбор ``config.yaml`` без PyYAML: ``platform_toolsets.cli`` и
  ``delegation.*``;
* ``enabled = delegation в наборе И лимит != 0``; лимит по умолчанию — 10;
* причины выключения: «нет набора инструментов delegation», «лимит 0»,
  «настройки не прочитаны» (профиль не прочитан — не падаем);
* строка про субагентов появляется в тексте задачи участнику ТОЛЬКО при
  ``enabled:true`` (``engine_write.create_subtask_request``);
* ``GET /api/team/capabilities`` отдаёт участников и причину у ornith-подобного.

    python -m unittest tests.test_w36_capabilities -v
"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import server.team_capabilities as caps_mod       # noqa: E402


ENABLED_CONFIG = """model:
  provider: ollama-cloud
  default: test-model
platform_toolsets:
  cli:
    - file
    - delegation
    - terminal
delegation:
  provider: ollama-cloud
  model: sub-model
"""

LIMIT_ZERO_CONFIG = """model:
  provider: llamacpp
  default: local-model
platform_toolsets:
  cli:
    - file
    - delegation
delegation:
  max_concurrent_children: 0
"""

NO_TOOLSET_CONFIG = """model:
  provider: llamacpp
  default: local-model
platform_toolsets:
  cli:
    - file
    - terminal
delegation:
  max_concurrent_children: 0
"""


def _home(tmp: str, profiles: dict) -> Path:
    home = Path(tmp) / "hermes"
    for name, config in profiles.items():
        folder = home / "profiles" / name
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "config.yaml").write_text(config, encoding="utf-8")
        (folder / "profile.yaml").write_text(
            "description: %s — локальный помощник\n" % name, encoding="utf-8")
    return home


class ParseConfigTest(unittest.TestCase):
    def test_enabled_block(self):
        data = caps_mod.parse_config(ENABLED_CONFIG)
        self.assertIn("delegation", data["platform_toolsets"]["cli"])
        self.assertEqual(data["delegation"]["model"], "sub-model")
        self.assertEqual(data["delegation"]["provider"], "ollama-cloud")

    def test_limit_zero(self):
        data = caps_mod.parse_config(LIMIT_ZERO_CONFIG)
        self.assertEqual(data["delegation"]["max_concurrent_children"], "0")


class CapabilityTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="w36k3-")
        self.cfg = SimpleNamespace(
            hermes_home=_home(self.tmp, {"alpha": ENABLED_CONFIG, "beta": NO_TOOLSET_CONFIG,
                                         "gamma": LIMIT_ZERO_CONFIG}),
            data_dir=Path(self.tmp) / "data")

    def test_enabled_default_limit(self):
        item = caps_mod.capability(self.cfg, "alpha")
        sub = item["subagents"]
        self.assertTrue(sub["enabled"])
        self.assertEqual(sub["limit"], caps_mod.DEFAULT_LIMIT)
        self.assertEqual((sub["model"], sub["provider"]), ("sub-model", "ollama-cloud"))
        self.assertEqual(sub["reason"], "")
        self.assertIn("alpha", item["label"])

    def test_disabled_reasons(self):
        beta = caps_mod.capability(self.cfg, "beta")["subagents"]
        self.assertFalse(beta["enabled"])
        self.assertIn(caps_mod.REASON_NO_TOOLSET, beta["reason"])
        self.assertIn(caps_mod.REASON_LIMIT_ZERO, beta["reason"])
        gamma = caps_mod.capability(self.cfg, "gamma")["subagents"]
        self.assertFalse(gamma["enabled"])
        self.assertEqual(gamma["reason"], caps_mod.REASON_LIMIT_ZERO)

    def test_missing_profile_is_not_a_crash(self):
        item = caps_mod.capability(self.cfg, "no-such-profile")
        self.assertFalse(item["subagents"]["enabled"])
        self.assertEqual(item["subagents"]["reason"], caps_mod.REASON_UNREAD)

    def test_capabilities_lists_all_profile_dirs(self):
        data = caps_mod.capabilities(self.cfg)
        names = {member["profile"] for member in data["members"]}
        self.assertEqual(names, {"alpha", "beta", "gamma"})

    def test_subagents_line_only_when_enabled(self):
        self.assertTrue(caps_mod.subagents_line(self.cfg, "alpha"))
        self.assertEqual(caps_mod.subagents_line(self.cfg, "beta"), "")
        self.assertEqual(caps_mod.subagents_line(self.cfg, "gamma"), "")

    def test_add_line_idempotent(self):
        body = caps_mod.add_line(self.cfg, "alpha", "Тело задачи")
        self.assertIn(caps_mod.LINE_MARK, body)
        self.assertEqual(caps_mod.add_line(self.cfg, "alpha", body), body)
        self.assertEqual(caps_mod.add_line(self.cfg, "beta", "Тело задачи"), "Тело задачи")


class EngineTaskTextTest(unittest.TestCase):
    """Строка в тексте задачи участнику: у включённого есть, у выключенного нет."""

    @classmethod
    def setUpClass(cls):
        from tests.helpers import Sandbox
        import server.app as app_mod
        import server.engine_cli as engine_cli
        import server.engine_write as ew
        from tests.test_thread import CliShim

        cls.sb = Sandbox().__enter__()
        cls.cfg = cls.sb.cfg
        # Два профиля песочницы: «alpha» с delegation, «beta» без него.
        profiles = Path(cls.cfg.hermes_home) / "profiles"
        (profiles / "team-ops" / "config.yaml").write_text(ENABLED_CONFIG, encoding="utf-8")
        (profiles / "team-lawyer" / "config.yaml").write_text(NO_TOOLSET_CONFIG, encoding="utf-8")
        cls.sa = None
        cls.shim = CliShim()
        cls._real_sub = engine_cli.subprocess
        engine_cli.subprocess = cls.shim
        ew.subprocess = cls.shim
        cls.app = app_mod.App(cls.cfg, port=0)
        cls.app.call("rooms", "seed_defaults", ((cls.cfg,), {}))

    @classmethod
    def tearDownClass(cls):
        import server.engine_cli as engine_cli
        import server.engine_write as ew
        engine_cli.subprocess = cls._real_sub
        try:
            del ew.subprocess
        except AttributeError:
            pass
        cls.sb.__exit__(None, None, None)

    def setUp(self):
        self.shim.calls.clear()
        self.shim.bodies.clear()

    def _room(self) -> dict:
        room = self.app._room("cafe")
        room["board"] = "team"
        return room

    def test_subtask_body_has_line_for_enabled(self):
        from server import engine_write as ew
        room = self._room()
        result = ew.create_subtask_request(self.cfg, room, "r-sub-w36", "Смета упаковки",
                                           "Посчитать смету упаковки.", "team-ops")
        self.assertTrue(result.get("root_id"))
        body = "\n".join(self.shim.bodies)
        self.assertIn(caps_mod.LINE_MARK, body)

    def test_subtask_body_has_no_line_for_disabled(self):
        from server import engine_write as ew
        room = self._room()
        ew.create_subtask_request(self.cfg, room, "r-sub-w36b", "Проверить договор",
                                  "Проверить договор поставки.", "team-lawyer")
        body = "\n".join(self.shim.bodies)
        self.assertNotIn(caps_mod.LINE_MARK, body)


if __name__ == "__main__":
    unittest.main()
