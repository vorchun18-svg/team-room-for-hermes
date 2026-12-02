# -*- coding: utf-8 -*-
"""Чистота итоговых файлов (волна 33, пакет S2; дефект 64, ТЗ продукта п.6).

Проверяем на ПЕСОЧНИЦЕ (свои каталоги, поддельный дом Hermes):

* маркеры хода обсуждения по-русски и по-английски: «предложил агент», «отвергли»,
  «возражал», «в версии 3 заменили», «обсуждение показало», «TODO», «draft:»,
  «rejected option»;
* обычный текст итогового файла маркеров НЕ даёт (проверка не воет на всё подряд);
* номер строки и выдержка — чтобы человек видел место, а не «где-то есть»;
* файл читается только из разрешённых каталогов комнаты; вне них — `clean: null`
  и честное «не проверялся», а не «чисто»;
* размер отдаётся у самого файла; папка и не-текст не считаются проверенными;
* сводка `summarize` считает чистые/грязные/непроверенные.

    python -m unittest tests.test_w33_purity -v

Данные вымышленные (кофейня, химчистка, грузоперевозки). Модели не вызываются.
"""
from __future__ import annotations

import contextlib
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import server.purity as purity_mod              # noqa: E402
from tests.helpers import Sandbox               # noqa: E402

CLEAN_MD = """# ТЗ для кодера — витрина кофейни

## Цель
Собрать страницу витрины с четырьмя напитками и ценой на месяц.

## Результаты
1. Макет страницы.
2. Список позиций с ценами.
3. Проверка на телефоне.

## Логика
Цена берётся из прайса; при отсутствии позиции показывается «нет в наличии».
"""

DIRTY_MD = """# Свод по химчистке

Обсуждение показало: в версии 3 заменили сроки, агент предложил два варианта.
Потом отвергли доставку на дом. Критик возражал против цены.

## Что осталось
- TODO: проверить прайс
- draft: раздел про скидки
"""


class PurityTextTest(unittest.TestCase):
    def test_01_russian_markers(self):
        result = purity_mod.check_text(DIRTY_MD)
        self.assertFalse(result["ok"])
        markers = {item["marker"] for item in result["issues"]}
        for expected in ("обсуждение показало", "в версии N заменили",
                         "предложил агент", "отвергнут вариант", "возражал",
                         "TODO", "draft:"):
            self.assertIn(expected, markers)

    def test_02_english_markers(self):
        text = ("Option B was rejected. The agent suggested a shorter list.\n"
                "rejected option: monthly plan\nTBD: prices\n")
        result = purity_mod.check_text(text)
        self.assertFalse(result["ok"])
        markers = {item["marker"] for item in result["issues"]}
        self.assertIn("was rejected", markers)
        self.assertIn("agent suggested", markers)
        self.assertIn("rejected option", markers)
        self.assertIn("TBD", markers)

    def test_03_clean_file_has_no_markers(self):
        result = purity_mod.check_text(CLEAN_MD)
        self.assertTrue(result["ok"], result["issues"])
        self.assertEqual(result["issues"], [])

    def test_04_word_suggested_alone_is_not_a_marker(self):
        # «предложили» без агента — обычная речь итогового файла, не ход обсуждения
        text = "Мы предложили четыре позиции меню и посчитали закупку зерна."
        self.assertTrue(purity_mod.check_text(text)["ok"])

    def test_05_line_and_excerpt(self):
        result = purity_mod.check_text("Первая строка чистая.\nВторая: TODO дописать.\n")
        self.assertEqual(len(result["issues"]), 1)
        issue = result["issues"][0]
        self.assertEqual(issue["line"], 2)
        self.assertEqual(issue["marker"], "TODO")
        self.assertIn("TODO", issue["excerpt"])

    def test_06_empty_and_garbage(self):
        for value in ("", "   ", None, 12, [], {"text": "TODO"}):
            result = purity_mod.check_text(value)
            self.assertTrue(result["ok"])
            self.assertEqual(result["issues"], [])

    def test_07_clean_business_prose_has_no_false_positives(self):
        """12 абзацев нейтральной деловой прозы: ни одного маркера (P1-2)."""
        clean = [
            "При отсутствии возражений сторон договор считается согласованным.",
            "Отсутствие возражений сторон считается согласием с условиями поставки.",
            "Мы предложили четыре позиции меню и посчитали закупку зерна на месяц.",
            "Финансовая модель предполагает рост выручки на двенадцать процентов.",
            "Заявку клиента отклонили из-за неполного комплекта документов.",
            "В первой половине дня работает только пункт выдачи на складе.",
            "Цель: собрать витрину кофейни с четырьмя напитками и ценами.",
            "Сроки поставки подтверждены поставщиком, отгрузка назначена на 14 марта.",
            "Курьерская доставка химчистки работает по будням с девяти до девятнадцати.",
            "Тариф на перевозку груза считается по весу и расстоянию маршрута.",
            "Проверка на телефоне пройдена, замечаний по вёрстке нет.",
            "Редакция прайса от 1 марта действует до конца квартала.",
        ]
        self.assertEqual(len(clean), 12)
        for paragraph in clean:
            result = purity_mod.check_text(paragraph)
            self.assertTrue(result["ok"], "ложное срабатывание: %r → %r"
                            % (paragraph, result["issues"]))

    def test_08_ten_discussion_paragraphs_are_all_caught(self):
        """10 типичных фраз хода обсуждения: все пойманы (P1-2, 0 пропусков)."""
        dirty = [
            "Модель предложила сценарий с двумя складами.",
            "Предложено агентом: сократить меню до трёх позиций.",
            "Вариант Б отклонили после проверки сроков.",
            "В первой версии был другой порядок разделов.",
            "По замечанию руководителя переписали раздел про сроки.",
            "Черновик (не финальный): цены уточняются.",
            "Правки внесены после обсуждения с командой.",
            "Критик возражал против выбранной цены.",
            "В версии 3 заменили сроки поставки.",
            "Обсуждение показало, что склад не справится с объёмом.",
        ]
        self.assertEqual(len(dirty), 10)
        for paragraph in dirty:
            result = purity_mod.check_text(paragraph)
            self.assertFalse(result["ok"], "пропуск: %r" % paragraph)
            self.assertTrue(result["issues"], paragraph)

    def test_09_structural_hints_are_advisory(self):
        """P2-6: нет заголовка/цели — подсказки; нормальный файл чист."""
        bare = "Собрать витрину и посчитать закупку зерна на месяц."
        result = purity_mod.check_structure(bare)
        self.assertFalse(result["ok"])
        codes = {item["code"] for item in result["issues"]}
        self.assertEqual(codes, {"no_heading", "no_goal"})
        self.assertTrue(all(item.get("message") for item in result["issues"]))
        good = "# Витрина кофейни\n\n## Цель\nСобрать страницу с четырьмя напитками.\n"
        self.assertTrue(purity_mod.check_structure(good)["ok"])

    def test_10_duplicate_of_another_final_file(self):
        """P2-6: дубль другого итогового файла — по тексту и по схожести."""
        text = ("# Витрина кофейни\n\n## Цель\nСобрать страницу с четырьмя напитками "
                "и ценами на месяц.\n\n## Состав\nКапучино, латте, американо, эспрессо.\n")
        exact = purity_mod.check_structure(text, siblings=[{"path": "C:/cafe/свод.md",
                                                             "text": text}])
        self.assertFalse(exact["ok"])
        self.assertEqual(exact["issues"][0]["code"], "duplicate")
        self.assertIn("свод.md", exact["issues"][0]["message"])
        near = purity_mod.check_structure(text, siblings=[("C:/cafe/копия.md",
                                                            text + "\nЦена: 240 руб.\n")])
        self.assertTrue(any(item["code"] == "duplicate" and item.get("similarity", 0) >= 0.9
                            for item in near["issues"]), near["issues"])
        other = purity_mod.check_structure(text, siblings=[("C:/cafe/прайс.md",
                                                            "# Прайс химчистки\n"
                                                            "Цель: тарифы на стирку.\n"
                                                            "Куртка — 600, пальто — 900.\n")])
        self.assertTrue(other["ok"], other["issues"])


class PurityFilesTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._stack = contextlib.ExitStack()
        cls.sb = cls._stack.enter_context(Sandbox())
        cls.cfg = cls.sb.cfg
        cls.real_before = cls.sb.snapshot_real()
        cls.root = Path(cls.cfg.allowed_roots[0])
        cls.root.mkdir(parents=True, exist_ok=True)

    @classmethod
    def tearDownClass(cls):
        try:
            cls.sb.assert_real_untouched(cls.real_before)
        finally:
            cls._stack.close()

    def _write(self, name: str, text: str, encoding: str = "utf-8") -> Path:
        path = self.root / name
        path.write_text(text, encoding=encoding)
        return path

    def test_10_clean_and_dirty_files(self):
        purity_mod.clear_cache()
        clean = self._write("w33-clean.md", CLEAN_MD)
        dirty = self._write("w33-dirty.md", DIRTY_MD)
        good = purity_mod.check_file(self.cfg, str(clean))
        self.assertTrue(good["allowed"])
        self.assertTrue(good["clean"], good["issues"])
        self.assertEqual(good["issues"], [])
        self.assertEqual(good["size"], clean.stat().st_size)
        bad = purity_mod.check_file(self.cfg, str(dirty))
        self.assertTrue(bad["allowed"])
        self.assertFalse(bad["clean"])
        self.assertTrue(bad["issues"])
        self.assertTrue(any("строка" in issue for issue in bad["issues"]))
        self.assertTrue(bad["details"])

    def test_11_outside_allowed_roots_is_not_clean(self):
        outside = Path(self.sb.root).parent / "w33-outside.md"
        outside.write_text("TODO вне каталогов\n", encoding="utf-8")
        try:
            result = purity_mod.check_file(self.cfg, str(outside))
            self.assertFalse(result["allowed"])
            self.assertIsNone(result["clean"])
            self.assertIn("вне разрешённых каталогов", result["issues"][0])
        finally:
            outside.unlink(missing_ok=True)

    def test_12_folder_and_non_text(self):
        folder = purity_mod.check_file(self.cfg, str(self.root))
        self.assertFalse(folder["allowed"])
        self.assertIsNone(folder["clean"])
        picture = self._write("w33-plan.png", "не текст")
        result = purity_mod.check_file(self.cfg, str(picture))
        self.assertTrue(result["allowed"])
        self.assertIsNone(result["clean"])
        self.assertIn("не текстовый", result["issues"][0])

    def test_13_cp1251_file_is_readable(self):
        purity_mod.clear_cache()
        path = self.root / "w33-cp1251.txt"
        path.write_bytes("Строка чистая.\nЗдесь TODO исправить.\n".encode("cp1251"))
        result = purity_mod.check_file(self.cfg, str(path))
        self.assertTrue(result["allowed"])
        self.assertFalse(result["clean"])
        self.assertEqual(result["details"][0]["marker"], "TODO")

    def test_14_missing_file_and_empty_path(self):
        missing = purity_mod.check_file(self.cfg, str(self.root / "w33-none.md"))
        self.assertFalse(missing["allowed"])
        self.assertIn("не найден", missing["issues"][0])
        empty = purity_mod.check_file(self.cfg, "")
        self.assertEqual(empty["issues"], ["путь не указан"])

    def test_15_check_paths_and_summary(self):
        purity_mod.clear_cache()
        clean = self._write("w33-sum-clean.md", CLEAN_MD)
        dirty = self._write("w33-sum-dirty.md", DIRTY_MD)
        items = purity_mod.check_paths(self.cfg, [str(clean), str(dirty), {"path": ""}])
        self.assertEqual(len(items), 3)
        summary = purity_mod.summarize(items)
        self.assertEqual(summary["total"], 3)
        self.assertEqual(summary["clean"], 1)
        self.assertEqual(summary["dirty"], 1)
        self.assertEqual(summary["unchecked"], 1)


if __name__ == "__main__":                          # pragma: no cover
    unittest.main()
