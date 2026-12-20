#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""check_overflow.py — страж вёрстки (Д98, волна 37).

Два режима, оба на стандартной библиотеке:

  * статический (по умолчанию) — читает `web/css/*.css` и проверяет правила,
    которые молча не работают или открывают наплыв текста:
      - `text-overflow: ellipsis` без `overflow: hidden|clip` (многоточие не
        появится, текст вылезет за блок);
      - обязательные «длинные» элементы (модель, профиль, путь, id) должны
        иметь защиту: `min-width: 0` + многоточие/перенос, иначе длинное имя
        упирается в соседнюю кнопку (подтверждённый случай Д98 — карточка
        участника на экране «Команда»);
      - `white-space: nowrap` у таких элементов без `max-width`/`overflow`
        (нечему сжаться — строка вылезает).
  * живой (`--live`) — открывает маршруты в Chromium через `tools/cdp.py` и
    измеряет настоящую геометрию на 360/768/1440 в светлой и тёмной темах:
    горизонтальная прокрутка, текст шире своего блока, обрезка без подсказки,
    выход за родителя, наложение соседей в одной строке.

Запуск:
    python tools/check_overflow.py                     # статика, код 1 при находках
    python tools/check_overflow.py --selftest          # проверка самого стража
    python tools/check_overflow.py --live --base http://127.0.0.1:9500/
    python tools/check_overflow.py --live --json docs/status/w37-overflow.json

Слово «запрос» здесь не в интерфейсе, поэтому допустимо; видимый текст
приложения страж не меняет.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CSS_DIR = ROOT / "web" / "css"

#: Основные маршруты приложения (по одной комнате достаточно: вёрстка общая).
ROUTES = [
    ("rooms", "#/"),
    ("today", "#/today"),
    ("search", "#/search?q=%D0%BB%D0%B5%D0%B3"),
    ("settings", "#/settings"),
    ("tasks", "#/room/cafe/tasks"),
    ("team", "#/room/cafe/team"),
    ("roadmap", "#/room/cafe/roadmap"),
    ("backlog", "#/room/cafe/backlog"),
    ("delos", "#/room/cafe/delos"),
    ("reports", "#/room/cafe/reports"),
    ("journal", "#/room/cafe/journal"),
    ("duties", "#/room/cafe/duties"),
    ("recipes", "#/room/cafe/recipes"),
    ("archive", "#/room/cafe/archive"),
    ("request", "#/room/cafe/request/t_a1b2c3d4"),
    ("request-svod", "#/room/cafe/request/t_5d0c11a2"),
    ("request-v30", "#/room/cafe/request/t_7a30b1c9"),
    ("request-long", "#/room/cafe/request/t_10e9f0a1"),
    # Волна 38 (P3): стенд новых блоков задачи и экран «Проект целиком».
    ("request-w38", "#/room/cafe/request/t_b38a0001"),
    ("project-w38", "#/room/cafe/project/t_b38a0001"),
]

WIDTHS = (360, 768, 1440)
THEMES = ("light", "dark")

#: Элементы, в которых живёт ДЛИННЫЙ пользовательский текст. Для каждого нужна
#: защита от наплыва: сжатие (`min-width: 0`) и многоточие или перенос.
#: Селектор → почему он здесь (для сообщения об ошибке).
LONG_TEXT = {
    ".agent-model__line-chip": "чип модели (имя модели бывает длинным)",
    ".agent-model__line-text": "текст внутри чипа модели",
    ".agent-model__option-label": "строка списка моделей",
    ".w36-caps__fact": "модель и лимит в «Возможностях участников»",
    ".w36-caps__profile": "профиль Hermes в карточке возможностей",
    ".req-bar__vers-pos": "подпись «версия N из M» в строке версий свода",
    ".today-row__owner": "имя участника в строке «Сегодня»",
    ".agr__mini-who": "имя участника в «Результатах агентов»",
    ".req__meta-item": "значение в строке меты задачи (профиль, этап, дата)",
    ".topbar__sub": "подпись комнаты в шапке",
    ".tasks-card__pending": "строка «модель применится со следующей задачи»",
    ".par__picker-label": "подпись выбора в «Сверке»",
    ".ps-card__origin": "источник пункта плана",
    ".usage-tbl__name": "имя модели в таблице расхода (P2)",
    ".usage-tbl__card-title": "имя модели в карточке расхода (P2)",
}

PROTECT_ELLIPSIS = re.compile(r"text-overflow\s*:\s*ellipsis")
PROTECT_WRAP = re.compile(r"overflow-wrap\s*:\s*anywhere|word-break\s*:\s*break-word")
PROTECT_HIDDEN = re.compile(r"overflow(?:-x)?\s*:\s*(hidden|clip)")
PROTECT_MINW = re.compile(r"min-width\s*:\s*0(?:px|r?em|%)?(?![0-9.])")
NOWRAP = re.compile(r"white-space\s*:\s*nowrap")


def strip_comments(text: str) -> str:
    return re.sub(r"/\*.*?\*/", "", text, flags=re.S)


def css_rules(text: str):
    """Плоский список правил CSS: (селектор, тело). Вложенные @media тоже видны."""
    out = []
    clean = strip_comments(text)
    for m in re.finditer(r"([^{}]+)\{([^{}]*)\}", clean):
        sel = " ".join(m.group(1).split())
        body = m.group(2)
        if not sel or sel.startswith("@"):
            continue
        out.append((sel, body))
    return out


def _rules_for(selector: str, rules) -> list[str]:
    """Тела правил, где селектор входит целиком (точное совпадение или в списке)."""
    found = []
    for sel, body in rules:
        parts = [p.strip() for p in sel.split(",")]
        for part in parts:
            if part == selector or part.endswith(" " + selector) or part.endswith(">" + selector):
                found.append(body)
    return found


def static_problems(css_dir: Path = CSS_DIR, strict_registry: bool = True) -> list[dict]:
    """Статический аудит CSS. Возвращает список находок (пустой — всё в порядке).

    strict_registry=True (по умолчанию): селектор из реестра, которого нет ни в
    одном правиле, — тоже находка. Иначе страж молча зеленеет после
    переименования класса: реестр ссылается в пустоту, а проверять нечего.
    Самопроверка зовёт с strict_registry=False: она проверяет правила, а не
    полноту реестра.
    """
    problems: list[dict] = []
    all_rules = []
    for path in sorted(css_dir.glob("*.css")):
        text = path.read_text(encoding="utf-8")
        rules = css_rules(text)
        all_rules.extend((path.name, sel, body) for sel, body in rules)
        for sel, body in rules:
            if PROTECT_ELLIPSIS.search(body) and not PROTECT_HIDDEN.search(body):
                problems.append({
                    "kind": "ellipsis-without-overflow",
                    "file": path.name, "selector": sel,
                    "why": "text-overflow: ellipsis без overflow: hidden|clip — многоточия не будет",
                })
    # Длинные элементы: защита может жить в любом правиле для этого селектора.
    for selector, why in LONG_TEXT.items():
        bodies = [body for _f, sel, body in all_rules
                  for part in [p.strip() for p in sel.split(",")]
                  if part == selector]
        if not bodies:
            if strict_registry:
                problems.append({
                    "kind": "registry-missing",
                    "file": "web/css", "selector": selector,
                    "why": why + ": селектора нет ни в одном CSS — страж его не проверяет",
                })
            continue  # элемента нет в этой сборке — не выдумываем ошибку
        joined = "\n".join(bodies)
        has_shrink = bool(PROTECT_MINW.search(joined))
        has_clip = bool(PROTECT_ELLIPSIS.search(joined)) and bool(PROTECT_HIDDEN.search(joined))
        has_wrap = bool(PROTECT_WRAP.search(joined))
        if not (has_clip or has_wrap):
            problems.append({
                "kind": "long-text-unprotected",
                "file": "web/css", "selector": selector,
                "why": why + ": нет многоточия/переноса — длинное слово вылезет за блок",
            })
        elif not has_shrink and not has_wrap:
            problems.append({
                "kind": "long-text-no-shrink",
                "file": "web/css", "selector": selector,
                "why": why + ": нет min-width: 0 — блок не сожмётся в узком окне",
            })
    return problems


# ─────────────────────────────────────────────────────────── живой обход

LIVE_JS = r"""
(() => {
  const W = innerWidth;
  const MAX = 60;
  const res = { vw: W, sw: document.scrollingElement ? document.scrollingElement.scrollWidth : 0, problems: [] };
  const add = (kind, el, extra) => {
    if (res.problems.length >= MAX) return;
    const cls = String((el && el.className) || '').trim().split(/\s+/).slice(0, 3).join('.');
    const text = String((el && el.textContent) || '').replace(/\s+/g, ' ').trim().slice(0, 80);
    res.problems.push(Object.assign({ kind, sel: el ? el.localName + (cls ? '.' + cls : '') : '?', text }, extra || {}));
  };
  const shown = (el) => {
    const cs = getComputedStyle(el);
    if (cs.display === 'none' || cs.visibility === 'hidden' || Number(cs.opacity) === 0) return false;
    const r = el.getBoundingClientRect();
    return r.width > 0 && r.height > 0;
  };
  const ownText = (el) => [...el.childNodes].some((n) => n.nodeType === 3 && n.data.trim().length > 1);
  if (res.sw > W + 1) add('hscroll', document.scrollingElement, { over: Math.round(res.sw - W) });

  const SKIP = new Set(['SCRIPT', 'STYLE', 'SVG', 'PATH', 'CANVAS', 'IFRAME', 'VIDEO', 'AUDIO', 'IMG', 'INPUT', 'TEXTAREA', 'SELECT']);
  for (const el of document.querySelectorAll('body *')) {
    if (SKIP.has(el.tagName)) continue;
    if (!shown(el)) continue;
    const cs = getComputedStyle(el);
    if (cs.position === 'fixed') continue;
    const r = el.getBoundingClientRect();
    // 1. Свой текст шире своего блока и ничем не ограничен — наплыв.
    if (ownText(el) && el.clientWidth > 0 && el.scrollWidth > el.clientWidth + 2) {
      const ox = cs.overflowX;
      const prot = ox === 'hidden' || ox === 'clip' || ox === 'auto' || ox === 'scroll';
      if (!prot) add('text-outside', el, { over: el.scrollWidth - el.clientWidth, overflowX: ox });
      const cut = el.scrollWidth > el.clientWidth + 2 && cs.textOverflow === 'ellipsis';
      if (cut && !el.title && !el.getAttribute('aria-label') && !el.closest('[title]')) {
        add('cut-without-title', el, { over: el.scrollWidth - el.clientWidth });
      }
    }
    // 2. Блок вылез за содержимое родителя (родитель не прокручивается).
    const p = el.parentElement;
    if (p && p !== document.body && cs.position !== 'absolute') {
      const pcs = getComputedStyle(p);
      if (['visible', ''].includes(pcs.overflowX) && p.clientWidth > 0) {
        const pr = p.getBoundingClientRect();
        const pl = pr.left + (parseFloat(pcs.paddingLeft) || 0);
        const prr = pr.right - (parseFloat(pcs.paddingRight) || 0);
        // Отрицательный margin — намеренный оптический сдвиг (крошка «К задачам»),
        // а не наплыв: разрешаем ровно его величину, но не больше 8 px.
        const ml = parseFloat(cs.marginLeft) || 0;
        const mr = parseFloat(cs.marginRight) || 0;
        const tolL = ml < 0 ? Math.min(8, -ml) : 0;
        const tolR = mr < 0 ? Math.min(8, -mr) : 0;
        if (r.right > prr + 2 + tolR || r.left < pl - 2 - tolL) {
          add('outside-parent', el, { over: Math.round(Math.max(r.right - prr - tolR, pl - r.left - tolL)), parent: p.localName + (p.className ? '.' + String(p.className).split(/\s+/)[0] : '') });
        }
      }
    }
  }
  // 3. Соседи одной строки (flex/grid) перекрывают друг друга.
  for (const p of document.querySelectorAll('body *')) {
    const cs = getComputedStyle(p);
    if (!/flex|grid/.test(cs.display)) continue;
    if (!shown(p)) continue;
    if (cs.flexWrap === 'wrap' || cs.flexWrap === 'wrap-reverse') continue;
    const kids = [...p.children].filter((k) => shown(k) && getComputedStyle(k).position === 'static');
    for (let i = 0; i < kids.length; i++) {
      for (let j = i + 1; j < kids.length; j++) {
        const a = kids[i], b = kids[j];
        if (a.contains(b) || b.contains(a)) continue;
        // Стопка аватаров — намеренный нахлёст (margin-left: -6px), не наплыв.
        if (a.classList.contains('avatar') || b.classList.contains('avatar')) continue;
        const ra = a.getBoundingClientRect(), rb = b.getBoundingClientRect();
        const ox = Math.min(ra.right, rb.right) - Math.max(ra.left, rb.left);
        const oy = Math.min(ra.bottom, rb.bottom) - Math.max(ra.top, rb.top);
        if (ox > 2 && oy > 2) add('siblings-overlap', a, { other: String(b.className || b.localName).slice(0, 40), over: Math.round(ox) });
      }
    }
  }
  // 4. 1.16.0: сырые «null»/«undefined» в видимом тексте и пустоты > 24px
  //    внутри блока «Вопросы и одобрения» (подразделы и карточки).
  const LITERAL = /\b(?:null|undefined)\b/;
  for (const el of document.querySelectorAll('body *')) {
    if (SKIP.has(el.tagName)) continue;
    if (!shown(el)) continue;
    const own = [...el.childNodes].filter((n) => n.nodeType === 3)
      .map((n) => n.data).join(' ').trim();
    if (own && LITERAL.test(own)) add('literal-null', el);
  }
  const GAP_HOSTS = '.w38-top, .w38-top .w38-sub--wait, .w38-top .w38-sub__items, .w38-top .w38-q';
  for (const host of document.querySelectorAll(GAP_HOSTS)) {
    if (!shown(host)) continue;
    const kids = [...host.children].filter((k) => shown(k));
    for (let i = 1; i < kids.length; i++) {
      const prev = kids[i - 1].getBoundingClientRect();
      const next = kids[i].getBoundingClientRect();
      const gap = Math.round(next.top - prev.bottom);
      if (gap > 24) add('empty-gap', kids[i], { gap, host: String(host.className || host.localName).slice(0, 40) });
    }
  }
  return res;
})()
"""


def _wait_ready(ch, tries: int = 80) -> bool:
    for _ in range(tries):
        try:
            if ch.cdp.eval_js("!!document.querySelector('#view')"):
                time.sleep(0.35)
                return True
        except Exception:  # noqa: BLE001 — страница ещё грузится
            pass
        time.sleep(0.1)
    return False


def live_problems(base: str, widths=WIDTHS, themes=THEMES, routes=ROUTES) -> dict:
    """Обход маршрутов в Chromium. Возвращает {кадр: [находки]} и сводку."""
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    from tools.cdp import Chrome  # noqa: E402  (тяжёлый импорт только в живом режиме)

    out: dict[str, list] = {}
    with Chrome.launch(width=1440, height=900) as ch:
        for theme in themes:
            for name, hash_ in routes:
                ch.set_viewport(1440, 900)
                ch.navigate(base.rstrip("/") + "/?theme=" + theme + hash_)
                _wait_ready(ch)
                for w in widths:
                    ch.set_viewport(w, 900)
                    time.sleep(0.22)
                    data = ch.cdp.eval_js(LIVE_JS) or {}
                    key = f"{name}/{theme}/{w}"
                    out[key] = data.get("problems", [])
    return out


# ───────────────────────────────────────────────────────────── самопроверка

BAD_CSS = """
.a { text-overflow: ellipsis; white-space: nowrap; }          /* нет overflow */
.agent-model__line-chip { white-space: nowrap; }                /* длинный текст без защиты */
"""

GOOD_CSS = """
.a { min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.agent-model__line-chip { min-width: 0; max-width: 100%; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.agent-model__line-text { min-width: 0; overflow-wrap: anywhere; }
"""


def selftest() -> bool:
    """Проверка самого стража на заведомо плохом и заведомо хорошем CSS."""
    import tempfile

    ok = True
    with tempfile.TemporaryDirectory() as tmp:
        d = Path(tmp)
        (d / "bad.css").write_text(BAD_CSS, encoding="utf-8")
        found = static_problems(d, strict_registry=False)
        kinds = {p["kind"] for p in found}
        if "ellipsis-without-overflow" not in kinds:
            print("Самопроверка: НЕ поймал ellipsis без overflow", file=sys.stderr)
            ok = False
        if "long-text-unprotected" not in kinds and "long-text-no-shrink" not in kinds:
            print("Самопроверка: НЕ поймал длинный текст без защиты", file=sys.stderr)
            ok = False
        (d / "bad.css").unlink()
        (d / "good.css").write_text(GOOD_CSS, encoding="utf-8")
        left = static_problems(d, strict_registry=False)
        if left:
            print("Самопроверка: ложные находки на хорошем CSS: " + str(left[:2]), file=sys.stderr)
            ok = False
        # Реестр, которому нечего проверять, — это не «всё хорошо», а дыра:
        # селектор переименовали, и защита молча перестала сторожиться.
        strict = static_problems(d, strict_registry=True)
        if not any(p["kind"] == "registry-missing" for p in strict):
            print("Самопроверка: НЕ поймал селектор реестра, которого нет в CSS", file=sys.stderr)
            ok = False
    print("Самопроверка: ок" if ok else "Самопроверка: провал")
    # 1.16.0: живой обход обязан ловить сырые null/undefined и пустоты > 24px.
    if "literal-null" not in LIVE_JS or "empty-gap" not in LIVE_JS:
        print("Самопроверка: нет проверок null/undefined и пустот в блоке", file=sys.stderr)
        ok = False
    return ok


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Страж вёрстки Д98: наплывы текста")
    ap.add_argument("--live", action="store_true", help="живой обход маршрутов в Chromium")
    ap.add_argument("--base", default="http://127.0.0.1:9500/", help="адрес демо-сервера")
    ap.add_argument("--widths", default=",".join(str(w) for w in WIDTHS))
    ap.add_argument("--themes", default=",".join(THEMES))
    ap.add_argument("--json", type=Path, default=None, help="куда записать машинный отчёт")
    ap.add_argument("--selftest", action="store_true", help="проверить сам страж")
    a = ap.parse_args(argv)
    if a.selftest:
        return 0 if selftest() else 1

    problems = static_problems()
    print(f"Статика: правил CSS проверено, находок {len(problems)}")
    for p in problems:
        print(f"  [{p['kind']}] {p['file']}: {p['selector']} — {p['why']}")
    report = {"static": problems}

    if a.live:
        widths = [int(x) for x in a.widths.split(",") if x.strip()]
        themes = [x.strip() for x in a.themes.split(",") if x.strip()]
        live = live_problems(a.base, widths=widths, themes=themes)
        bad = {k: v for k, v in live.items() if v}
        print(f"Живой обход: кадров {len(live)}, с находками {len(bad)}")
        for k, v in list(bad.items())[:20]:
            print("  " + k + ": " + json.dumps(v[:3], ensure_ascii=False)[:400])
        report["live"] = live
        report["live_bad"] = list(bad)

    if a.json:
        a.json.parent.mkdir(parents=True, exist_ok=True)
        a.json.write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
        print("JSON: " + str(a.json))
    return 1 if problems or report.get("live_bad") else 0


if __name__ == "__main__":
    raise SystemExit(main())
