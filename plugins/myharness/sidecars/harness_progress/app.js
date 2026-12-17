(() => {
  const $ = (id) => document.getElementById(id);
  const POLL_MS = 1500;
  const RESULT_WAIT_MS = 15000;
  let activeTab = 'progress';
  const anchor = window.sidecar?.conversationId
    ? { conversationId: window.sidecar.conversationId }
    : { task: new URLSearchParams(window.location.search).get('task') || '' };
  let selected = '', menu = '', selectionNo = 0;
  let pending = false;
  let latestSnap = null;
  let finalizingRun = '', finalizingSince = 0;

  const esc = (s) => String(s || '').replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
  const fmtClock = (sec) => {
    const s = Math.max(0, Math.floor(sec || 0));
    return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`;
  };

  async function getJson(path) {
    const f = window.sidecar?.fetch ? window.sidecar.fetch.bind(window.sidecar) : fetch;
    let timer;
    try {
      return await Promise.race([
        f(path, { method: 'GET' }).then(res => {
          if (!res.ok) throw new Error(`${path}: ${res.status}`);
          return res.json();
        }),
        new Promise((_, reject) => { timer = setTimeout(reject, 8000); }),
      ]);
    } finally { clearTimeout(timer); }
  }

  function switchTab(name) {
    activeTab = name;
    document.querySelectorAll('.tab').forEach((b) => {
      const on = b.dataset.tab === name;
      b.classList.toggle('active', on);
      b.setAttribute('aria-selected', on ? 'true' : 'false');
    });
    document.querySelectorAll('.pane').forEach((p) => {
      p.classList.toggle('active', p.id === `tab-${name}`);
    });
  }

  document.querySelectorAll('.tab').forEach((b) => b.addEventListener('click', () => switchTab(b.dataset.tab)));
  $('task-select').addEventListener('change', () => choose($('task-select').value));
  $('latest').addEventListener('click', () => choose(''));

  function currentElapsed(snap) {
    if (!snap || snap.waiting) return 0;
    if (snap.final) return snap.elapsed || 0;
    return snap.started ? Math.max(0, Date.now() / 1000 - snap.started) : (snap.elapsed || 0);
  }

  function renderStepper(snap) {
    const steps = ['Context', 'Write', 'Checks & Review', 'Done'];
    const st = (snap.stage?.text || '').toLowerCase();
    const done = (snap.done || []).join(' ').toLowerCase();
    let cur = 0;
    if (snap.final) cur = 4;
    else if (st.includes('check') || st.includes('review')) cur = 2;
    else if (st.includes('writer') || done.includes('writer')) cur = 1;
    $('stepper').innerHTML = steps.map((label, i) => {
      const cls = i < cur ? 'done' : i === cur ? 'now' : '';
      return `<span class="step-dot ${cls}">${esc(label)}</span>${i < 3 ? '<span>→</span>' : ''}`;
    }).join('');
  }

  function renderProgress(snap, elapsed) {
    renderStepper(snap);
    const rows = [];
    for (const l of snap.done || []) {
      const fail = l.toLowerCase().includes('failed');
      rows.push(`<div class="row-done${fail ? ' fail' : ''}">${esc(l)}</div>`);
    }
    if (snap.stage) {
      const stEl = Math.max(0, elapsed - (snap.stage.t || 0));
      rows.push(`<div class="row-stage">  → ${esc(snap.stage.text)} · ${fmtClock(stEl)}</div>`);
    }
    for (const l of snap.rest || []) {
      const t = l.trimStart();
      const cls = t.startsWith('tests: pass') ? 'row-test-pass' : t.startsWith('tests:') ? 'row-test-fail' : t.startsWith('→') ? 'row-stage' : t.startsWith('✓') ? 'row-done' : 'row-muted';
      rows.push(`<div class="${cls}">${esc(l)}</div>`);
    }
    $('lines').innerHTML = rows.join('') || '<div class="row-muted">Waiting for the run to start…</div>';
  }

  let behaviorKey = '', graphKey = '', selectedCase = 0, rendered = '';

  // Draw the same graph as the Mermaid export. A vertical list with arcs keeps
  // filenames readable even in a narrow pane and needs no external scripts.
  function fileGraph(nodes, edges) {
    const positions = new Map();
    const rows = [];
    for (const [layer, title] of [['callers', 'Callers'], ['tests', 'Tests'], ['changed', 'Changed'], ['dependencies', 'Dependencies']]) {
      const group = nodes.filter(n => n.layer === layer);
      if (!group.length) continue;
      rows.push('<b>' + title + '</b>');
      for (const node of group) {
        const label = node.label || node.path;
        if (node.id) positions.set(node.id, { row: rows.length, label });
        const delta = node.added || node.removed ? ' +' + (node.added || 0) + '/−' + (node.removed || 0) : '';
        const status = layer === 'tests' ? (node.status === 'pass' ? ' ✓' : node.status === 'fail' ? ' ✗' : '') : '';
        rows.push('<div data-row="' + rows.length + '" class="' + layer + '" title="' + esc(node.path || label) + '">' +
          '<code>' + (node.owner ? '★ ' : '') + esc(label) + '</code>' + esc(delta + status) + '</div>');
      }
    }
    const arcs = [];
    const kinds = new Set();
    for (const edge of edges) {
      const from = positions.get(edge?.from), to = positions.get(edge?.to);
      if (!from || !to || from === to) continue;
      const kind = ['covers', 'warning'].includes(edge.kind) ? edge.kind : 'calls';
      kinds.add(kind);
      // One SVG unit per row. Offset the arrowheads so coverage and warnings
      // stay visible when the same file also receives calls.
      const start = from.row + 0.8;
      const end = to.row + {calls: 0.2, covers: 0.4, warning: 0.6}[kind];
      const bend = 94 - 122 * Math.sqrt(Math.abs(start - end) / rows.length);
      const description = esc(from.label) + ' ' + kind + ' → ' + esc(to.label);
      arcs.push(`<g role="img" class="${kind}" data-from="${from.row}" data-to="${to.row}"><title>${description}</title>
        <ellipse cx="97" cy="${start}" rx="3" ry="0.095"/>
        <path d="M97 ${start} C${bend} ${start} ${bend} ${end} 90 ${end}"/>
        <polygon points="90,${end - 0.1} 100,${end} 90,${end + 0.1}"/></g>`);
    }
    const legend = [...kinds].map(kind => '<span class="' + kind + '">' + kind + '</span>').join('');
    const lines = arcs.length ? `<svg role="group" aria-label="File connections" viewBox="0 0 100 ${rows.length}" preserveAspectRatio="none">${arcs.join('')}</svg>` : '';
    return '<h4>File relationships</h4><div class="graph-key">' + legend + '</div>' +
      '<div class="file-map">' + lines + '<div class="file-rows">' + rows.join('') + '</div></div>';
  }

  // The writer describes the decision. Checks below it come from the captured run.
  function renderSolution(sol, diagram) {
    const nodes = Array.isArray(diagram?.nodes) ? diagram.nodes.filter(n => n?.layer && (n.label || n.path)) : [];
    const mermaid = nodes.length ? diagram.mermaid : null;
    const root = $('solution');
    const key = JSON.stringify([sol?.task, sol?.attempt, sol?.revision, sol?.round, sol?.commit, sol?.flow]);
    const version = JSON.stringify([sol, nodes, diagram?.edges, mermaid]);
    if (rendered === version) return;
    rendered = version;
    const keep = behaviorKey === key;
    if (!keep) selectedCase = 0;
    const expanded = keep && root.querySelector('details.evidence')?.open;
    const run = JSON.stringify([sol?.task, sol?.attempt, sol?.revision]);
    const graphOpen = graphKey === run && root.querySelector('details.graph')?.open;
    const focused = keep ? root.ownerDocument?.activeElement : null;
    const caseFocus = Array.from(root.querySelectorAll('button.case')).indexOf(focused);
    const detailsFocus = focused && focused === root.querySelector('details.evidence summary');
    const graphFocus = graphKey === run && root.ownerDocument?.activeElement === root.querySelector('details.graph summary');
    graphKey = run;
    behaviorKey = key;
    root.className = 'behavior';
    if (!sol?.ready && !nodes.length) {
      root.textContent = sol?.phase === 'updating' ? 'Updating explanation…' : 'Waiting for the writer’s explanation…';
      return;
    }
    sol = sol || {};
    const pairs = rows => Array.isArray(rows) && rows.length > 0 && rows.every(pair =>
      Array.isArray(pair) && pair.length === 2 && pair.every(s => typeof s === 'string'));
    const flow = pairs(sol.flow?.cases) ? sol.flow : null;
    const phase = [sol.phase, sol.round && 'round ' + sol.round, sol.revision && 'request ' + sol.revision].filter(Boolean).join(' · ');
    let html = phase ? '<div class="phase">' + esc(phase) + '</div>' : '';
    if (!sol.ready) {
      html += '<p>' + (sol.phase === 'updating' ? 'Updating explanation…' : 'Waiting for the writer’s explanation…') + '</p>';
    } else if (Array.isArray(sol.updates) && sol.updates.length) {
      html += '<h3>Writer’s draft</h3>';
      sol.updates.forEach((text, i) => {
        const latest = i === sol.updates.length - 1;
        html += '<p' + (latest ? ' class="rule"' : '') + '>' + esc(text) + '</p>';
      });
    } else if (flow) {
      if (flow.question) html += '<h3>' + esc(flow.question) + '</h3>';
      html += '<p><strong>' + esc(flow.answer || flow.rule) + '</strong></p>';
      html += '<p><b>Example</b> · ' + esc(flow.input) + '</p>';
      if (flow.answer && flow.answer !== flow.rule) {
        html += '<div class="rule"><b>Decision</b> · ' + esc(flow.rule) + '</div>';
      }
      if (flow.kind === 'sequence') {
        const before = pairs(flow.before) ? flow.before : [];
        const actors = [...new Set([...before, ...flow.cases].map(pair => pair[0]))];
        const timeline = (heading, steps) => {
          if (actors.length > 3) {
            return '<h4>' + heading + '</h4><ol>' + steps.map(([actor, action]) =>
              '<li><b>' + esc(actor) + '</b> · ' + esc(action) + '</li>').join('') + '</ol>';
          }
          return '<table><caption>' + heading + '</caption><thead><tr><th scope="col">Step</th>' +
            actors.map(actor => '<th scope="col">' + esc(actor) + '</th>').join('') +
            '</tr></thead><tbody>' + steps.map(([who, action], i) =>
              '<tr><th scope="row">' + (i + 1) + '</th>' + actors.map(actor =>
                '<td>' + (actor === who ? esc(action) : '') + '</td>').join('') + '</tr>'
            ).join('') + '</tbody></table>';
        };
        if (before.length) html += timeline('Before', before);
        html += timeline(before.length ? 'After' : 'Steps', flow.cases);
      } else {
        if (flow.kind === 'branch') {
          html += '<output aria-live="polite">' + esc('Selected outcome · ' + flow.cases[selectedCase].join(' → ')) + '</output>';
        }
        html += '<div class="cases">';
        flow.cases.forEach(([label, outcome], i) => {
          const row = '<b>' + esc(label) + '</b><span aria-hidden="true">→</span><span>' + esc(outcome) + '</span>';
          html += flow.kind === 'branch'
            ? '<button type="button" class="case" aria-pressed="' + (i === selectedCase) + '">' + row + '</button>'
            : '<div class="case">' + row + '</div>';
        });
        html += '</div>';
      }
      if (flow.changed) html += '<p><b>Changed</b> · ' + esc(flow.changed) + '</p>';
      if (flow.same) html += '<p><b>Unchanged</b> · ' + esc(flow.same) + '</p>';
      if (flow.tradeoff) html += '<p><b>Trade-off</b> · ' + esc(flow.tradeoff) + '</p>';
    } else {
      html += '<h3>' + esc(sol.fix || sol.cause || 'No explanation supplied') + '</h3>';
      if (sol.place || sol.owner) html += '<p>' + esc(sol.place || sol.owner) + '</p>';
    }
    if (nodes.length) {
      html += fileGraph(nodes, Array.isArray(diagram.edges) ? diagram.edges : []);
      if (mermaid) {
        html += '<details class="graph"' + (graphOpen ? ' open' : '') +
          '><summary>View source</summary><pre>' + esc(mermaid) + '</pre></details>';
      }
    }
    const proof = sol.ready ? sol.proof || [] : [];
    if (proof.length) html += '<h4>Checks</h4>';
    const details = [];
    if (Array.isArray(flow?.refs)) details.push(...flow.refs.map(ref => ['Source', ref]));
    for (const p of proof) {
      const tone = p.tone === 'ok' ? 'ok' : p.tone === 'bad' ? 'bad' : 'wait';
      const parts = /^Tests (?:pass|fail|also failed on base|skipped) · /.test(p.text) ? p.text.split(' · ') : [p.text];
      if (parts.length > 1) details.push(['Test command', parts.slice(1).join(' · ')]);
      html += '<div class="' + tone + '">' + (tone === 'ok' ? '✓ ' : tone === 'bad' ? '× ' : '· ') + esc(parts[0]) + '</div>';
    }
    if (sol.ready && (sol.files?.length || details.length)) {
      const counts = sol.counts;
      const split = counts ? ' · ' + counts.source + ' source · ' + counts.tests + ' tests' : '';
      const title = sol.files?.length ? sol.files.length + ' changed files' + split : '';
      html += '<details class="evidence"' + (expanded ? ' open' : '') + '><summary>' + esc(['Details', title].filter(Boolean).join(' · ')) + '</summary>';
      for (const [label, detail] of details) {
        html += '<div>' + esc(label) + ' · <code>' + esc(detail) + '</code></div>';
      }
      for (const f of sol.files || []) html += '<div><code>' + esc(f.name) + '</code> +' + esc(String(f.added)) + ' −' + esc(String(f.removed)) + '</div>';
      html += '</details>';
    }
    root.innerHTML = html;
    const arcs = root.querySelectorAll('.file-map g');
    root.querySelectorAll('.file-rows [data-row]').forEach(file => {
      file.addEventListener('mouseenter', () => {
        const row = file.dataset.row;
        arcs.forEach(arc => arc.classList.toggle('dim', arc.dataset.from !== row && arc.dataset.to !== row));
      });
      file.addEventListener('mouseleave', () => arcs.forEach(arc => arc.classList.remove('dim')));
    });
    const buttons = root.querySelectorAll('button.case');
    if (caseFocus >= 0) buttons[caseFocus]?.focus();
    if (detailsFocus) root.querySelector('details.evidence summary')?.focus();
    if (graphFocus) root.querySelector('details.graph summary')?.focus();
    buttons.forEach((button, i) => button.addEventListener('click', () => {
      selectedCase = i;
      root.querySelector('output').textContent = 'Selected outcome · ' + flow.cases[i].join(' → ');
      buttons.forEach((el, n) => el.setAttribute('aria-pressed', String(n === i)));
    }));
  }

  function splitSpec(spec) {
    if (!spec) return { request: '', clarified: '' };
    const marker = '\n\nClarified with the developer:\n';
    const idx = spec.indexOf(marker);
    if (idx === -1) return { request: spec.trim(), clarified: '' };
    return { request: spec.slice(0, idx).trim(), clarified: spec.slice(idx + marker.length).trim() };
  }

  function renderSummary(snap) {
    const sections = [];
    const { request, clarified } = splitSpec(snap.spec);
    if (request || clarified) {
      let body = request ? `<div class="spec-text">${esc(request)}</div>` : '';
      if (clarified) {
        body += `<div class="spec-clarified"><div class="sum-subtitle">Clarified with developer</div><div class="spec-text">${esc(clarified)}</div></div>`;
      }
      sections.push(`<div class="sum-section"><div class="sum-title">Task</div>${body}</div>`);
    }

    const steps = Array.isArray(snap.plan) ? snap.plan.filter(Boolean) : [];
    if (steps.length) {
      sections.push(`<div class="sum-section"><div class="sum-title">Plan</div><ol class="plan-steps">${steps.map((x) => `<li>${esc(x)}</li>`).join('')}</ol></div>`);
    }

    const sum = snap.summary;
    if (sum) {
      const bd = sum.breakdown || {};
      let resHtml = '<div class="kv">';
      if (sum.added !== undefined && sum.added !== null) resHtml += `<span><strong>+${sum.added}/-${sum.removed || 0}</strong> lines</span>`;
      if (sum.files?.length) resHtml += `<span><strong>${sum.files.length}</strong> file(s)</span>`;
      if (sum.rounds !== undefined && sum.rounds !== null) resHtml += `<span><strong>${sum.rounds}</strong> round(s)</span>`;
      if (sum.tokens !== undefined && sum.tokens !== null) resHtml += `<span><strong>${Number(sum.tokens).toLocaleString()}</strong> tokens</span>`;
      if (bd.input || bd.output) resHtml += `<span>in ${bd.input || 0} · cache ${bd.cache_read || 0} · out ${bd.output || 0}</span>`;
      resHtml += '</div>';
      if (Array.isArray(sum.possible_concurrent_files) && sum.possible_concurrent_files.length) {
        resHtml += '<div><strong>Possible concurrent edits included in totals</strong><ul class="list">' +
          sum.possible_concurrent_files.map((p) => "<li>" + esc(p) + "</li>").join("") + "</ul></div>";
      }
      if (sum.stop) resHtml += `<div class="restore"><strong>Stopped (${esc(sum.stop.code)}):</strong> ${esc(sum.stop.detail)}<br>${esc(sum.stop.remedy)}</div>`;
      if (sum.findings?.length) resHtml += `<div><strong>Open findings</strong><ul class="list">${sum.findings.map((f) => `<li>${esc(typeof f === 'string' ? f : f.text)}</li>`).join('')}</ul></div>`;
      if (sum.removal_candidates?.length) {
        const fmtCand = (c) => (typeof c === 'string' ? c : `${c.path}:${c.line} — ${c.reason}`);
        resHtml += `<div><strong>Removal candidates</strong><ul class="list">${sum.removal_candidates.map((c) => `<li>${esc(fmtCand(c))}</li>`).join('')}</ul></div>`;
      }
      if (sum.restore?.command) resHtml += `<div class="restore">Restore: <code>${esc(sum.restore.command)}</code></div>`;
      sections.push(`<div class="sum-section"><div class="sum-title">Result</div>${resHtml}</div>`);
    } else {
      sections.push('<div class="sum-section"><div class="sum-title">Result</div><div class="muted">Run metrics and findings appear once the run finishes.</div></div>');
    }

    $('summary-body').className = '';
    $('summary-body').innerHTML = sections.join('');
  }

  function updateHistory(recent) {
    const current = latestSnap?.final ? 'Current run' : latestSnap?.waiting ? 'Waiting for run' : 'Live run';
    const label = recent.length ? current + ' · ' + recent.length + ' earlier' : 'No earlier runs in this session';
    const key = JSON.stringify([recent, label]);
    const select = $('task-select');
    select.disabled = !recent.length;
    if (key !== menu) {
      menu = key;
      select.replaceChildren(new Option(label, ''));
      recent.forEach((run, i) => {
        const status = String(run.status || 'finished').replace('_', ' ');
        const name = `Run ${recent.length - i} · ${run.worktree ? run.worktree + ' · ' : ''}${run.title || run.task} · ${status} · ${fmtClock(run.elapsed)} · rev ${run.revision}`;
        select.add(new Option(name, run.attempt));
      });
    }
    select.value = selected;
    $('latest').classList.toggle('hidden', !selected);
    $('latest').textContent = latestSnap?.final ? 'Current run' : 'Back to live';
  }

  let runs = [];
  async function choose(attempt) {
    const mine = ++selectionNo;
    selected = attempt;
    updateHistory(runs);
    $('history-error').textContent = '';
    if (!selected) return show(latestSnap);
    try {
      const data = await getJson('/api/progress?' + new URLSearchParams({ ...anchor, attempt }));
      if (mine !== selectionNo) return;
      if (data.snapshot?.meta?.attempt !== attempt || !data.snapshot.final) throw new Error();
      show(data.snapshot);
    } catch {
      if (mine !== selectionNo) return;
      await choose('');
      $('history-error').textContent = 'This saved run is unavailable.';
    }
  }

  function show(snap) {
    const tree = snap?.meta?.worktree || runs.find(run => run.attempt === selected)?.worktree;
    $('worktree').textContent = tree ? 'Worktree · ' + tree : '';
    if (!snap) {
      $('empty').classList.remove('hidden');
      document.querySelectorAll('.pane').forEach((p) => p.classList.add('hidden'));
      $('title').textContent = 'Harness';
      $('models').textContent = '';
      $('pill').className = 'pill';
      $('pill-text').textContent = 'Idle';
      $('clock').textContent = '0:00';
      return;
    }
    $('empty').classList.add('hidden');
    document.querySelectorAll('.pane').forEach((p) => p.classList.remove('hidden'));
    switchTab(activeTab);
    const elapsed = currentElapsed(snap);
    const st = snap.finalizing ? 'finalizing' : snap.status || (snap.final ? 'unknown' : 'running');
    $('title').textContent = `harness ${snap.task}`;
    const m = snap.meta || {};
    const reviewer = m.review_unavailable ? 'Review unavailable' : m.reviewer_model;
    $('models').textContent = m.writer_model && reviewer ? `${m.writer_model} → ${reviewer}` : '';
    $('pill').className = `pill ${st}`;
    $('pill-text').textContent = st.replace('_', ' ').replace(/\b\w/g, (c) => c.toUpperCase());
    $('clock').textContent = fmtClock(elapsed);
    renderProgress(snap, elapsed);
    if (snap.finalizing) $('lines').textContent = 'Waiting for the matching result…';
    if (snap.status === 'unavailable') $('lines').textContent = `Matching result unavailable. Run harness status ${snap.task} to check the stored result.`;
    renderSolution(snap.solution, snap.diagram);
    renderSummary(snap);
  }

  async function poll() {
    if (pending) return;
    pending = true;
    try {
      const data = await getJson('/api/progress?' + new URLSearchParams(anchor));
      if (!data || !('snapshot' in data)) throw new Error();
      $('sync').textContent = data.snapshot?.stale ? 'No progress reported for 2 minutes. Still checking…' : '';
      runs = data.recent || [];
      latestSnap = data.snapshot;
      // The sidecar follows the conversation even after this attempt times out.
      const run = latestSnap?.finalizing ? latestSnap.task + ':' + latestSnap.meta?.attempt : '';
      if (run !== finalizingRun) {
        finalizingRun = run;
        finalizingSince = performance.now();
      }
      if (run && performance.now() - finalizingSince >= RESULT_WAIT_MS) {
        latestSnap = { ...latestSnap, finalizing: false, status: 'unavailable' };
      }
      updateHistory(runs);
      if (!selected) show(latestSnap);
    } catch {
      $('sync').textContent = 'Progress disconnected. Retrying…';
    } finally {
      pending = false;
    }
  }

  poll();
  setInterval(poll, POLL_MS);
  setInterval(() => {
    if (!selected && latestSnap && !latestSnap.final && !latestSnap.waiting) {
      const el = currentElapsed(latestSnap);
      $('clock').textContent = fmtClock(el);
      renderProgress(latestSnap, el);
    }
  }, 1000);
})();
