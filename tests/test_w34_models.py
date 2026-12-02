"""Волна 34, пакет A1: честный счётчик «не на ту модель», имена моделей, preflight.

Что проверяется (Д83 а–г):

1. Единый разбор имени: `:1017`, `-1017`, `провайдер/`, регистр — ОДНА модель; похожие
   имена (`qwen36` / `qwen36v`, `glm-5.3` / `glm-5.3-flash`) — РАЗНЫЕ (тест красный на
   старом коде: тогда `:1017` считался другой моделью).
2. `same_model` / `needs_update` / `sent_of.mismatch` не срабатывают на иное написание —
   значит, сторож не «исправляет» карточку каждый проход (источник 45 pinned и 288 parked
   на живых данных 02.12).
3. Счётчик K1 один на все экраны: деталь задачи (`wrong_model`), `wrong_model_spend`,
   `/api/health.guard.wrong_model` дают одно и то же число; `label_only` в него не входит.
4. Панель расхода (`usage.mismatched`) не считает «не на ту модель» по событиям
   `reclaimed`/`model_override_set` — только по факту чужой модели.
5. Счётчик «вмешательств» в health не включает собственную работу сторожа
   (`pinned`/`parked`/`held`).
6. Preflight ставит модель комнаты ДО запуска: карточка с чужой моделью в `ready`
   получает верную модель, сессии и траты нет.

Фикстуры — нейтральная сфера `cafe`; агенты не запускаются, доска — песочная.
"""
import hashlib
import json
import re
import sqlite3
import sys
import time
import unittest
from unittest import mock
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import server.agent_models as models_mod          # noqa: E402
import server.config as config_mod                # noqa: E402
import server.model_guard as guard                # noqa: E402
import server.thread_usage as thread              # noqa: E402
import server.usage as usage_mod                  # noqa: E402
from tests.test_model_guard_preflight import (    # noqa: E402
    CHEAP, EXPECTED, ROOM, TENANT, WORKER, Base)


class ModelKeyTests(unittest.TestCase):
    """Разбор имени модели: один на весь продукт (agent_models.model_key)."""

    def test_real_spellings_are_one_model(self):
        forms = ["deepseek-v4.1-flash:1017", "deepseek-v4.1-flash",
                 "deepseek/deepseek-v4.1-flash-1017", "DeepSeek-V4.1-Flash",
                 "deepseek-v4.1-flash:latest", "ollama-cloud/deepseek-v4.1-flash:1017"]
        keys = {models_mod.model_key(f) for f in forms}
        self.assertEqual(keys, {"deepseek-v4.1-flash"}, keys)
        for form in forms[1:]:
            self.assertEqual(models_mod.model_key_diff(forms[0], form), "label_only", form)

    def test_similar_names_stay_different(self):
        pairs = [("qwen36", "qwen36v"), ("qwen36", "qwen36av"), ("glm-5.3", "glm-5.3-flash"),
                 ("deepseek-v4.1-flash:1017", "deepseek-v4-pro:1017"),
                 ("claude-sonnet-5-5", "claude-haiku-5-5"),
                 ("claude-sonnet-5-5", "claude-sonnet-5-5-mini")]
        for left, right in pairs:
            self.assertNotEqual(models_mod.model_key(left), models_mod.model_key(right), left)
            self.assertEqual(models_mod.model_key_diff(left, right), "wrong", left)

    def test_provider_prefix_is_not_a_model(self):
        self.assertEqual(models_mod.provider_key("llama.cpp"), models_mod.provider_key("llamacpp"))
        self.assertEqual(models_mod.model_key("openai/gpt-5.2"), "gpt-5.2")


class GuardSpellingTests(Base):
    """Сторож не трогает карточку из-за написания модели (Д83 б)."""

    def test_needs_update_false_for_label_only(self):
        self.select_room_model(model=EXPECTED[1], provider=EXPECTED[0])
        card = {"provider": EXPECTED[0], "model": "deepseek/deepseek-v4.1-flash-1017"}
        want = {"provider": EXPECTED[0], "model": EXPECTED[1]}
        self.assertFalse(guard.needs_update(card, want))
        self.assertTrue(guard.same_model(want, card))
        self.assertTrue(guard.same_name(want, card))

    def test_sent_of_label_only_is_not_mismatch(self):
        self.select_room_model(model=EXPECTED[1], provider=EXPECTED[0])
        cid = self.card(assignee=WORKER, status="running",
                        model="deepseek/deepseek-v4.1-flash-1017", provider=EXPECTED[0])
        con = self.sa.connect()
        try:
            con.execute("INSERT INTO task_runs (task_id, profile, status, started_at, metadata) "
                        "VALUES (?,?,?,?,?)",
                        (cid, WORKER, "running", int(time.time()),
                         json.dumps({"worker_session_id": "sess-label"})))
            con.commit()
        finally:
            con.close()
        self.session(WORKER, "sess-label", "deepseek/deepseek-v4.1-flash-1017",
                     EXPECTED[0], calls=3, tokens_in=1000, tokens_out=100, cost=0.0)
        sent = models_mod.sent_of(self.cfg, self.room(), {"id": cid, "assignee": WORKER},
                                  board=self.room().get("board") or "team")
        self.assertEqual(sent.get("verdict"), "label_only", sent)
        self.assertFalse(sent.get("mismatch"), sent)


class SingleCounterTests(Base):
    """K1: одна цифра «не на ту модель» на всех экранах (Д83 а, г)."""

    def _detail(self, ids) -> dict:
        detail = {"id": ids[0], "tree": [{"id": i} for i in ids]}
        thread.attach(self.cfg, self.room(), detail, ids=ids)
        return detail

    def test_k1_shape_and_same_number_everywhere(self):
        self.select_room_model(model=EXPECTED[1], provider=EXPECTED[0])
        root = self.sa.card(title="Свод по сменам", assignee="", status="triage", tenant=TENANT)
        good = self.card(assignee=WORKER, status="done", parent=root)
        bad = self.card(assignee=WORKER, status="done", parent=root)
        label = self.card(assignee=WORKER, status="done", parent=root)
        rows = ((good, "sess-ok", EXPECTED[1], EXPECTED[0], 4, 1000, 200, 0.01),
                (bad, "sess-bad", CHEAP[1], CHEAP[0], 2, 500, 50, 0.17),
                (label, "sess-label", "deepseek/deepseek-v4.1-flash-1017", EXPECTED[0],
                 1, 300, 30, 0.0))
        con = self.sa.connect()
        try:
            for cid, sid, _m, _p, _c, _i, _o, _cost in rows:
                con.execute("INSERT INTO task_runs (task_id, profile, status, started_at, metadata) "
                            "VALUES (?,?,?,?,?)",
                            (cid, WORKER, "done", int(time.time()),
                             json.dumps({"worker_session_id": sid})))
            con.commit()
        finally:
            con.close()
        for cid, sid, model, provider, calls, tokens_in, tokens_out, cost in rows:
            self.session(WORKER, sid, model, provider, calls=calls,
                         tokens_in=tokens_in, tokens_out=tokens_out, cost=cost)
        detail = self._detail([root, good, bad, label])
        usage = detail["usage"]
        self.assertEqual(set(usage), {"by_model", "total", "by_card"})
        self.assertEqual(set(usage["total"]),
                         {"calls", "input_tokens", "output_tokens", "cache_read_tokens",
                          "cache_write_tokens", "cost_usd"})
        self.assertEqual(usage["total"]["calls"], 7)
        self.assertTrue(usage["by_model"] and "share" in usage["by_model"][0])
        wrong = detail["wrong_model"]
        for key in ("count", "tokens", "cost_usd", "text", "items"):
            self.assertIn(key, wrong)
        # W34 (доводчик): раскладка не скрывает перезапуски; новые поля — добавлением.
        for key in ("wrong", "restarts", "label_only", "by_verdict", "restarts_tokens"):
            self.assertIn(key, wrong)
        self.assertEqual(wrong["count"], 1, wrong)          # label_only не в счётчике
        self.assertEqual(wrong["wrong"], 1, wrong)
        self.assertEqual(wrong["restarts"], 0, wrong)
        self.assertEqual(wrong["items"][0]["verdict"], "wrong")
        wrong_ids = [i["card_id"] for i in wrong["items"] if i["verdict"] == "wrong"]
        self.assertEqual(wrong_ids, [bad])
        self.assertEqual({i["verdict"] for i in wrong["items"]}, {"wrong", "label_only"})
        spend = guard.wrong_model_spend(self.cfg, self.room(), root_id=root)
        self.assertEqual(spend["count"], wrong["count"])
        self.assertEqual(spend["tokens"], wrong["tokens"])
        self.assertAlmostEqual(spend["cost_usd"], wrong["cost_usd"], places=2)
        status, health, _hdr = self.app.dispatch("GET", "/api/health", {}, None)
        self.assertEqual(status, 200, health)
        self.assertEqual(health["guard"]["wrong_model"]["count"], wrong["count"], health["guard"])
        self.assertIn("не на той модели", health["guard"]["wrong_model"]["text"])

    def test_panel_does_not_count_reclaimed_events(self):
        """Старый код считал «попыткой не на той модели» любое событие reclaimed."""
        self.select_room_model(model=EXPECTED[1], provider=EXPECTED[0])
        root = self.sa.card(title="Раскладка смен", assignee="", status="triage", tenant=TENANT)
        cid = self.card(assignee=WORKER, status="done", parent=root)
        con = self.sa.connect()
        try:
            for sid in ("sess-a", "sess-b"):
                self.sa._event(con, cid, "reclaimed", {"session_id": sid})
            con.execute("INSERT INTO task_runs (task_id, profile, status, started_at, metadata) "
                        "VALUES (?,?,?,?,?)",
                        (cid, WORKER, "done", int(time.time()),
                         json.dumps({"worker_session_id": "sess-a"})))
            con.commit()
        finally:
            con.close()
        self.session(WORKER, "sess-a", EXPECTED[1], EXPECTED[0], calls=2,
                     tokens_in=800, tokens_out=80, cost=0.02)
        # фикстуру выключаем: проверяем именно счётчик по факту, а не учебные данные
        with mock.patch.object(usage_mod, "fixture_usage", lambda cfg, rid: None):
            payload = usage_mod.usage(self.cfg, self.room(), root,
                                      detail={"id": root,
                                              "tree": [{"id": root}, {"id": cid}]},
                                      rec={"root_id": root})
        self.assertEqual(payload["mismatched"]["attempts"], 0, payload["mismatched"])
        self.assertEqual(payload["wasted"]["attempts"], 0, payload["wasted"])
        self.assertEqual(payload["source"], "none", payload.get("warnings"))

    def test_incidents_counter_is_honest(self):
        """«Вмешательств за 7 дней» — карточки с реальным случаем, не пины и не паузы.

        W34-F1: `parked` — настоящий случай (карточка уже шла на чужой модели), поэтому
        карточка `t_000000aa` входит в счётчик; повторы не раздувают число карточек.
        """
        self.select_room_model()
        now = int(time.time())
        for kind in ("pinned", "pinned", "parked", "held", "released"):
            guard.incident(self.cfg, ROOM, kind, card_id="t_000000aa", at=now)
        guard.incident(self.cfg, ROOM, "fixed", card_id="t_000000bb", at=now)
        self.assertEqual(guard.incidents_count(self.cfg, ROOM), 2)
        self.assertEqual(guard.incidents_count(self.cfg, ROOM, kinds=()), 2)
        self.assertEqual(guard.incidents_count(self.cfg, ROOM, kinds=("stopped",)), 0)
        data = guard.incidents_breakdown(self.cfg, [self.room()], now=now)
        self.assertEqual(data["count"], 2)
        self.assertEqual(data["attempts"], 2)     # parked + fixed, без pinned/held/released
        self.assertEqual(data["by_kind"].get("parked"), 1)

    def test_incidents_text_explains_354_to_21(self):
        """Подпись объясняет состав живого счётчика: карточки + попытки, не голая цифра."""
        data = {"count": 21, "attempts": 354, "total": 354, "service": 333,
                "by_kind": {"parked": 288, "pinned": 45, "fixed": 20, "reclaimed": 1}}
        text = guard.incidents_text(data)
        for part in ("за 7 дней: 21", "попыток: 354", "исправлено до запуска: 20",
                     "снято с чужой модели: 1", "Ещё 333",
                     "удержано после чужой модели: 288", "назначена модель: 45"):
            self.assertIn(part, text)
        self.assertNotIn("за 7 дней: 354", text)


class PreflightBeforeSpendTests(Base):
    """Модель ставится ДО запуска: чужой модели не тратится ни одного токена (Д83 в)."""

    def test_ready_card_gets_room_model_without_session(self):
        self.select_room_model(model=EXPECTED[1], provider=EXPECTED[0])
        cid = self.card(assignee=WORKER, status="ready", model=CHEAP[1], provider=CHEAP[0])
        out = guard.preflight(self.cfg, self.room())
        self.assertIn(cid, out["pinned"], out)
        row = self.sb.one("SELECT model_override, provider_override FROM tasks WHERE id = ?",
                          (cid,))
        self.assertEqual(str(row["model_override"]), EXPECTED[1])
        self.assertEqual(str(row["provider_override"]), EXPECTED[0])
        runs = self.sb.one("SELECT COUNT(*) AS n FROM task_runs WHERE task_id = ?", (cid,))
        self.assertEqual(int(runs["n"]), 0, "карточка успела запуститься до правки модели")
        spend = guard.wrong_model_spend(self.cfg, self.room())
        self.assertEqual(spend["count"], 0, spend)      # траты не было — и счётчика нет

    def test_label_only_card_is_not_repinned(self):
        """`:1017` в карточке и без него в комнате — ОДНА модель: пина и инцидента нет."""
        self.select_room_model(model="deepseek-v4.1-flash", provider=EXPECTED[0])
        cid = self.card(assignee=WORKER, status="ready",
                        model="deepseek-v4.1-flash:1017", provider=EXPECTED[0])
        self.shim.calls.clear()
        out = guard.preflight(self.cfg, self.room())
        self.assertNotIn(cid, out["pinned"], out)
        self.assertEqual([c for c in self.shim.calls if c and "set-model" in c], [])
        self.assertEqual(guard.incidents_count(self.cfg, ROOM), 0)

    def test_running_on_wrong_model_is_stopped_once(self):
        """Настоящая чужая модель ловится и останавливается один раз, попытка закрыта."""
        self.select_room_model(model=EXPECTED[1], provider=EXPECTED[0])
        cid = self.card(assignee=WORKER, status="running")
        con = self.sa.connect()
        try:
            con.execute("INSERT INTO task_runs (task_id, profile, status, started_at, metadata) "
                        "VALUES (?,?,?,?,?)",
                        (cid, WORKER, "running", int(time.time()) - 60,
                         json.dumps({"worker_session_id": "sess-wrong"})))
            con.commit()
        finally:
            con.close()
        self.session(WORKER, "sess-wrong", CHEAP[1], CHEAP[0], calls=2,
                     tokens_in=400, tokens_out=40, cost=0.05)
        out = guard.preflight(self.cfg, self.room())
        self.assertIn(cid, out["reclaimed"], out)
        state = json.loads((Path(self.cfg.state_dir) / ROOM / "model_guard.json")
                           .read_text("utf-8"))
        self.assertIn("sess-wrong", state.get("attempts") or {}, state.get("attempts"))
        self.assertEqual(guard.incidents_count(self.cfg, ROOM), 1)
        out2 = guard.preflight(self.cfg, self.room())
        self.assertNotIn(cid, out2["reclaimed"], "второй остановки быть не должно")


class RestartWasteAndPerfTests(Base):
    """Волна 34, доводчик: перезапуски видны, числа совпадают, повтор дешёвый."""

    def _detail(self, ids) -> dict:
        detail = {"id": ids[0], "tree": [{"id": i} for i in ids]}
        thread.attach(self.cfg, self.room(), detail, ids=ids)
        return detail

    def test_restart_waste_is_visible_and_counted(self):
        """Карточку запускали дважды — это видно и входит в счётчик, но не как `wrong`."""
        self.select_room_model(model=EXPECTED[1], provider=EXPECTED[0])
        root = self.sa.card(title="Смены", assignee="", status="triage", tenant=TENANT)
        cid = self.card(assignee=WORKER, status="done", parent=root)
        con = self.sa.connect()
        try:
            for sid, status in (("sess-first", "reclaimed"), ("sess-again", "done")):
                con.execute("INSERT INTO task_runs (task_id, profile, status, started_at, metadata) "
                            "VALUES (?,?,?,?,?)",
                            (cid, WORKER, status, int(time.time()),
                             json.dumps({"worker_session_id": sid})))
            con.commit()
        finally:
            con.close()
        self.session(WORKER, "sess-first", EXPECTED[1], EXPECTED[0], calls=2,
                     tokens_in=1000, tokens_out=100, cost=0.01)
        self.session(WORKER, "sess-again", EXPECTED[1], EXPECTED[0], calls=1,
                     tokens_in=300, tokens_out=30, cost=0.01)
        detail = self._detail([root, cid])
        wrong = detail["wrong_model"]
        self.assertEqual(wrong["count"], 1, wrong)       # карточка одна, не два прогона
        self.assertEqual(wrong["wrong"], 0, wrong)       # чужой модели не было
        self.assertEqual(wrong["restarts"], 1, wrong)    # а перезапуск не скрыт
        self.assertEqual([i["verdict"] for i in wrong["items"]], ["restart_waste"])
        self.assertIn("повторных запусков", wrong["text"])
        self.assertIn("не на той модели", wrong["text"])
        spend = guard.wrong_model_spend(self.cfg, self.room(), root_id=root)
        self.assertEqual(spend["count"], 1, spend)
        self.assertEqual(spend["wrong"], 0, spend)
        self.assertEqual(spend["restarts"], 1, spend)
        # Перезапуск не скрыт и на других экранах: health и «Проверки системы».
        thread.refresh_health(self.cfg, self.app._rooms())
        status, health, _h = self.app.dispatch("GET", "/api/health", {}, None)
        self.assertEqual(status, 200, health)
        hwrong = health["guard"]["wrong_model"]
        self.assertEqual(hwrong["count"], 1, hwrong)
        self.assertEqual(hwrong["wrong"], 0, hwrong)
        self.assertEqual(hwrong["restarts"], 1, hwrong)

    def test_same_number_in_task_health_and_checks(self):
        """Деталь, `/api/health` и «Проверки системы» — одно число одного источника."""
        self.select_room_model(model=EXPECTED[1], provider=EXPECTED[0])
        now = int(time.time())
        for kind in ("parked", "parked", "pinned", "fixed", "reclaimed"):
            guard.incident(self.cfg, ROOM, kind, card_id="t_000000aa", at=now)
        root = self.sa.card(title="Смены", assignee="", status="triage", tenant=TENANT)
        good = self.card(assignee=WORKER, status="done", parent=root)
        bad = self.card(assignee=WORKER, status="done", parent=root)
        label = self.card(assignee=WORKER, status="done", parent=root)
        rows = ((good, "sess-ok", EXPECTED[1], EXPECTED[0], 1, 100, 10, 0.01),
                (bad, "sess-bad", CHEAP[1], CHEAP[0], 2, 500, 50, 0.17),
                (label, "sess-label", "deepseek/deepseek-v4.1-flash-1017",
                 EXPECTED[0], 1, 300, 30, 0.0))
        con = self.sa.connect()
        try:
            for cid, sid, _m, _p, _c, _i, _o, _cost in rows:
                con.execute("INSERT INTO task_runs (task_id, profile, status, started_at, metadata) "
                            "VALUES (?,?,?,?,?)",
                            (cid, WORKER, "done", now,
                             json.dumps({"worker_session_id": sid})))
            con.commit()
        finally:
            con.close()
        for cid, sid, model, provider, calls, tokens_in, tokens_out, cost in rows:
            self.session(WORKER, sid, model, provider, calls=calls,
                         tokens_in=tokens_in, tokens_out=tokens_out, cost=cost)
        detail = self._detail([root, good, bad, label])
        wrong = detail["wrong_model"]
        thread.refresh_health(self.cfg, self.app._rooms())
        status, health, _h = self.app.dispatch("GET", "/api/health", {}, None)
        self.assertEqual(status, 200, health)
        hwrong = health["guard"]["wrong_model"]
        status, report, _h = self.app.dispatch("GET", "/api/diagnostics", {}, None)
        self.assertEqual(status, 200, report)
        check = [i for i in report.get("checks") or [] if i.get("id") == "model_guard"][0]
        dwrong = check.get("wrong_model") or {}
        for field in ("count", "tokens", "wrong", "restarts"):
            self.assertEqual(hwrong.get(field), wrong.get(field),
                             "health.%s ≠ детали" % field)
            self.assertEqual(dwrong.get(field), wrong.get(field),
                             "Проверки системы.%s ≠ детали" % field)
        self.assertEqual(hwrong.get("text"), wrong.get("text"))
        # Счётчик вмешательств: 1 КАРТОЧКА (t_aa: parked×2 + fixed + reclaimed), 4 попытки;
        # pinned — служебное событие, в честный счётчик не входит.
        self.assertEqual(health["guard"]["incidents_7d"], 1, health["guard"])
        self.assertEqual((health["guard"]["incidents"] or {}).get("total"), 5,
                         health["guard"])
        self.assertEqual((health["guard"]["incidents"] or {}).get("attempts"), 4,
                         health["guard"])
        self.assertIn("Ещё 1", health["guard"]["incidents_text"])
        self.assertIn("удержано после чужой модели", health["guard"]["incidents_text"])
        self.assertIn("назначена модель", health["guard"]["incidents_text"])

    def test_health_reads_ready_snapshot_without_recompute(self):
        """После снимка health не зовёт room_summary: занятая доска его не ждёт."""
        self.select_room_model()
        thread.refresh_health(self.cfg, self.app._rooms())
        with mock.patch.object(thread, "room_summary",
                               side_effect=AssertionError("health считал в запросе")):
            started = time.monotonic()
            status, health, _h = self.app.dispatch("GET", "/api/health", {}, None)
            elapsed = time.monotonic() - started
        self.assertEqual(status, 200, health)
        self.assertLess(elapsed, 1.0, "health с готовым снимком %.2f с" % elapsed)

    def test_cold_health_returns_pending_without_blocking(self):
        """Холодный старт: «считается…» за < 1 с, расчёт — в фоне."""
        self.select_room_model()
        thread.reset_cache()
        try:
            thread._health_file(self.cfg).unlink()
        except OSError:
            pass
        old = thread.HEALTH_WAIT
        with mock.patch.object(thread, "room_summary",
                               side_effect=lambda *a, **k: time.sleep(1.5) or {}):
            started = time.monotonic()
            status, health, _h = self.app.dispatch("GET", "/api/health", {}, None)
            elapsed = time.monotonic() - started
        self.assertEqual(status, 200, health)
        # 1,5 с на комнату × 3 комнаты = 4,5 с, если бы health считал в запросе;
        # порог с запасом на tracemalloc/загруженную машину, но всё ещё «не ждёт расчёт».
        self.assertLess(elapsed, 2.5, "health ждал расчёт %.2f с" % elapsed)
        wrong = health["guard"]["wrong_model"]
        self.assertTrue(wrong.get("pending"), wrong)
        self.assertIn("Считается", wrong.get("text") or "")
        self.assertEqual(thread.HEALTH_WAIT, old)

    def test_repeated_detail_call_does_not_recompute(self):
        """Второй опрос задачи (раз в 5 с) — из кэша, без чтения доски и state.db."""
        self.select_room_model(model=EXPECTED[1], provider=EXPECTED[0])
        root = self.sa.card(title="Смены", assignee="", status="triage", tenant=TENANT)
        cid = self.card(assignee=WORKER, status="done", parent=root)
        con = self.sa.connect()
        try:
            con.execute("INSERT INTO task_runs (task_id, profile, status, started_at, metadata) "
                        "VALUES (?,?,?,?,?)",
                        (cid, WORKER, "done", int(time.time()),
                         json.dumps({"worker_session_id": "sess-cache"})))
            con.commit()
        finally:
            con.close()
        self.session(WORKER, "sess-cache", EXPECTED[1], EXPECTED[0], calls=1,
                     tokens_in=100, tokens_out=10, cost=0.01)
        ids = [root, cid]
        first = thread.summarize(self.cfg, self.room(), ids)
        with mock.patch.object(thread, "_rows",
                               side_effect=AssertionError("повторный расчёт")):
            started = time.monotonic()
            second = thread.summarize(self.cfg, self.room(), ids)
            elapsed = time.monotonic() - started
        self.assertEqual(first["wrong_model"]["count"], second["wrong_model"]["count"])
        self.assertLess(elapsed, 0.1, "повторный вызов %.3f с" % elapsed)
        # Отпечаток изменился (доска/state.db) — кэш обязан пересчитать, а не отдать старое.
        entry = thread._CACHE[(str(self.cfg.data_dir), ROOM, tuple(ids))]
        entry["at"] = time.time() - thread.CACHE_TTL - 1
        with mock.patch.object(thread, "_signal_tuple", return_value=(("changed",),)), \
                mock.patch.object(thread, "_rows",
                                  side_effect=AssertionError("кэш не проверил отпечаток")):
            self.assertFalse(thread._cache_entry_ok(self.cfg, self.room(), entry),
                             ("кэш считает старый отпечаток свежим", entry.get("signals")))
            with self.assertRaises(AssertionError):
                thread.summarize(self.cfg, self.room(), ids)


class RealConfigSpellingTests(unittest.TestCase):
    """Регрессия на реальных формах написания моделей из конфигурации (только чтение)."""

    def _files(self) -> list:
        home = Path(config_mod.real_hermes_home())
        files = [home / "config.yaml"]
        try:
            files += sorted((home / "profiles").glob("*/config.yaml"))
        except OSError:
            pass
        return [p for p in files if p.is_file()]

    def test_config_models_do_not_collapse(self):
        files = self._files()
        if len(files) < 2:
            self.skipTest("конфигов профилей нет — сверять нечего")
        before = {str(p): hashlib.sha256(p.read_bytes()).hexdigest() for p in files}
        raws = set()
        for path in files:
            try:
                info = models_mod._defaults_of(path.read_text(encoding="utf-8"))
            except (OSError, UnicodeDecodeError):
                continue
            model = str(info.get("model") or "").strip()
            if model:
                raws.add(model)
        self.assertGreaterEqual(len(raws), 2, raws)

        def canon(value) -> str:
            text = " ".join(str(value or "").strip().lower().split())
            if "/" in text:
                text = text.split("/", 1)[1].strip()
            if text.endswith(":latest"):
                text = text[:-len(":latest")].strip()
            text = re.sub(r"(?::\d{1,8}|-\d{4})$", "", text).strip()
            return text

        # Одно и то же имя, записанное по-разному, — один ключ; РАЗНЫЕ модели — разные.
        groups: dict = {}
        for raw in sorted(raws):
            groups.setdefault(canon(raw), set()).add(models_mod.model_key(raw))
        for base, keys in groups.items():
            self.assertEqual(len(keys), 1, "%s → разные ключи %s" % (base, keys))
            self.assertEqual(next(iter(keys)),
                             models_mod.MODEL_ALIASES.get(base, base), base)

        def same_by_alias(left: str, right: str) -> bool:
            return (models_mod.MODEL_ALIASES.get(left) == right
                    or models_mod.MODEL_ALIASES.get(right) == left)

        bases = sorted(groups)
        for i, left in enumerate(bases):
            for right in bases[i + 1:]:
                self.assertNotEqual(groups[left], groups[right],
                                    "разные модели склеились: %r и %r" % (left, right))
                if not same_by_alias(left, right):
                    self.assertEqual(models_mod.model_key_diff(left, right), "wrong",
                                     "%s и %s — разные модели" % (left, right))
        # Конфиги только читались.
        after = {str(p): hashlib.sha256(p.read_bytes()).hexdigest() for p in files}
        self.assertEqual(before, after, "конфиг изменился при чтении")


if __name__ == "__main__":
    unittest.main()
