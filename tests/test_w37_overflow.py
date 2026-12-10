# -*- coding: utf-8 -*-
"""Волна 37, P1: тест-гард наплывов текста (tools/check_overflow.py, Д98).

Проверяем САМ страж без браузера: он ловит «многоточие без overflow», длинный
элемент без защиты и не даёт ложных находок на хорошем CSS. Отдельно —
инварианты репозитория: в `web/css` нет таких правил, а фикстура с 30 версиями
свода зарегистрирована в демо-сервере.

    python -m unittest tests.test_w37_overflow -v
    python tools/check_overflow.py --selftest
    python tools/check_overflow.py --live --base http://127.0.0.1:9500
"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

import check_overflow as co  # noqa: E402


class OverflowCheckTest(unittest.TestCase):
    def test_selftest_passes(self):
        self.assertTrue(co.selftest())

    def test_parse_rules_sees_selector_and_body(self):
        rules = co.css_rules(".a, .b { min-width: 0; overflow: hidden; }\n@media (x) { .c { color: red; } }")
        self.assertTrue(any(sel == ".a, .b" and "min-width" in body for sel, body in rules))
        self.assertTrue(any(sel == ".c" for sel, _body in rules))

    def test_ellipsis_without_overflow_is_caught(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            (d / "bad.css").write_text(".x { white-space: nowrap; text-overflow: ellipsis; }", encoding="utf-8")
            kinds = {p["kind"] for p in co.static_problems(d)}
            self.assertIn("ellipsis-without-overflow", kinds)

    def test_long_chip_without_shrink_is_caught(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            (d / "bad.css").write_text(
                ".agent-model__line-chip { white-space: nowrap; }", encoding="utf-8")
            kinds = {p["kind"] for p in co.static_problems(d)}
            self.assertIn("long-text-unprotected", kinds)

    def test_long_chip_with_ellipsis_but_no_min_width_is_caught(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            (d / "bad.css").write_text(
                ".agent-model__line-chip { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }",
                encoding="utf-8")
            kinds = {p["kind"] for p in co.static_problems(d)}
            self.assertIn("long-text-no-shrink", kinds)

    def test_good_css_has_no_findings(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            (d / "good.css").write_text(
                ".agent-model__line-chip { min-width: 0; max-width: 100%; overflow: hidden; "
                "text-overflow: ellipsis; white-space: nowrap; }"
                "\n.agent-model__line-text { min-width: 0; overflow-wrap: anywhere; }"
                "\n.a { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }",
                encoding="utf-8")
            # Временный каталог — про правила, а не про полноту реестра.
            self.assertEqual(co.static_problems(d, strict_registry=False), [])

    def test_registry_selector_missing_from_css_is_a_finding(self):
        """Селектор реестра, которого нет в CSS, — дыра, а не «всё хорошо»."""
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            (d / "only.css").write_text(".a { color: red; }", encoding="utf-8")
            kinds = {p["kind"] for p in co.static_problems(d)}
            self.assertIn("registry-missing", kinds)
            strict_off = {p["kind"] for p in co.static_problems(d, strict_registry=False)}
            self.assertNotIn("registry-missing", strict_off)

    def test_every_registry_selector_exists_in_web_css(self):
        """Реестр не ссылается в пустоту: у каждого селектора есть правило."""
        missing = [p["selector"] for p in co.static_problems() if p["kind"] == "registry-missing"]
        self.assertEqual(missing, [], "реестр LONG_TEXT проверяет несуществующие селекторы")

    def test_repository_css_is_clean(self):
        problems = co.static_problems()
        self.assertEqual(problems, [], "в web/css появились правила с наплывом текста")

    def test_registry_covers_confirmed_case(self):
        for sel in (".agent-model__line-chip", ".agent-model__line-text",
                    ".w36-caps__fact", ".w36-caps__profile", ".req-bar__vers-pos"):
            self.assertIn(sel, co.LONG_TEXT)

    def test_routes_cover_main_screens_and_thirty_versions(self):
        names = {name for name, _hash in co.ROUTES}
        for need in ("rooms", "today", "settings", "tasks", "team", "request", "request-v30", "request-long"):
            self.assertIn(need, names)
        hashes = {h for _name, h in co.ROUTES}
        self.assertIn("#/room/cafe/request/t_7a30b1c9", hashes)

    def test_thirty_versions_fixture_is_registered(self):
        fx = ROOT / "fixtures" / "svod30.json"
        self.assertTrue(fx.is_file(), "нет фикстуры с 30 версиями")
        data = json.loads(fx.read_text(encoding="utf-8"))
        history = data["synthesis"]["history"]
        self.assertEqual(len(history), 30)
        self.assertEqual([h["version"] for h in history], list(range(1, 31)))
        self.assertEqual(data["synthesis"]["version"], 30)
        import mock_core  # noqa: E402 — из каталога tools
        self.assertEqual(mock_core.EXTRA_DETAILS.get("t_7a30b1c9"), "svod30.json")
        self.assertNotIn("t_7a30b1c9", mock_core.FIXTURE_BY_RID,
                         "стенд не входит в реестр задач комнаты")

    def test_cli_static_returns_zero(self):
        self.assertEqual(co.main([]), 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
