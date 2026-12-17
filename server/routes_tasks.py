"""HTTP-слой канбана задач комнаты (W30-D1): ``GET /api/rooms/{room}/tasks``.

Правила стадий, строки и счётчики — ``server/tasks_board.py``; принятие,
паспорт и заморозка — ``server/passports.py``. Здесь только сбор данных из уже
существующих чтений приложения:

* реестр комнаты (``self._records``) — какие задачи есть;
* доска (``engine_read.today_states``) — статус и признак принятия;
* сводка запроса (``self._summary``) — название, прогресс, подпись;
* пункты «ждёт вас» — ТОТ ЖЕ расчёт, что на странице запроса и на экране
  «Сегодня» (``routes_today.LiveSources.waiting``): число пунктов на доске и на
  странице обязано совпадать, второго счёта нет.

Подключение — одной строкой в ``server/app.py``::

    from server.routes_tasks import install_tasks_routes
    install_tasks_routes(App, ROUTES)
"""
from __future__ import annotations

import copy
import re as _re
import time

try:  # пакетный и «плоский» импорт
    from . import passports as passports_mod
    from . import projects as projects_mod
    from . import read_cache as cache_mod
    from . import tasks_board as board_mod
    from .app_common import err
except ImportError:  # pragma: no cover
    import passports as passports_mod        # type: ignore
    import projects as projects_mod          # type: ignore
    import read_cache as cache_mod           # type: ignore
    import tasks_board as board_mod          # type: ignore
    from app_common import err               # type: ignore

ROUTES = [
    ("GET", r"/api/rooms/(?P<room_id>[a-z][a-z0-9_-]{1,31})/tasks", "h_room_tasks"),
]


class TasksRoutes:
    """Методы ``App`` для канбана задач комнаты."""

    def _tasks_waiting(self, room: dict) -> dict:
        """``{root_id: [пункты]}`` — один расчёт на комнату (страница = доска).

        Источник — ``routes_today.LiveSources.waiting``: он уже умеет дешёвый
        отбор (``engine_read.waiting_candidates``) и отдаёт только пункты с
        действием. Нет модуля/сбой — пустой словарь: доска покажет задачи без
        числа пунктов, но не упадёт.
        """
        try:
            from . import routes_today as today_routes
        except ImportError:  # pragma: no cover
            import routes_today as today_routes      # type: ignore
        try:
            found = today_routes.LiveSources(self).waiting(room)
        except Exception:  # noqa: BLE001 - пункты вторичны для доски
            return {}
        return found if isinstance(found, dict) else {}

    def _tasks_summary(self, room: dict, rec: dict) -> dict:
        """Сводка запроса; любой сбой чтения — «сводки нет», карточка остаётся."""
        root_id = str(rec.get("root_id") or "")
        if not root_id:
            return {}
        try:
            return self._summary(room, root_id, rec.get("extra_cards"),
                                 rec.get("critic"), rec.get("answers")) or {}
        except Exception:  # noqa: BLE001 - одна карточка не валит доску
            return {}

    def h_room_tasks(self, query, body, room_id):
        """``GET /api/rooms/{room}/tasks`` — доска задач комнаты (контракт §3).

        W31-A1 (дефекты 17/20): ответ кэшируется по отпечатку доски
        (``server/read_cache.py``). Пока на доске не появилось ни одного события
        (кроме heartbeat), ни комментария, ни нового прогона и файлы состояния
        комнаты не менялись — отдаём собранный ранее ответ. Любое изменение
        статуса, ответ на вопрос или новая задача меняют отпечаток, поэтому
        устаревшее не отдаётся.
        """
        room_id = str(room_id or "")
        if not room_id:
            raise err(400, "Не передана комната", field="room")
        room = self._room(room_id)
        board = room.get("board") or self.board
        records = [rec for rec in self._records(room_id)
                   if isinstance(rec, dict) and rec.get("root_id")]
        try:
            mark = cache_mod.fingerprint(self.cfg, room, records, board)
        except Exception as exc:  # noqa: BLE001 - кэш вторичен, доска важнее
            self.log.warning("доска задач %s: отпечаток недоступен: %s" % (room_id, exc))
            mark = ""
        if mark:
            hit = cache_mod.lookup("room_tasks", room_id, mark)
            if hit is not None:
                # Копия: обработчики/тесты не должны менять закэшированный ответ.
                return 200, copy.deepcopy(hit), {"Cache-Control": "no-store"}
        root_records = [rec for rec in records
                        if str(rec.get("kind") or "root") not in ("subtask", "service")]
        root_ids = [str(rec["root_id"]) for rec in root_records]
        try:
            entries = projects_mod.task_board_entries(self.cfg, room, root_ids) or {}
        except Exception as exc:  # noqa: BLE001 - подзадачи вторичны для доски
            self.log.warning("доска задач %s: подзадачи недоступны: %s" % (room_id, exc))
            entries = {"roots": {}, "nodes": {}, "orphans": []}
        # K2/Д115: рабочие подзадачи (в т.ч. сироты) — полноценные задачи комнаты:
        # если их нет в реестре, добавляем строку с данными доски.
        known_ids = {str(rec.get("root_id") or "") for rec in records}
        children_map: dict = {}
        kinds: dict = {}
        for rid, node in (entries.get("nodes") or {}).items():
            if rid and rid not in known_ids:
                task = node if isinstance(node, dict) else {}
                records.append({"root_id": rid, "title": task.get("title") or rid, "text": "",
                                "created_at": int(task.get("created_at") or 0),
                                "kind": "subtask", "extra_cards": [], "critic": False,
                                "adopted": False, "ingested": {}, "retargeted": False})
                known_ids.add(rid)
            kinds[rid] = "subtask"
        for rec in records:
            rid = str(rec.get("root_id") or "")
            if rid and rid not in kinds:
                kinds[rid] = ("subtask" if str(rec.get("kind") or "") == "subtask" else "root")
        # W38 крит-фикс: сначала пересчитать «ждёт вас» (это обновляет состояние
        # привратника вопросов), потом сводки — иначе open_counts в строке доски
        # считались по старому состоянию привратника.
        waiting = self._tasks_waiting(room)
        summaries: dict = {}
        for rec in records:
            rid = str(rec.get("root_id") or "")
            if rid:
                summaries[rid] = self._tasks_summary(room, rec)
        all_ids = [str(rec["root_id"]) for rec in records if rec.get("root_id")]
        states: dict = {}
        if all_ids:
            try:
                found = self.call("engine_read", "today_states", ((self.cfg, board, all_ids), {}))
                states = found if isinstance(found, dict) else {}
            except Exception as exc:  # noqa: BLE001 - доска без статусов, но с задачами
                self.log.warning("доска задач %s: статусы недоступны: %s" % (room_id, exc))
                states = {}
        try:
            accepted = passports_mod.accepted_ids(self.cfg, room)
        except Exception as exc:  # noqa: BLE001 - отметка вторична
            self.log.warning("доска задач %s: принятые недоступны: %s" % (room_id, exc))
            accepted = set()
        try:
            work_marks_map = board_mod.work_marks(self.cfg, room_id)
        except Exception:  # noqa: BLE001
            work_marks_map = {}
        try:
            review_marks_map = board_mod.review_marks(self.cfg, room_id)
        except Exception:  # noqa: BLE001
            review_marks_map = {}
        links_map: dict = {}
        for rid, node in (entries.get("nodes") or {}).items():
            if not rid:
                continue
            parent = node.get("parent_id") if isinstance(node, dict) else None
            links_map[rid] = {"parent": parent, "children": []}
            if parent:
                links_map.setdefault(str(parent), {"parent": None, "children": []})["children"].append(rid)
        for rid, root in (entries.get("roots") or {}).items():
            subtasks = (root or {}).get("subtasks") or []
            links_map.setdefault(rid, {"parent": None, "children": []})["children"] = [
                str(s.get("id")) for s in subtasks if isinstance(s, dict) and s.get("id")]
            # счётчики детей для корня — по всем подзадачам (K2)
        lifecycle_map: dict = {}
        for rec in records:
            rid = str(rec.get("root_id") or "")
            if not rid:
                continue
            summary = summaries.get(rid) or {}
            state = states.get(rid) if isinstance(states.get(rid), dict) else {}
            status = str(summary.get("status") or state.get("status") or "")
            archived = (bool(summary.get("archived")) or status == "archived"
                        or str(state.get("status") or "") == "archived")
            is_root = kinds.get(rid) != "subtask"
            root_entry = (entries.get("roots") or {}).get(rid) if is_root else {}
            subtasks = (root_entry or {}).get("subtasks") or []
            if not is_root:
                # для подзадачи дети — из её поддерева (если есть)
                subtasks = [s for s in (entries.get("nodes") or {}).values()
                            if isinstance(s, dict) and s.get("parent_id") == rid]
            open_counts = dict(summary.get("open_counts") or {}) \
                if isinstance(summary.get("open_counts"), dict) else {}
            witems = waiting.get(rid) or []
            if is_root:
                wcnt = {"questions": 0, "decisions": 0, "actions": 0, "limits": 0}
                for it in witems:
                    if not isinstance(it, dict):
                        continue
                    k = str(it.get("kind") or "")
                    if k == "question":
                        wcnt["questions"] += 1
                    elif k == "decision":
                        wcnt["decisions"] += 1
                    elif k == "limit":
                        wcnt["limits"] += 1
                    elif k in ("action", "blocked"):
                        wcnt["actions"] += 1
                if rid in waiting:
                    # Точный расчёт страницы (после привратника K3): заменяем сырые
                    # счётчики сводки, где отвеченные/скрытые вопросы ещё видны.
                    for key in ("questions", "decisions", "actions", "limits"):
                        open_counts[key] = wcnt[key]
                else:
                    for key in ("questions", "decisions", "actions", "limits"):
                        if wcnt[key]:
                            open_counts[key] = max(int(open_counts.get(key) or 0), wcnt[key])
                blocked_kids = sum(1 for s in subtasks if isinstance(s, dict)
                                   and s.get("blocked"))
                if blocked_kids:
                    open_counts["actions"] = max(int(open_counts.get("actions") or 0), blocked_kids)
                lc = board_mod.lifecycle(
                    self.cfg, room, rid, status=status, accepted=rid in accepted, archived=archived,
                    open_counts=open_counts, work_mark=rid in work_marks_map,
                    review_mark=rid in review_marks_map, children=subtasks, kind="root")
            else:
                sub_open = {"actions": 1} if str(state.get("status") or status) == "blocked" else {}
                lc = board_mod.lifecycle(
                    self.cfg, room, rid, status=status, accepted=rid in accepted, archived=archived,
                    waiting=witems or None, open_counts=sub_open or None,
                    work_mark=rid in work_marks_map, review_mark=rid in review_marks_map,
                    children=subtasks, kind="subtask")
            if is_root:
                lc["lead_summary"] = projects_mod.lead_summary_for(subtasks)
                lc["children_count"] = len(subtasks)
                sm = projects_mod.subtasks_summary(subtasks)
                children_map[rid] = {"done": sm["done"], "blocked": sm["blocked"]}
            else:
                lc["children_count"] = len(subtasks)
                children_map[rid] = board_mod._children_counts(subtasks)
            try:
                lc["waiting_total"] = sum(int(v or 0) for v in
                                          (lc.get("conditions", {}).get("open") or {}).values())
            except Exception:  # noqa: BLE001
                lc["waiting_total"] = 0
            lifecycle_map[rid] = lc
        rows = board_mod.build_rows(
            records, states=states, accepted=accepted, waiting=waiting,
            links_map=links_map, work_marks_map=work_marks_map,
            review_marks_map=review_marks_map, lifecycle_map=lifecycle_map,
            kinds=kinds, children_map=children_map,
            summary_of=lambda rec: summaries.get(str(rec.get("root_id") or "")) or {})
        payload = board_mod.payload(room_id, rows)
        if mark:
            # Отпечаток считается ДО сборки: событие, пришедшее во время сборки,
            # попадёт в следующую проверку и запись не «залипнет» устаревшей.
            cache_mod.store("room_tasks", room_id, mark, payload)
        return 200, payload, {"Cache-Control": "no-store"}


def install_tasks_routes(app_cls, routes: list) -> None:
    """Подключить доску задач к ``App``: методы + строки таблицы маршрутов."""
    for name, value in vars(TasksRoutes).items():
        if name.startswith("__") or not callable(value):
            continue
        setattr(app_cls, name, value)
    existing = {(method, pattern) for method, pattern, _handler in routes}
    for method, pattern, handler in ROUTES:
        if (method, pattern) in existing:
            continue
        routes.append((method, _re.compile(pattern), handler))
