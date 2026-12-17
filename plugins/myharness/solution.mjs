// Native readers use the snapshot normalized by Harness. Validate its envelope
// before passing optional content from disk to a renderer.
export function matchesRun(expected, artifact) {
  return Boolean(artifact) &&
    (!expected.attempt || expected.attempt === artifact.attempt) &&
    ['task', 'revision'].every(key =>
      expected[key] == null || artifact[key] == null || expected[key] === artifact[key]);
}

export function matchesCapture(expected, artifact) {
  const round = expected.round ?? expected.rounds;
  return matchesRun(expected, artifact) &&
    (round == null || round === (artifact.round ?? artifact.rounds)) &&
    (expected.commit == null || expected.commit === artifact.commit);
}

export function readSolution(view, source) {
  const snap = source?.solution;
  if (snap?.version !== 1 || !matchesCapture(source, snap) ||
      !matchesCapture({ ...view.meta, task: view.task, round: view.final ? undefined : view.round }, snap)) {
    return null;
  }
  const text = value => typeof value === 'string';
  const pairs = rows => Array.isArray(rows) && rows.length >= 1 && rows.length <= 4 &&
    rows.every(pair => Array.isArray(pair) && pair.length === 2 &&
      pair.every(value => text(value) && value.trim() && value.length <= 220));
  const flow = snap.flow;
  const count = value => Number.isInteger(value) && value >= 0 ? value : 0;
  return {
    ...snap,
    phase: text(snap.phase) ? snap.phase : undefined,
    updates: !view.final && !snap.commit && ['live', 'updating'].includes(snap.phase) &&
      Array.isArray(snap.updates)
      ? snap.updates.slice(-3).filter(s => text(s) && s.trim() && s.length <= 320)
      : [],
    fix: text(snap.fix) ? snap.fix : undefined,
    cause: text(snap.cause) ? snap.cause : undefined,
    place: text(snap.place) ? snap.place : undefined,
    owner: text(snap.owner) ? snap.owner : undefined,
    flow: flow && ['branch', 'sequence', 'state'].includes(flow.kind) &&
      text(flow.input) && flow.input.trim() && flow.input.length <= 220 &&
      text(flow.rule) && flow.rule.trim() && flow.rule.length <= 220 && pairs(flow.cases)
      ? {
          ...flow,
          before: flow.kind === 'sequence' && pairs(flow.before) ? flow.before : undefined,
          refs: Array.isArray(flow.refs) ? flow.refs.slice(0, 6).filter(text) : [],
          ...Object.fromEntries(['question', 'answer', 'changed', 'same', 'tradeoff'].map(key =>
            [key, text(flow[key]) && flow[key].length <= 220 ? flow[key] : undefined])),
        }
      : null,
    proof: Array.isArray(snap.proof) ? snap.proof.filter(row => text(row?.text)) : [],
    counts: snap.counts ? { source: count(snap.counts.source), tests: count(snap.counts.tests) } : undefined,
    files: Array.isArray(snap.files) ? snap.files.filter(row => text(row?.name)).map(row => ({
      name: row.name, added: count(row.added), removed: count(row.removed),
    })) : undefined,
  };
}

export function readChange(source) {
  const change = {};
  if (typeof source?.root_cause === 'string') {
    for (const match of source.root_cause.matchAll(/^\s*(CAUSE|PLACE|OWNER|ORDERS|OPTIONS|CHOICE|CHANGE|REUSE):[ \t]+([^\r\n]+)/gm)) {
      change[match[1]] = match[2].trim();
    }
  }
  if (source?.change && typeof source.change === 'object') {
    for (const key of ['CAUSE', 'PLACE', 'OWNER', 'ORDERS', 'OPTIONS', 'CHOICE', 'CHANGE', 'REUSE']) {
      const value = source.change[key];
      if (typeof value === 'string' && value.trim()) change[key] = value.trim().slice(0, 1600);
    }
  }
  return change;
}
