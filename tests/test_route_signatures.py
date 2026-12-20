# -*- coding: utf-8 -*-
"""Страж маршрутов: имена групп в адресе должны совпадать с параметрами обработчика.

Ловит класс ошибок «TypeError: h_x() got an unexpected keyword argument» на живом
запросе (так упал /api/rooms/{id}/usage в 1.18.0: группа `room`, а параметр `room_id`).
    python -m unittest tests.test_route_signatures -v
"""
from __future__ import annotations

import inspect
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


class RouteSignatureTest(unittest.TestCase):
    def test_every_route_group_matches_handler_parameters(self):
        import server.app as app_mod
        app_cls = app_mod.App
        problems = []
        for method, pattern, handler in app_mod.ROUTES:
            func = getattr(app_cls, handler, None)
            if func is None:
                problems.append("%s %s: нет обработчика %s" % (method, pattern.pattern, handler))
                continue
            params = inspect.signature(func).parameters
            accepts_kwargs = any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values())
            if accepts_kwargs:
                continue
            names = set(params) - {"self"}
            for group in pattern.groupindex:
                if group not in names:
                    problems.append("%s %s: группа «%s» не принята %s(%s)" % (
                        method, pattern.pattern, group, handler, ", ".join(sorted(names))))
        self.assertEqual(problems, [], "\n" + "\n".join(problems))


if __name__ == "__main__":
    unittest.main()
