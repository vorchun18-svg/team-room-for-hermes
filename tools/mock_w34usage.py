# -*- coding: utf-8 -*-
"""W34-E — расход задачи и «не та модель» (Д75), контракт K1 волны 34.

Серверный пакет A1 собирает эти данные из `state.db` (один источник счётчика на
все экраны). Клиент E строится по контракту, поэтому мок обязан отдавать ровно
его формы:

* ``usage`` в детали задачи ``GET /api/requests/{id}``:
  ``{by_model: [{provider, model, label, calls, input_tokens, output_tokens,
  cache_read_tokens, cache_write_tokens, cost_usd, share}],
  total: {calls, input_tokens, output_tokens, cache_read_tokens,
  cache_write_tokens, cost_usd},
  by_card: [{card_id, title, profile, model, calls, tokens, cost_usd}]}``
  — ``by_card`` топ-10 по стоимости, ``share`` 0..1 по токенам;
* ``wrong_model``: ``{count, tokens, cost_usd, text, items: [{card_id, title,
  profile, expected{provider,model,reasoning}, actual{provider,model}, calls,
  tokens, cost_usd, at, verdict, reason}]}``, где ``verdict`` —
  ``wrong`` (реально чужая модель), ``restart_waste`` (карточку перезапускали)
  или ``label_only`` (расхождение только в написании, в счётчик НЕ входит).

Итоги мок считает сам из ``by_model`` — как сервер: сумма строк обязана совпадать
с итоговой строкой, иначе таблица врёт.

Старый путь тоже живой: ``GET /api/requests/{id}/usage`` отдаёт прежнюю форму
(``line``/``tokens``/``split``/``models``) — клиент держит её запасной для задач
без новых полей.

Данные вымышленные и нейтральные (кофейня, химчистка, грузоперевозки), модели не
вызываются, состояние только в памяти.

    python tools/mock_server.py --port 9070
    # → #/room/cafe/request/t_a1b2c3d4 — полный расход: 3 модели, топ-10 карточек,
    #   9 карточек не на той модели (+6 расхождений только в написании);
    # → #/room/cafe/request/t_9f3c2a10 — расход без «не той модели» (плашки нет);
    # → остальные задачи — старый путь (строка /usage).
"""
from __future__ import annotations

import copy
import re

#: Модели задачи: провайдер, имя, подпись и режим рассуждения (необязательное
#: поле `reasoning` — клиент показывает его мелко под моделью, если пришло).
MODELS_FULL = [
    {"provider": "ollama-cloud", "model": "deepseek-v4.1-flash", "label": "DeepSeek 4.1 Flash",
     "reasoning": "высокое", "calls": 448, "input_tokens": 486300, "output_tokens": 168900,
     "cache_read_tokens": 210400, "cache_write_tokens": 32700, "cost_usd": 3.21},
    {"provider": "anthropic", "model": "claude-sonnet-4.5", "label": "Claude Sonnet 4.5",
     "reasoning": "среднее", "calls": 96, "input_tokens": 52800, "output_tokens": 21450,
     "cache_read_tokens": 0, "cache_write_tokens": 0, "cost_usd": 0.98},
    {"provider": "local", "model": "qwen3-coder:32b", "label": "Qwen3 Coder 32B",
     "reasoning": "обычное", "calls": 130, "input_tokens": 41200, "output_tokens": 21250,
     "cache_read_tokens": 0, "cache_write_tokens": 0, "cost_usd": 0.14},
]

#: Топ-10 карточек по стоимости.
CARDS_FULL = [
    {"card_id": "k-2101", "title": "Сверка заявок кофейни", "profile": "middle",
     "model": "deepseek-v4.1-flash", "calls": 62, "tokens": 141200, "cost_usd": 0.52},
    {"card_id": "k-2102", "title": "План загрузки склада", "profile": "middle",
     "model": "deepseek-v4.1-flash", "calls": 58, "tokens": 128600, "cost_usd": 0.47},
    {"card_id": "k-2103", "title": "Окна доставки", "profile": "senior",
     "model": "deepseek-v4.1-flash", "calls": 54, "tokens": 119400, "cost_usd": 0.44},
    {"card_id": "k-2104", "title": "Выдача готового белья", "profile": "middle",
     "model": "deepseek-v4.1-flash", "calls": 51, "tokens": 110800, "cost_usd": 0.41},
    {"card_id": "k-2105", "title": "Ночная смена химчистки", "profile": "senior",
     "model": "claude-sonnet-4.5", "calls": 22, "tokens": 98400, "cost_usd": 0.38},
    {"card_id": "k-2106", "title": "Список заявок на неделю", "profile": "junior",
     "model": "deepseek-v4.1-flash", "calls": 47, "tokens": 96200, "cost_usd": 0.36},
    {"card_id": "k-2107", "title": "Сверка остатков", "profile": "junior",
     "model": "qwen3-coder:32b", "calls": 44, "tokens": 88700, "cost_usd": 0.33},
    {"card_id": "k-2108", "title": "Сообщения клиентам", "profile": "junior",
     "model": "deepseek-v4.1-flash", "calls": 39, "tokens": 80100, "cost_usd": 0.29},
    {"card_id": "k-2109", "title": "Маршруты грузоперевозок", "profile": "middle",
     "model": "deepseek-v4.1-flash", "calls": 36, "tokens": 74600, "cost_usd": 0.27},
    {"card_id": "k-2110", "title": "Итоговая сверка по пунктам", "profile": "senior",
     "model": "claude-sonnet-4.5", "calls": 18, "tokens": 68300, "cost_usd": 0.24},
]

#: Ожидаемая модель комнаты — одна на все карточки (в счётчике — с суффиксом).
EXPECTED = {"provider": "ollama-cloud", "model": "deepseek-v4.1-flash:1017", "reasoning": "высокое"}


def _item(card_id, title, profile, actual, calls, tokens, cost, verdict, reason, at):
    return {
        "card_id": card_id, "title": title, "profile": profile,
        "expected": copy.deepcopy(EXPECTED),
        "actual": actual,
        "calls": calls, "tokens": tokens, "cost_usd": cost, "at": at,
        "verdict": verdict, "reason": reason,
    }


#: 15 карточек «не на той модели»: 9 в счётчике (wrong + restart_waste),
#: 6 — только написание (label_only), в счётчик не входят.
WRONG_FULL = [
    _item("k-2103", "Окна доставки", "senior",
          {"provider": "anthropic", "model": "claude-sonnet-4.5"}, 14, 32400, 0.31,
          "wrong", "карточка ушла на модель критика: у неё свой профиль", 1764700000),
    _item("k-2105", "Ночная смена химчистки", "senior",
          {"provider": "anthropic", "model": "claude-sonnet-4.5"}, 9, 18900, 0.14,
          "wrong", "модель назначена вручную до правки настроек комнаты", 1764702400),
    _item("k-2109", "Маршруты грузоперевозок", "middle",
          {"provider": "local", "model": "qwen3-coder:32b"}, 7, 12300, 0.09,
          "wrong", "запасная модель подставилась, когда основная была занята", 1764704800),
    _item("k-2107", "Сверка остатков", "junior",
          {"provider": "local", "model": "qwen3-coder:32b"}, 6, 9800, 0.05,
          "wrong", "модель комнаты не применилась к готовой карточке", 1764707200),
    _item("k-2108", "Сообщения клиентам", "junior",
          {"provider": "anthropic", "model": "claude-sonnet-4.5"}, 4, 7600, 0.03,
          "wrong", "карточку создал руководитель со своей моделью", 1764709600),
    _item("k-2102", "План загрузки склада", "middle",
          {"provider": "ollama-cloud", "model": "deepseek-v4.1-flash:1017"}, 18, 22100, 0.18,
          "restart_waste", "карточку перезапускали: токены ушли дважды", 1764712000),
    _item("k-2104", "Выдача готового белья", "middle",
          {"provider": "ollama-cloud", "model": "deepseek-v4.1-flash:1017"}, 11, 11400, 0.07,
          "restart_waste", "перезапуск после остановки сторожа", 1764714400),
    _item("k-2106", "Список заявок на неделю", "junior",
          {"provider": "ollama-cloud", "model": "deepseek-v4.1-flash:1017"}, 8, 8200, 0.04,
          "restart_waste", "перезапуск после правки ТЗ", 1764716800),
    _item("k-2110", "Итоговая сверка по пунктам", "senior",
          {"provider": "ollama-cloud", "model": "deepseek-v4.1-flash:1017"}, 5, 5700, 0.02,
          "restart_waste", "перезапуск сверки после новой версии свода", 1764719200),
    _item("k-2111", "Раскладка блока «Приём заказов»", "junior",
          {"provider": "ollama-cloud", "model": "DeepSeek-V4.1-Flash"}, 3, 3200, 0.02,
          "label_only", "расхождение только в регистре и префиксе провайдера", 1764721600),
    _item("k-2112", "Проверка окон выдачи", "junior",
          {"provider": "ollama-cloud", "model": "deepseek-v4.1-flash:1017"}, 2, 2400, 0.01,
          "label_only", "суффикс версии :1017 — то же самое имя", 1764724000),
    _item("k-2113", "Сверка адресов доставки", "middle",
          {"provider": "ollama-cloud", "model": "deepseek-v4.1-flash:1017"}, 2, 2100, 0.01,
          "label_only", "то же имя с суффиксом версии", 1764726400),
    _item("k-2114", "Текст сообщения о готовности", "junior",
          {"provider": "ollama-cloud", "model": "deepseek-v4.1-flash:1017"}, 2, 1900, 0.01,
          "label_only", "то же имя, другой регистр", 1764728800),
    _item("k-2115", "Список машин на район", "middle",
          {"provider": "ollama-cloud", "model": "deepseek-v4.1-flash:1017"}, 1, 1200, 0.01,
          "label_only", "совпадение по смыслу, расхождение в написании", 1764731200),
    _item("k-2116", "Заметка о ночной смене", "junior",
          {"provider": "ollama-cloud", "model": "deepseek-v4.1-flash:1017"}, 1, 900, 0.01,
          "label_only", "то же имя с суффиксом версии", 1764733600),
]

#: Модели второй задачи: без единой карточки «не на той модели».
MODELS_SMALL = [
    {"provider": "ollama-cloud", "model": "deepseek-v4.1-flash", "label": "DeepSeek 4.1 Flash",
     "reasoning": "обычное", "calls": 84, "input_tokens": 61200, "output_tokens": 24800,
     "cache_read_tokens": 18600, "cache_write_tokens": 4200, "cost_usd": 0.44},
    {"provider": "local", "model": "qwen3-coder:32b", "label": "Qwen3 Coder 32B",
     "reasoning": "обычное", "calls": 26, "input_tokens": 9400, "output_tokens": 5100,
     "cache_read_tokens": 0, "cache_write_tokens": 0, "cost_usd": 0.03},
]
CARDS_SMALL = [
    {"card_id": "k-3001", "title": "Сводка по сменам", "profile": "middle",
     "model": "deepseek-v4.1-flash", "calls": 44, "tokens": 52100, "cost_usd": 0.24},
    {"card_id": "k-3002", "title": "Текст объявления", "profile": "junior",
     "model": "deepseek-v4.1-flash", "calls": 22, "tokens": 24100, "cost_usd": 0.11},
    {"card_id": "k-3003", "title": "Сверка количества машин", "profile": "junior",
     "model": "qwen3-coder:32b", "calls": 18, "tokens": 14200, "cost_usd": 0.08},
]

#: Токены модели = вход + выход + чтение кэша + запись кэша (как у сервера).
def _tokens(row: dict) -> int:
    return sum(int(row.get(key) or 0) for key in
               ("input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens"))


def usage_of(models: list, cards: list) -> dict:
    """`usage` контракта K1: строки моделей, итог (сумма строк) и топ-10 карточек."""
    rows = copy.deepcopy(models)
    total = {"calls": 0, "input_tokens": 0, "output_tokens": 0,
             "cache_read_tokens": 0, "cache_write_tokens": 0, "cost_usd": 0.0}
    for row in rows:
        row["calls"] = int(row.get("calls") or 0)
        for key in ("input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens"):
            row[key] = int(row.get(key) or 0)
        row["cost_usd"] = round(float(row.get("cost_usd") or 0), 2)
        total["calls"] += row["calls"]
        for key in ("input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens"):
            total[key] += row[key]
        total["cost_usd"] = round(total["cost_usd"] + row["cost_usd"], 2)
    all_tokens = sum(_tokens(row) for row in rows)
    for row in rows:
        row["share"] = round(_tokens(row) / all_tokens, 3) if all_tokens else 0.0
    top = sorted(copy.deepcopy(cards), key=lambda c: float(c.get("cost_usd") or 0), reverse=True)[:10]
    return {"by_model": rows, "total": total, "by_card": top}


def wrong_model_of(items: list) -> dict:
    """`wrong_model` контракта K1. В счётчик входят все verdict, кроме label_only."""
    rows = copy.deepcopy(items)
    counted = [row for row in rows if str(row.get("verdict")) != "label_only"]
    count = len(counted)
    tokens = sum(int(row.get("tokens") or 0) for row in counted)
    cost = round(sum(float(row.get("cost_usd") or 0) for row in counted), 2)
    labels_only = len(rows) - count
    if count:
        text = ("Карточек не на той модели: %d — потеряно %s токенов (≈ $%.2f)."
                % (count, "{:,}".format(tokens).replace(",", " "), cost))
    else:
        text = "Карточек не на той модели нет."
    if labels_only:
        text += " Ещё %d расхождений только в написании — в счётчик не входят." % labels_only
    return {"count": count, "tokens": tokens, "cost_usd": cost, "text": text, "items": rows}


#: Расход по задачам песочницы. Нет ключа — полей нет (старая задача → старый путь).
SEEDS = {
    "t_a1b2c3d4": {"models": MODELS_FULL, "cards": CARDS_FULL, "wrong": WRONG_FULL},
    "t_9f3c2a10": {"models": MODELS_SMALL, "cards": CARDS_SMALL, "wrong": []},
}


def usage_for(rid: str) -> dict | None:
    seed = SEEDS.get(str(rid or ""))
    if not seed:
        return None
    return usage_of(seed["models"], seed["cards"])


def wrong_for(rid: str) -> dict | None:
    seed = SEEDS.get(str(rid or ""))
    if not seed:
        return None
    return wrong_model_of(seed["wrong"])


def attach(app, detail: dict) -> dict:
    """Положить `usage` и `wrong_model` в деталь задачи (контракт K1)."""
    if not isinstance(detail, dict):
        return detail
    rid = str(detail.get("id") or "")
    usage = usage_for(rid)
    if usage is not None:
        detail["usage"] = usage
        detail["wrong_model"] = wrong_for(rid)
    return detail


def _legacy_line(payload: dict) -> str:
    """Старая строка расхода — тот же вид, что собирает `server/usage.py`."""
    split = payload.get("split") or {}
    total = sum(int(payload.get("tokens", {}).get(key) or 0)
                for key in ("input", "cache_read", "cache_write", "output"))
    parts = []
    for key, name in (("base", "база"), ("body", "тело"), ("tools", "инструменты")):
        if int(split.get(key) or 0):
            parts.append("%s %d" % (name, int(split[key]) // 1000))
    tail = (" (%s тыс.)" % " / ".join(parts)) if parts else ""
    return "Расход: %d вызовов, %d тыс. токенов%s" % (int(payload.get("calls") or 0),
                                                       total // 1000, tail)


def legacy_usage(rid: str) -> dict:
    """Прежняя форма `/usage` для задач без новых полей (запасной путь клиента)."""
    seed = SEEDS.get(str(rid or ""))
    if seed:
        rows = seed["models"]
        calls = sum(int(row.get("calls") or 0) for row in rows)
        total_tokens = sum(_tokens(row) for row in rows)
        split_total = {"base": total_tokens // 2, "body": total_tokens // 3}
        split_total["tools"] = total_tokens - split_total["base"] - split_total["body"]
        models = [{"model": row["model"], "calls": int(row.get("calls") or 0),
                   "cost_usd": float(row.get("cost_usd") or 0)} for row in rows]
        cards = [{"task_id": card["card_id"], "cost_usd": float(card.get("cost_usd") or 0)}
                 for card in seed["cards"][:3]]
        cost = round(sum(float(row.get("cost_usd") or 0) for row in rows), 2)
    else:
        calls, total_tokens = 12, 84000
        split_total = {"base": 20000, "body": 40000, "tools": 24000}
        models = [{"model": "deepseek-v4.1-flash", "calls": 12, "cost_usd": 0.21}]
        cards = [{"task_id": "k-9001", "cost_usd": 0.12}]
        cost = 0.21
    payload = {
        "calls": calls,
        "tokens": {"input": split_total["base"], "output": split_total["body"],
                   "cache_read": split_total["tools"], "cache_write": 0},
        "split": split_total,
        "models": models,
        "by_card": cards,
        "cost_usd": cost,
        "mismatched": {"attempts": 0},
        "wasted": {"cost_usd": 0, "text": ""},
        "source": "fixtures",
    }
    payload["line"] = _legacy_line(payload)
    return payload


def handle(app, method: str, path: str, query: dict, body: dict):
    """GET-ветка мока; ``None`` — не наш маршрут."""
    if method != "GET":
        return None
    m = re.fullmatch(r"/api/requests/([A-Za-z0-9_.-]{1,64})/usage", str(path))
    if not m:
        return None
    return 200, legacy_usage(m.group(1))
