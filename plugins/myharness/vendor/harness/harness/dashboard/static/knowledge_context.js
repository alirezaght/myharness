"use strict";

async function loadKnowledgeContext(container, taskId, snapshot, receipt) {
  const scope = `${taskId}:${snapshot || "current"}`;
  if (container._scope !== scope) { container._selectedReceipt = null; container._scope = scope; }
  receipt = receipt || container._selectedReceipt;
  const sequence = (container._sequence || 0) + 1;
  container._sequence = sequence;
  const request = { task: taskId };
  if (snapshot) request.snapshot_id = snapshot;
  if (receipt) request.receipt_id = receipt;
  try {
    const result = await postJson("/api/knowledge/context", request);
    if (container._sequence !== sequence || !container.isConnected) return;
    if (!result.res?.ok) throw new Error(result.data?.error || result.netErr || "No response");
    const data = result.data;
    if (JSON.stringify(data) === container._identity) return;
    const wasOpen = container.querySelector("details")?.open;
    const view = captureKnowledgeStatusView(container);
    const receiptFocused = container.contains(document.activeElement) && document.activeElement.tagName === "SELECT";
    const exactFocused = container.contains(document.activeElement) && document.activeElement.tagName === "PRE";
    const exactScroll = container.querySelector("pre")?.scrollTop || 0;
    const panel = kEl("details");
    panel.className = "knowledge-context-overlay";
    panel.open = wasOpen || false;
    panel.append(kEl("summary", "Recorded task / agent context"));
    panel.append(kEl("p", "Exact server-return-prepared content; model use unobserved. This is a task overlay on the same project graph."));
    if (data.deliveries?.length) {
      panel.append(kEl("p", `Latest ${data.delivery_limit || 100} recorded deliveries at most. Select a receipt and its snapshot for history.`));
      const selection = kEl("select");
      selection.setAttribute("aria-label", "Recorded context receipt");
      for (const delivery of data.deliveries) {
        const option = kEl("option", `${delivery.created_at} · ${delivery.receipt_id}`);
        option.value = delivery.receipt_id;
        selection.append(option);
      }
      selection.value = data.receipt_id || receipt || data.deliveries[0].receipt_id;
      selection.addEventListener("change", () => {
        container._selectedReceipt = selection.value;
        loadKnowledgeContext(container, taskId, snapshot, selection.value);
      });
      panel.append(selection);
    }
    if (data.status !== "available") panel.append(kEl("p", data.reason));
    else {
      panel.append(
        kEl("p", `${data.role} · ${data.principal_id} · execution ${data.execution_id} · snapshot ${data.snapshot_id} · ${data.historical ? "historical" : "current evidence checked"}`),
        kEl("p", `Receipt ${data.receipt_id} · bundle ${data.bundle_hash} · presentation sha256 ${data.presentation.sha256} · ${data.presentation.size} bytes`));
      panel.append(kEl("p", `Selection and stage: ${JSON.stringify(data.selection)}`));
      const exact = kEl("pre", JSON.stringify(data.context, null, 2));
      exact.className = "knowledge-source-text";
      exact.setAttribute("aria-label", "Exact prepared context content");
      exact.tabIndex = 0;
      panel.append(exact);
    }
    container.replaceChildren(panel);
    container._identity = JSON.stringify(data);
    restoreKnowledgeStatusView(container, view);
    if (receiptFocused) container.querySelector("select")?.focus({ preventScroll: true });
    if (exactFocused) container.querySelector("pre")?.focus({ preventScroll: true });
    if (container.querySelector("pre")) container.querySelector("pre").scrollTop = exactScroll;
  } catch (error) {
    if (container._sequence !== sequence || !container.isConnected) return;
    container.replaceChildren(kEl("p", `Recorded context unavailable: ${error.message}. Explore again to retry.`));
  }
}
