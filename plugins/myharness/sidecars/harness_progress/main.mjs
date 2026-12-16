/**
 * Antigravity native UI sidecar for myharness (#330).
 *
 * Strictly read-only: reads Harness's live notes (`$XDG_STATE_HOME/myharness/live/*.json` or
 * `~/.local/state/myharness/live/*.json`) and the task progress, logical diagram, and result files
 * they point to. No shell, no subprocesses, no network, no writes, zero model tokens.
 */
import { createHash } from 'node:crypto';
import { lstatSync, readFileSync } from 'node:fs';
import { homedir } from 'node:os';
import { basename, dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { SidecarApp, Response } from 'sidecar_sdk';
import { matchesCapture, matchesRun, readChange, readSolution } from '../../solution.mjs';

const __dirname = dirname(fileURLToPath(import.meta.url));
const TASK_RE = /^t\d{8}-\d{6}-[0-9a-f]{6}$/;
const ATTEMPT_RE = /^[0-9a-f]{32}$/;
const MAX_SPEC_CHARS = 16000;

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
  const status = String(view.head || '').split(/[\s:]/, 1)[0].toLowerCase();
  return ['approved', 'needs_attention', 'stopped'].includes(status) ? status : 'unknown';
}

function summaryOf(folder, fallback) {
  const res = fallback || readJson(join(folder, 'result.json'));
  if (!res || typeof res !== 'object') return null;
  const usage = res.usage || {};
  const size = res.size || {};
  const findings = Array.isArray(res.open_findings)
    ? res.open_findings
    : Array.isArray(res.findings)
      ? res.findings
      : [];
  return {
    status: res.status, solution: res.solution, attempt: res.attempt, revision: res.revision, task: res.task,
    commit: res.commit, round: res.round,
    rounds: res.rounds,
    added: size.added !== undefined ? size.added : res.added,
    removed: size.removed !== undefined ? size.removed : res.removed,
    files: Array.isArray(res.files) ? res.files : [],
    tokens: usage.tokens,
    breakdown: usage.breakdown || null,
    findings,
    possible_concurrent_files: Array.isArray(res.possible_concurrent_files) ? res.possible_concurrent_files : [],
    removal_candidates: Array.isArray(res.removal_candidates) ? res.removal_candidates : [],
    restore: res.restore || null,
    stop: res.stop || null,
    change: readChange(res),
  };
}

function solutionOf(view, source) {
  const solution = readSolution(view, source);
  if (solution) return solution;
  const change = readChange(source);
  const fix = change.CHANGE || change.CHOICE || change.CAUSE;
  return {
    task: view.task, attempt: view.meta?.attempt, revision: view.meta?.revision,
    ready: Boolean(fix), fix, place: change.PLACE || change.OWNER,
    phase: view.final ? 'complete' : view.round > 1 ? 'updating' : 'live', round: view.round,
  };
}

function sessionHistory(folder, requestedAttempt) {
  const scope = readJson(join(folder, 'scope.json'));
  if (typeof scope !== 'string' || !/^[0-9a-f]{64}$/.test(scope)) return {};
  const history = join(dirname(dirname(folder)), 'history', scope);
  if (isSymlink(dirname(history)) || isSymlink(history)) return {};
  const entries = readJson(join(history, 'index.json'));
  if (!Array.isArray(entries)) return {};
  const runs = entries.filter(r => TASK_RE.test(r?.task) && ATTEMPT_RE.test(r?.attempt));
  const entry = requestedAttempt && runs.find(r => r.attempt === requestedAttempt);
  if (!entry) return { runs };
  const saved = readJson(join(history, requestedAttempt + '.json'));
  if (saved?.final && saved.task === entry.task && saved.meta?.attempt === requestedAttempt &&
      saved.status === statusOf(saved) && saved.summary?.status === saved.status &&
      matchesRun({ ...saved.meta, task: saved.task }, saved.summary)) {
    if (!matchesCapture(saved.summary, saved.diagram)) delete saved.diagram;
    const solution = solutionOf(saved, saved.summary);
    return { runs, saved: { ...saved, solution, summary: { ...saved.summary, solution } } };
  }
  return { runs };
}

export function buildResponse(requestedTask, requestedAttempt, conversationId) {
  // A native conversation is authoritative, even before its first run starts.
  const idle = { activeTask: null, latestRunning: null, recent: [], snapshot: null };
  let note;
  if (conversationId) {
    const key = createHash('sha256').update(conversationId).digest('hex');
    note = readJson(join(liveDir(), 'sessions', key + '.json'));
  } else if (TASK_RE.test(requestedTask)) {
    note = readJson(join(liveDir(), requestedTask + '.json'));
    if (note?.task !== requestedTask) return idle;
  }
  if (!TASK_RE.test(note?.task)) return idle;
  const task = note.task;
  const folder = taskFolder(note, task);
  if (!folder) return idle;
  const view = readJson(join(folder, 'progress.view.json'));
  if (view && view.task !== task) return idle;
  const attempt = view?.meta?.attempt;
  const { runs = [], saved } = sessionHistory(folder, requestedAttempt);
  const recent = runs.filter(r => r.attempt !== attempt);
  const latestRunning = view && !view.final ? task : null;
  if (requestedAttempt) {
    return { activeTask: task, latestRunning, recent, snapshot: saved || null };
  }
  const summary = view?.final ? summaryOf(folder, view.receipt) : null;
  const identity = { ...view?.meta, task, round: view?.final ? undefined : view?.round };
  const graph = readJson(join(folder, 'progress.diagram.json'));
  const diagram = matchesCapture(identity, graph) && (!summary || matchesCapture(summary, graph))
    ? graph : null;
  const finishing = view?.final && (!matchesRun(identity, summary) ||
    (attempt && summary?.status !== statusOf(view)));
  const spec = readText(join(folder, attempt ? 'attempt.md' : 'spec.md'));
  const now = Date.now() / 1000;
  const started = Number((view && view.started) || note.at || now);
  const elapsed = view && view.final ? Number(view.t || 0) : Math.max(0, now - started);
  const solution = view && !finishing ? solutionOf(view, view.final ? summary : diagram) : null;
  if (summary) summary.solution = solution;
  if (diagram) {
    delete diagram.solution;
    delete diagram.flow;
  }
  const snapshot = view && !finishing
    ? {
        task,
        final: Boolean(view.final),
        waiting: false,
        status: statusOf(view),
        head: view.head || '',
        started,
        elapsed: view.final ? elapsed : Math.round(elapsed * 10) / 10,
        stale: !view.final && elapsed - Number(view.t || 0) >= 120,
        meta: view.meta || null,
        done: Array.isArray(view.done) ? view.done : [],
        stage: view.stage || null,
        rest: Array.isArray(view.rest) ? view.rest : [],
        spec,
        plan: Array.isArray(view.plan) ? view.plan : [],
        diagram,
        solution,
        summary,
      }
    : {
        task,
        final: false,
        waiting: true,
        finalizing: Boolean(finishing),
        meta: view?.meta || null,
        status: 'waiting',
        spec,
        plan: [],
        diagram: null,
      };
  return { activeTask: task, latestRunning, recent, snapshot };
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
  (data) => buildResponse(data.task, data.attempt, app.config?.conversationId || data.conversationId),
  'GET',
);

app.run();
