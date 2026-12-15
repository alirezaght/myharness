/**
 * Antigravity native UI sidecar for myharness (#330).
 *
 * Strictly read-only: reads Harness's live notes (`$XDG_STATE_HOME/myharness/live/*.json` or
 * `~/.local/state/myharness/live/*.json`) and the task progress, logical diagram, and result files
 * they point to. No shell, no subprocesses, no network, no writes, zero model tokens.
 */
import { lstatSync, readdirSync, readFileSync } from 'node:fs';
import { homedir } from 'node:os';
import { basename, dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { SidecarApp, Response } from 'sidecar_sdk';

const __dirname = dirname(fileURLToPath(import.meta.url));
const TASK_RE = /^t\d{8}-\d{6}-[0-9a-f]{6}$/;
const MAX_RECENT = 15;
const MAX_SPEC_CHARS = 16000;
const CHANGE_FIELDS = new Set([
  'CAUSE',
  'PLACE',
  'OWNER',
  'ORDERS',
  'OPTIONS',
  'CHOICE',
  'CHANGE',
  'REUSE',
]);

function liveDir() {
  const base = process.env.XDG_STATE_HOME || join(homedir(), '.local', 'state');
  return join(base, 'myharness', 'live');
}

function isSymlink(path) {
  try {
    return lstatSync(path).isSymbolicLink();
  } catch {
    return false;
  }
}

function readJson(path) {
  try {
    if (isSymlink(path)) return null;
    return JSON.parse(readFileSync(path, 'utf-8'));
  } catch {
    return null;
  }
}

function readText(path, limit = MAX_SPEC_CHARS) {
  try {
    if (isSymlink(path)) return null;
    const text = readFileSync(path, 'utf-8').trim();
    if (!text) return null;
    return text.length <= limit ? text : `${text.slice(0, limit - 1).trimEnd()}…`;
  } catch {
    return null;
  }
}

function parseChangeBlock(text) {
  if (typeof text !== 'string' || !text.trim()) return null;
  const info = {};
  for (const line of text.split(/\r?\n/)) {
    const idx = line.indexOf(': ');
    if (idx <= 0) continue;
    const key = line.slice(0, idx).trim();
    const value = line.slice(idx + 2).trim();
    if (CHANGE_FIELDS.has(key) && value) info[key] = value;
  }
  return Object.keys(info).length ? info : null;
}

function taskFolder(note, task) {
  if (!note || typeof note.view !== 'string') return null;
  const viewPath = note.view;
  const folder = dirname(viewPath);
  const tasksDir = dirname(folder);
  const rootDir = dirname(tasksDir);
  if (
    basename(viewPath) !== 'progress.view.json' ||
    basename(folder) !== task ||
    basename(tasksDir) !== 'tasks' ||
    basename(rootDir) !== 'myharness'
  ) {
    return null;
  }
  if (isSymlink(folder) || isSymlink(viewPath) || isSymlink(join(folder, 'progress.log'))) {
    return null;
  }
  return folder;
}

function statusOf(view) {
  if (!view || !view.final) return 'running';
  const head = String(view.head || '').toUpperCase();
  if (head.startsWith('APPROVED')) return 'approved';
  if (head.startsWith('NEEDS_ATTENTION')) return 'needs_attention';
  if (head.startsWith('STOPPED')) return 'stopped';
  return 'unknown';
}

function summaryOf(folder) {
  const res = readJson(join(folder, 'result.json'));
  if (!res || typeof res !== 'object') return null;
  const usage = res.usage || {};
  const size = res.size || {};
  const findings = Array.isArray(res.open_findings)
    ? res.open_findings
    : Array.isArray(res.findings)
      ? res.findings
      : [];
  return {
    status: res.status, solution: res.solution, attempt: res.attempt,
    rounds: res.rounds,
    added: size.added !== undefined ? size.added : res.added,
    removed: size.removed !== undefined ? size.removed : res.removed,
    files: Array.isArray(res.files) ? res.files : [],
    tokens: usage.tokens,
    breakdown: usage.breakdown || null,
    findings,
    removal_candidates: Array.isArray(res.removal_candidates) ? res.removal_candidates : [],
    restore: res.restore || null,
    stop: res.stop || null,
    change: parseChangeBlock(res.root_cause),
  };
}

function listRecent() {
  const dir = liveDir();
  let entries;
  try {
    entries = readdirSync(dir);
  } catch {
    return [];
  }
  const items = [];
  for (const name of entries) {
    if (!name.endsWith('.json') || name === 'latest.json' || name.startsWith('.')) continue;
    const task = name.slice(0, -5);
    if (!TASK_RE.test(task)) continue;
    const note = readJson(join(dir, name));
    if (!note || note.task !== task) continue;
    const folder = taskFolder(note, task);
    if (!folder) continue;
    const view = readJson(join(folder, 'progress.view.json'));
    items.push({
      task,
      at: Number(note.at || 0),
      folder,
      final: Boolean(view && view.final),
      status: view ? statusOf(view) : 'waiting',
    });
  }
  items.sort((a, b) => b.at - a.at);
  return items.slice(0, MAX_RECENT);
}

export function buildResponse(requestedTask) {
  const recent = listRecent();
  const latestNote = readJson(join(liveDir(), 'latest.json'));
  const latestTask = latestNote && TASK_RE.test(String(latestNote.task || '')) ? latestNote.task : null;
  let picked = null;
  if (requestedTask && TASK_RE.test(requestedTask)) {
    picked = recent.find((r) => r.task === requestedTask) || null;
  }
  if (!picked) {
    picked = recent.find((r) => !r.final) || recent.find((r) => r.task === latestTask) || recent[0] || null;
  }
  const publicRecent = recent.map(({ task, at, final, status }) => ({ task, at, final, status }));
  if (!picked) {
    return { activeTask: null, latestRunning: null, recent: publicRecent, snapshot: null };
  }
  const latestRunning = (recent.find((r) => !r.final) || {}).task || null;
  const view = readJson(join(picked.folder, 'progress.view.json'));
  const attempt = view?.meta?.attempt;
  const diagram = readJson(join(picked.folder, 'progress.diagram.json'));
  const summary = view?.final ? summaryOf(picked.folder) : null;
  const finishing = attempt && view?.final && summary?.attempt !== attempt;
  const spec = readText(join(picked.folder, attempt ? 'attempt.md' : 'spec.md'));
  const now = Date.now() / 1000;
  const started = Number((view && view.started) || picked.at || now);
  const elapsed = view && view.final ? Number(view.t || 0) : Math.max(0, now - started);
  const snapshot = view && !finishing
    ? {
        task: picked.task,
        final: Boolean(view.final),
        waiting: false,
        status: statusOf(view),
        head: view.head || '',
        started,
        elapsed: Math.round(elapsed * 10) / 10,
        meta: view.meta || null,
        done: Array.isArray(view.done) ? view.done : [],
        stage: view.stage || null,
        rest: Array.isArray(view.rest) ? view.rest : [],
        spec,
        plan: Array.isArray(view.plan) ? view.plan : [],
        diagram: attempt && diagram?.attempt !== attempt ? null : diagram || null,
        summary,
      }
    : {
        task: picked.task,
        final: false,
        waiting: true,
        status: 'waiting',
        spec,
        plan: [],
        diagram: diagram || null,
      };
  return { activeTask: picked.task, latestRunning, recent: publicRecent, snapshot };
}

const app = new SidecarApp();

app.page('/', () => readFileSync(join(__dirname, 'index.html'), 'utf-8'));
app.api(
  '/styles.css',
  () => new Response(readFileSync(join(__dirname, 'styles.css'), 'utf-8'), { contentType: 'text/css' }),
  'GET',
);
app.api(
  '/app.js',
  () => new Response(readFileSync(join(__dirname, 'app.js'), 'utf-8'), { contentType: 'application/javascript' }),
  'GET',
);
app.api(
  '/api/progress',
  (data) => buildResponse(typeof data?.task === 'string' ? data.task : ''),
  'GET',
);

app.run();
