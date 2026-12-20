/**
 * w38-readiness.test.mjs — 1.15.3: готовность исполнителей и честная причина
 * «исполнитель не запускается» (без браузера, нейтральные фикстуры).
 *
 *   node --test tests/w38-readiness.test.mjs
 */
import test from 'node:test';
import assert from 'node:assert/strict';

import {
  executorReasonOf, normalizeReadyProfiles, retryAfterFixBody,
  reassignReadyBody, waitingModel,
} from '../web/js/views/w38-model.js';
import { capabilitiesModel } from '../web/js/views/w36-team-capabilities.js';
import { blockedCards } from '../web/js/views/backlog-model.js';
import { nodeActions } from '../web/js/views/request-parts-model.js';

const PROFILE = 'freight-courier';

test('Возможности участников: readiness {ok, missing} и предупреждение', () => {
  const data = { members: [
    { profile: PROFILE, label: 'Курьер', subagents: { enabled: true, limit: 10 },
      readiness: { ok: false, missing: ['sdlc-review'],
        message: 'нет навыка sdlc-review: карточки на проверке будут валиться',
        how_to_fix: 'Что делать: скопировать каталог из hermes-agent/skills/devops/sdlc-review в profiles/freight-courier/skills/devops/.' } },
    { profile: 'laundry-ops', label: 'Прачечная', subagents: { enabled: true },
      readiness: { ok: true, missing: [] } },
    { profile: 'cafe-baker', label: 'Пекарь', subagents: { enabled: false } },
  ] };
  const model = capabilitiesModel(data);
  const courier = model.find((m) => m.profile === PROFILE);
  assert.equal(courier.readiness.ok, false);
  assert.deepEqual(courier.readiness.missing, ['sdlc-review']);
  assert.match(courier.readiness.message, /карточки на проверке будут валиться/);
  assert.match(courier.readiness.how_to_fix, /profiles\/freight-courier\/skills\/devops/);
  const ops = model.find((m) => m.profile === 'laundry-ops');
  assert.equal(ops.readiness.ok, true);
  assert.deepEqual(ops.readiness.missing, []);
  // Старый сервер без readiness — поле пустое, не падаем.
  const legacy = model.find((m) => m.profile === 'cafe-baker');
  assert.equal(legacy.readiness, null);
});

test('Пункт «Исполнитель не запускается»: причина, готовые профили, две кнопки', () => {
  const detail = {
    id: 't_b38a0001',
    blocked_waiting: [{
      id: 't_b38a0002', card_id: 't_b38a0002', kind: 'action',
      title: 'Исполнитель не запускается', assignee: PROFILE,
      instruction: 'Причина: у исполнителя нет нужного навыка.',
      done_button: false, custom_answer: false, yes_label: '', no_label: '',
      executor_not_starting: true, reason_kind: 'missing_skill',
      reason: 'у исполнителя нет нужного навыка',
      what_to_do: 'Что делать: скопировать каталог навыка sdlc-review.',
      ready_profiles: [{ profile: 'laundry-ops', label: 'Прачечная' }],
      readiness: { ok: false, missing: ['sdlc-review'] },
      actions: ['reassign', 'retry_after_fix'],
    }],
    needs_you_count: { questions: 0, decisions: 0, approvals: 0, steps: 0, blocked: 1, total: 1 },
  };
  const wait = waitingModel(detail);
  const item = wait.items.find((x) => x.kind === 'blocked');
  assert.ok(item);
  assert.equal(item.executor_not_starting, true);
  assert.equal(item.reason_kind, 'missing_skill');
  assert.equal(item.reason_text, 'у исполнителя нет нужного навыка');
  assert.equal(item.custom_answer, false);
  assert.equal(item.yes_label, '');
  assert.deepEqual(item.ready_profiles.map((p) => p.profile), ['laundry-ops']);
  const info = executorReasonOf(item);
  assert.ok(info);
  assert.equal(info.reason, 'у исполнителя нет нужного навыка');
  assert.deepEqual(info.profiles.map((p) => p.profile), ['laundry-ops']);
  // Обычная блокировка — не «исполнитель не запускается».
  assert.equal(executorReasonOf({ title: 'Ждём «да»', instruction: 'UAC' }), null);
});

test('Пункт из дерева без blocked_waiting тоже даёт честную причину', () => {
  const detail = {
    id: 't_b38a0001',
    tree: [{
      id: 't_b38a0002', status: 'blocked', title: 'Рецепт', assignee: PROFILE,
      executor_not_starting: {
        kind: 'missing_skill', reason: 'у исполнителя нет нужного навыка',
        what_to_do: 'Что делать: скопировать навык.',
        ready_profiles: [{ profile: 'laundry-ops', label: 'Прачечная' }],
        readiness: { ok: false, missing: ['sdlc-review'] }, failures: 2,
      },
      actions: [{ id: 'reassign' }, { id: 'retry_after_fix' }],
    }],
  };
  const items = waitingModel(detail).items;
  const item = items.find((x) => x.kind === 'blocked');
  assert.ok(item);
  assert.equal(item.executor_not_starting, true);
  assert.equal(item.title, 'Исполнитель не запускается');
  assert.match(item.instruction, /нет нужного навыка/);
  assert.match(item.instruction, /скопировать навык/);
});

test('Тела кнопок: «Повторить после исправления» и «Передать другому исполнителю»', () => {
  const item = { id: 't_b38a0002', card_id: 't_b38a0002' };
  assert.deepEqual(retryAfterFixBody(item), { action: 'retry_after_fix', task_id: 't_b38a0002' });
  assert.deepEqual(reassignReadyBody(item, 'laundry-ops'),
    { action: 'reassign', task_id: 't_b38a0002', profile: 'laundry-ops' });
  assert.equal(retryAfterFixBody({}), null);
  assert.equal(reassignReadyBody(item, ''), null);
  assert.deepEqual(normalizeReadyProfiles([{ profile: 'laundry-ops' }, 'cafe-baker', 'laundry-ops']),
    [{ profile: 'laundry-ops', label: 'laundry-ops' }, { profile: 'cafe-baker', label: 'cafe-baker' }]);
});

test('Карточка «не запускается»: в дереве нет кнопки «Повторить»', () => {
  const node = { id: 't_b38a0002', status: 'blocked', error: { code: 'crashed' },
    executor_not_starting: { reason: 'у исполнителя нет нужного навыка' }, role: 'worker' };
  assert.deepEqual(nodeActions(node), ['reassign']);
  // обычная упавшая карточка по-прежнему получает «Повторить»
  assert.ok(nodeActions({ status: 'blocked', error: { code: 'crashed' }, role: 'worker' })
    .includes('retry'));
});

test('Список блокировок для правой колонки несёт причину и готовые профили', () => {
  const detail = {
    id: 't_b38a0001', title: 'Меню кофейни',
    tree: [{
      id: 't_b38a0002', status: 'blocked', title: 'Рецепт', assignee: PROFILE,
      executor_not_starting: {
        kind: 'missing_skill', reason: 'у исполнителя нет нужного навыка',
        what_to_do: 'Что делать: скопировать навык sdlc-review.',
        ready_profiles: [{ profile: 'laundry-ops', label: 'Прачечная' }],
      },
    }],
  };
  const cards = blockedCards([detail]);
  assert.equal(cards.length, 1);
  assert.equal(cards[0].executor_not_starting, true);
  assert.equal(cards[0].reason_text, 'у исполнителя нет нужного навыка');
  assert.equal(cards[0].ready_profiles[0].profile, 'laundry-ops');
  assert.match(cards[0].hint, /скопировать навык/);
});
