"use strict";

// State belongs to the retained task panel. Every request is fenced by its selection.
function renderKnowledgeExplorer(taskId) {
  const root = kEl("section");
  root.className = "knowledge-explorer";
  root.setAttribute("aria-label", "Project context explorer");
  const state = { taskId, sequence: 0, selected: null, expanded: new Set(), zoom: 1, scrollOffsets: new Map(), data: null };
  const snapshots = new Map();
  let previousSnapshot = "";
  root._explorerState = state;
  root.addEventListener("scroll", event => {
    const key = event.target?.dataset?.scrollKey;
    if (key) state.scrollOffsets.set(key, [event.target.scrollLeft, event.target.scrollTop]);
  }, true);
  // The dashboard reuses this panel while replacing its task DOM after SSE.
  // Moving it between parents clears browser scroll positions, so restore the
  // last observed offsets once the same Explorer is attached again.
  const dashboardMain = document.getElementById("main") || document.querySelector("main");
  const observer = new MutationObserver(records => {
    if (!records.length) return;
    if (!root.isConnected) { observer.disconnect(); return; }
    requestAnimationFrame(() => {
      if (!root.isConnected) return;
      for (const [key, [left, top]] of state.scrollOffsets) {
        const scroller = [...root.querySelectorAll("[data-scroll-key]")]
          .find(node => node.dataset.scrollKey === key);
        if (scroller) { scroller.scrollLeft = left; scroller.scrollTop = top; }
      }
    });
  });
  if (dashboardMain) observer.observe(dashboardMain, { childList: true });
  root.append(kEl("h4", "Explore project context"));
  const form = kEl("form");
  form.className = "knowledge-explorer-controls";
  const control = (name, label, options) => {
    const wrapper = kEl("label", label);
    const input = kEl("select");
    input.name = name;
    input.setAttribute("aria-label", label);
    for (const [value, text] of options) {
      const option = kEl("option", text);
      option.value = value;
      input.append(option);
    }
    wrapper.append(input);
    form.append(wrapper);
    return input;
  };
  const view = control("view", "View", [["architecture", "Logical architecture"], ["code", "Code navigation"], ["impact", "Change impact"], ["history", "Decisions and history"]]);
  const snapshot = control("snapshot", "Snapshot", [["", "Current snapshot"]]);
  const direction = control("direction", "Direction", [["both", "Incoming and outgoing"], ["incoming", "Incoming"], ["outgoing", "Outgoing"]]);
  const relation = control("relation", "Relationship", [["", "All relationship types"]]);
  const search = kEl("input");
  search.type = "search";
  search.name = "search";
  search.maxLength = 4096;
  search.placeholder = "Search project context";
  search.setAttribute("aria-label", "Find project context");
  const submit = kEl("button", "Explore");
  submit.type = "submit";
  const overview = kEl("button", "Project overview");
  overview.type = "button";
  overview.addEventListener("click", () => { state.selected = null; search.value = ""; load(); });
  form.append(search, submit, overview);
  root.append(form);
  const status = kEl("p", "Loading project overview…");
  status.setAttribute("role", "status");
  status.className = "knowledge-explorer-status";
  root.append(status);
  const scopeIdentity = kEl("details");
  scopeIdentity.className = "knowledge-scope-identity";
  scopeIdentity.append(kEl("summary", "Full project and snapshot identity"));
  root.append(scopeIdentity);
  const content = kEl("div");
  content.className = "knowledge-explorer-content";
  const context = kEl("div");
  context.className = "knowledge-context";
  root.append(content, context);
  const scopeKey = () => [snapshot.value, view.value, search.value, relation.value, direction.value, state.selected].join("\0");
  async function load() {
    const sequence = ++state.sequence;
    context._sequence = (context._sequence || 0) + 1;
    const key = scopeKey();
    status.textContent = "Loading selected scope… Previous view retained until this request completes.";
    const request = { task: taskId, view: view.value, direction: direction.value };
    for (const [name, value] of [["search", search.value], ["focus", state.selected], ["relation", relation.value], ["snapshot_id", snapshot.value]]) {
      if (value) request[name] = value;
    }
    try {
      const result = await postJson("/api/knowledge/explore", request);
      if (sequence !== state.sequence || key !== scopeKey() || !root.isConnected) return;
      if (!result.res?.ok) throw new Error(result.data?.error || result.netErr || "No response");
      const data = result.data;
      state.data = data;
      status.textContent = `${data.status} · ${data.historical ? "Historical" : "Current"} snapshot ${(data.snapshot_id || "unavailable").slice(0, 12)}. ${data.coverage_notice || "Refresh to create an index."}`;
      scopeIdentity.replaceChildren(
        kEl("summary", "Full project and snapshot identity"),
        kEl("p", `Repository: ${data.repository}`),
        kEl("p", `Project: ${data.project_id}`),
        kEl("p", `Task: ${taskId}`),
        kEl("p", `Snapshot: ${data.snapshot_id || "unavailable"}`),
      );
      // Keep controls and their focus/selection intact; update options only when changed.
      updateKnowledgeOptions(snapshot, [["", "Current snapshot"], ...(data.snapshots || []).map(s => [s.snapshot_id, `${s.created_at} · ${s.snapshot_id.slice(0, 12)}`])]);
      updateKnowledgeOptions(relation, [["", "All relationship types"], ...(data.relations || []).map(r => [r, r])]);
      renderExplorerContent(content, data, state, selected => { state.selected = selected; load(); });
      if (typeof loadKnowledgeContext === "function") loadKnowledgeContext(context, taskId, snapshot.value || null);
    } catch (error) {
      if (sequence !== state.sequence || key !== scopeKey() || !root.isConnected) return;
      status.textContent = `Explorer unavailable: ${error.message}. Previous view may be stale. Use Explore to retry or refresh the project index.`;
    }
  }
  form.addEventListener("submit", event => { event.preventDefault(); state.selected = null; load(); });
  for (const input of [view, snapshot, direction, relation]) input.addEventListener("change", () => {
    if (input === snapshot) {
      snapshots.set(previousSnapshot, { selected: state.selected, expanded: state.expanded, zoom: state.zoom });
      const restored = snapshots.get(snapshot.value);
      state.selected = restored?.selected || null;
      state.expanded = restored?.expanded || new Set();
      state.zoom = restored?.zoom || 1;
      previousSnapshot = snapshot.value;
      context._selectedReceipt = null;
    }
    load();
  });
  root._reloadExplorer = load;
  root._reloadContext = () => loadKnowledgeContext(context, taskId, snapshot.value || null, context._selectedReceipt);
  // The caller attaches the panel before the asynchronous response arrives.
  load();
  return root;
}

function updateKnowledgeOptions(select, options) {
  const existing = [...select.options].map(o => [o.value, o.textContent]);
  if (JSON.stringify(existing) === JSON.stringify(options)) return;
  const selected = select.value;
  // Retain a selected historical filter even when absent from the bounded latest list.
  if (selected && !options.some(([value]) => value === selected)) options.push([selected, selected]);
  select.replaceChildren(...options.map(([value, text]) => {
    const option = kEl("option", text); option.value = value; return option;
  }));
  select.value = selected;
}

function renderExplorerContent(container, data, state, select) {
  const old = container._identity;
  const identity = JSON.stringify(data);
  if (old === identity) return;
  const bundle = data.bundle ? { ...data.bundle } : null;
  if (bundle) delete bundle.receipt_id;
  const evidenceIdentity = JSON.stringify({
    task: state.taskId,
    repository: data.repository,
    project: data.project_id,
    snapshot: data.snapshot_id,
    activeSnapshot: data.active_snapshot_id,
    historical: data.historical,
    scope: {
      view: data.view,
      focus: data.focus ?? null,
      search: data.search ?? "",
      direction: data.direction ?? "both",
      relation: data.relation ?? "",
    },
    bundle,
  });
  const retainedAssertions = container._evidenceIdentity === evidenceIdentity
    ? new Map([...container.querySelectorAll(".knowledge-assertion")]
      .map(article => [article.id, article]))
    : null;
  const view = captureKnowledgeStatusView(container);
  const openDisclosures = new Set([...container.querySelectorAll("details")]
    .filter(n => n.open).map(n => n.dataset.explorerKey || n.querySelector("summary")?.textContent));
  const focused = container.contains(document.activeElement) ? document.activeElement.dataset.explorerKey : null;
  const scrolls = [...container.querySelectorAll("[data-scroll-key]")].map(n => [n.dataset.scrollKey, n.scrollLeft, n.scrollTop]);
  const fragment = document.createDocumentFragment();
  fragment.append(kEl("p", `Dependency analysis: ${data.dependency_analysis}. Absent analysis does not mean zero dependencies.`));
  if (data.bounds) fragment.append(kEl("p", `Bounded to ${data.bounds.max_nodes} nodes and ${data.bounds.max_edges} edges; ${data.bounds.omitted_seeds} candidate entities omitted, ${data.bounds.omitted_nodes} nodes and ${data.bounds.omitted_edges} edges omitted, ${data.bounds.omitted_assertions} returned observations hidden by view filters. ${data.bounds.truncated ? "Retrieval truncated." : ""}`));
  if (data.revision) {
    const revision = kEl("details");
    revision.append(kEl("summary", "Selected worktree / revision identity"), kEl("p", JSON.stringify(data.revision)));
    fragment.append(revision);
  }
  if (data.view === "impact") fragment.append(kEl("p", data.impact_notice));
  if (data.bundle) {
    renderCoverage(fragment, "Missing coverage", data.bundle.coverage);
    renderCoverage(fragment, "Stale or withheld evidence", data.bundle.staleness);
    renderCoverage(fragment, "Conflicting claims", data.bundle.conflicts);
    renderCoverage(fragment, "Identity uncertainty", data.bundle.ambiguities);
    if (Object.keys(data.bundle.exclusions || {}).length) fragment.append(kEl("p", `Retrieval omissions: ${JSON.stringify(data.bundle.exclusions)}`));
  }
  if (!data.nodes.length) fragment.append(kEl("p", "No eligible matching context. Refresh the index, change the filter, or inspect a different snapshot. Missing relationships and rationale remain unknown."));
  const toolbar = kEl("div");
  const zoom = kEl("input");
  zoom.type = "range"; zoom.min = "75"; zoom.max = "150"; zoom.value = String(state.zoom * 100);
  zoom.setAttribute("aria-label", "Graph zoom");
  zoom.dataset.explorerKey = "zoom";
  toolbar.append(kEl("span", "Graph zoom "), zoom);
  fragment.append(toolbar);
  const groups = kEl("div");
  groups.className = "knowledge-component-groups";
  groups.dataset.scrollKey = "groups";
  groups.style.fontSize = `${state.zoom}em`;
  zoom.addEventListener("input", () => {
    state.zoom = Number(zoom.value) / 100;
    groups.style.fontSize = `${state.zoom}em`;
    const diagram = container.querySelector(".knowledge-graph-svg");
    if (diagram) diagram.style.width = `${850 * state.zoom}px`;
  });
  for (const group of data.groups) {
    const details = kEl("details");
    details.dataset.explorerKey = group.id;
    details.open = state.expanded.has(group.id);
    const summary = kEl("summary", `${group.label} (${group.members.length}) · ${group.basis}`);
    summary.dataset.explorerKey = group.id;
    details.append(summary);
    details.addEventListener("toggle", () => { if (details.open) state.expanded.add(group.id); else state.expanded.delete(group.id); });
    for (const id of group.members) {
      const node = data.nodes.find(n => n.id === id);
      const card = kEl("article");
      card.className = "knowledge-component";
      const button = kEl("button", `${node.label} · ${node.kind}`);
      button.type = "button";
      button.dataset.explorerKey = id;
      button.dataset.contextNode = id;
      button.setAttribute("aria-pressed", String(id === state.selected));
      button.addEventListener("click", () => select(id));
      card.append(button, kEl("p", node.classification), kEl("p", node.purpose || "Purpose not documented in the returned evidence. Expand sources for details."));
      details.append(card);
    }
    groups.append(details);
  }
  // Put the navigable overview before longer coverage and identity evidence so
  // narrow viewports can reach components without paging through diagnostics.
  fragment.insertBefore(groups, fragment.firstChild);
  if (data.edges.length) {
    const diagram = renderKnowledgeGraph({ assertions: data.edges });
    diagram.querySelector("h4").textContent = "Logical relationship overview";
    diagram.querySelector("p").textContent = "Directed evidence paths. Dashed arrows denote inferred claims. The grouped overview and full typed relationship list remain available below.";
    for (const node of diagram.querySelectorAll("[data-knowledge-node]")) {
      const activate = () => select(node.dataset.knowledgeNode);
      node.addEventListener("click", activate);
      node.addEventListener("keydown", event => {
        if (event.key === "Enter" || event.key === " ") { event.preventDefault(); activate(); }
      });
      node.dataset.explorerKey = `diagram:${node.dataset.knowledgeNode}`;
    }
    diagram.querySelector(".knowledge-graph-scroll").dataset.scrollKey = "diagram";
    diagram.querySelector("svg").style.width = `${850 * state.zoom}px`;
    for (const edge of diagram.querySelectorAll("[data-knowledge-edge]")) {
      edge.setAttribute("role", "button");
      edge.setAttribute("tabindex", "0");
      edge.setAttribute("aria-label", `${edge.querySelector("title")?.textContent}. Open relationship explanation.`);
      edge.dataset.explorerKey = `diagram-edge:${edge.dataset.knowledgeEdge}`;
      const activate = () => {
        const explanation = [...container.querySelectorAll("[data-relationship]")]
          .find(n => n.dataset.relationship === edge.dataset.knowledgeEdge);
        if (explanation) {
          explanation.open = true;
          state.expanded.add(edge.dataset.knowledgeEdge);
          explanation.querySelector("summary").focus({ preventScroll: true });
          explanation.scrollIntoView({ block: "nearest" });
        }
      };
      edge.addEventListener("click", activate);
      edge.addEventListener("keydown", event => {
        if (event.key === "Enter" || event.key === " ") { event.preventDefault(); activate(); }
      });
    }
    fragment.append(diagram);
  }
  const relationships = kEl("section");
  relationships.className = "knowledge-directed-relationships";
  relationships.append(kEl("h4", "Directed relationships and explanations"));
  for (const edge of data.edges) {
    const details = kEl("details");
    details.className = edge.inferred ? "knowledge-edge inferred" : "knowledge-edge";
    details.open = state.expanded.has(edge.id);
    details.dataset.relationship = edge.id;
    const summary = kEl("summary", `${edge.from} → ${edge.predicate} → ${edge.to}${edge.inferred ? " · inferred claim" : " · source-backed observation"}`);
    summary.dataset.explorerKey = edge.id;
    details.append(summary, kEl("p", edge.text || "Rationale not documented."),
      kEl("p", `${edge.origin} · ${edge.verification} · confidence ${edge.confidence} · ${edge.historical ? "historical" : "current source checked"} · execution approval not conferred`));
    details.addEventListener("toggle", () => { if (details.open) state.expanded.add(edge.id); else state.expanded.delete(edge.id); });
    for (const citation of edge.citations) details.append(kEl("p", `${citation.locator} · bytes ${citation.start_byte}–${citation.end_byte} · source sha256 ${citation.content_sha256} · ${citation.observation_json}`));
    const focus = kEl("button", "Follow target");
    focus.type = "button";
    focus.dataset.explorerKey = `follow:${edge.id}`;
    focus.addEventListener("click", () => select(edge.to));
    details.append(focus);
    relationships.append(details);
  }
  if (!data.edges.length) relationships.append(kEl("p", "No relationships returned for this view. Dependency completeness is unknown."));
  fragment.append(relationships);
  if (data.paths?.length) {
    const paths = kEl("details");
    paths.append(kEl("summary", "Typed paths and likely impact"));
    for (const path of data.paths) paths.append(kEl("p", path.edges.map(e => `${e.from} — ${e.predicate} (${e.direction}) → ${e.to}`).join("; ")));
    fragment.append(paths);
  }
  if (data.bundle?.assertions.length) {
    const sources = kEl("details");
    sources.dataset.explorerKey = "sources";
    sources.open = state.expanded.has("sources");
    const summary = kEl("summary", "Source observations, decisions and rationale");
    summary.dataset.explorerKey = "sources";
    sources.append(summary);
    sources.addEventListener("toggle", () => { if (sources.open) state.expanded.add("sources"); else state.expanded.delete("sources"); });
    const evidence = kEl("div");
    renderKnowledgeResults(evidence, state.taskId, data.bundle, `knowledge-explorer-${state.taskId}`);
    // The logical explorer is the primary graph; evidence stays a cited list.
    evidence.querySelector(".knowledge-graph")?.remove();
    evidence.querySelector(".knowledge-graph-selection")?.remove();
    sources.append(evidence);
    fragment.append(sources);
  }
  if (retainedAssertions) {
    for (const article of fragment.querySelectorAll(".knowledge-assertion")) {
      const previous = retainedAssertions.get(article.id);
      if (previous) article.replaceWith(previous);
    }
  }
  container.replaceChildren(fragment);
  container._identity = identity;
  container._evidenceIdentity = evidenceIdentity;
  for (const disclosure of container.querySelectorAll("details")) {
    if (openDisclosures.has(disclosure.dataset.explorerKey || disclosure.querySelector("summary")?.textContent)) disclosure.open = true;
  }
  restoreKnowledgeStatusView(container, view);
  if (focused) [...container.querySelectorAll("[data-explorer-key]")].find(n => n.dataset.explorerKey === focused)?.focus({ preventScroll: true });
  for (const [key, left, top] of scrolls) {
    const node = [...container.querySelectorAll("[data-scroll-key]")].find(n => n.dataset.scrollKey === key);
    if (node) {
      node.scrollLeft = left; node.scrollTop = top;
      state.scrollOffsets.set(key, [left, top]);
    }
  }
}
