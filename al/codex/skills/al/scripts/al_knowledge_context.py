"""Bounded advisory references at direct AL dispatch boundaries; never authority."""
from pathlib import Path

import al_artifacts as A
import al_proof_json as J
import al_store

MAX_ITEMS = 16
MAX_BYTES = 8192
MAX_SOURCE_BYTES = 16 * 1024 * 1024
MAX_RULE_SOURCES = 64
MAX_RULE_BYTES = 1024 * 1024


def _scoped(path, paths):
    return path == "." or any(p == "." or path == p or path.startswith(p.rstrip("/") + "/")
               or p.startswith(path.rstrip("/") + "/") for p in paths)


def _artifact(st, ref):
    """Only this run's content-addressed artifacts, verified before use."""
    if not isinstance(ref, dict) or set(ref) != J.REF or not J.SHA.fullmatch(str(ref.get("sha256", ""))):
        raise ValueError("malformed artifact reference")
    if ref["id"] != ref["sha256"]:
        raise ValueError("artifact identity differs from revision")
    expected = al_store.RUNTIME_DIR / st["session_id"] / "artifacts" / ref["sha256"]
    path = Path(ref["stored_path"])
    run_root = (al_store.RUNTIME_DIR / st["session_id"]).resolve()
    if (path != expected or path.is_symlink() or path.resolve().parent != run_root / "artifacts"
            or path.stat().st_size > MAX_SOURCE_BYTES):
        raise ValueError("foreign or oversized artifact reference")
    return A.read(ref)


def _bundle(st, role, stage, paths, objective, budget, basis):
    return {"schema_version": 1, "kind": "dispatch-knowledge-context-v1",
            "role": role, "stage": stage, "affected_paths": sorted(set(paths)),
            "objective": objective[:512], "repository_identity": st.get("identity"),
            "task_revision": (st.get("task_package") or {}).get("sha256"),
            "amendment_revisions": [a.get("artifact", {}).get("sha256") for a in st.get("amendments", [])],
            "source_basis": basis, "observation": "prepared; host delivery and model use unobserved",
            "max_items": MAX_ITEMS, "max_bytes": budget, "items": [], "exclusions": [],
            "gaps": ["Reference selection does not establish semantic relationship completeness."]}


def _add(bundle, reference, revision, purpose):
    item = {"reference": reference, "revision": revision, "purpose": purpose}
    if item in bundle["items"]:
        return
    if len(bundle["items"]) >= MAX_ITEMS or len(J.raw(bundle["items"] + [item])) > bundle["max_bytes"]:
        if "context reference budget exhausted" not in bundle["gaps"]:
            bundle["gaps"].append("context reference budget exhausted")
        return
    bundle["items"].append(item)


def _finish(bundle):
    bundle["exclusions"] = bundle["exclusions"][:MAX_ITEMS]
    bundle["items_bytes"] = len(J.raw(bundle["items"]))
    bundle["snapshot_id"] = J.digest(bundle)
    return bundle


def assemble(st, *, role, stage, paths=(), objective="", max_bytes=MAX_BYTES):
    """Select only current runtime references; an unavailable source is a named gap."""
    if not isinstance(max_bytes, int) or isinstance(max_bytes, bool) or not 2 <= max_bytes <= MAX_BYTES:
        raise ValueError("context byte budget must be between 2 and 8192")
    if role not in {"al-engineer", "al-builder", "al-architect", "al-designer"} or stage in {"fresh", "compare", "light"}:
        raise ValueError("review context requires its issued packet")
    if st.get("gate_recovery") or st.get("phase") in {
            "RECOVERY", "CORRECTION", "REWORK", "REWORK_REASSESSMENT"}:
        stage = "recovery"
    paths = sorted(set(paths))
    if not paths and st.get("gate_manifests"):
        try:
            manifest = J.loads(_artifact(st, st["gate_manifests"][-1]))
            if isinstance(manifest, dict):
                paths = [p for p in manifest.get("paths", []) if isinstance(p, str)]
        except (OSError, ValueError, KeyError, TypeError, SystemExit):
            pass
    bundle = _bundle(st, role, stage, paths, objective, max_bytes, "bounded raw-source fallback")
    bundle["graph_context"] = {
        "status": "unavailable",
        "reason": "Direct AL has no authenticated Harness Knowledge principal; no corpus query attempted.",
        "fallback": "Use these verified task/source references and authorized repository investigation. "
                    "Harness principals receive scoped graph context through await_assignment.",
    }

    def select(ref, purpose):
        try:
            raw = _artifact(st, ref)
        except (OSError, ValueError, KeyError, TypeError, SystemExit):
            bundle["exclusions"].append(purpose + ": unavailable, foreign or changed artifact")
            return None
        _add(bundle, ref["stored_path"], ref["sha256"], purpose)
        return raw

    select(st.get("task_package"), "current task requirements; advisory reference, authority unchanged")
    for amendment in st.get("amendments", []):
        select(amendment.get("artifact"), "applicable task amendment")
    if stage in {"verification", "recovery", "operational", "observations"} or st.get("phase") in {"CORRECTION", "REWORK"}:
        failures = [e for e in st.get("evidence", {}).get("entries", [])
                    if e.get("status") in {"FAIL", "INFRA", "EMPTY"}]
        if not failures:
            bundle["gaps"].append("No recorded failed evidence is available for this dispatch.")
        for entry in reversed(failures[-4:]):
            # Ledger identity and digest refer to the recorded failure, never a phase label.
            _add(bundle, "ledger:" + str(entry.get("id")), J.digest(entry),
                 "recorded " + str(entry.get("status")) + " evidence; inspect currentness before recovery")
    admission = st.get("proof_admission") or {}
    if stage != "planning" and admission.get("status") == "admitted":
        select(admission.get("report"), "admitted engineering decisions and implementation plan")
    root = Path(st["identity"]["root"]).resolve()
    for name in paths[:MAX_ITEMS]:
        path = root / name
        try:
            if (Path(name).is_absolute() or ".." in Path(name).parts or path.is_symlink()
                    or not path.resolve().is_relative_to(root) or not path.is_file()
                    or path.stat().st_size > 131072):
                raise ValueError("unavailable scoped source")
            _add(bundle, "repository:" + name, A.digest(path.read_bytes()),
                 "current affected source; verify interfaces and relevant checks here")
        except (OSError, ValueError):
            bundle["exclusions"].append("affected source " + name[:128] + ": no bounded regular file")
    manifests = st.get("gate_manifests") or []
    raw = select(manifests[-1], "current scoped consumers, rules and check obligations") if manifests else None
    if not manifests:
        bundle["gaps"].append("No current gate manifest; consumer and check links unavailable.")
    if raw is not None:
        try:
            manifest = J.loads(raw)
            if not isinstance(manifest, dict):
                raise ValueError("manifest must be an object")
            _rules(st, bundle, manifest, paths)
        except (ValueError, KeyError, TypeError, SystemExit):
            bundle["gaps"].append("Gate manifest content unavailable or malformed.")
    return _finish(bundle)


def _rules(st, bundle, manifest, paths):
    root = Path(st["identity"]["root"]).resolve()
    groups = {}
    count, total = 0, 0
    for rule in manifest.get("rules", []):
        name = rule.get("path") if isinstance(rule, dict) else None
        if not isinstance(name, str):
            continue
        scope = Path(name).parent.as_posix()
        if scope != "." and (not paths or not _scoped(scope, paths)):
            continue
        if count >= MAX_RULE_SOURCES or total >= MAX_RULE_BYTES:
            bundle["gaps"].append("Applicable rule inspection budget exhausted; remaining provenance unavailable.")
            break
        count += 1
        path = root / name
        try:
            if (Path(name).is_absolute() or ".." in Path(name).parts or path.is_symlink()
                    or not path.resolve().is_relative_to(root) or path.stat().st_size > 131072):
                raise ValueError("unsafe rule source")
            raw = path.read_bytes()
            total += len(raw)
            if total > MAX_RULE_BYTES:
                bundle["gaps"].append("Applicable rule inspection byte budget exhausted.")
                break
            sha = A.digest(raw)
            # Manifest rule hashes fence changes since discovery when supplied.
            expected = rule.get("sha256")
            if expected and sha != expected:
                raise ValueError("rule changed")
        except (OSError, ValueError):
            bundle["exclusions"].append("rule " + name[:128] + ": unavailable or changed")
            continue
        groups.setdefault(sha, []).append((name, scope))
    for sha, rows in groups.items():
        _add(bundle, "repository:" + ",".join(name for name, _ in rows), sha,
             "applicable guidance; scopes " + ",".join(scope for _, scope in rows)
             + "; all duplicate provenance retained; approvals unchanged")


def packet_context(packet):
    """Pure projection: no state access, file reads, Knowledge query or authority expansion."""
    stage = packet.get("stage", "fresh")
    bundle = _bundle({}, "al-architect", stage, (), "review issued packet", MAX_BYTES,
                     "packet-only; clean host provenance unavailable; corpus retrieval refused")
    bundle["packet_basis_sha256"] = J.digest(packet)
    bundle["gaps"] = ["Only packet fields are available; this does not qualify clean reviewer provenance."]
    keys = ["task_package", "amendments", "candidate", "repository_review_rules", "evidence", "gates",
            "unverified", "coverage", "rework_recovery_lineage"]
    if packet.get("review_mode") == "delta":
        keys = ["delta"]
    elif stage == "compare":
        keys += ["fresh", "prior_findings", "approved_inputs", "comparison_artifacts"]
    for key in keys:
        if key in packet:
            _add(bundle, "packet:#/" + key, J.digest(packet[key]), "issued " + stage + " packet " + key)
    return _finish(bundle)


def packet_metadata(bundle, *, delta=False):
    """The issued packet already carries the items; never duplicate them in metadata."""
    if delta:
        return {"source_basis": "packet-only; corpus retrieval refused",
                "gaps": ["Clean host provenance unavailable."],
                "observation": "prepared; model use unobserved",
                "packet_basis_sha256": bundle["packet_basis_sha256"]}
    return {key: value for key, value in bundle.items() if key != "items"}


def render(bundle):
    return "KNOWLEDGE — bounded advisory context; preparation only:\n" + J.raw(bundle).decode()
