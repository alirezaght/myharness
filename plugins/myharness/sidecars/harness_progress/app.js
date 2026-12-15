(() => {
  const $ = (id) => document.getElementById(id);
  const POLL_MS = 1500;
  let activeTab = 'progress';
  let manualTask = '';
  let lastAutoRunning = null;
  let latestSnap = null;

  const esc = (s) => String(s || '').replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
  const fmtClock = (sec) => {
    const s = Math.max(0, Math.floor(sec || 0));
    return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`;
  };

  async function getJson(path) {
    const f = window.sidecar?.fetch ? window.sidecar.fetch.bind(window.sidecar) : fetch;
    const res = await f(path, { method: 'GET' });
    if (!res.ok) throw new Error(`${path}: ${res.status}`);
    return res.json();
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
  $('task-select').addEventListener('change', () => {
    manualTask = $('task-select').value;
    poll();
  });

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

  // The solution at a glance: cause -> fix -> proof, then the files. Built here from the stored
  // diagram and the result (0 tokens); the same reading as `harness diagram`.
  const first = (t) => String(t || '').replace(/\s+/g, ' ').replace(/^[-\s]+/, '').trim();
  function solutionOf(diag, sum) {
    const ch = (diag && diag.change) || {};
    const nodes = Array.isArray(diag?.nodes) ? diag.nodes : [];
    const files = nodes.filter((n) => n.layer === 'changed').map((n) => ({ name: n.label || '', added: n.added || 0, removed: n.removed || 0 }));
    const tests = nodes.filter((n) => n.layer === 'tests').map((n) => n.status);
    const state = tests.includes('fail') ? 'fail' : tests.includes('pass') ? 'pass' : 'unknown';
    const proof = [state === 'pass' ? { text: 'Tests pass', tone: 'ok' } : state === 'fail' ? { text: 'Tests fail', tone: 'bad' } : { text: 'Tests not run yet', tone: 'wait' }];
    if (!sum) proof.push({ text: 'Review pending', tone: 'wait' });
    else if (sum.stop) proof.push({ text: 'Stopped', tone: 'bad' });
    else if (sum.findings && sum.findings.length) proof.push({ text: `${sum.findings.length} open finding(s)`, tone: 'bad' });
    else proof.push({ text: `Review: ${sum.status || 'done'}`, tone: 'ok' });
    const cause = first(ch.CAUSE);
    const fix = first(ch.CHANGE) || first(ch.CHOICE);
    const size = sum && sum.added !== undefined && sum.added !== null ? `+${sum.added} −${sum.removed || 0} lines` : '';
    return { ready: Boolean(cause || fix), cause, fix, owner: first(ch.OWNER), place: first(ch.PLACE), reuse: first(ch.REUSE), proof, files, size };
  }

  function renderSolution(snap) {
    const sol = solutionOf(snap.diagram, snap.summary);
    if (!sol.ready) {
      $('solution').className = 'muted';
      $('solution').textContent = 'The solution is drawn once the writer has stated its cause and change.';
      return;
    }
    const note = (t) => (t ? `<div class="note">${esc(t)}</div>` : '');
    const proof = sol.proof.map((p) => `<div class="${esc(p.tone)}">${p.tone === 'ok' ? '✓' : p.tone === 'bad' ? '✗' : '…'} ${esc(p.text)}</div>`).join('');
    const meta = [sol.files.length ? `${sol.files.length} file(s)` : '', sol.size].filter(Boolean).join(' · ');
    const chips = sol.files.slice(0, 9).map((f) => `<span class="sol-chip">${esc(f.name)} +${f.added} −${f.removed}</span>`).join('');
    const more = sol.files.length > 9 ? `<span class="muted">+${sol.files.length - 9} more</span>` : '';
    $('solution').className = '';
    $('solution').innerHTML = `<div class="sol">`
      + `<div class="sol-card sol-cause"><h4>CAUSE</h4>${esc(sol.cause || '—')}${note(sol.owner && `owner: ${sol.owner}`)}</div>`
      + `<div class="sol-arrow">→</div>`
      + `<div class="sol-card sol-fix"><h4>FIX</h4>${esc(sol.fix || '—')}${note(sol.place ? `where: ${sol.place}` : sol.reuse ? `reuses: ${sol.reuse}` : '')}</div>`
      + `<div class="sol-arrow">→</div>`
      + `<div class="sol-card sol-proof"><h4>PROOF</h4>${proof}${note(meta)}</div></div>`
      + (chips ? `<div class="sol-files">${chips}${more}</div>` : '');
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

  function updateTaskSelect(recent, activeTask) {
    const sel = $('task-select');
    if (!recent.length) {
      sel.innerHTML = '<option value="">No recent tasks</option>';
      sel.disabled = true;
      return;
    }
    sel.disabled = false;
    sel.innerHTML = recent.map((r) => `<option value="${esc(r.task)}"${r.task === activeTask ? ' selected' : ''}>${esc(r.task)} · ${esc(r.status)}</option>`).join('');
  }

  async function poll() {
    try {
      const qs = manualTask ? `?task=${encodeURIComponent(manualTask)}` : '';
      const data = await getJson(`/api/progress${qs}`);
      if (data.latestRunning && data.latestRunning !== lastAutoRunning) {
        lastAutoRunning = data.latestRunning;
        manualTask = '';
      }
      updateTaskSelect(data.recent || [], data.activeTask);
      const snap = data.snapshot;
      if (!snap) {
        latestSnap = null;
        $('empty').classList.remove('hidden');
        document.querySelectorAll('.pane').forEach((p) => p.classList.add('hidden'));
        $('title').textContent = 'Harness';
        $('models').textContent = '';
        $('pill').className = 'pill';
        $('pill-text').textContent = 'Idle';
        $('clock').textContent = '0:00';
        return;
      }
      latestSnap = snap;
      $('empty').classList.add('hidden');
      document.querySelectorAll('.pane').forEach((p) => p.classList.remove('hidden'));
      switchTab(activeTab);
      const elapsed = currentElapsed(snap);
      const st = snap.status || (snap.final ? 'approved' : 'running');
      $('title').textContent = `harness ${snap.task}`;
      const m = snap.meta || {};
      $('models').textContent = m.writer_model && m.reviewer_model ? `${m.writer_model} → ${m.reviewer_model}` : '';
      $('pill').className = `pill ${st}`;
      $('pill-text').textContent = st.replace('_', ' ').replace(/\b\w/g, (c) => c.toUpperCase());
      $('clock').textContent = fmtClock(elapsed);
      renderProgress(snap, elapsed);
      renderSolution(snap);
      renderSummary(snap);
    } catch {
      // Transient read error while file is being rotated: retry on next tick.
    }
  }

  poll();
  setInterval(poll, POLL_MS);
  setInterval(() => {
    if (latestSnap && !latestSnap.final && !latestSnap.waiting) {
      const el = currentElapsed(latestSnap);
      $('clock').textContent = fmtClock(el);
      renderProgress(latestSnap, el);
    }
  }, 1000);
})();
