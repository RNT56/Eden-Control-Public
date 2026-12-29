import assert from 'node:assert/strict';
import { collectorRows } from './static/controls-page.js';
import { projectSelection } from './static/project-page.js';
assert.deepEqual(collectorRows(), []);
assert.deepEqual(collectorRows({
  links: { runs: 0, missed: 0, overdue: false, failure: null },
  catalog: { runs: 2, missed: 1, overdue: true, failure: null },
  observer: { runs: 3, missed: 0, overdue: true, failure: 'OSError' },
  sampler: { runs: 4, missed: 1, overdue: false, failure: null },
}), [
  ['Connections', 'Starting · 0 cycles · 0 late'],
  ['Project catalog', 'Overdue · 2 cycles · 1 late'],
  ['Observer', 'Stopped · OSError · 3 cycles · 0 late'],
  ['Sampler', 'Running · 4 cycles · 1 late'],
]);
const rows = [
  { id: 'shop', repository: 'example/shop', site: { status: 'offline' } },
  { id: 'portal', repository: 'example/portal', site: { status: 'online', host: 'lab.invalid' } },
];
for (const [status, query, expected, selected] of [
  ['', 'portal', ['portal'], null],
  ['offline', 'portal', [], null],
  ['online', 'LAB', ['portal'], null],
  ['offline', 'example', ['shop'], 'shop'],
  ['', '', ['shop', 'portal'], 'shop'],
]) {
  const view = projectSelection(rows, 'shop', status, query);
  assert.deepEqual([...view.ids], expected);
  assert.equal(view.selected, selected);
}
assert.equal(projectSelection(rows.slice(1), 'shop', '', '').selected, null);
console.log('Project filters, aliases, disappeared rows and action target passed.');
