# -*- coding: utf-8 -*-
"""Диктовка не должна умирать, если Hermes переустановил пакеты в venv воркера.

Случай 21.12.2026: найденный раньше интерпретатор остался на месте, а faster_whisper в нём
пропал; «Распознать ещё раз» бесконечно получало «faster-whisper не импортируется».
    python -m unittest tests.test_w44_stt_recover -v
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


class SttRecoverTest(unittest.TestCase):
    def _client(self, responses):
        from server import stt
        client = stt._WorkerClient()
        calls = {"kill": 0, "exchange": 0}

        def fake_exchange(payload, timeout):
            calls["exchange"] += 1
            return responses.pop(0)

        client._exchange = fake_exchange
        client._kill = lambda: calls.__setitem__("kill", calls["kill"] + 1)
        return stt, client, calls

    def test_import_failure_triggers_fresh_lookup_and_retry(self):
        bad = {"ok": False, "code": "stt_failed",
               "message": "Не удалось распознать аудио: faster-whisper не импортируется: ModuleNotFoundError"}
        good = {"ok": True, "text": "привет", "loaded": True, "model": "m", "device": "cpu"}
        stt, client, calls = self._client([bad, good])
        with mock.patch.object(stt.stt_worker, "reset_lookup") as reset, \
                mock.patch.object(stt.stt_worker, "find_python", return_value="C:/py/python.exe") as find:
            result = client.transcribe("C:/x/a.webm", "ru", "", 10)
        self.assertTrue(result["ok"])
        reset.assert_called_once()
        find.assert_called_once_with(refresh=True)
        self.assertEqual(calls["exchange"], 2)
        self.assertEqual(calls["kill"], 1)

    def test_import_failure_without_other_python_reports_error_once(self):
        bad = {"ok": False, "code": "stt_failed",
               "message": "faster-whisper не импортируется: нет пакета"}
        stt, client, calls = self._client([bad])
        with mock.patch.object(stt.stt_worker, "reset_lookup"), \
                mock.patch.object(stt.stt_worker, "find_python", return_value=None):
            with self.assertRaises(stt.SttError):
                client.transcribe("C:/x/a.webm", "ru", "", 10)
        self.assertEqual(calls["exchange"], 1)

    def test_other_errors_are_not_retried(self):
        bad = {"ok": False, "code": "audio_empty", "message": "Пустое аудио"}
        stt, client, calls = self._client([bad])
        with mock.patch.object(stt.stt_worker, "find_python") as find:
            with self.assertRaises(stt.SttError):
                client.transcribe("C:/x/a.webm", "ru", "", 10)
        find.assert_not_called()
        self.assertEqual(calls["exchange"], 1)


if __name__ == "__main__":
    unittest.main()
