"""Журнал открытий страницы (волна 32, E, дефекты 51/55).

Проверяем поведением: ``POST /api/client/log`` пишет ОДНУ строку в
``data/logs/app.log`` с адресом и причиной, не пропускает управляющие символы
(журнал нельзя «сломать» переводом строки) и не падает на мусоре в теле.

    python -m unittest tests.test_client_log -v
"""
from __future__ import annotations

import http.client
import json
import sys
import threading
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from server import app as app_mod                      # noqa: E402
from server import routes_client_log                     # noqa: E402
from tests.helpers import Sandbox                        # noqa: E402


class TestClientLogRoute(unittest.TestCase):
    """POST /api/client/log → строка «страница открыта: адрес=… причина=…»."""

    @classmethod
    def setUpClass(cls):
        cls.sandbox = Sandbox()
        cls.sb = cls.sandbox.__enter__()
        cls.cfg = cls.sb.cfg
        cls.server = app_mod.create_app(cls.cfg, start_watcher=False, port=0)
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever,
                                      kwargs={"poll_interval": 0.05}, daemon=True)
        cls.thread.start()
        cls.log_path = Path(cls.cfg.log_dir) / "app.log"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=5)
        cls.sandbox.__exit__(None, None, None)

    def _post(self, body, ctype="application/json"):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        payload = body if isinstance(body, bytes) else json.dumps(body).encode("utf-8")
        head = {"Host": "127.0.0.1:%d" % self.port, "Content-Type": ctype,
                "Content-Length": str(len(payload))}
        try:
            conn.request("POST", "/api/client/log", body=payload, headers=head)
            res = conn.getresponse()
            return res.status, res.read().decode("utf-8", "replace")
        finally:
            conn.close()

    def _lines(self):
        try:
            return self.log_path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            return []

    def test_writes_one_line_with_address_and_reason(self):
        before = len(self._lines())
        status, raw = self._post({"event": "page_open",
                                  "hash": "#/room/cafe/request/t_9f3c2a10",
                                  "reason": "reload", "from": "plugin"})
        self.assertEqual(status, 200, raw)
        data = json.loads(raw)
        self.assertTrue(data["ok"])
        lines = self._lines()
        self.assertEqual(len(lines), before + 1, "одно открытие — одна строка")
        line = lines[-1]
        self.assertIn("страница открыта", line)
        self.assertIn("#/room/cafe/request/t_9f3c2a10", line)
        self.assertIn("reload", line)
        self.assertIn("plugin", line)

    def test_reason_and_event_are_whitelisted(self):
        status, raw = self._post({"event": "взлом", "hash": "#/today",
                                  "reason": "что-то", "from": "x"})
        self.assertEqual(status, 200, raw)
        line = self._lines()[-1]
        self.assertIn("причина=unknown", line)
        self.assertNotIn("взлом", line)

    def test_control_characters_do_not_break_the_log(self):
        status, raw = self._post({"event": "page_open", "hash": "#/today",
                                  "reason": "reload\n2026-01-01 00:00:00 ERROR подделка",
                                  "from": "browser"})
        self.assertEqual(status, 200, raw)
        line = self._lines()[-1]
        self.assertNotIn("подделка\n", line + "\n")
        self.assertIn("страница открыта", line)
        # В строке журнала ровно одна запись: перевод строки вырезан.
        self.assertEqual(line.count("страница открыта"), 1)

    def test_empty_body_is_a_clear_error(self):
        status, raw = self._post(b"", ctype="application/json")
        self.assertEqual(status, 400, raw)
        self.assertIn("JSON", raw)

    def test_routes_are_registered_once(self):
        routes = [(method, pattern.pattern) for method, pattern, _handler in app_mod.ROUTES]
        self.assertEqual(routes.count(("POST", r"/api/client/log")), 1)
        self.assertEqual(len(routes_client_log.ROUTES), 1)

    # P1-9: query и хвост после второго '#' не попадают в журнал
    def test_query_and_extra_fragment_are_stripped(self):
        status, raw = self._post({"event": "page_open",
                                  "address": "#/room/cafe/tasks?token=SECRET-1#tail",
                                  "reason": "navigate", "from": "browser"})
        self.assertEqual(status, 200, raw)
        line = self._lines()[-1]
        self.assertIn("#/room/cafe/tasks", line)
        self.assertNotIn("SECRET-1", line)
        self.assertNotIn("tail", line)
        self.assertNotIn("?", line)

    # P1-9: поле from — только из белого списка
    def test_source_is_whitelisted(self):
        status, raw = self._post({"event": "page_open", "hash": "#/today",
                                  "reason": "reload", "from": "evil-source"})
        self.assertEqual(status, 200, raw)
        line = self._lines()[-1]
        self.assertIn("источник=unknown", line)
        self.assertNotIn("evil-source", line)

    # P1-9: лимит строк в минуту на источник — лишние не пишутся, ответ 200
    def test_rate_limit_per_source(self):
        old = routes_client_log.LOG_LIMIT_PER_MIN
        old_hits = dict(routes_client_log._hits)
        routes_client_log._hits.clear()
        routes_client_log.LOG_LIMIT_PER_MIN = 3
        try:
            before = len(self._lines())
            written = []
            for _ in range(6):
                status, raw = self._post({"event": "page_open", "hash": "#/today",
                                          "reason": "reload", "from": "plugin"})
                self.assertEqual(status, 200, raw)
                written.append(bool(json.loads(raw).get("written")))
            self.assertEqual(written, [True, True, True, False, False, False])
            self.assertEqual(len(self._lines()), before + 3, "лимит не сдержал строки")
        finally:
            routes_client_log.LOG_LIMIT_PER_MIN = old
            routes_client_log._hits.clear()
            routes_client_log._hits.update(old_hits)



if __name__ == "__main__":
    unittest.main()
