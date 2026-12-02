# Как выпустить версию

Короткая версия: **обновили `VERSION` и `CHANGELOG.md` → поставили тег → запушили тег → CI сам
собрал `team-room-<version>.zip`, `.tar.gz` и загрузил их в GitHub Release**. Установщики
качают архив из последнего релиза, поэтому пользователям ничего делать не нужно, кроме
повторного запуска установки.

Всё локально и без секретов: релизный workflow не требует ни токенов, ни ключей — только
встроенный `GITHUB_TOKEN`.

## Одна цифра правды — `VERSION`

`VERSION` в корне репозитория содержит единственную версию продукта, например `1.0.0`.
Её читают:

| Кто | Как |
|---|---|
| сервер | `server/config.py` читает `VERSION` при старте → `/api/health` отдаёт `app.version` (`1.0.0`) |
| плагин Hermes Desktop | `PLUGIN_VERSION` в `desktop-plugin/plugin.js` — сборка релиза сверяет его с `VERSION` и падает при расхождении |
| сборка | `tools/build_release.py` берёт версию из `VERSION`: имя папки, имя архива, тег `v<version>`, раздел в `CHANGELOG.md`, `package.json` |
| установщик | печатает версию скачанного архива (тег, с которого он собран) |

Нигде больше числа версии нет — специально, чтобы архив, сервер и плагин не разъезжались.

## Выпуск: по шагам

1. **Проверить, что тесты зелёные локально** (те же команды, что в CI):

   ```bash
   python -m unittest discover -s tests -p "test_*.py"
   node --test tests/
   python tools/check_conformance.py
   python tools/check_fixtures.py
   ```

2. **Обновить `VERSION`** — одна строка, без `v`:

   ```
   1.0.1
   ```

3. **Обновить `CHANGELOG.md`** — новый раздел сверху, ровно `## <version> — ГГГГ-ММ-ДД`.
   Без раздела текущей версии сборка релиза завершится ошибкой.

4. **Проверить сборку целиком** (ничего не публикует, пишет в `dist/`):

   ```bash
   python tools/build_release.py --no-git --run-tests --out-dir dist
   ls -l dist
   ```

   В конце сборщик сам проверяет: `VERSION` внутри копии, `PLUGIN_VERSION`, раздел
   CHANGELOG, `release_scan` (0 находок), наличие `install.ps1`, `server/app.py` в архиве.

5. **Коммит и тег** (тег обязан совпадать с `VERSION`, иначе релизный workflow остановится):

   ```bash
   git add -A
   git commit -m "Team Room 1.0.1"
   git tag -a v1.0.1 -m "Team Room 1.0.1"
   git push origin main --tags
   ```

6. **Дождаться workflow `Release`** (`.github/workflows/release.yml`). Он на теге `v*`:

   * сверяет тег с `VERSION`;
   * ставит в PATH тонкую замену CLI Hermes (`tools/ci_hermes_shim.py`) — на раннере нет
     Hermes, а тесты в собранной копии создают доску песочницы;
   * гоняет тесты и собирает копию **из чекаута без обезличивания** (`--no-sanitize`):
     публичный репозиторий уже чист, таблица `tools/release_sanitize.json` — данные сборки
     и в архив не попадает;
   * собирает `team-room-<version>.zip` и `team-room-<version>.tar.gz` (внутри одна папка
     `team-room-<version>/` с файлом `docs/RELEASE-TAG.txt`), кладёт рядом копии без версии
     — `team-room.zip` / `team-room.tar.gz` для ссылки «последний выпуск», считает
     `SHA256SUMS.txt`; отдельным шагом проверяется, что оба имени на месте;
   * публикует файлы в GitHub Release через `gh`. Если релиз по тегу уже существует
     (повторный запуск, ручной `workflow_dispatch`), workflow **не падает**: файлы
     догружаются и перезаписываются (`gh release upload --clobber`).

7. **Проверить результат**: `https://github.com/vorchun18-svg/team-room-for-hermes/releases/latest`
   и прямые ссылки

   ```
   https://github.com/vorchun18-svg/team-room-for-hermes/releases/latest/download/team-room-1.0.1.zip
   https://github.com/vorchun18-svg/team-room-for-hermes/releases/latest/download/team-room.zip
   ```

   Имя без версии — то, что качают установщики: оно всегда указывает на последний выпуск.
   Имя с версией — для точной ссылки на конкретный релиз и для установки старой версии.

   Скачать zip, распаковать, убедиться, что внутри есть `VERSION` с новой версией и
   `install.ps1` / `install.sh`.

Тег `v*` не запускает обычный CI (там `tags-ignore: ['v*']`) — на теге работает только
релизный workflow, чтобы не собирать одно и то же дважды.

## Перенос на боевой (только когда в комнате тихо)

Боевой сервер обновляется скриптом `tools/deploy_live.py` — он не заменяет выпуск
версии, а ставит уже собранное дерево на работающий сервер. Режимы (ровно один;
**без режима — пробный прогон, который ничего не меняет**):

```bash
python tools/deploy_live.py --check-quiet --live-root C:/TeamRoom/Team/team-room
python tools/deploy_live.py --dry-run --live-root C:/TeamRoom/Team/team-room \
    --build-root C:/TeamRoom/Team/team-room-dev/dist/team-room-1.11.0
python tools/deploy_live.py --wait-quiet --max-wait-min 240 \
    --live-root C:/TeamRoom/Team/team-room \
    --build-root C:/TeamRoom/Team/team-room-dev/dist/team-room-1.11.0
python tools/deploy_live.py --deploy --live-root C:/TeamRoom/Team/team-room \
    --build-root C:/TeamRoom/Team/team-room-dev/dist/team-room-1.11.0
```

**«Тихо»** — подряд `--quiet-minutes` (по умолчанию 10) в досках всех комнат нет:

* карточек `running`, `ready` и `triage` (`triage` — авто-декомпозиция: LLM и запуск
  агентов, это работа, а не ожидание);
* `todo` с назначенным исполнителем и закрытыми родителями — движок поднимет их в
  `ready` и запустит (правило `docs/ENGINE-FACTS.md`); `todo` без исполнителя или с
  открытым родителем работой не считается;
* живых воркеров `task_runs.ended_at IS NULL` (воркер без `ended_at` старше
  `--stale-run-hours`, по умолчанию 12 ч, считается зависшим и не блокирует);
* карточек, которые создавали/начинали/завершали/обновляли меньше `--recent-minutes`
  (по умолчанию 5) минут назад: завершение ребёнка может разбудить родителя.

`blocked`/`done`/`archived` сами по себе работой не считаются. Состояние между
вызовами — `<данные>/state/deploy-quiet.json` (не рядом с доской Hermes); смена
доски или порта начинает отсчёт заново. Каталог данных — `--data-dir` или
`<live-root>/data`; если его определить нельзя, `--check-quiet` откажется угадывать
(код 1), чтобы никуда не писать «рядом с доской».

`--check-quiet`: 0 — тихо, 1 — тихо, но ещё не долго (или не найдена доска/каталог
данных), 2 — не тихо.

`--wait-quiet --max-wait-min N` — для планировщика: свой цикл (раз в
`--poll-seconds`, 15 с) ждёт «тихо»; дождался — сразу выполняет перенос; не дождался
за N минут — код **6**, ничего не меняя. Блокировку держит всё время ожидания.

**Двойной запуск запрещён:** `<данные>/state/deploy.lock` с PID. Второй
`--deploy`/`--wait-quiet` отказывает (код 3); блокировка мёртвого PID снимается
сама, пустой файл (процесс не успел записать PID) — через 2 минуты.

**Что делает `--deploy` по порядку и как откатить каждый шаг вручную:**

| Шаг | Что делает | Как откатить вручную |
|---|---|---|
| 1. Проверки | отказ без явных путей, на рабочей копии разработки, при вложенных деревьях, без `server/app.py`/`VERSION` в сборке | ничего не менялось — откатывать нечего |
| 2. Эталон | ДО остановки снимает статусы решений, `needs_you`, backlog, счётчики доски в `baseline-pre-<версия>.json` в папке бэкапа (только чтение) | файл на боевой не влияет; можно удалить |
| 3. Бэкап | `C:/TeamRoom/Backups/team-room-live-pre-<версия>-<время>/`: `code/` (всё, кроме `data/`, `__pycache__`, `.git`, `node_modules`) + `data/` (ровно один раз) + `backup.json` (размер, число файлов) | это и есть точка возврата: **не удалять до приёмки** |
| 4. Остановка | `tools/stop_team_room.py --port <порт>` по PID из pid-файла; ждёт, пока порт освободится; чужие процессы не трогает | поднять обратно: `python tools/team_room_guard.py --project-root C:/TeamRoom/Team/team-room --port 8777` |
| 5. Копирование | ровно файлы сборки (`RELEASE-MANIFEST.json`, иначе обход без `data/`); ничего не удаляет | скопировать `<бэкап>/code` поверх боевого дерева (`robocopy <бэкап>\code <live> /E` или `Copy-Item -Recurse -Force`); данные не трогать |
| 6. Плагин | копирует `desktop-plugin/plugin.js` в `<Hermes>/desktop-plugins/team-room/` | старый плагин лежит в `<бэкап>/code/desktop-plugin/plugin.js` — скопировать обратно |
| 7. Сторож | снимает счётчик частоты запуска в `data/state/guard.json`, иначе откат не поднимется | восстановить `<бэкап>/data/state/guard.json` |
| 8. Запуск | `tools/team_room_guard.py --project-root <live> --port <порт>`; ждёт `/api/health` с версией сборки | не поднялся — автоматический откат (шаг 9) |
| 9. Проверки | 19 маршрутов (любой 5xx или молчание — провал), «без тупиков», сверка с эталоном; при ухудшении решения человека, несовпадении версии, 5xx или неподнявшемся сервере — **автооткат**: стоп, файлы из `<бэкап>/code`, запуск, проверка, причина в журнале | автоматика уже вернула код; если нет — ручной откат целиком (ниже) |
| 10. Журнал | `Projects/Developer/Team-Room/Перенос-<версия>.md` в Vault | не требуется |

**Ручной откат целиком** (если автоматика не сработала):

```bash
python tools/stop_team_room.py --port 8777
# скопировать <бэкап>/code поверх боевого дерева; data/ не трогать
python tools/team_room_guard.py --project-root C:/TeamRoom/Team/team-room --port 8777
```

Затем проверить `http://127.0.0.1:8777/api/health` — версия должна быть прежней.
Данные пользователя (`data/`) не перезаписываются ни переносом, ни откатом;
`<бэкап>/data` — страховка на случай ручной порчи.

Коды возврата: 0 — перенос выполнен, 1 — ошибка/не долго тихо, 2 — не тихо,
3 — отказ до изменений, 4 — откат выполнен, 5 — авария (откат не удался),
6 — `--wait-quiet` не дождался тишины (ничего не менялось).

Запрещено и не делается: `taskkill`, `Stop-Process` по маске, правка `config.yaml`,
профилей Hermes и боевой доски. Проверка на песочнице (своё дерево, фейковая доска,
порт 9190): `python -m unittest tests.test_w34_deploy -v`.

## Откат

**Тег не переписываем.** Перезапись тега ломает уже скачанные архивы и кеш GitHub; вместо
этого выпускаем следующую версию.

| Что случилось | Что делать |
|---|---|
| В релизе ошибка, пользователи ещё не обновились | удалить Release (`gh release delete v1.0.1 --yes --cleanup-tag`) — тогда `releases/latest` снова указывает на предыдущий выпуск, установщик скачает его |
| Релиз уже скачали | выпустить `1.0.2` с исправлением (пункты 2–6): установщик всегда берёт последний релиз, поэтому все получат исправление при повторной установке |
| Плохой коммит в `main` | `git revert <sha>`, обычный PR, затем патч-версия |
| Нужна конкретная старая версия | `install.ps1 -Version v1.0.0` / `install.sh --version v1.0.0` — установщики умеют ставить тег напрямую (архив тега), если релиза с таким тегом нет |
| Надо просто откатить установку у себя | `install.ps1 -Uninstall` — папка `data/` с комнатами остаётся; `-RemoveData` удаляет и её |

Данные пользователя (`data/` рядом с программой) откат не затрагивает: установщик заменяет
программу и не трогает комнаты, журнал и настройки.

## Как устроены установщики

* **Windows** — `install.ps1` (одна команда PowerShell из README). Качает архив последнего
  релиза (`releases/latest/download/team-room.zip`), при отсутствии релиза берёт
  `archive/refs/tags/<tag>.zip`, и только потом `main`; распаковывает в
  `%LOCALAPPDATA%\TeamRoom` (`-Home` / `TEAMROOM_HOME`), ставит плагин в Hermes Desktop,
  включает автозапуск, поднимает сервер и открывает страницу. `-Version v1.0.0` — поставить
  конкретный тег, `-DryRun` — только проверить компьютер, `-Uninstall` — удалить.
* **macOS / Linux** — `install.sh`: те же шаги, установка в
  `${XDG_DATA_HOME:-$HOME/.local/share}/TeamRoom`, плагин в `~/.hermes/desktop-plugins/team-room`,
  автозапуск через launchd / systemd --user.
* Оба установщика печатают версию скачанного архива и путь, куда его положили: если версия
  в отчёте не та, что ждали, — значит скачался не тот тег.

Архив релиза содержит: `server/`, `web/`, `desktop-plugin/`, `reportkit/`, `tests/`,
`fixtures/`, `tools/`, публичные `docs/`, скриншоты, `README.md`, `LICENSE`, `CHANGELOG.md`,
`VERSION`, `install.ps1`, `install.sh`, `bin/`, `.gitignore`, `package.json`.

## Что проверяет CI

`.github/workflows/ci.yml` — на push в `main` и на pull request, матрица
**Windows + Ubuntu × Python 3.11 / 3.13**, Node 22. На раннере нет ни Hermes Desktop, ни его
CLI, поэтому первым шагом проверок ставится тонкая замена `hermes`
(`tools/ci_hermes_shim.py` + `ci_hermes_shim.cmd|sh`): она умеет ровно то, что нужно песочнице
и тестам — доска `team`, карточки, комментарии, статусы. Всё, что требует настоящего движка
(диспетчер, декомпозиция, запуск агентов), тесты честно пропускают через `tests/ci_marks.py`
(`has_real_hermes_cli()` / `WHY_CI_SHIM`), а не выдают за проверенное. Порядок:

1. `python -m unittest discover -s tests -p "test_*.py"`;
2. `node --test tests/`;
3. `python tools/check_conformance.py` (живой бэкенд против `docs/API.md`);
4. `python tools/check_fixtures.py`;
5. `python tools/build_release.py --no-git` и `python tools/release_scan.py <папка релиза>`.

Секреты workflow не нужны: `permissions: contents: read` в CI и `contents: write` только в
релизном (для загрузки файлов). Проверка YAML локально (нужен PyYAML):

```bash
python -c "import yaml,glob; [yaml.safe_load(open(f, encoding='utf-8')) for f in glob.glob('.github/workflows/*.yml')]; print('ok')"
```

Тесты, которым нужен живой Hermes Desktop, GPU, сеть или Windows-плагин, сами себя
пропускают при `TEAMROOM_CI=1` (см. `tests/ci_marks.py`) — на чистом раннере падений нет.

Проверить то же самое локально, «как на раннере»: положить `hermes` из `tools/ci_hermes_shim.*`
в отдельный каталог первым в `PATH`, задать пустой фиктивный `HERMES_HOME` и прогнать набор —
падений быть не должно, только осознанные `skipped` с причиной.
