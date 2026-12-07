"""Typed output requirements supplement, never replace, authored dependency provenance."""

from pathlib import Path

from harness import agent_contracts as C


def require_typed_result(execution, state, task_id):
    writers = [
        w
        for w in state["writers"].values()
        if w.get("task") == task_id and w.get("handoffs") and w["handoffs"][-1].get("contract")
    ]
    if not writers:
        return
    if execution is None:
        raise C.ContractError("/expected_outputs", kind="implementation-result")
    from harness.knowledge.sources import read_artifact

    store, records = _published(execution, state)
    refs = [
        state["task_package"],
        *[a["artifact"] for a in state.get("amendments", [])],
        *state.get("recorded_artifacts", []),
    ]
    refs += [h["artifact"] for w in state["writers"].values() for h in w.get("handoffs", [])]

    cache = {}

    def load(reference):
        from harness.knowledge.sources import read_artifact
        from harness.policy.context import check_deadline

        check_deadline()
        actual = next((r for r in refs if C.ref(r) == reference), None)
        if actual:
            raw = read_artifact(Path(state["task_package"]["stored_path"]).parent, actual)
        elif reference["kind"] == "execution-artifact" and store is not None:
            raw = store.buffer(reference["id"], reference["sha256"])
        else:
            raise C.ContractError("/required_inputs", kind="implementation-result")
        check_deadline()
        return raw

    def resolve(reference):
        key = tuple(reference[k] for k in ("kind", "id", "sha256"))
        if key not in cache:
            cache[key] = load(reference)
        return cache[key]

    from harness.agent_exchange import specification

    for writer in writers:
        declared = writer["handoffs"][-1]["contract"]
        C.validate(declared, specification=specification(state))
        matching = [
            r
            for r in records
            if r.get("owner") == writer.get("agent")
            and r.get("contract")
            and r["graph_revision"] == state["integration"]["graph_revision"]
        ]
        found = False
        for record in matching:
            value = record["contract"]
            C.validate(value)
            if (
                value["kind"] != "implementation-result"
                or value["context"]["subtask"] != task_id
                or value["context"]["task_revision"]
                != state["integration"]["tasks"][task_id]["revision"]
                or value["context"]["producer"] != writer.get("agent")
                or value["context"]["execution"] != execution["id"]
                or not _same_epoch(value["context"], execution, observed=store is not None)
                or value["source_specification"] != declared["source_specification"]
            ):
                continue
            if {"name": value["payload"]["record_id"], "kind": value["kind"]} not in declared[
                "expected_outputs"
            ]:
                continue
            required = [r for r in declared["required_inputs"] if r["required"]]
            if any(r not in value["required_inputs"] for r in required):
                continue
            C.validate(value, specification=specification(state), resolve=resolve)
            C.validate_dependencies(value, state, task_id, resolve)
            if store is None:  # AL validated and stored it (`al artifact output`, #298)
                base = Path(state["task_package"]["stored_path"]).parent
                raw = read_artifact(base, record["artifact"])
            else:
                raw = store.buffer(record["artifact_id"], record["sha256"])
            if C.fingerprint(raw.decode("utf-8")) != value["payload"]["record_digest"]:
                raise C.ContractError("/payload", kind="implementation-result")
            found = True
        if not found:
            raise C.ContractError("/expected_outputs", kind="implementation-result")


def _published(execution, state):
    """(draft store or None, typed output records) for the execution's mode.

    A native run's writers publish through the worker's `submit_output`, into the execution's
    draft store. An in-session run has no worker: its writers publish with AL's
    `artifact output --result` (or `--contract-file`), which validates the same contract against
    the writer's handoff and keeps the record (with its graph revision) in the AL state (#298).
    Superseded versions of a named output stay in `agent_output_history`, so a later writer that
    reuses a name does not hide an earlier writer's result; a record without a usable contract is
    not a typed result and is skipped."""
    from harness.execution_in_session import IN_SESSION, execution_mode

    if execution_mode(execution) == IN_SESSION:
        published = [
            *state.get("agent_output_history", []),
            *state.get("agent_outputs", {}).values(),
        ]
        records = []
        for record in published:
            contract = record.get("contract") if isinstance(record, dict) else None
            context = contract.get("context") if isinstance(contract, dict) else None
            producer = context.get("producer") if isinstance(context, dict) else None
            if not producer or not isinstance(record.get("artifact"), dict):
                continue
            revision = record.get("graph_revision")
            records.append({**record, "owner": producer, "graph_revision": revision})
        return None, records
    from harness.execution_artifacts import ArtifactStore

    store = ArtifactStore(
        Path(execution["handoff_path"]).parent / "operations/drafts", create=False
    )
    # This lock reads only local index metadata and is released before byte validation.
    with store.locked(read_only=True) as index:
        records = [
            dict(index["records"][ref])
            for rows in index.get("outputs", {}).values()
            for ref in rows.values()
        ]
    return store, records


def _same_epoch(context, execution, *, observed):
    """Whether the result belongs to the execution's current epoch.

    The worker stamps a native result with its epoch, and a result from an earlier epoch (a
    worker that outlived a recovery) never counts. A context AL builds carries no epoch and marks
    it "not-observed". That is accepted only for an in-session result: such a run has no worker
    that could outlive an epoch, and its run, session, execution, task and graph revisions
    still bind the result (#298). A native result must carry the current epoch."""
    pairs = (("epoch", "epoch_id"), ("authority_generation", "authority_generation"))
    for field, column in pairs:
        if context[field] == execution.get(column):
            continue
        unobserved = context.get("applicability", {}).get(field) == "not-observed"
        if observed or context[field] is not None or not unobserved:
            return False
    return True
