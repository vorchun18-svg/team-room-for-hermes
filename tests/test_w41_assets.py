# -*- coding: utf-8 -*-
"""Волна 41 (1.19.0): версия клиентских ассетов в адресе и без кеша в <webview>.

Проверяется без сети и моделей:

* `asset_version()` берёт версию из единственного источника — файла `VERSION`;
* `serve_static()` отдаёт `index.html`, где все локальные `css/...` и `js/...`
  получили `?v=<версия>`, а в `<head>` стоит `<meta name="asset-version">`;
* смена версии меняет адреса ассетов (старый JS/CSS не застревает в кеше);
* JS/CSS отдаются с `Cache-Control: no-store`, HTML — `no-cache`;
* мусорная версия HTML не портит.

    python -m unittest tests.test_w41_assets -v
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import server.config as config_mod      # noqa: E402
import server.http_util as http_util    # noqa: E402

WEB = ROOT / "web"


class AssetVersionTest(unittest.TestCase):
    def test_version_from_version_file(self):
        expected = (ROOT / "VERSION").read_text(encoding="utf-8").strip()
        self.assertEqual(config_mod.VERSION, expected)
        self.assertEqual(http_util.asset_version(), expected)

    def test_index_urls_carry_version(self):
        code, body, ctype, headers = http_util.serve_static(WEB, "/")
        self.assertEqual(code, 200)
        self.assertIn("text/html", ctype)
        html = body.decode("utf-8")
        version = http_util.asset_version()
        self.assertIn('href="css/tokens.css?v=' + version + '"', html)
        self.assertIn('src="js/app.js?v=' + version + '"', html)
        self.assertIn('<meta name="asset-version" content="' + version + '">', html)
        self.assertNotIn('css/tokens.css"', html)
        self.assertNotIn('js/app.js"', html)

    def test_version_change_changes_urls(self):
        html = '<html><head><link rel="stylesheet" href="css/base.css"></head>' \
               '<body><script type="module" src="js/app.js"></script></body></html>'
        a = http_util.version_html_assets(html, "1.19.0")
        b = http_util.version_html_assets(html, "1.19.1")
        self.assertIn('href="css/base.css?v=1.19.0"', a)
        self.assertIn('src="js/app.js?v=1.19.0"', a)
        self.assertIn('href="css/base.css?v=1.19.1"', b)
        self.assertNotIn("1.19.0", b)
        self.assertIn('content="1.19.0"', a)

    def test_garbage_version_leaves_html_alone(self):
        html = '<html><head></head><body><script src="js/app.js"></script></body></html>'
        self.assertEqual(http_util.version_html_assets(html, ""), html)
        self.assertEqual(http_util.version_html_assets(html, '1.0"><script>'), html)

    def test_serve_static_uses_config_version(self):
        with mock.patch.object(config_mod, "VERSION", "9.9.9-test"):
            code, body, _ctype, _headers = http_util.serve_static(WEB, "/")
        self.assertEqual(code, 200)
        html = body.decode("utf-8")
        self.assertIn("?v=9.9.9-test", html)
        self.assertIn('content="9.9.9-test"', html)

    def test_js_css_no_store_html_no_cache(self):
        _code, _body, _ctype, html_headers = http_util.serve_static(WEB, "/")
        self.assertEqual(html_headers.get("Cache-Control"), "no-cache")
        for rel in ("js/app.js", "js/views/usage-table.js", "css/tokens.css"):
            code, _body, _ctype, headers = http_util.serve_static(WEB, "/" + rel)
            self.assertEqual(code, 200, rel)
            self.assertEqual(headers.get("Cache-Control"), "no-store", rel)


if __name__ == "__main__":
    unittest.main()
