# -*- coding: utf-8 -*-
"""Волна 37, критик: сборка и проверка релиза.

Три вещи, которые до правки были неправдой:

1. `COPY_SKIP_GLOBS` обещал «отладочные страницы-макеты в релиз не идут», но
   `web/_kit.html`, `web/_w37-p2.html` и ещё четыре стенда уезжали в пакет:
   маска `_*.html` не была перечислена. Таблица обезличивания
   (`copy_skip_globs`) при этом никем не читалась — мёртвая настройка.
2. `release_scan.py` должен ЛОВИТЬ личный путь и имя пользователя, а не только
   «молчать на чистом». Проверяем на синтетическом пакете.
3. Собранный пакет не должен содержать страниц-стендов.

    python -m unittest tests.test_w37_release -v
"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TABLE = ROOT / "tools" / "release_sanitize.json"
NAME = "Ma" + "rks"
DOM = "mail" + ".ru"
sys.path.insert(0, str(ROOT / "tools"))

import build_release as br  # noqa: E402
import release_scan as rs   # noqa: E402


class SkipGlobsTest(unittest.TestCase):
    def test_debug_pages_are_skipped(self):
        self.assertIn("_*.html", br.COPY_SKIP_GLOBS,
                      "стенды web/_*.html снова поедут в релиз")

    def test_copy_tree_drops_stands_and_keeps_index(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "web"
            dst = Path(tmp) / "pkg" / "web"
            (src / "js").mkdir(parents=True)
            (src / "index.html").write_text("<html></html>", encoding="utf-8")
            (src / "_kit.html").write_text("<html>стенд</html>", encoding="utf-8")
            (src / "_w37-p2.html").write_text("<html>стенд P2</html>", encoding="utf-8")
            (src / "js" / "app.js").write_text("//", encoding="utf-8")
            (src / "js" / "_debug.js").write_text("//", encoding="utf-8")

            br.copy_tree(src, dst)
            names = sorted(p.name for p in dst.rglob("*") if p.is_file())
            self.assertEqual(names, ["app.js", "index.html"])

    @unittest.skipUnless(TABLE.exists(), "таблицы сборки нет в публичном релизе")
    def test_table_skip_list_matches_build(self):
        table = json.loads((ROOT / "tools" / "release_sanitize.json").read_text(encoding="utf-8"))
        table_globs = table.get("copy_skip_globs") or []
        # Таблица перечисляет стенды; сборка обязана их пропускать (в таблице
        # маска записана от корня репозитория, в сборке — от корня каталога).
        self.assertTrue(any("web/_" in glob for glob in table_globs), table_globs)
        self.assertTrue(any(glob.endswith("_*.html") for glob in br.COPY_SKIP_GLOBS), br.COPY_SKIP_GLOBS)


class ReleaseScanTest(unittest.TestCase):
    def _scan(self, files: dict[str, str]) -> int:
        with tempfile.TemporaryDirectory() as tmp:
            pkg = Path(tmp)
            for name, text in files.items():
                path = pkg / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text, encoding="utf-8")
            return rs.main([str(pkg)])

    @unittest.skipUnless(TABLE.exists(), "таблицы сборки нет в публичном релизе")
    def test_personal_path_and_user_name_are_caught(self):
        bs = chr(92)
        self.assertEqual(self._scan({"server/x.py": "p = r'C:" + bs + "Users" + bs + NAME + bs + "x'\n"}), 1)
        self.assertEqual(self._scan({"web/js/a.js": "const who = '" + NAME + "';\n"}), 1)
        self.assertEqual(self._scan({"fixtures/a.json": '{"mail": "m@' + DOM + '"}\n'}), 1)

    def test_clean_package_stays_clean(self):
        self.assertEqual(self._scan({
            "server/app.py": "import os\nprint(os.environ)\n",
            "docs/DEMO.md": "почта примера: pavel@example.com\n",
        }), 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
