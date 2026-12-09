"""Профиль без своего списка инструментов: Hermes берёт набор по умолчанию (delegation включён)."""
import unittest
from types import SimpleNamespace

from server import team_capabilities as tc


class DefaultToolsetTests(unittest.TestCase):
    def _cap(self, text):
        cfg = SimpleNamespace()
        orig = tc.read_profile
        tc.read_profile = lambda c, n: tc.parse_config(text)
        try:
            return tc.capability(cfg, "alpha")["subagents"]
        finally:
            tc.read_profile = orig

    def test_no_explicit_list_means_default_enabled(self):
        sub = self._cap("delegation:\n  max_concurrent_children: 3\n")
        self.assertTrue(sub["enabled"])
        self.assertEqual(sub["limit"], 3)
        self.assertEqual(sub["reason"], "")

    def test_explicit_list_without_delegation_is_off(self):
        sub = self._cap("platform_toolsets:\n  cli:\n    - file\n    - web\n")
        self.assertFalse(sub["enabled"])
        self.assertIn("delegation", sub["reason"])

    def test_explicit_list_with_delegation_is_on(self):
        sub = self._cap("platform_toolsets:\n  cli:\n    - file\n    - delegation\n")
        self.assertTrue(sub["enabled"])

    def test_default_list_but_limit_zero_is_off(self):
        sub = self._cap("delegation:\n  max_concurrent_children: 0\n")
        self.assertFalse(sub["enabled"])
        self.assertIn("лимит 0", sub["reason"])


if __name__ == "__main__":
    unittest.main()
