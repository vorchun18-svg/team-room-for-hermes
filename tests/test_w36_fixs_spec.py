# -*- coding: utf-8 -*-
"""Доводчик W36 (P2-3, P2-5): перестановка пунктов и обрезка заголовков.

* переставленные пункты с одинаковым текстом — «без изменений»
  (``unchanged_count``), а не «удалён + добавлен»;
* заголовки ``changes[].title`` режутся по границе слова/предложения с «…».

    python -m unittest tests.test_w36_fixs_spec -v
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import server.spec_changes as changes_mod     # noqa: E402

HEAD = "## Пункты-критерии готовности\n\n"


def _criteria(items: list) -> str:
    return HEAD + "".join("- [ ] %s\n" % text for text in items)


class ReorderTest(unittest.TestCase):
    def test_swap_first_two_counts_unchanged(self):
        old = _criteria(["Первый пункт.", "Второй пункт.", "Третий пункт.", "Четвёртый пункт."])
        new = _criteria(["Второй пункт.", "Первый пункт.", "Третий пункт.", "Четвёртый пункт."])
        data = changes_mod.diff_versions(old, new)
        self.assertEqual(data["unchanged_count"], 4, data)
        self.assertEqual(data["items"], [], data)

    def test_swap_middle_paragraphs_counts_unchanged(self):
        old = ("## Результаты\n\n- Таблица заказов\n- Журнал истории\n- Таблица химчистки\n")
        new = ("## Результаты\n\n- Таблица заказов\n- Таблица химчистки\n- Журнал истории\n")
        data = changes_mod.diff_versions(old, new)
        self.assertEqual(data["unchanged_count"], 3, data)
        self.assertEqual(data["items"], [], data)

    def test_real_changes_still_reported(self):
        old = _criteria(["Первый пункт.", "Второй пункт."])
        new = _criteria(["Первый пункт.", "Второй пункт изменён.", "Третий."])
        data = changes_mod.diff_versions(old, new)
        self.assertEqual(data["unchanged_count"], 1, data)
        kinds = sorted(item["kind"] for item in data["items"])
        self.assertEqual(kinds, ["added", "changed"], data["items"])
        changed = next(item for item in data["items"] if item["kind"] == "changed")
        self.assertEqual(changed["before"], "Второй пункт.")
        self.assertEqual(changed["after"], "Второй пункт изменён.")


class TitleShortTest(unittest.TestCase):
    def test_title_does_not_cut_word(self):
        text = ("Проверить, что можно перейти на новую версию свода и всё будет "
                "хорошо, а старые пункты останутся в архиве версий")
        title = changes_mod._short(text, 60)          # noqa: SLF001 - чистая функция
        self.assertTrue(title.endswith("…"), title)
        prefix = title[:-1]
        self.assertTrue(text.startswith(prefix), (prefix, title))
        self.assertEqual(text[len(prefix)], " ", (prefix, title))

    def test_long_word_falls_back_to_hyphen(self):
        text = "свод-картина-платформа-версии-двадцать-три-пункт-критерий-готовности"
        title = changes_mod._short(text, 40)          # noqa: SLF001
        self.assertTrue(title.endswith("…"), title)
        self.assertLessEqual(len(title), 40)
        self.assertFalse(title[:-1].endswith("-"), title)

    def test_entry_title_uses_word_boundary(self):
        old = _criteria(["Коротко."])
        long_text = ("Проверить, что можно перейти на новую версию свода и всё будет "
                     "хорошо, а старые пункты останутся в архиве версий и истории")
        new = _criteria(["Коротко.", long_text])
        data = changes_mod.diff_versions(old, new)
        added = next(item for item in data["items"] if item["kind"] == "added")
        self.assertTrue(added["title"].endswith("…"))
        prefix = added["title"][:-1]
        self.assertEqual(long_text[len(prefix)], " ", added["title"])


if __name__ == "__main__":
    unittest.main()
