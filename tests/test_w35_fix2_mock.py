# -*- coding: utf-8 -*-
"""W35-fix2: мок отчёта — только нейтральные данные, без живого Vault.

Проверяем фикстуру, а не сеть: у готового отчёта `built_from.clean = False`
(клиент показывает мелкую пометку о черновике), в тексте нет живых id, путей
Vault и слов «проект «Лето»»; кандидаты и вкладки — кофейня/химчистка.
"""
import importlib.util
import json
import pathlib
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location(
    "mock_w35_report", ROOT / "tools" / "mock_w35_report.py")
mock = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(mock)

FORBIDDEN = ("Лето", "Платформа", "Vault", "t_65238442", "t_bbd46401",
             "Платформа —", "запрос")


class MockW35ReportTest(unittest.TestCase):
    def test_ready_fixture_is_neutral_and_dirty(self):
        payload = mock.ready_payload(mock.READY_RID)
        text = json.dumps(payload, ensure_ascii=False)
        for word in FORBIDDEN:
            self.assertNotIn(word, text, "в фикстуре осталось %r" % word)
        built_from = payload["report"]["built_from"]
        self.assertIs(built_from["clean"], False,
                      "готовый файл помечен как черновой — клиент покажет метку")
        self.assertTrue(built_from["path"].startswith("C:/RoomData/materials/"))
        titles = [t["title"] for t in payload["report"]["tabs"]]
        self.assertIn("Решения", titles, "процессные вкладки нарочно есть — клиент их не рисует")

    def test_ask_fixture_is_neutral(self):
        payload = mock.ask_payload(mock.ASK_RID)
        text = json.dumps(payload, ensure_ascii=False)
        for word in FORBIDDEN:
            self.assertNotIn(word, text)
        labels = [c["label"] for c in payload["question"]["candidates"]]
        self.assertEqual(labels, ["Строка ТЗ", "Итоговый свод", "Меню и план закупок кофейни"])

    def test_source_with_spec_has_no_clean_flag(self):
        payload = mock.ready_payload(mock.READY_RID, {"kind": "spec", "label": "Строка ТЗ", "path": None})
        self.assertIsNone(payload["report"]["built_from"]["clean"],
                          "у строки ТЗ чистоты файла нет — метку не показываем")


if __name__ == "__main__":
    unittest.main()
