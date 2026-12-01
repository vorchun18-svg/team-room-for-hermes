#!/usr/bin/env python3
"""Тесты прогонщика ``tools/run_all_tests.py`` (A3 волны 32).

Проверяем ровно то, ради чего он есть: модули находятся по одному, служебные
файлы не считаются тестами, фильтры работают, у каждого прогона есть лог, а
падение модуля видно в сводке (а не тонет в общем выводе).

    python -m unittest tests.test_run_all_tests -v
"""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools import run_all_tests as runner                                   # noqa: E402


class DiscoverTests(unittest.TestCase):
    def test_finds_test_modules_only(self):
        names = runner.discover()
        self.assertIn("test_contract_w27", names)
        self.assertIn("test_guard", names)
        for service in runner.NOT_MODULES:
            self.assertNotIn(Path(service).stem, names,
                             "служебный файл %s попал в прогон как модуль" % service)
        self.assertEqual(names, sorted(names), "порядок модулей должен быть стабильным")

    def test_match_and_skip(self):
        matched = runner.discover(match="guard")
        self.assertTrue(matched)
        self.assertTrue(all("guard" in name for name in matched))
        skipped = runner.discover(skip="guard")
        self.assertEqual([n for n in skipped if "guard" in n], [])


class RunModuleTests(unittest.TestCase):
    def test_log_is_written_and_green_is_green(self):
        with tempfile.TemporaryDirectory(prefix="w32-a3-runner-") as tmp:
            result = runner.run_module("test_version", 120, Path(tmp))
            self.assertTrue(result["ok"], result.get("tail"))
            self.assertFalse(result["timed_out"])
            log = Path(result["log"])
            self.assertTrue(log.is_file(), "лог модуля не создан")
            text = log.read_text(encoding="utf-8")
            self.assertIn("test_version", text)

    def test_unknown_module_is_red_not_crash(self):
        with tempfile.TemporaryDirectory(prefix="w32-a3-runner-") as tmp:
            result = runner.run_module("test_w32_a3_нет_такого", 60, Path(tmp))
            self.assertFalse(result["ok"])
            self.assertEqual(result["code"], 1)
            self.assertTrue(Path(result["log"]).is_file())


if __name__ == "__main__":
    unittest.main(verbosity=2)
