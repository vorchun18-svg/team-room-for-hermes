# -*- coding: utf-8 -*-
"""P1-6 (волна 33): «Открыть» у чипа вложения не открывает чужие файлы.

Проверяем на ПЕСОЧНИЦЕ (свои каталоги, поддельный дом Hermes; живое не трогаем):

* путь ``../../../../Windows/win.ini`` и абсолютный путь вне корней → 403
  ``outside_roots`` (раньше отвечало 200 ``opened:true``);
* файл внутри разрешённых корней комнаты открывается как раньше;
* вложение человека из любой папки открывается, если он правда прикрепил его
  через приложение (``attach-check``) — правило W28 не сломано;
* решение записано в ``docs/status/w33-fin.md``.

    python -m unittest tests.test_w33_fin_pick -v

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

import server.routes_files_pick as pick_mod          # noqa: E402
from server.http_util import ApiError                # noqa: E402
from tests.helpers import Sandbox                    # noqa: E402


class Host:
    """Мини-хозяин маршрутов: только то, что нужно обработчикам файлов."""

    def __init__(self, cfg):
        self.cfg = cfg

    def _rooms(self, include_archived: bool = True) -> list:
        return []

    def _room(self, room_id: str) -> dict:
        raise KeyError(room_id)

    def _pick_cfg(self):
        return self.cfg

    _attach_roots = pick_mod.PickRoutes._attach_roots
    h_files_attach_check = pick_mod.PickRoutes.h_files_attach_check
    h_files_attach_open = pick_mod.PickRoutes.h_files_attach_open


class AttachOpenGuardTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._stack = contextlib.ExitStack()
        cls.sb = cls._stack.enter_context(Sandbox())
        cls.cfg = cls.sb.cfg
        cls.host = Host(cls.cfg)
        cls.inside = Path(cls.cfg.allowed_roots[0])
        cls.inside.mkdir(parents=True, exist_ok=True)

    @classmethod
    def tearDownClass(cls):
        try:
            cls._stack.close()
        finally:
            pass

    def setUp(self):
        pick_mod._attach_ledger.clear()
        self._opened = pick_mod.proc.open_path
        self._popen = pick_mod.proc.popen_line
        pick_mod.proc.open_path = lambda target: True
        pick_mod.proc.popen_line = lambda *args, **kwargs: None

    def tearDown(self):
        pick_mod.proc.open_path = self._opened
        pick_mod.proc.popen_line = self._popen

    def _assert_forbidden(self, path: str):
        with self.assertRaises(ApiError) as caught:
            self.host.h_files_attach_open({}, {"path": path, "mode": "reveal"})
        self.assertEqual(caught.exception.status, 403)
        self.assertEqual(getattr(caught.exception, "code", ""), "outside_roots")

    def test_01_traversal_path_is_forbidden(self):
        self._assert_forbidden("../../../../Windows/win.ini")

    def test_02_absolute_path_outside_roots_is_forbidden(self):
        outside = Path(self.sb.root).parent / "w33-fin-attach.txt"
        outside.write_text("Вложение вне корней\n", encoding="utf-8")
        try:
            self._assert_forbidden(str(outside))
        finally:
            outside.unlink(missing_ok=True)

    def test_03_file_inside_room_roots_opens(self):
        target = self.inside / "w33-fin-inside.md"
        target.write_text("# Свод кофейни\n\nЦель: витрина.\n", encoding="utf-8")
        status, payload, _headers = self.host.h_files_attach_open(
            {}, {"path": str(target), "mode": "reveal"})
        self.assertEqual(status, 200)
        self.assertTrue(payload["opened"])
        self.assertTrue(payload["revealed"])

    def test_04_human_attachment_outside_roots_opens_after_check(self):
        outside = Path(self.sb.root).parent / "w33-fin-human.txt"
        outside.write_text("Прайс химчистки, вымышленный.\n", encoding="utf-8")
        try:
            # До проверки — 403: файл ещё никому не прикрепляли.
            self._assert_forbidden(str(outside))
            status, payload, _headers = self.host.h_files_attach_check(
                {}, {"attach": [str(outside)]})
            self.assertEqual(status, 200)
            self.assertEqual(payload["accepted"], [str(outside.resolve())])
            status, opened, _headers = self.host.h_files_attach_open(
                {}, {"path": str(outside), "mode": "open"})
            self.assertEqual(status, 200)
            self.assertTrue(opened["opened"])
        finally:
            outside.unlink(missing_ok=True)

    def test_05_ledger_survives_restart(self):
        outside = Path(self.sb.root).parent / "w33-fin-restart.txt"
        outside.write_text("Накладная грузоперевозки, вымышленная.\n", encoding="utf-8")
        try:
            self.host.h_files_attach_check({}, {"attach": [str(outside)]})
            pick_mod._attach_ledger.clear()          # как после перезапуска сервера
            self.assertTrue(pick_mod.attachment_known(self.cfg, str(outside)))
            status, _payload, _headers = self.host.h_files_attach_open(
                {}, {"path": str(outside), "mode": "reveal"})
            self.assertEqual(status, 200)
        finally:
            outside.unlink(missing_ok=True)


if __name__ == "__main__":                          # pragma: no cover
    unittest.main()
