import { App } from "@modelcontextprotocol/ext-apps";
import { renderDiagram, renderChangeIllustration } from "./diagram.js";
const app = new App({ name: "Harness review", version: "1.0.0" }, {});
const root = document.getElementById("review");
let state = null,
  capability = null,
  task = null,
  busy = false,
  disconnected = false;
let selected = "",
  message = "",
  conflict = false;
const drafts = new Map();
const changeSelections = new Map();
const retiredCapabilities = new Set();
let approvalOutcome = null;
const el = (tag, text, attrs = {}) => {
  const e = document.createElement(tag);
  if (text != null) e.textContent = text;
  for (const [k, v] of Object.entries(attrs)) e.setAttribute(k, String(v));
  return e;
};
const append = (parent, ...children) => {
  parent.append(...children);
  return parent;
};
const button = (text, action, disabled = false) => {
  const e = el("button", text, { type: "button" });
  e.disabled = disabled;
  e.addEventListener("click", action);
  return e;
};
function field(label, key, value, rows = 3) {
  const box = el("label", label);
  const input = el("textarea", null, {
    "aria-label": label,
    rows,
    "data-draft": key,
    "data-original": value || "",
  });
  input.value = drafts.has(key) ? drafts.get(key) : value || "";
  input.addEventListener("input", () => {
    drafts.set(key, input.value);
    const approval = document.getElementById("native-approve");
    const confirmation = document.getElementById("native-review-confirm");
    if (approval) approval.disabled = true;
    if (confirmation) confirmation.checked = false;
  });
  box.append(input);
  return [box, input];
}
function accept(result, approvalPayload = null) {
  const data = result?._meta?.harness;
  if (!data) {
    message =
      "This host did not deliver the component metadata. Use the Harness dashboard to continue.";
    capability = null;
    render();
    return false;
  }
  if (retiredCapabilities.has(data.capability)) return false;
  const next = data.snapshot?.task?.id;
  if (capability && data.capability !== capability)
    retiredCapabilities.add(capability);
  if (task && next !== task) {
    drafts.clear();
    changeSelections.clear();
    approvalOutcome = null;
    selected = "";
  }
  if (data.status < 400 && data.result?.approval) {
    approvalOutcome = {
      task: next,
      result: data.result,
      payload: approvalPayload || approvalOutcome?.payload || null,
    };
  }
  task = next;
  capability = data.capability;
  state = data.snapshot;
  busy = false;
  if (data.status >= 400) {
    conflict = true;
    message =
      data.result?.error ||
      "The task changed. Refresh and review before retrying.";
  } else {
    conflict = false;
    message = "";
  }
  render();
  return data.status < 400;
}
async function call(operation, payload = {}, clear = []) {
  if (busy || !capability) return;
  const current = capability;
  busy = true;
  message = "Saving…";
  render();
  try {
    const result = await app.callServerTool({
      name: "harness_ui",
      arguments: { capability: current, operation, payload },
    });
    if (current !== capability) return;
    if (result.isError && !result._meta?.harness) {
      message =
        "The component session is unavailable. Reopen this task from Harness.";
      capability = null;
      busy = false;
      render();
      return;
    }
    if (result._meta?.harness?.status < 400)
      for (const key of clear) drafts.delete(key);
    if (accept(result, operation === "approve" ? payload : null)) {
      message =
        operation === "refresh"
          ? "Refreshed."
          : operation === "approve"
            ? "Approval recorded."
            : "Saved.";
    }
    render();
  } catch {
    busy = false;
    disconnected = true;
    message =
      "Connection lost. Your pending edits remain here. Reopen the component to continue.";
    render();
  }
}
function editable() {
  return Boolean(
    state?.native?.writes && capability && !busy && !disconnected && !conflict,
  );
}
function author(operation, payload, clear = []) {
  return call(
    operation,
    {
      expected: state.authoring.base,
      request_id: crypto.randomUUID(),
      ...payload,
    },
    clear,
  );
}
function interview(parent) {
  const section = append(el("section"), el("h2", "Interview"));
  const questions = state.authoring?.questions || [];
  for (const q of questions) {
    const article = append(
      el("article"),
      el("h3", q.display_text || q.text),
      el("small", `Q${q.id} · ${q.status}`),
    );
    if (q.answer) article.append(el("p", q.answer));
    if (q.status === "open") {
      const key = `answer:${q.id}`;
      const [box, input] = field(`Answer question ${q.id}`, key, "");
      article.append(box);
      article.append(
        button(
          "Save answer",
          () =>
            author(
              "answer",
              {
                question: q.id,
                mode: "answer",
                answer: input.value,
                source: null,
                ref: null,
              },
              [key],
            ),
          !editable(),
        ),
      );
    }
    section.append(article);
  }
  if (!questions.length)
    section.append(el("p", "No interview questions are recorded."));
  parent.append(section);
}
function spec(parent) {
  const section = append(el("section"), el("h2", "Specification"));
  const body =
    state.authoring?.working?.body ??
    state.authoring?.effective_body ??
    state.task?.spec?.shown?.body ??
    "";
  const [box, input] = field("Specification text", "spec", body, 14);
  input.classList.add("spec");
  section.append(box);
  section.append(
    button(
      "Save specification",
      () => author("save-spec", { body: input.value }, ["spec"]),
      !editable(),
    ),
  );
  parent.append(section);
}
function planning(parent) {
  const section = append(el("section"), el("h2", "Plan"));
  const planning = state.authoring?.planning;
  const entries = planning?.design || [];
  const effectiveText = (item) =>
    item.status === "modified" && item.response
      ? item.response
      : item.statement;
  for (const item of entries) {
    const record = append(
      el("article"),
      el("small", `E${item.id} · ${item.section} · ${item.status}`),
      el("p", effectiveText(item)),
    );
    if (item.rationale) record.append(el("p", item.rationale));
    if (item.status === "modified" && item.response) {
      record.append(
        append(
          el("details"),
          el("summary", "Original recommendation"),
          el("p", item.statement),
        ),
      );
    }
    section.append(record);
  }
  if (!entries.length)
    section.append(
      el(
        "p",
        state.task?.phase
          ? `Current phase · ${state.task.phase}`
          : "No plan recorded.",
      ),
    );
  section.append(el("h3", "Test scenarios"));
  const scenarios = planning?.scenarios || [];
  for (const item of scenarios) {
    const record = append(
      el("article"),
      el("small", `S${item.id} · ${item.category} · ${item.status}`),
      el("p", effectiveText(item)),
    );
    if (item.covers?.length)
      record.append(el("small", `Covers ${item.covers.join(", ")}`));
    if (item.mock) record.append(el("p", `Simulated boundary · ${item.mock}`));
    if (item.mock_justification)
      record.append(el("p", item.mock_justification));
    if (item.concern) record.append(el("p", item.concern, { class: "notice" }));
    section.append(record);
  }
  if (!scenarios.length)
    section.append(el("p", "No test scenarios are recorded."));
  const testPlan = planning?.test_plan;
  if (testPlan) {
    section.append(
      el(
        "p",
        testPlan.approved ? "Test plan approved." : "Test plan needs review.",
      ),
    );
    if (testPlan.review?.approval)
      section.append(el("small", testPlan.review.approval.content_hash));
    for (const item of testPlan.review?.unresolved || []) {
      section.append(
        el(
          "p",
          `${item.ref} · ${item.state}${item.text ? ` · ${item.text}` : ""}`,
        ),
      );
    }
  }
  const [box, input] = field("Plan note", "plan-note", "");
  section.append(box);
  section.append(
    button(
      "Propose plan note",
      () =>
        author(
          "planning",
          {
            operation: {
              op: "design-add",
              section: "components",
              text: input.value,
              delegated: false,
            },
          },
          ["plan-note"],
        ),
      !editable(),
    ),
  );
  parent.append(section);
}
function chooseElement(id, focusKey) {
  selected = id;
  render(focusKey);
}
function diagrams(parent) {
  const section = append(el("section"), el("h2", "Diagrams and comments"));
  const diagramState = state.task?.diagrams || {};
  const current = diagramState.current;
  const scenes = current?.diagrams || [];
  if (diagramState.provenance && scenes.length)
    section.append(el("p", diagramState.provenance));
  if (diagramState.unavailable)
    section.append(el("p", diagramState.unavailable, { role: "alert" }));
  if (diagramState.outdated)
    section.append(
      el(
        "p",
        "The recorded design diagram is outdated. Refresh and review the current design before adding comments.",
        { class: "notice" },
      ),
    );
  for (const issue of diagramState.issues || [])
    section.append(
      el("p", issue.message || issue.text || "Diagram notation needs review."),
    );
  if (diagramState.hint) section.append(el("p", diagramState.hint));
  if (current)
    section.append(el("small", `Design diagram version ${current.version}`));
  const implementation = diagramState.implementation;
  if (implementation) {
    const key = JSON.stringify([
      task,
      implementation.binding,
      implementation.caption,
    ]);
    section.append(
      renderChangeIllustration(
        implementation,
        changeSelections.get(key),
        (id, focusKey) => {
          changeSelections.set(key, id);
          render(focusKey);
        },
      ),
    );
  }
  for (const proposal of diagramState.proposals || []) {
    section.append(
      el("h3", `Pending design proposal ${proposal.ref || proposal.entry_id}`),
    );
    section.append(
      el(
        "p",
        "This proposal is awaiting a design decision. Its diagram is read-only.",
      ),
    );
    for (const [index, scene] of (proposal.diagrams || []).entries()) {
      const canvas = el("div", null, {
        class: "diagram",
        "data-pan": `proposal:${proposal.entry_id}:${index}`,
      });
      canvas.append(
        renderDiagram(
          scene,
          index,
          null,
          () => {},
          `proposal-${proposal.entry_id}`,
        ),
      );
      section.append(canvas);
    }
  }
  if (diagramState.guidance && !scenes.length && !implementation)
    section.append(el("p", diagramState.guidance));
  const items = new Map();
  for (const [index, scene] of scenes.entries()) {
    section.append(el("h3", scene.title || scene.type));
    const canvas = el("div", null, {
      class: "diagram",
      "data-pan": `design:${scene.type}:${index}`,
    });
    for (const item of scene.items || []) items.set(item.id, item);
    canvas.append(renderDiagram(scene, index, selected, chooseElement));
    section.append(canvas);
  }
  const label = el("label", "Comment on component or relationship");
  const picker = el("select", null, {
    "aria-label": "Comment on component or relationship",
    "data-focus": "diagram-picker",
  });
  picker.append(el("option", "Choose an element", { value: "" }));
  for (const item of items.values())
    picker.append(
      el("option", `${item.kind} · ${item.label}`, { value: item.id }),
    );
  if (!items.has(selected)) selected = "";
  picker.value = selected;
  picker.addEventListener("change", () =>
    chooseElement(picker.value, "diagram-picker"),
  );
  label.append(picker);
  section.append(label);
  if (!scenes.length && !implementation)
    section.append(el("p", "No current design diagram version is recorded."));
  const key = `comment:${selected}`;
  const [box, input] = field("Diagram comment", key, "");
  section.append(box);
  section.append(
    button(
      "Add comment",
      () =>
        call(
          "add-comment",
          {
            version: current.version,
            element: selected,
            kind: "correction",
            text: input.value,
            request_id: crypto.randomUUID(),
          },
          [key],
        ),
      !editable() ||
        !selected ||
        !current ||
        Boolean(diagramState.outdated || diagramState.unavailable),
    ),
  );
  for (const c of state.task?.comments?.items || []) {
    const article = append(
      el("article"),
      el("small", `${c.element_label} · version ${c.version} · ${c.status}`),
      el("p", c.text),
    );
    if (c.status === "addressed")
      article.append(
        button(
          "Resolve comment",
          () => call("resolve-comment", { comment: c.id }),
          !editable(),
        ),
      );
    if (c.status === "resolved")
      article.append(
        button(
          "Reopen comment",
          () => call("reopen-comment", { comment: c.id }),
          !editable(),
        ),
      );
    section.append(article);
  }
  parent.append(section);
}
function renderApprovalOutcome(section) {
  const recorded = approvalOutcome?.task === task ? approvalOutcome : null;
  const execution = state.task?.execution;
  const approval = recorded?.result?.approval;
  if (approval) {
    section.append(el("h3", "Recorded approval"));
    section.append(
      el(
        "p",
        `Approval #${approval.id} · specification v${approval.spec_version}`,
      ),
    );
    section.append(el("small", approval.content_hash));
  }
  const attempt = recorded?.result?.launch;
  const launch =
    attempt ||
    (execution
      ? {
          status: execution.status,
          mode: execution.mode,
          error: execution.error,
          continuation: execution.in_session,
        }
      : null);
  const sameExecution =
    !recorded?.result?.execution?.id ||
    !execution ||
    recorded.result.execution.id === execution.id;
  const sameApproval =
    !approval || !execution || execution.approval_id === approval.id;
  if (!launch) return;
  const inSession =
    launch.mode === "in-session" || execution?.mode === "in-session";
  const unavailable = Boolean(launch.error || launch.status === "Unavailable");
  const label = inSession ? "AL initialization" : "AL launch";
  const outcome = el("div", null, { "data-approval-outcome": "" });
  outcome.append(el("h3", attempt ? `Last ${label} attempt` : label));
  outcome.append(
    el("p", `${label} · ${launch.status || launch.state || "requested"}`, {
      role: unavailable ? "alert" : "status",
    }),
  );
  if (launch.error) outcome.append(el("p", launch.error));
  if (launch.refresh_error)
    outcome.append(el("p", launch.refresh_error, { role: "alert" }));
  if (attempt && execution) {
    outcome.append(
      el(
        "p",
        `Current execution · ${execution.status} · ${execution.mode || "mode unavailable"}`,
      ),
    );
    if (execution.error && execution.error !== attempt.error)
      outcome.append(el("p", execution.error, { role: "alert" }));
  }
  const continuation = execution
    ? execution.in_session
    : sameExecution && sameApproval
      ? launch.continuation
      : null;
  if (inSession && continuation?.instruction)
    outcome.append(el("p", continuation.instruction));
  if (continuation?.error)
    outcome.append(el("p", continuation.error, { role: "alert" }));
  if (unavailable) {
    outcome.append(
      el(
        "p",
        "The approval remains recorded. Retry this initialization or launch, or refresh to inspect its current state.",
      ),
    );
    if (recorded?.payload && sameExecution && sameApproval) {
      const recovery = button(
        inSession ? "Retry AL initialization" : "Retry AL launch",
        () => call("approve", recorded.payload),
        !editable() || !state.native?.approval,
      );
      recovery.setAttribute("data-focus", "approval-retry");
      outcome.append(recovery);
    } else if (continuation?.status_command) {
      outcome.append(el("pre", continuation.status_command));
    }
  }
  section.append(outcome);
}
function approval(parent) {
  const final = state.task?.approval_center?.final;
  const section = append(el("section"), el("h2", "Review and approve"));
  if (final?.blockers?.some((row) => row.code === "approved")) {
    section.append(el("p", "Specification approved."));
  }
  for (const blocker of final?.blockers || [])
    section.append(el("p", blocker.message || blocker.text || blocker.code));
  if (final?.spec_hash)
    section.append(
      el(
        "small",
        `Specification ${final.spec_hash} · diagram ${final.version ?? "none"}`,
      ),
    );
  const confirm = el("input", null, {
    type: "checkbox",
    id: "native-review-confirm",
    "aria-label": "I reviewed this specification, plan and diagram",
  });
  const label = el("label");
  label.append(
    confirm,
    document.createTextNode(" I reviewed this specification, plan and diagram"),
  );
  section.append(label);
  const canApprove = () =>
    editable() &&
    state.native.approval &&
    final?.enabled &&
    confirm.checked &&
    ![...root.querySelectorAll("[data-draft]")].some(
      (input) => input.value !== input.getAttribute("data-original"),
    );
  const action = button(
    "Approve and implement",
    () =>
      call("approve", {
        version: final.version,
        spec_hash: final.spec_hash,
        review_hash: final.review_hash,
      }),
    true,
  );
  action.id = "native-approve";
  confirm.addEventListener("change", () => {
    action.disabled = !canApprove();
  });
  section.append(action);
  if (!state.native?.approval)
    section.append(
      el(
        "p",
        "Approval needs an established execution provider in this desktop session.",
      ),
    );
  renderApprovalOutcome(section);
  parent.append(section);
}
function render(focusKey = null) {
  const preserve = root.getAttribute("data-task") === task;
  const pans = new Map(
    preserve
      ? [...root.querySelectorAll("[data-pan]")].map((node) => [
          node.getAttribute("data-pan"),
          [node.scrollLeft, node.scrollTop],
        ])
      : [],
  );
  const scroll = preserve ? [window.scrollX, window.scrollY] : null;
  focusKey = focusKey || document.activeElement?.getAttribute("data-focus");
  const active = document.activeElement?.getAttribute("data-draft");
  const start = document.activeElement?.selectionStart;
  const end = document.activeElement?.selectionEnd;
  root.replaceChildren();
  root.setAttribute("data-task", task || "");
  append(
    root,
    append(
      el("header"),
      el("h1", "Harness review"),
      button("Refresh", () => call("refresh"), busy || !capability),
    ),
  );
  if (message)
    root.append(
      el("p", message, {
        role: conflict || disconnected ? "alert" : "status",
        class: conflict || disconnected ? "error" : "notice",
      }),
    );
  if (!state?.task) {
    root.append(el("p", "Open an existing Harness task to review it here."));
    return;
  }
  root.append(
    el("p", state.task.request),
    el("small", `${state.task.id} · ${state.task.phase}`),
  );
  if (state.native?.limitation)
    root.append(el("p", state.native.limitation, { class: "notice" }));
  interview(root);
  spec(root);
  planning(root);
  diagrams(root);
  approval(root);
  for (const node of root.querySelectorAll("[data-pan]")) {
    const pan = pans.get(node.getAttribute("data-pan"));
    if (pan) {
      node.scrollLeft = pan[0];
      node.scrollTop = pan[1];
    }
  }
  if (scroll) window.scrollTo(scroll[0], scroll[1]);
  if (focusKey) {
    const target = [...root.querySelectorAll("[data-focus]")].find(
      (node) => node.getAttribute("data-focus") === focusKey,
    );
    target?.focus({ preventScroll: true });
  }
  if (active) {
    const input = [...root.querySelectorAll("[data-draft]")].find(
      (n) => n.getAttribute("data-draft") === active,
    );
    if (input) {
      input.focus({ preventScroll: true });
      input.setSelectionRange(start, end);
    }
  }
}
app.ontoolresult = (result) => {
  if (!busy) accept(result);
};
app.onteardown = async () => {
  capability = null;
  state = null;
  drafts.clear();
  changeSelections.clear();
  approvalOutcome = null;
  retiredCapabilities.clear();
  render();
  return {};
};
app.onclose = () => {
  disconnected = true;
  busy = false;
  capability = null;
  message = "The desktop connection closed. Your unsaved edits remain here.";
  render();
};
app.onerror = () => {
  message =
    "The desktop component could not complete its request. Refresh or reopen the task.";
  render();
};
app.onhostcontextchanged = () => {};
app.connect().catch(() => {
  disconnected = true;
  message =
    "This desktop surface cannot connect to the MCP Apps component. Continue in Harness using its dashboard or CLI.";
  render();
});
