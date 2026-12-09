# -*- coding: utf-8 -*-
"""Доводчик W36 (P1-3, P2-6): профиль default, подпись профиля целиком.

Проверяется:

* ``default`` читается из КОРНЕВОГО ``config.yaml`` (как
  ``engine_write.list_profiles``): enabled, limit 10, модель delegation;
* строка про субагентов попадает в задачу, назначенную ``default``;
* у ``ornith`` по-прежнему выключено;
* подпись профиля ``tester`` — многострочный YAML-скаляр целиком, без ведущей
  кавычки и без обрыва.

    python -m unittest tests.test_w36_fixs_caps -v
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

ROOT_CONFIG = """model:
  provider: ollama-cloud
  default: root-model
platform_toolsets:
  cli:
    - file
    - delegation
    - terminal
delegation:
  provider: ollama-cloud
  model: deepseek-v4.1-flash:1017
  max_concurrent_children: 10
"""

PROFILE_CONFIG = """model:
  provider: llamacpp
  default: local-model
platform_toolsets:
  cli:
    - file
    - terminal
delegation:
  max_concurrent_children: 0
"""

TESTER_PROFILE = """description: 'Тестер — независимый QA-инженер: тест-планы, тесты по ТЗ и по коду,
  прогон и отчёты о дефектах'
description_auto: false
"""


def _home(tmp: str, profiles: dict, root_config: str | None = ROOT_CONFIG) -> Path:
    home = Path(tmp) / "hermes"
    home.mkdir(parents=True, exist_ok=True)
    if root_config is not None:
        (home / "config.yaml").write_text(root_config, encoding="utf-8")
    for name, config in profiles.items():
        folder = home / "profiles" / name
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "config.yaml").write_text(config, encoding="utf-8")
    return home


class DefaultProfileTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="w36fix-caps-")
        self.home = _home(self.tmp, {"tester": PROFILE_CONFIG, "ornith": PROFILE_CONFIG})
        (self.home / "profiles" / "tester" / "profile.yaml").write_text(
            TESTER_PROFILE, encoding="utf-8")
        self.cfg = SimpleNamespace(hermes_home=self.home,
                                   data_dir=Path(self.tmp) / "data")

    def test_default_reads_root_config(self):
        item = caps_mod.capability(self.cfg, "default")
        sub = item["subagents"]
        self.assertTrue(sub["enabled"], item)
        self.assertEqual(sub["limit"], 10)
        self.assertEqual(sub["model"], "deepseek-v4.1-flash:1017")
        self.assertEqual(sub["provider"], "ollama-cloud")
        self.assertEqual(sub["reason"], "")

    def test_default_listed_with_all_profiles(self):
        names = [member["profile"] for member in caps_mod.capabilities(self.cfg)["members"]]
        self.assertIn("default", names)
        self.assertIn("tester", names)

    def test_default_line_added_to_task_body(self):
        body = caps_mod.add_line(self.cfg, "default", "Тело задачи")
        self.assertIn(caps_mod.LINE_MARK, body)
        self.assertTrue(body.startswith("Тело задачи"))

    def test_disabled_profile_still_disabled(self):
        ornith = caps_mod.capability(self.cfg, "ornith")["subagents"]
        self.assertFalse(ornith["enabled"])
        self.assertEqual(caps_mod.subagents_line(self.cfg, "ornith"), "")

    def test_tester_label_is_whole_multiline_scalar(self):
        label = caps_mod.capability(self.cfg, "tester")["label"]
        self.assertFalse(label.startswith("'"), label)
        self.assertFalse(label.startswith('"'), label)
        self.assertIn("Тестер — независимый QA-инженер", label)
        self.assertIn("прогон и отчёты о дефектах", label)
        self.assertNotIn("'", label)


class RealProfileTest(unittest.TestCase):
    """Живой корень Hermes — ТОЛЬКО чтение (пропуск, если файла нет)."""

    @classmethod
    def setUpClass(cls):
        import server.config as config_mod

        cls.cfg = config_mod.load()
        cls.root_config = Path(cls.cfg.hermes_home) / "config.yaml"

    def test_default_is_enabled_on_live_config(self):
        if not self.root_config.is_file():
            raise unittest.SkipTest("нет живого config.yaml")
        text = self.root_config.read_text(encoding="utf-8", errors="replace")
        parsed = caps_mod.parse_config(text)
        toolsets = parsed["platform_toolsets"].get("cli") or []
        if "delegation" not in toolsets:
            raise unittest.SkipTest("в живом config.yaml нет delegation")
        item = caps_mod.capability(self.cfg, "default")["subagents"]
        self.assertNotEqual(item["reason"], caps_mod.REASON_UNREAD)
        expected_limit = parsed["delegation"].get("max_concurrent_children")
        if str(expected_limit or "10").strip() == "0":
            raise unittest.SkipTest("в живом config.yaml лимит 0")
        self.assertTrue(item["enabled"], item)
        self.assertEqual(item["limit"], int(expected_limit) if expected_limit else 10)
        expected_model = parsed["delegation"].get("model") or parsed["model"].get("default", "")
        self.assertEqual(item["model"], expected_model)
        if "deepseek-v4.1-flash:1017" in text:
            self.assertEqual(item["model"], "deepseek-v4.1-flash:1017")

    def test_ornith_disabled_on_live_config(self):
        folder = Path(self.cfg.hermes_home) / "profiles" / "ornith"
        if not (folder / "config.yaml").is_file():
            raise unittest.SkipTest("нет профиля ornith")
        item = caps_mod.capability(self.cfg, "ornith")["subagents"]
        self.assertFalse(item["enabled"], item)

    def test_tester_label_on_live_config(self):
        folder = Path(self.cfg.hermes_home) / "profiles" / "tester"
        if not (folder / "profile.yaml").is_file():
            raise unittest.SkipTest("нет профиля tester")
        raw = (folder / "profile.yaml").read_text(encoding="utf-8", errors="replace")
        label = caps_mod.capability(self.cfg, "tester")["label"]
        self.assertFalse(label.startswith("'"), label)
        self.assertIn("QA-инженер", label)
        second = [line.strip() for line in raw.splitlines()[1:] if line.strip()]
        if second:
            tail = second[0].rstrip("'")
            self.assertIn(tail[:20], label)


class DefaultTaskTextTest(unittest.TestCase):
    """Строка про субагентов попадает в текст задачи, назначенной default."""

    @classmethod
    def setUpClass(cls):
        from tests.helpers import Sandbox
        import server.app as app_mod
        import server.engine_cli as engine_cli
        import server.engine_write as ew
        from tests.test_thread import CliShim

        cls.sb = Sandbox().__enter__()
        cls.cfg = cls.sb.cfg
        # У песочницы поддельный дом: default — корневой config.yaml.
        (Path(cls.cfg.hermes_home) / "config.yaml").write_text(ROOT_CONFIG, encoding="utf-8")
        profiles = Path(cls.cfg.hermes_home) / "profiles"
        (profiles / "ornith").mkdir(parents=True, exist_ok=True)
        (profiles / "ornith" / "config.yaml").write_text(PROFILE_CONFIG, encoding="utf-8")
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

    def test_task_to_default_has_subagents_line(self):
        from server import engine_write as ew
        room = self.app._room("cafe")
        room["board"] = "team"
        result = ew.create_subtask_request(self.cfg, room, "r-sub-w36fix", "Смета",
                                           "Посчитать смету.", "default")
        self.assertTrue(result.get("root_id"))
        body = "\n".join(self.shim.bodies)
        self.assertIn(caps_mod.LINE_MARK, body)

    def test_task_to_ornith_has_no_line(self):
        from server import engine_write as ew
        room = self.app._room("cafe")
        room["board"] = "team"
        ew.create_subtask_request(self.cfg, room, "r-sub-w36fixb", "Проверить",
                                  "Проверить файл.", "ornith")
        body = "\n".join(self.shim.bodies)
        self.assertNotIn(caps_mod.LINE_MARK, body)


if __name__ == "__main__":
    unittest.main()
