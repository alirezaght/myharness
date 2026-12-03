"use strict";

let knowledgeGraphSequence = 0;

function kEl(tag, text) {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  return node;
}

function renderKnowledgePanel(taskId) {
  const section = kEl("section");
  section.id = "knowledge";
  section.className = "knowledge-panel";
  section.dataset.task = taskId;
  section.append(kEl("h3", "Project knowledge graph"));
  section.append(kEl("p", "Sourced context for this task’s investigated repository. Relationships are knowledge observations, not approved architecture or execution authority."));
  const status = kEl("div");
  status.className = "knowledge-status";
  status.setAttribute("role", "status");
  status.tabIndex = -1;
  status.append(kEl("p", "Loading index status…"));
  section.append(status);
  const refresh = kEl("button", "Refresh project knowledge");
  refresh.type = "button";
  refresh.className = "knowledge-refresh";
  refresh.addEventListener("click", async () => {
    await refreshKnowledge(section, taskId);
  });
  section.append(refresh);
  const form = document.createElement("form");
  form.className = "knowledge-query-form";
  const input = document.createElement("input");
  input.type = "search";
  input.maxLength = 4096;
  input.setAttribute("aria-label", "Search project knowledge");
  input.placeholder = "Search components, decisions, or relationships";
  const submit = kEl("button", "Search");
  submit.type = "submit";
  form.append(input, submit);
  const results = kEl("div");
  results.className = "knowledge-results";
  form.addEventListener("submit", async event => {
    event.preventDefault();
    if (!input.value.trim()) return;
    results.replaceChildren(kEl("p", "Searching the current snapshot…"));
    try {
      const result = await postJson("/api/knowledge/query", { task: taskId, query: input.value });
      if (!result.res?.ok) {
        results.replaceChildren(kEl("p", `Query failed: ${result.data.error || result.netErr || result.res?.statusText || "No response"}`));
        return;
      }
      renderKnowledgeResults(results, taskId, result.data);
    } catch (error) {
      results.replaceChildren(kEl("p", `Query failed: ${error.message}`));
    }
  });
  if (typeof renderKnowledgeExplorer === "function") section.append(renderKnowledgeExplorer(taskId));
  section.append(form, results);
  const summaryForm = document.createElement("form");
  summaryForm.className = "knowledge-query-form knowledge-summary-form";
  const summarySubject = document.createElement("input");
  summarySubject.type = "text";
  summarySubject.maxLength = 1024;
  summarySubject.setAttribute("aria-label", "Summary subject");
  summarySubject.placeholder = "Component or decision to explain";
  const summaryKind = document.createElement("select");
  summaryKind.setAttribute("aria-label", "Summary scope");
  for (const [value, label] of [["component", "Component overview"], ["project", "Project overview (within this task’s authorization)"], ["task", "Task summary"]]) {
    const option = kEl("option", label);
    option.value = value;
    summaryKind.append(option);
  }
  const summarize = kEl("button", "Generate explanation");
  summarize.type = "submit";
  const scopeHelp = kEl("p", "This panel uses the selected task’s authorized repository scope. A project overview here does not expand access to other tasks or sources.");
  scopeHelp.id = `knowledge-summary-scope-${taskId}`;
  summaryKind.setAttribute("aria-describedby", scopeHelp.id);
  summaryForm.append(summarySubject, summaryKind, summarize, scopeHelp);
  const summaries = kEl("div");
  summaries.className = "knowledge-summary-results";
  summaries.setAttribute("aria-live", "polite");
  summaryForm.addEventListener("submit", async event => {
    event.preventDefault();
    const subject = summarySubject.value.trim();
    if (!subject || summarize.disabled) return;
    summarize.disabled = true;
    summaries.replaceChildren(kEl("p", "Generating a bounded explanation from current cited evidence…"));
    try {
      const result = await postJson("/api/knowledge/summarize", {
        task: taskId, subject, kind: summaryKind.value,
      });
      if (!result.res?.ok) {
        summaries.replaceChildren(kEl("p", `Explanation unavailable: ${result.data.error || result.netErr || result.res?.statusText || "No response"}`));
        return;
      }
      if (result.data.status === "unavailable") {
        summaries.replaceChildren(kEl("p", "Explanation unavailable; showing the raw sourced observations for this request."));
        if (result.data.reason) summaries.append(kEl("p", `Reason: ${result.data.reason}.`));
        if (result.data.raw_bundle) {
          const raw = kEl("div");
          raw.className = "knowledge-raw-fallback";
          renderKnowledgeResults(raw, taskId, result.data.raw_bundle);
          summaries.append(raw);
        }
      } else if (result.data.summary) {
        renderKnowledgeSummary(summaries, taskId, result.data.summary);
        await loadKnowledgeStatus(section, taskId);
      } else {
        summaries.replaceChildren(kEl("p", "No explanation was returned."));
      }
    } catch (error) {
      summaries.replaceChildren(kEl("p", `Explanation unavailable: ${error.message}`));
    } finally {
      summarize.disabled = false;
    }
  });
  section.append(summaryForm, summaries);
  loadKnowledgeStatus(section, taskId);
  section._statusTimer = window.setInterval(() => {
    if (section.isConnected) loadKnowledgeStatus(section, taskId);
    else window.clearInterval(section._statusTimer);
  }, 15000);
  return section;
}

async function loadKnowledgeStatus(section, taskId) {
  const status = section.querySelector(".knowledge-status");
  const sequence = section._knowledgeStatusSequence = (section._knowledgeStatusSequence || 0) + 1;
  try {
    const params = new URLSearchParams({ task: taskId });
    const response = await fetch(`/api/knowledge?${params}`, { cache: "no-store" });
    const data = await response.json();
    if (!section.isConnected || sequence !== section._knowledgeStatusSequence) return;
    if (!response.ok) throw new Error(data.error || response.statusText);
    renderKnowledgeStatus(status, data, taskId);
    if (section._snapshot !== data.active_snapshot_id) {
      section._snapshot = data.active_snapshot_id;
      section.querySelector(".knowledge-explorer")?._reloadExplorer?.();
    } else {
      section.querySelector(".knowledge-explorer")?._reloadContext?.();
    }
    for (const panel of section.querySelectorAll(".knowledge-summary-results .knowledge-summary[data-summary-id]")) {
      let item = data.summaries?.find(item => item.summary_id === panel.dataset.summaryId);
      if (!item) {
        const result = await postJson("/api/knowledge/summary", { task: taskId, summary_id: panel.dataset.summaryId });
        item = result.res?.ok ? result.data : { freshness: "unavailable" };
      }
      if (sequence === section._knowledgeStatusSequence && panel.isConnected) updateKnowledgeSummaryState(panel, item);
    }
    return data;
  } catch (error) {
    if (!section.isConnected || sequence !== section._knowledgeStatusSequence) return;
    const view = captureKnowledgeStatusView(status);
    const retry = kEl("button", "Retry index status");
    retry.type = "button";
    retry.addEventListener("click", () => loadKnowledgeStatus(section, taskId));
    for (const panel of section.querySelectorAll(".knowledge-summary")) updateKnowledgeSummaryState(panel, { freshness: "unavailable" });
    status.replaceChildren(kEl("p", `Index status unavailable: ${error.message}`), retry);
    restoreKnowledgeStatusView(status, view);
    return null;
  }
}

function captureKnowledgeStatusView(container) {
  const active = document.activeElement;
  return {
    focus: container.contains(active)
      ? { node: active, tag: active.tagName, text: active.textContent.trim() }
      : null,
    x: window.scrollX,
    y: window.scrollY,
    scrollTop: container.scrollTop,
  };
}

function restoreKnowledgeStatusView(container, view) {
  if (view.focus) {
    const replacement = [...container.querySelectorAll("summary, button")].find(
      node => node.tagName === view.focus.tag && node.textContent.trim() === view.focus.text,
    );
    (view.focus.node.isConnected ? view.focus.node : replacement || container).focus({ preventScroll: true });
  }
  container.scrollTop = view.scrollTop;
  window.scrollTo(view.x, view.y);
}

function renderCoverage(container, label, coverage) {
  if (!coverage?.length) return;
  const details = document.createElement("details");
  details.className = "knowledge-coverage";
  details.append(kEl("summary", `${label} (${coverage.length})`));
  for (const item of coverage.slice(0, 30)) {
    const line = typeof item === "string" ? item : [
      item.status || "coverage note",
      item.reason,
      item.locator || item.path,
      item.message,
      item.limit ? `limit ${item.limit} bytes` : null,
      item.observed_bytes ? `observed ${item.observed_bytes} bytes` : null,
      item.read_limit && item.read_limit !== item.limit ? `read limit ${item.read_limit} bytes` : null,
    ].filter(Boolean).join(" · ");
    details.append(kEl("p", line));
  }
  if (coverage.length > 30) details.append(kEl("p", `${coverage.length - 30} additional coverage items omitted.`));
  container.append(details);
}

function renderKnowledgeStatus(container, data, taskId) {
  const view = captureKnowledgeStatusView(container);
  const previousSaved = container.querySelector(":scope > .knowledge-summaries");
  const previousRows = new Map([...previousSaved?.querySelectorAll(":scope > [data-summary-id]") || []].map(row => [row.dataset.summaryId, row]));
  const openSections = new Set([...container.querySelectorAll("details")]
    .filter(details => details.open)
    .map(details => details.querySelector("summary")?.textContent));
  const hasSnapshot = Boolean(data.active_snapshot_id);
  const refreshStatus = data.latest_refresh?.status;
  const failed = refreshStatus === "incomplete";
  let summary;
  if (!hasSnapshot && failed) summary = "No knowledge snapshot yet. Refresh incomplete.";
  else if (!hasSnapshot) summary = "No knowledge snapshot yet. Refresh to build one from eligible repository sources.";
  else if (failed) summary = "Active knowledge snapshot retained. Latest refresh incomplete.";
  else if (refreshStatus === "published") summary = "Index available — latest refresh published a complete snapshot.";
  else if (refreshStatus === "published-partial") summary = "Index available — latest refresh published partial coverage.";
  else if (refreshStatus === "unchanged") summary = "Index available — latest refresh found no source changes.";
  else if (refreshStatus) summary = `Index available; latest refresh status: ${refreshStatus}.`;
  else if (hasSnapshot) summary = "A knowledge snapshot is available; no refresh outcome is recorded.";
  else summary = "No knowledge snapshot yet. Refresh to build one from eligible repository sources.";
  container.replaceChildren(kEl("p", summary));
  if (hasSnapshot) {
    container.append(kEl("p", `Snapshot ${data.active_snapshot_id} · ${data.source_count} sources · ${data.entity_count} entities · ${data.relationship_count} observations`));
    renderCoverage(container, "Coverage of active snapshot", data.snapshot_coverage);
  }
  if (data.summaries?.length) {
    const saved = previousSaved || kEl("section");
    saved.className = "knowledge-summaries";
    const rows = [];
    for (const item of data.summaries) {
      const row = previousRows.get(item.summary_id) || kEl("div");
      row.dataset.summaryId = item.summary_id;
      row.dataset.freshness = item.freshness;
      let label = row.querySelector(":scope > .knowledge-saved-label");
      if (!label) { label = kEl("p"); label.className = "knowledge-saved-label"; row.prepend(label); }
      const freshness = item.freshness === "current" ? "current" : item.freshness === "historical" ? "historical snapshot" : "stale or unavailable";
      label.textContent = `${item.kind || "summary"} · ${item.subject || "saved explanation"} · ${freshness}${item.source_review ? ` · source review ${item.source_review}` : ""}`;
      const opened = row.querySelector(".knowledge-summary");
      if (opened) updateKnowledgeSummaryState(opened, item);
      let open = row.querySelector(":scope > button");
      if (!open && item.summary_id && item.freshness !== "unavailable") {
        open = kEl("button", "Open saved explanation");
        open.type = "button";
        const body = kEl("div");
        body.className = "knowledge-saved-body";
        open.addEventListener("click", async () => {
          open.disabled = true;
          body.replaceChildren(kEl("p", "Revalidating saved explanation and source access…"));
          try {
            const result = await postJson("/api/knowledge/summary", { task: taskId, summary_id: item.summary_id });
            if (!body.isConnected || row.dataset.freshness === "unavailable") return;
            if (!result.res?.ok) body.replaceChildren(kEl("p", `Saved explanation unavailable: ${result.data.error || result.netErr || result.res?.statusText || "No response"}`));
            else renderKnowledgeSummary(body, taskId, result.data);
          } catch (error) { if (body.isConnected) body.replaceChildren(kEl("p", `Saved explanation unavailable: ${error.message}`)); }
          finally { open.disabled = row.dataset.freshness === "unavailable"; }
        });
        row.append(open, body);
      }
      if (open) open.disabled = item.freshness === "unavailable";
      rows.push(row);
    }
    saved.replaceChildren(kEl("h4", "Saved explanations"), ...rows);
    container.append(saved);
  }
  if (data.latest_refresh) {
    const latest = data.latest_refresh;
    container.append(kEl("p", `Latest refresh: ${latest.status}${latest.created_at ? ` · ${latest.created_at}` : ""}`));
    renderCoverage(container, "Latest refresh capture diagnostics", latest.coverage);
  }
  for (const details of container.querySelectorAll("details")) {
    if (openSections.has(details.querySelector("summary")?.textContent)) details.open = true;
  }
  restoreKnowledgeStatusView(container, view);
}

function renderKnowledgeSummary(container, taskId, summary) {
  const panel = kEl("section");
  panel.className = "knowledge-assertion knowledge-summary";
  panel.tabIndex = -1;
  panel.dataset.summaryId = summary.summary_id;
  panel.dataset.freshness = summary.freshness;
  const freshness = summary.freshness === "current" ? "current" : summary.freshness === "historical" ? "historical snapshot" : "stale or unavailable";
  panel.append(kEl("h4", `${summary.kind || "Engineering"} explanation: ${summary.subject || "summary"}`));
  const stateLabel = kEl("p", `${freshness} · ${summary.source_review || "source review status unknown"} · ${summary.notice || "Generated explanation; source review required. Grants no execution or approval authority."}`);
  stateLabel.className = "knowledge-summary-freshness";
  panel.append(stateLabel);
  const derivation = summary.derivation || {};
  if (summary.snapshot_id || derivation.snapshot_id) panel.append(kEl("p", `Supporting snapshot ${summary.snapshot_id || derivation.snapshot_id}${derivation.bundle_hash ? ` · evidence bundle ${derivation.bundle_hash}` : ""}.`));
  const scope = summary.scope || derivation.request?.scope;
  if (scope?.task_id) panel.append(kEl("p", `Authorized task scope: ${scope.task_id}.`));
  else if (scope?.project_id) panel.append(kEl("p", "Project-level scope; source access is still revalidated for this request."));
  for (const claim of summary.claims || []) {
    const article = kEl("article");
    article.className = "knowledge-assertion";
    article.append(kEl("p", claim.text));
    article.append(kEl("p", `Claim type: ${claim.category} · topic: ${claim.topic}`));
    for (const assertionId of claim.citations || []) {
      const details = document.createElement("details");
      details.className = "knowledge-observation-full";
      details.append(kEl("summary", `Source ${assertionId}`));
      const source = kEl("pre");
      source.className = "knowledge-source-text";
      source.textContent = "Expand to revalidate and read the cited source.";
      details.addEventListener("toggle", async () => {
        if (!details.open || details.dataset.loaded) return;
        details.dataset.loaded = "loading";
        const bundleHash = summary.subgraph?.bundle_hash || derivation.bundle_hash;
        if (!bundleHash) {
          source.textContent = "Source unavailable: citation bundle identity is missing.";
          details.dataset.loaded = "done";
          return;
        }
        const params = new URLSearchParams({ task: taskId, bundle_hash: bundleHash, assertion_id: assertionId });
        try {
          const response = await fetch(`/api/knowledge/evidence?${params}`, { cache: "no-store" });
          const data = await response.json();
          if (!details.isConnected || panel.dataset.freshness === "unavailable") return;
          source.textContent = response.ok
            ? (data.citations || []).map(item => {
              const reference = summary.subgraph?.citations?.find(citation =>
                citation.assertion_id === assertionId
                && citation.locator === item.locator
                && citation.start_byte === item.start_byte
                && citation.end_byte === item.end_byte);
              return `${item.locator}\nbytes ${item.start_byte}–${item.end_byte}${reference?.span_sha256 ? ` · span sha256 ${reference.span_sha256}` : ""}\n${item.text}${item.truncated ? "\n[excerpt truncated]" : ""}`;
            }).join("\n\n")
            : `Source unavailable: ${data.error || response.statusText}`;
        } catch (error) { source.textContent = `Source unavailable: ${error.message}`; }
        details.dataset.loaded = "done";
      });
      details.append(source);
      article.append(details);
    }
    panel.append(article);
  }
  for (const [label, values] of [["Uncertainty", summary.uncertainty], ["Coverage limits", summary.coverage]]) {
    if (!values?.length) continue;
    const details = document.createElement("details");
    details.className = "knowledge-coverage";
    details.append(kEl("summary", `${label} (${values.length})`));
    for (const value of values) details.append(kEl("p", value));
    panel.append(details);
  }
  if (summary.coverage_complete === false) panel.append(kEl("p", "Coverage is incomplete; use the cited raw sources and the Knowledge search for broader context."));
  container.replaceChildren(panel);
  panel.focus({ preventScroll: true });
}

function updateKnowledgeSummaryState(panel, item) {
  const freshness = item.freshness || "unavailable";
  if (freshness === panel.dataset.freshness) return;
  if (panel.dataset.freshness === "unavailable") return;
  panel.dataset.freshness = freshness;
  const label = panel.querySelector(".knowledge-summary-freshness");
  if (freshness === "unavailable") {
    const focused = panel.contains(document.activeElement);
    const title = panel.querySelector("h4");
    const notice = kEl("p", "Explanation stale or unavailable: supporting evidence changed or is no longer accessible. Claims and cached source text have been withheld. Use the raw Knowledge search for currently authorized evidence.");
    notice.className = "knowledge-summary-freshness";
    panel.replaceChildren(...(title ? [title] : []), notice);
    if (focused) panel.focus({ preventScroll: true });
  } else if (label) {
    label.textContent = `${freshness === "historical" ? "historical snapshot" : "current"} · Generated explanation; source review required. Grants no execution or approval authority.`;
  }
}

async function refreshKnowledge(section, taskId) {
  const status = section.querySelector(".knowledge-status");
  const refresh = section.querySelector(".knowledge-refresh");
  if (!refresh || refresh.disabled) return;
  refresh.disabled = true;
  section._knowledgeStatusSequence = (section._knowledgeStatusSequence || 0) + 1;
  const refreshing = kEl("div", "Refreshing eligible sources…");
  status.prepend(refreshing);
  try {
    const result = await postJson("/api/knowledge/refresh", { task: taskId });
    if (!result.res?.ok) {
      refreshing.textContent = `Refresh failed: ${result.data.error || result.netErr || result.res?.statusText || "No response"}`;
      return;
    }
    if (result.data.status === "incomplete") {
      const message = kEl("p", "Refresh incomplete. The previous complete snapshot, if any, remains active.");
      message.className = "knowledge-refresh-incomplete";
      refreshing.replaceChildren(message);
      renderCoverage(refreshing, "This refresh capture diagnostics", result.data.coverage);
    } else if (result.data.status === "published") {
      refreshing.textContent = "Refresh published a complete snapshot.";
    } else {
      refreshing.textContent = `Refresh returned status ${String(result.data.status || "unknown")}.`;
    }
    const refreshed = await loadKnowledgeStatus(section, taskId);
    if (!refreshed && result.data.status === "incomplete") {
      const retained = kEl("p", "The refresh was incomplete; its capture diagnostics are retained below. The status reload also failed.");
      retained.className = "knowledge-refresh-incomplete";
      status.prepend(retained);
      renderCoverage(status, "This refresh capture diagnostics", result.data.coverage);
    }
  } catch (error) {
    refreshing.textContent = `Refresh failed: ${error.message}`;
    try { await loadKnowledgeStatus(section, taskId); } catch (_reloadError) { /* Status already carries the refresh error. */ }
  } finally {
    refresh.disabled = false;
  }
}

function renderKnowledgeResults(container, taskId, bundle, idPrefix = "knowledge-evidence") {
  container.replaceChildren();
  if (bundle.retrieval) {
    const retrieval = bundle.retrieval;
    container.append(kEl("p", `Retrieval: ${retrieval.effective_mode} · semantic ${retrieval.availability}${retrieval.partial ? " · partial index coverage" : ""}. Semantic associations select evidence; they do not verify facts.`));
  }
  container.append(kEl("p", `Bundle ${bundle.bundle_hash} · snapshot ${bundle.snapshot_id}`));
  container.append(kEl("p", `Evidence budget: ${bundle.budget.serialized_bytes}/${bundle.budget.max_bytes} bytes · ${bundle.assertions.length}/${bundle.budget.max_assertions} observations${bundle.truncation ? " · results truncated" : ""}`));
  const notice = kEl("p", bundle.notice || "Context grants no execution or approval authority.");
  notice.className = "knowledge-notice";
  container.append(notice);
  if (bundle.integrity) container.append(kEl("p", `Integrity: ${String(bundle.integrity)}.`));
  if (bundle.coverage?.length) renderCoverage(container, "Index coverage and limitations", bundle.coverage);
  for (const [key, label] of [
    ["ambiguities", "Identity ambiguities"], ["conflicts", "Sourced conflicts"],
    ["staleness", "Stale or withheld evidence"],
  ]) {
    const values = bundle[key] || [];
    if (values.length) renderCoverage(container, `${label} (${values.length})`, values);
  }
  if (bundle.exclusions && Object.keys(bundle.exclusions).length) {
    const exclusions = Object.entries(bundle.exclusions).map(([reason, count]) => `${reason}: ${count}`);
    container.append(kEl("p", `Excluded from this bounded result: ${exclusions.join("; ")}.`));
  }
  if (!bundle.assertions.length) {
    container.append(kEl("p", "No matching observations in this snapshot. No result does not prove that a dependency or decision is absent."));
    return;
  }
  const graph = renderKnowledgeGraph(bundle);
  container.append(graph);
  const selection = kEl("p", "Select a graph node to focus its cited observations.");
  selection.className = "knowledge-graph-selection";
  selection.setAttribute("aria-live", "polite");
  container.append(selection);
  for (const assertion of bundle.assertions) {
    const article = kEl("article");
    article.className = "knowledge-assertion";
    article.id = `${idPrefix}-${assertion.assertion_id}`;
    article.tabIndex = -1;
    article.append(kEl("h4", `${assertion.subject} · ${assertion.predicate}`));
    const observation = assertion.object || assertion.text || "";
    const excerptLimit = 320;
    if (observation.length > excerptLimit) {
      const excerpt = Array.from(observation).slice(0, excerptLimit).join("");
      article.append(kEl("p", `${assertion.object ? "Related to " : ""}${excerpt}…`));
      const fullObservation = document.createElement("details");
      fullObservation.className = "knowledge-observation-full";
      fullObservation.append(kEl("summary", `Show full observation (${observation.length} characters)`));
      fullObservation.append(kEl("p", observation));
      article.append(fullObservation);
    } else {
      article.append(kEl("p", assertion.object ? `Related to ${observation}` : observation));
    }
    article.append(kEl("p", `${assertion.verification} · ${assertion.origin}${assertion.historical ? " · historical" : ""}${assertion.stale ? " · stale" : ""}`));
    const kind = assertion.applicability?.evidence_kind;
    if (kind) article.append(kEl("p", `Evidence kind: ${kind}`));
    if (assertion.predicate === "relevant-test") {
      article.append(kEl("p", "Test relevance from source; behavioral coverage requires execution evidence."));
    }
    if (kind === "declaration") {
      article.append(kEl("p", "Declared applicability; external references and architectural entailment require source checking."));
    }
    if (["produces", "consumes", "routes-to", "calls"].includes(assertion.predicate)) {
      article.append(kEl("p", "Static source relationship; runtime delivery is not established."));
    }
    for (const citation of (bundle.citations || []).filter(item => item.assertion_id === assertion.assertion_id)) {
      article.append(kEl("p", `${citation.locator} · bytes ${citation.start_byte}–${citation.end_byte}`));
    }
    const explain = kEl("button", "Explain evidence");
    explain.type = "button";
    const evidence = kEl("div");
    explain.addEventListener("click", async () => {
      explain.disabled = true;
      evidence.replaceChildren(kEl("p", "Checking cited source evidence…"));
      const result = await postJson("/api/knowledge/explain", {
        task: taskId, bundle_hash: bundle.bundle_hash, assertion_id: assertion.assertion_id,
      });
      explain.disabled = false;
      if (!result.res?.ok) {
        evidence.replaceChildren(kEl("p", `Evidence unavailable: ${result.data.error || result.netErr || result.res?.statusText || "No response"}`));
        return;
      }
      evidence.replaceChildren();
      evidence.append(kEl("p", result.data.authority));
      for (const citation of result.data.citations || []) {
        const row = kEl("div");
        row.append(kEl("p", `${citation.locator} · bytes ${citation.start_byte}–${citation.end_byte} · sha256 ${citation.span_sha256}`));
        const sourceButton = kEl("button", "View cited source text");
        sourceButton.type = "button";
        const source = kEl("pre");
        source.className = "knowledge-source-text";
        sourceButton.addEventListener("click", async () => {
          sourceButton.disabled = true;
          source.textContent = "Revalidating cited source…";
          const params = new URLSearchParams({ task: taskId, bundle_hash: bundle.bundle_hash,
            assertion_id: assertion.assertion_id });
          try {
            const response = await fetch(`/api/knowledge/evidence?${params}`, { cache: "no-store" });
            const data = await response.json();
            source.textContent = response.ok
              ? (data.citations || []).map(item => `${item.locator}\n${item.text}${item.truncated ? "\n[excerpt truncated at 4096 bytes]" : ""}`).join("\n\n")
              : `Evidence unavailable: ${data.error || response.statusText}`;
          } catch (error) { source.textContent = `Evidence unavailable: ${error.message}`; }
          sourceButton.disabled = false;
        });
        row.append(sourceButton, source);
        evidence.append(row);
      }
      if (!result.data.citations?.length) evidence.append(kEl("p", "No citation was returned."));
    });
    article.append(explain, evidence);
    container.append(article);
  }
  graph.querySelectorAll("[data-knowledge-node]").forEach(node => {
    const activate = () => {
      const label = node.dataset.knowledgeNode;
      const related = bundle.assertions.filter(item => item.subject === label || item.object === label);
      selection.textContent = `${label}: ${related.length} returned observation(s) link to this node.`;
      const article = related.length && document.getElementById(`${idPrefix}-${related[0].assertion_id}`);
      if (article) {
        article.focus({ preventScroll: true });
        article.scrollIntoView({ block: "nearest" });
      }
    };
    node.addEventListener("click", activate);
    node.addEventListener("keydown", event => {
      if (event.key === "Enter" || event.key === " ") {
        event.preventDefault();
        activate();
      }
    });
  });
}

function renderKnowledgeGraph(bundle) {
  const section = kEl("section");
  section.className = "knowledge-graph";
  section.setAttribute("aria-label", "Selected knowledge relationship graph");
  section.append(kEl("h4", "Selected relationships"));
  section.append(kEl("p", "Sourced knowledge observations only; this is separate from approved architecture and AL execution diagrams."));
  const all = bundle.assertions || [];
  const edges = all.filter(item => item.object && item.subject).slice(0, 16);
  const labels = [];
  for (const edge of edges) {
    for (const label of [edge.subject, edge.object]) {
      if (!labels.includes(label) && labels.length < 12) labels.push(label);
    }
  }
  if (!labels.length) {
    for (const item of all.slice(0, 12)) if (!labels.includes(item.subject)) labels.push(item.subject);
  }
  if (!labels.length) {
    section.append(kEl("p", "No relationship nodes were selected within the bounded result."));
    return section;
  }
  const nodeIndex = new Map(labels.map((label, index) => [label, index]));
  const graphEdges = edges.filter(edge => nodeIndex.has(edge.subject) && nodeIndex.has(edge.object));
  const rows = Math.ceil(labels.length / 3);
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  svg.classList.add("knowledge-graph-svg");
  svg.setAttribute("role", "img");
  svg.setAttribute("aria-label", `Knowledge graph with ${labels.length} nodes and ${graphEdges.length} sourced relationships`);
  svg.setAttribute("viewBox", `0 0 850 ${Math.max(170, rows * 145 + 20)}`);
  svg.setAttribute("width", "850");
  svg.setAttribute("height", String(Math.max(170, rows * 145 + 20)));
  const title = document.createElementNS(svg.namespaceURI, "title");
  title.textContent = "Bounded sourced knowledge graph";
  svg.append(title);
  const defs = document.createElementNS(svg.namespaceURI, "defs");
  const marker = document.createElementNS(svg.namespaceURI, "marker");
  marker.setAttribute("id", `knowledge-arrow-${++knowledgeGraphSequence}`);
  marker.setAttribute("markerWidth", "8");
  marker.setAttribute("markerHeight", "8");
  marker.setAttribute("refX", "7");
  marker.setAttribute("refY", "4");
  marker.setAttribute("orient", "auto");
  const arrowHead = document.createElementNS(svg.namespaceURI, "path");
  arrowHead.setAttribute("d", "M0,0 L8,4 L0,8 z");
  arrowHead.setAttribute("class", "knowledge-arrowhead");
  marker.append(arrowHead);
  defs.append(marker);
  svg.append(defs);
  const markerId = marker.id;
  for (const edge of graphEdges) {
    const sourceIndex = nodeIndex.get(edge.subject);
    const targetIndex = nodeIndex.get(edge.object);
    const source = { x: 35 + (sourceIndex % 3) * 275 + 200, y: 35 + Math.floor(sourceIndex / 3) * 145 + 42 };
    const target = { x: 35 + (targetIndex % 3) * 275, y: 35 + Math.floor(targetIndex / 3) * 145 + 42 };
    const line = document.createElementNS(svg.namespaceURI, "line");
    line.setAttribute("x1", String(source.x));
    line.setAttribute("y1", String(source.y));
    line.setAttribute("x2", String(target.x));
    line.setAttribute("y2", String(target.y));
    line.setAttribute("marker-end", `url(#${markerId})`);
    const inferred = edge.verification !== "source-backed" || ["inferred", "attributed-inference"].includes(edge.origin);
    line.setAttribute("class", `knowledge-arrow${inferred ? " knowledge-arrow-inferred" : ""}`);
    const edgeTitle = document.createElementNS(svg.namespaceURI, "title");
    edgeTitle.textContent = `${edge.subject} ${edge.predicate} ${edge.object} · ${edge.verification} · ${edge.origin}${edge.historical ? " · historical" : ""}`;
    line.append(edgeTitle);
    line.dataset.knowledgeEdge = edge.assertion_id;
    svg.append(line);
    const relation = document.createElementNS(svg.namespaceURI, "text");
    relation.setAttribute("x", String((source.x + target.x) / 2));
    relation.setAttribute("y", String((source.y + target.y) / 2 - 6));
    relation.setAttribute("text-anchor", "middle");
    relation.setAttribute("class", "knowledge-edge-label");
    relation.textContent = edge.predicate;
    svg.append(relation);
  }
  labels.forEach((label, index) => {
    const group = document.createElementNS(svg.namespaceURI, "g");
    group.classList.add("knowledge-node");
    group.setAttribute("tabindex", "0");
    group.setAttribute("role", "button");
    group.setAttribute("aria-label", `${label}. Select to focus supporting evidence.`);
    group.dataset.knowledgeNode = label;
    const x = 35 + (index % 3) * 275;
    const y = 35 + Math.floor(index / 3) * 145;
    const rect = document.createElementNS(svg.namespaceURI, "rect");
    rect.setAttribute("x", String(x));
    rect.setAttribute("y", String(y));
    rect.setAttribute("width", "200");
    rect.setAttribute("height", "84");
    rect.setAttribute("rx", "10");
    group.append(rect);
    const fullTitle = document.createElementNS(svg.namespaceURI, "title");
    fullTitle.textContent = label;
    group.append(fullTitle);
    const text = document.createElementNS(svg.namespaceURI, "text");
    text.setAttribute("x", String(x + 12));
    text.setAttribute("y", String(y + 32));
    text.textContent = label.length > 25 ? `${label.slice(0, 22)}…` : label;
    group.append(text);
    const trust = [...new Set(all.filter(item => item.subject === label || item.object === label)
      .map(item => `${item.verification}${item.historical ? " · historical" : ""}`))].slice(0, 3);
    const state = document.createElementNS(svg.namespaceURI, "text");
    state.setAttribute("x", String(x + 12));
    state.setAttribute("y", String(y + 57));
    state.classList.add("knowledge-node-state");
    state.textContent = trust.join(" / ") || "no returned assertion";
    group.append(state);
    svg.append(group);
  });
  const scroll = kEl("div");
  scroll.className = "knowledge-graph-scroll";
  scroll.append(svg);
  section.append(scroll);
  if (all.filter(item => item.object && item.subject).length > graphEdges.length || labels.length >= 12) {
    section.append(kEl("p", "Graph view is bounded to 12 nodes and 16 returned relationships; the evidence list retains the full returned bundle."));
  }
  return section;
}
