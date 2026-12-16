// Run the real widget with a controlled MCP host and timers. No network or browser required.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { runInNewContext } from 'node:vm';

const task = 't20260101-000000-aaaaaa';
const first = 'a'.repeat(32);
const next = 'b'.repeat(32);
const saved = { task, final: true, status: 'stopped', meta: { attempt: first }, elapsed: 1806, recent: [] };
let response = saved;
let now = 1000000;
const elements = new Map();
const element = id => {
  if (!elements.has(id)) elements.set(id, {
    listeners: {}, addEventListener(event, callback) { this.listeners[event] = callback; },
    querySelectorAll: () => [], querySelector: () => null,
    replaceChildren(...options) { this.options = options; }, add(option) { this.options.push(option); },
  });
  return elements.get(id);
};
const timers = new Set();
let receive;
let calls = 0;
const window = {
  addEventListener(event, callback) { if (event === 'message') receive = callback; },
  parent: { postMessage({ id, method, params }) {
    if (!id) return;
    let result = {};
    if (method === 'tools/call') {
      calls++;
      assert.equal(params.arguments.task, task);
      result = { structuredContent: params.arguments.attempt === first ? saved : response };
    }
    queueMicrotask(() => receive({ data: { jsonrpc: '2.0', id, result } }));
  } },
  openai: { toolOutput: { ...saved, named: true, since: 0 } },
};
const html = readFileSync(new URL('../harness/core/widget.html', import.meta.url), 'utf8');
runInNewContext(html.split('<script>')[1].split('</script>')[0], {
  window, Date: { now: () => now },
  document: { getElementById: element, querySelectorAll: () => [],
    body: { getBoundingClientRect: () => ({ height: 100 }) }, documentElement: {} },
  Option: class { constructor(text, value) { Object.assign(this, { text, value }); } },
  setTimeout, clearTimeout,
  setInterval(fn, ms) { const timer = { fn, ms }; timers.add(timer); return timer; },
  clearInterval(timer) { timers.delete(timer); },
});
const settle = () => new Promise(resolve => setImmediate(resolve));
async function advance(seconds) {
  for (let n = 0; n < seconds; n++) {
    now += 1000;
    for (const { fn, ms } of timers) if (now % ms === 0) fn();
    await settle();
  }
}
await settle();
assert.equal(element('pill-text').textContent, 'Stopped');
assert.equal(element('task-select').disabled, true);
response = { task, final: false, status: 'running', meta: { attempt: next }, started: now / 1000,
  recent: [{ task, attempt: first, worktree: 'feature/api', status: 'stopped', revision: 1 }],
  solution: { ready: false, phase: 'live' },
  diagram: { nodes: [{ label: '<api>.py', layer: 'changed' }], mermaid: 'flowchart LR' } };
await advance(12);
assert.equal(element('pill-text').textContent, 'Running');
const menu = element('task-select');
assert.equal(menu.disabled, false);
assert.match(menu.options[1].text, /feature\/api/);
assert.match(element('solution').innerHTML, /&lt;api&gt;.py/);
assert.doesNotMatch(element('solution').innerHTML, /<api>/);
assert.match(element('solution').innerHTML, /Waiting for the writer/);
menu.value = first;
await menu.listeners.change();
await advance(4);
assert.equal(element('pill-text').textContent, 'Stopped');
assert.match(element('worktree').textContent, /feature\/api/);
await element('latest').listeners.click();
assert.equal(element('pill-text').textContent, 'Running');
const live = response;
response = null;
await advance(4);
assert.match(element('sync').textContent, /disconnected/i);
response = { ...live, stale: true };
await advance(4);
assert.match(element('sync').textContent, /stale|no progress/i);
response = live;
await advance(4);
assert.equal(element('sync').textContent, '');
receive({ data: { method: 'ui/resource-teardown', jsonrpc: '2.0' } });
const closed = calls;
await advance(12);
assert.equal(calls, closed);
