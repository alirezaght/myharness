(() => {
  const $ = (id) => document.getElementById(id);
  const POLL_MS = 1500;
  let activeTab = 'progress';
  let manualTask = '';
  let lastAutoRunning = null;
  let latestSnap = null;
  let selectedNode = null;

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
  $('mini-flow').addEventListener('click', () => switchTab('diagram'));
  $('task-select').addEventListener('change', () => {
    manualTask = $('task-select').value;
    selectedNode = null;
    poll();
  });
  $('copy-mmd').addEventListener('click', async () => {
    const text = latestSnap?.diagram?.mermaid;
    if (!text) return;
    try {
      await navigator.clipboard.writeText(text);
      $('copy-mmd').textContent = 'Copied!';
    } catch {
      $('copy-mmd').textContent = 'Unavailable';
    }
    setTimeout(() => { $('copy-mmd').textContent = 'Copy Mermaid'; }, 1400);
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
    const ascii = snap.diagram?.ascii;
    if (Array.isArray(ascii) && ascii.length) {
      $('mini-flow').classList.remove('hidden');
      $('mini-flow').innerHTML = `<strong>Logical flow</strong> (click for diagram)\n${esc(ascii.slice(0, 2).join('\n'))}`;
    } else {
      $('mini-flow').classList.add('hidden');
    }
  }

  function renderDiagram(diag) {
    if (!diag || !Array.isArray(diag.nodes) || !diag.nodes.length) {
      $('svg-wrap').innerHTML = '<span class="muted">Waiting for file edits…</span>';
      $('inspector').classList.add('hidden');
      $('why').innerHTML = '';
      return;
    }
    $('diag-meta').textContent = `${diag.stage === 'verified' ? 'Verified' : 'Live'} logical diagram · ${diag.nodes.length} nodes`;
    const cols = ['callers', 'changed', 'dependencies', 'tests'];
    const titles = { callers: 'Callers', changed: 'Changed / Owner', dependencies: 'Reused / Deps', tests: 'Tests' };
    const grouped = cols.map((c) => ({ key: c, items: diag.nodes.filter((n) => n.layer === c) })).filter((g) => g.items.length);
    const colW = 165, gapX = 36, padX = 14, padY = 26, nodeH = 38, gapY = 10;
    const maxRows = Math.max(...grouped.map((g) => g.items.length), 1);
    const width = padX * 2 + grouped.length * colW + Math.max(0, grouped.length - 1) * gapX;
    const height = padY + maxRows * (nodeH + gapY) + 12;
    const pos = {};
    grouped.forEach((g, ci) => {
      const x = padX + ci * (colW + gapX);
      g.items.forEach((n, ri) => { pos[n.id] = { x, y: padY + ri * (nodeH + gapY), w: colW, h: nodeH, node: n }; });
    });
    let svg = `<svg width="${width}" height="${height}" viewBox="0 0 ${width} ${height}" xmlns="http://www.w3.org/2000/svg">`;
    svg += '<defs><marker id="arr" viewBox="0 0 8 8" refX="7" refY="4" markerWidth="6" markerHeight="6" orient="auto"><path d="M0,1 L7,4 L0,7 Z" fill="currentColor" opacity="0.55"/></marker></defs>';
    grouped.forEach((g, ci) => {
      const x = padX + ci * (colW + gapX);
      svg += `<text x="${x}" y="16" font-size="10.5" font-weight="600" fill="var(--h-muted)">${esc(titles[g.key])}</text>`;
    });
    for (const e of diag.edges || []) {
      const a = pos[e.from], b = pos[e.to];
      if (!a || !b) continue;
      const hi = selectedNode && (selectedNode === e.from || selectedNode === e.to);
      const x1 = a.x < b.x ? a.x + a.w : a.x, y1 = a.y + a.h / 2;
      const x2 = a.x < b.x ? b.x : b.x + b.w, y2 = b.y + b.h / 2;
      const mx = (x1 + x2) / 2;
      const stroke = e.kind === 'warning' ? 'var(--h-err)' : hi ? 'var(--h-primary)' : 'var(--h-muted)';
      const dash = e.kind === 'covers' || e.kind === 'warning' ? ' stroke-dasharray="4 3"' : '';
      svg += `<path d="M${x1},${y1} C${mx},${y1} ${mx},${y2} ${x2},${y2}" fill="none" stroke="${stroke}" stroke-width="${hi ? 2 : 1.2}" opacity="${hi ? 0.95 : 0.45}"${dash} marker-end="url(#arr)"/>`;
    }
    for (const id of Object.keys(pos)) {
      const p = pos[id], n = p.node;
      const sel = selectedNode === id;
      const stroke = sel ? 'var(--h-primary)' : n.layer === 'changed' ? 'var(--h-primary)' : n.status === 'fail' ? 'var(--h-err)' : n.status === 'pass' ? 'var(--h-ok)' : 'var(--h-border)';
      const delta = (n.added || n.removed) ? `+${n.added}/-${n.removed}` : n.layer === 'tests' && n.status !== 'unknown' ? (n.status === 'pass' ? 'pass' : 'fail') : n.reused ? 'reused' : n.layer;
      const label = (n.owner ? '★ ' : '') + n.label;
      svg += `<g data-node="${esc(id)}" style="cursor:pointer">`;
      svg += `<rect x="${p.x}" y="${p.y}" width="${p.w}" height="${p.h}" rx="6" fill="var(--h-card)" stroke="${stroke}" stroke-width="${sel ? 2 : 1.2}"/>`;
      svg += `<text x="${p.x + 8}" y="${p.y + 16}" font-size="11.5" font-weight="600" font-family="var(--h-mono)" fill="var(--h-fg)">${esc(label.slice(0, 21))}</text>`;
      svg += `<text x="${p.x + 8}" y="${p.y + 30}" font-size="10" font-family="var(--h-mono)" fill="var(--h-muted)">${esc(delta)}</text>`;
      svg += '</g>';
    }
    svg += '</svg>';
    $('svg-wrap').innerHTML = svg;
    $('svg-wrap').querySelectorAll('[data-node]').forEach((g) => {
      g.addEventListener('click', () => {
        selectedNode = selectedNode === g.dataset.node ? null : g.dataset.node;
        renderDiagram(diag);
      });
    });
    const picked = selectedNode && pos[selectedNode]?.node;
    if (picked) {
      let html = `<strong>${esc(picked.path)}</strong>`;
      if (picked.added || picked.removed) html += ` <code>+${picked.added}/-${picked.removed}</code>`;
      if (picked.symbols?.length) html += `<br>Symbols: <code>${esc(picked.symbols.join(', '))}</code>`;
      if (picked.findings?.length) html += `<br>Findings: ${esc(picked.findings.join(' · '))}`;
      $('inspector').innerHTML = html;
      $('inspector').classList.remove('hidden');
    } else {
      $('inspector').classList.add('hidden');
    }
    const ch = diag.change || {};
    $('why').innerHTML = ['CAUSE', 'PLACE', 'OWNER', 'CHOICE', 'CHANGE', 'REUSE'].filter((k) => ch[k]).map((k) => `<dt>${k}</dt><dd>${esc(ch[k])}</dd>`).join('');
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
    const ch = (snap.diagram && snap.diagram.change && Object.keys(snap.diagram.change).length)
      ? snap.diagram.change
      : (snap.summary && snap.summary.change) || {};
    const chKeys = ['CAUSE', 'PLACE', 'OWNER', 'ORDERS', 'OPTIONS', 'CHOICE', 'CHANGE', 'REUSE'].filter((k) => ch[k]);
    let planBody = '';
    if (steps.length) {
      planBody += `<ol class="plan-steps">${steps.map((s) => `<li>${esc(s)}</li>`).join('')}</ol>`;
    }
    if (chKeys.length) {
      planBody += `<dl class="why plan-dl">${chKeys.map((k) => `<dt>${k}</dt><dd>${esc(ch[k])}</dd>`).join('')}</dl>`;
    }
    if (!planBody) {
      planBody = `<div class="muted">${snap.final ? 'No explicit plan recorded.' : 'Plan appears once the writer states its steps or change summary.'}</div>`;
    }
    sections.push(`<div class="sum-section"><div class="sum-title">Plan</div>${planBody}</div>`);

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
      renderDiagram(snap.diagram);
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
