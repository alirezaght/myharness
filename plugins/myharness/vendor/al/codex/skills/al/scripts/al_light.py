"""AL light route (#184): small, fully specified tasks, enforced by the runtime.

A light run keeps the specification gate, the task package, the repository gates (discover,
plan, base and candidate runs), one writer, at least one broad evidence check and ONE
AL-Architect light review that itemises the specification's requirements itself and can block.
It skips the planning Architect and planning admission, behaviour obligations and observations,
and the comparison review stage.

Every light branch elsewhere is keyed on `active(st)`: a run without a `light` record, or one
whose light route was escalated, takes the full route exactly as before. A light run escalates,
recorded and never silently, to the full STANDARD route on a second blocking light review, a
change beyond the size limits, a new unit, or the owner's request (`escalate`). It keeps its task
package, writers, evidence and gate runs, and gains planning admission and the two-stage review;
the light review's open blocking findings become the full review's prior findings.

Harness-driven runs never take this route.
"""
import re
import time

import al_artifacts as A
import al_proof_json as J
import al_store
from al_schema import refuse

MAX_FILES = 8
MAX_LINES = 400  # changed lines outside test files; every file counts toward MAX_FILES
MAX_TEST_LINES = 3 * MAX_LINES  # a backstop: test-looking paths cannot carry an unbounded change
# Test files, by the common layouts and names across ecosystems. Their lines count toward
# MAX_TEST_LINES, not MAX_LINES: a thorough test suite must not push a small change off the light
# route. `spec/`, `specs/` and `fixtures/` count only at the top level; nested, they are often code
# or runtime data (a Go `pkg/spec`, OpenAPI `api/specs`, loaded fixtures).
TEST_PATH = re.compile(r"(^|/)(tests?|__tests__|testdata)/|^(specs?|fixtures)/|(^|/)(test_[^/]*|conftest\.py)$"
                       r"|_test\.[A-Za-z]+$|\.(test|spec)\.[A-Za-z]+$")


def is_test(path):
    """A test file by its path; an unreadable path (None) counts as code."""
    return isinstance(path, str) and bool(TEST_PATH.search(path))


KIND = "light-route-v1"
AUTHORITY_KIND = "light-authority-v1"
PATH = "{impl} → Verify → Architect light review"
WRITERS = {"al-engineer", "al-builder"}
# The reserved knowledge slot (#57 fills it): cited by reference and revision, bounded in size.
KNOWLEDGE_MAX_ITEMS = 16
KNOWLEDGE_MAX_BYTES = 8192
KNOWLEDGE_ITEM = {"reference", "revision", "purpose"}


def active(st):
    """The run is on the light route (not escalated)."""
    value = st.get("light")
    return isinstance(value, dict) and value.get("status") == "active"


def escalated(st):
    value = st.get("light")
    return isinstance(value, dict) and value.get("status") == "escalated"


# ---------------------------------------------------------------- knowledge slot

def knowledge_slot(items=()):
    """The bounded, cite-by-reference `knowledge` slot of the light packet and writer handoff."""
    items = list(items)
    if len(items) > KNOWLEDGE_MAX_ITEMS:
        refuse("knowledge slot holds at most " + str(KNOWLEDGE_MAX_ITEMS) + " items")
    for item in items:
        J.closed(item, KNOWLEDGE_ITEM, "knowledge item")
        for key in KNOWLEDGE_ITEM:
            J.text(item[key], "knowledge item " + key)
    slot = {"schema_version": 1, "kind": "knowledge-context-v1", "items": items,
            "max_items": KNOWLEDGE_MAX_ITEMS, "max_bytes": KNOWLEDGE_MAX_BYTES,
            "rule": "cite by artifact or source reference and revision; never paste whole files"}
    if len(J.raw(items)) > KNOWLEDGE_MAX_BYTES:
        refuse("knowledge slot exceeds its " + str(KNOWLEDGE_MAX_BYTES) + "-byte bound; cite by reference")
    return slot


def knowledge_block(st):
    """The writer handoff's knowledge section on the light route ('' on the full route)."""
    if not active(st):
        return ""
    slot = knowledge_slot()
    return ("KNOWLEDGE — task-relevant context, cited by reference and revision (at most "
            + str(slot["max_items"]) + " items, " + str(slot["max_bytes"]) + " bytes): "
            + ("none supplied" if not slot["items"] else J.raw(slot["items"]).decode()))


# ---------------------------------------------------------------- authority

def expected_authority(st):
    import al_task
    from al_requirement_bindings import registry
    return {
        "schema_version": 1, "kind": AUTHORITY_KIND,
        "repository_identity": st["identity"], "session_id": st["session_id"], "run_id": st["run_id"],
        "original_task_package": st["task_package"],
        "substantive_amendments": [entry["artifact"] for entry in st["amendments"]],
        "task_hash": al_task.task_hash(st),
        "criteria": [entry["id"] for entry in registry(st, "criteria")],
        "invariants": [entry["id"] for entry in registry(st, "invariants")],
    }


def authority(st):
    """The current light authority record: the criteria and the task package hash.

    It replaces admitted planning on the light route; a changed task package or amendment
    makes it stale until `classify LIGHT` is recorded again during planning."""
    if not active(st):
        refuse("the run is not on the light route")
    reference = st["light"].get("authority")
    value = J.read(reference)
    if J.raw(value) != J.raw(expected_authority(st)):
        refuse("light authority differs from the current task package; after an amendment, "
               "rerun `spec-gate SPEC_READY` and `classify LIGHT ...` during planning")
    return {"hash": reference["sha256"], "artifact": reference, "value": value}


def criteria_text(st):
    """Every accepted text a light requirement may quote: the task package and its amendments."""
    package = A.read_json(st["task_package"])
    texts = [package.get("original_request"), package.get("accepted_spec"),
             (package.get("acceptance") or {}).get("text"), (package.get("ticket") or {}).get("content")]
    texts += list(package.get("constraints") or []) + list(package.get("criteria") or [])
    texts += list(package.get("invariants") or [])
    for amendment in st.get("amendments", []):
        data = A.read_json(amendment["artifact"])
        texts.append(data.get("text"))
        texts += list(data.get("criteria") or []) + list(data.get("supplemental_acceptance") or [])
    return [t for t in texts if isinstance(t, str) and t.strip()]


# ---------------------------------------------------------------- classification

def harness_bound(st, package):
    return "integration" in st or bool(package.get("implementation_risk")) or bool(package.get("routing_override"))


def classify(a, sid):
    """`classify LIGHT`: record the light route. Small and fully specified, new code included."""
    st = al_store.load(sid)
    package = A.read_json(st["task_package"])
    if harness_bound(st, package):
        refuse("the light route is for direct /al runs; a Harness-driven run keeps the full route: "
               "classify SMALL|STANDARD|COMPLEX")
    if escalated(st):
        refuse("this run escalated from the light route and stays on the full route; "
               "classify SMALL|STANDARD|COMPLEX during planning")
    if a.designer != "no":
        refuse("the light route runs no Designer: classify LIGHT --designer no, or classify STANDARD|COMPLEX")
    if getattr(a, "hard_part", None) or getattr(a, "assessment_file", None):
        refuse("hard parts and risk assessments classify the full route; the light route is for small, "
               "fully specified tasks")
    impl = [x.strip() for x in (a.implementers or "al-engineer").split(",") if x.strip()]
    if len(impl) != 1 or impl[0] not in WRITERS:
        refuse("the light route admits exactly one writer: --implementers al-engineer (or al-builder)")
    reason = (a.reason or "").strip()
    if not reason:
        refuse("classify LIGHT needs --reason: why the task is small and fully specified "
               "(or that the owner asked for the light route, with --owner)")
    if st.get("spec_status") != "SPEC_READY":
        refuse("the light route needs a fully specified task: record `spec-gate SPEC_READY` first")
    if st["phase"] != "PLANNING" or (st.get("writers") and not active(st)):
        # A light run renews its authority after an amendment (PLANNING again, writers kept).
        refuse("the light route is chosen during planning, before any writer starts")
    import al_models
    from al_phases import MAIN_PHASES, phase_plan
    source = "owner" if getattr(a, "owner", False) else "classification"
    earlier = None
    if not active(st) and st.get("classification"):
        # A de-escalation is never silent: the earlier classification is recorded, and only the
        # owner may take a STANDARD or COMPLEX run to the light route.
        if st["classification"] in {"STANDARD", "COMPLEX"} and source != "owner":
            refuse("this run is classified " + st["classification"] + "; only the owner may move it to the light "
                   "route: classify LIGHT ... --owner (the earlier classification is recorded)")
        earlier = {key: st.get(key) for key in ("classification", "classification_reason", "designer_required",
                                                "designer_reason", "implementers", "classification_hard_parts",
                                                "classification_assessment") if st.get(key) is not None}
    authority_ref = J.snapshot(sid, expected_authority(st), AUTHORITY_KIND)
    previous = st.get("light") if active(st) else None
    if previous and previous["authority"]["sha256"] == authority_ref["sha256"] and previous.get("reason") == reason \
            and previous.get("source") == source and st.get("implementers") == impl:
        print("AL · Task classification unchanged: LIGHT")
        print("Path: " + st["path"])
        print(next_after_classify())
        return
    _, optional, skipped = phase_plan("SMALL", False)
    st["classification"] = "SMALL"
    st["classification_reason"] = reason
    st.pop("classification_assessment", None)
    st.pop("classification_hard_parts", None)
    st["designer_required"] = False
    st["designer_reason"] = a.designer_reason or "light route: no Designer"
    st["skipped_phases"] = skipped
    st["optional_phases"] = optional
    st["implementers"] = impl
    st["path"] = PATH.format(impl=al_models.display(impl[0]))
    st["completed_phases"] = [p for p in st["completed_phases"] if p not in skipped]
    st["pending_phases"] = [p for p in MAIN_PHASES if p not in st["completed_phases"] and p not in skipped]
    # A renewed light authority (after an amendment) keeps the light review history and its
    # block count, so a second block still escalates.
    st["light"] = {
        "schema_version": 1, "kind": KIND, "status": "active", "source": source, "reason": reason,
        "authority": authority_ref, "limits": {"files": MAX_FILES, "lines": MAX_LINES},
        "reviews": previous["reviews"] if previous else [], "blocks": previous["blocks"] if previous else 0,
        "classified_at": time.time(),
    }
    if earlier or (previous and previous.get("reclassified_from")):
        st["light"]["reclassified_from"] = earlier or previous["reclassified_from"]
    al_store.save(sid, st)
    print("AL · Task classification: LIGHT (" + ("the owner's explicit choice" if source == "owner"
                                                  else "small and fully specified") + ")")
    print("Reason: " + reason)
    if earlier:
        print("AL · reclassified from " + earlier["classification"] + " to the light route (recorded): "
              + str(earlier.get("classification_reason") or "no earlier reason"))
    print("Path: " + st["path"])
    print("AL · light route: no planning Architect, no behaviour obligations, one Architect light review; "
          "limits " + str(MAX_FILES) + " changed files / " + str(MAX_LINES) + " changed lines outside tests ("
          + str(MAX_TEST_LINES) + " in tests), no new unit")
    print(next_after_classify())


def next_after_classify():
    return ("AL · next: `gates discover --paths-file <json>`, `gates plan --file <manifest>`, "
            "`evidence plan --area <name> --tier broad --scope <paths> -- <command>`, then "
            "`writer start --id ID --role al-engineer --files PATHS` (it enters IMPLEMENTATION)")


# ---------------------------------------------------------------- size and units

_ESCAPES = {"n": b"\n", "t": b"\t", "r": b"\r", "a": b"\a", "b": b"\b", "f": b"\f", "v": b"\v",
            '"': b'"', "\\": b"\\"}


def _unquote(text):
    """Git's C-quoted path (without its quotes): octal byte escapes and backslash escapes."""
    out, i = bytearray(), 0
    while i < len(text):
        if text[i] == "\\" and i + 1 < len(text):
            octal = text[i + 1:i + 4]
            if re.fullmatch(r"[0-7]{3}", octal):
                out.append(int(octal, 8))
                i += 4
                continue
            out += _ESCAPES.get(text[i + 1], text[i + 1].encode())
            i += 2
            continue
        out += text[i].encode()
        i += 1
    return out.decode("utf-8", "replace")


def _diff_path(header):
    """The new-side path of a `diff --git a/X b/Y` header, unquoting git's C-quoted form
    (non-ASCII or special characters); None when it cannot be read."""
    rest = header[len("diff --git "):].strip()
    if rest.endswith('"') and ' "b/' in rest:
        return _unquote(rest.rsplit(' "b/', 1)[1][:-1])
    if " b/" not in rest:
        return None
    return rest.rsplit(" b/", 1)[1]


def line_counts(candidate):
    """{path: added plus removed lines} of the captured candidate: diff hunks and untracked files."""
    counts, current, in_hunk = {}, None, False
    for line in (candidate.get("diff") or "").splitlines():
        if line.startswith("diff --git "):
            current, in_hunk = _diff_path(line), False
        elif line.startswith("@@"):
            in_hunk = True
        elif in_hunk and line[:1] in {"+", "-"}:
            counts[current] = counts.get(current, 0) + 1
    import base64
    for path, item in (candidate.get("untracked") or {}).items():
        content = base64.b64decode(item["content"])
        if b"\0" in content:
            continue  # binary: counted as a changed file, not as lines
        counts[path] = counts.get(path, 0) + content.count(b"\n") + (1 if content and not content.endswith(b"\n") else 0)
    return counts


def changed_lines(candidate):
    return sum(line_counts(candidate).values())


def moves(candidate, paths):
    """[(old, new)] unstaged moves: a deleted tracked file and an untracked file with its bytes."""
    rows = {row["path"]: row for row in candidate.get("files") or []}
    deleted = {}
    for path in paths:
        row = rows.get(path) or {}
        index = row.get("index") if isinstance(row.get("index"), dict) else {}
        if (row.get("worktree") or {}).get("type") == "deleted" and index.get("sha256") and "child" not in row:
            deleted.setdefault(index["sha256"], []).append(path)
    out = []
    for path in paths:
        row = rows.get(path) or {}
        worktree = row.get("worktree") or {}
        if row.get("index") is None and worktree.get("type") == "file" and deleted.get(worktree.get("sha256")):
            out.append((deleted[worktree["sha256"]].pop(0), path))
    return out


def gitlinks(candidate, paths):
    """Changed gitlinks (submodules): their line count would hide the size of the change."""
    rows = {row["path"]: row for row in candidate.get("files") or []}
    return sorted(p for p in paths if "child" in (rows.get(p) or {}) and (
        ((rows[p].get("worktree") or {}).get("type") == "gitlink")
        or ((rows[p].get("base") or {}).get("mode") == "160000")))


def _base_files(st):
    import al_scope as S
    raw = S.git_bytes("ls-tree", "-r", "--name-only", "-z", S._decision_base(st))
    return {name.decode(errors="replace") for name in raw.split(b"\0") if name}


def _is_manifest(name):
    import al_gate_inventory as V
    base = name.rsplit("/", 1)[-1]
    return base in V.MANIFESTS or base.endswith((".csproj", ".fsproj"))


PREFIXES = ("services/", "apps/", "packages/")


def new_units(st, paths):
    """Units the change creates that the start-time (base) tree does not have.

    The first package created in a repository with no units yet does not count as new."""
    import al_gate_inventory as V
    import al_gitlinks as G
    import al_scope as S
    opaque = {row["path"] for row in S.source_rows() if G.opaque(row)}
    base = _base_files(st)

    def existed(unit):
        if unit == ".":
            return True
        if any(name == unit + "/" + m for name in base for m in V.MANIFESTS):
            return True
        if any(name.startswith(unit + "/") and _is_manifest(name) and name.count("/") == unit.count("/") + 1
               for name in base):
            return True
        return unit.startswith(PREFIXES) and unit.count("/") == 1 and any(n.startswith(unit + "/") for n in base)

    created = sorted({unit for unit in (V.classify_unit(p, opaque) for p in paths) if not existed(unit)})
    unitless = not any(_is_manifest(n) or (n.startswith(PREFIXES) and n.count("/") >= 2) for n in base)
    if unitless and len(created) == 1:
        return []
    return created


def measure(st, candidate=None):
    """{'files', 'lines', 'test_lines', 'paths', 'new_units'} of the current candidate.

    `lines` counts changed lines outside test files (the light limit); `test_lines` the rest."""
    import al_scope as S
    candidate = candidate or S.capture_candidate(st)
    paths = candidate.get("changed_paths")
    if paths is None:
        paths = S.changed_paths(S._decision_base(st))
    counts = line_counts(candidate)
    renamed = moves(candidate, paths)
    moved = {path for pair in renamed for path in pair}
    lines = sum(n for path, n in counts.items() if path not in moved and not is_test(path))
    tests = sum(n for path, n in counts.items() if path not in moved and is_test(path))
    return {"files": len(paths) - len(renamed), "lines": lines, "test_lines": tests, "paths": list(paths),
            "moves": renamed,
            "gitlinks": gitlinks(candidate, paths), "new_units": new_units(st, paths)}


def limit_gaps(size):
    """[(trigger, reason)] for every light limit the measured change exceeds."""
    out = []
    if size["files"] > MAX_FILES:
        out.append(("size", str(size["files"]) + " changed files exceed the light limit of " + str(MAX_FILES)))
    if size["lines"] > MAX_LINES:
        out.append(("size", str(size["lines"]) + " changed non-test lines exceed the light limit of "
                    + str(MAX_LINES)))
    if size.get("test_lines", 0) > MAX_TEST_LINES:
        out.append(("size", str(size["test_lines"]) + " changed test lines exceed the light limit of "
                    + str(MAX_TEST_LINES)))
    if size.get("gitlinks"):
        out.append(("size", "gitlink (submodule) change(s) " + ", ".join(size["gitlinks"])
                    + " hide their size from the light limits"))
    if size["new_units"]:
        out.append(("new-unit", "the change creates new unit(s) " + ", ".join(size["new_units"])))
    return out


def escalate_if_exceeded(st, sid, command):
    """Escalate a light run whose change exceeds the limits (saved); True when it escalated."""
    if not active(st):
        return False
    gaps = limit_gaps(measure(st))
    if not gaps:
        return False
    escalate(st, sid, gaps[0][0], "; ".join(reason for _, reason in gaps), command=command)
    return True


# ---------------------------------------------------------------- escalation

ESCALATION_PHASES = {"PLANNING", "IMPLEMENTATION", "FINALIZATION", "REWORK", "CORRECTION",
                     "VERIFICATION", "REVIEW", "FINAL_VERIFICATION"}


def escalate(st, sid, trigger, reason, *, command="escalate"):
    """Reroute a light run to the full STANDARD route, recorded with its trigger and reason.

    The run keeps its task package, writers, evidence and gate runs. Planning admission becomes
    required (a planning Architect packet built from the current candidate), and the light
    review's open blocking findings become the full review's prior findings."""
    if not active(st):
        refuse("the run is not on the light route")
    if st["status"] != "RUNNING":
        refuse("escalation needs a running run; use `recovery next`")
    phase = st["phase"]
    if phase not in ESCALATION_PHASES:
        refuse("escalation is not supported from phase " + str(phase))
    import al_light_review as Review
    import al_models
    from al_phases import PATH_TEMPLATE, phase_plan
    carried = Review.open_blocking(st)
    review = st.get("review") or {}
    landing = phase
    if phase in {"REVIEW", "FINAL_VERIFICATION"}:
        active_writers = [w["id"] for w in st["writers"].values() if w["state"] == "ACTIVE"]
        if active_writers:
            refuse("escalation from review needs no active writer: " + ", ".join(active_writers))
        latest_blocks = review.get("stage") == "light-saved" and (st.get("findings") or {}).get("blocking", 0) > 0
        if latest_blocks and st["correction_iteration"] < st["max_correction_iterations"]:
            landing = "CORRECTION"
            review["correction_consumed"] = True
            st["correction_iteration"] += 1
        else:
            landing = "VERIFICATION"
    findings_ref = J.snapshot(sid, carried, "light-escalation-findings-v1")
    record = {"trigger": trigger, "reason": reason, "command": command, "from_phase": phase,
              "to_phase": landing, "at": time.time(), "carried_findings": findings_ref,
              "light_reviews": [entry["report"] for entry in st["light"]["reviews"]]}
    st["light"]["status"] = "escalated"
    st["light"]["escalation"] = record
    _, optional, skipped = phase_plan("STANDARD", False)
    st["classification"] = "STANDARD"
    st["classification_reason"] = "escalated from the light route (" + trigger + "): " + reason
    st["designer_required"] = False
    st["skipped_phases"] = skipped
    st["optional_phases"] = optional
    impl = st.get("implementers") or ["al-engineer"]
    st["path"] = PATH_TEMPLATE["STANDARD"].format(impl=" + ".join(al_models.display(i) for i in impl))
    if st.get("review") is not None:
        st["review"] = None
        st["review_status"] = None
    if landing != phase:
        agents = [impl[0]] if landing == "CORRECTION" else None
        al_store.set_phase(st, landing, agents)
    readiness = st.get("implementation_readiness")
    if readiness is not None:
        readiness["obligations"] = sorted(set(readiness["obligations"] + [
            "light route escalated; Architect planning admission required"]))
    al_store.save(sid, st)
    print("AL · light route escalated to STANDARD (" + trigger + "): " + reason)
    print("AL · kept: task package, writers, evidence and gate runs; phase " + landing
          + "; " + str(len(carried)) + " open light finding(s) carried as prior findings "
          + "(artifact " + findings_ref["sha256"][:12] + ")")
    print(escalation_next(st))
    return record


def escalation_next(st):
    record = st["light"]["escalation"]
    fix = (" Fix the carried findings with a writer in CORRECTION, then `verify`." if record["to_phase"] == "CORRECTION"
           else " Then `verify` (or `review-start`) starts the full fresh and comparison review.")
    return ("AL · next: `planning packet` (it prints the carried light findings for the planning Architect), "
            "dispatch AL-Architect planning, `planning report --file REPORT`, `planning admit`, and record the "
            "behaviour observations (`behavior observe`)." + fix)


def cmd_escalate(a, sid):
    st = al_store.load(sid)
    if not active(st):
        refuse("the run is not on the light route; nothing to escalate")
    escalate(st, sid, "owner", a.reason.strip() or "owner request", command="escalate")


def carried_findings(st):
    """The open blocking light findings an escalated run carries into its full review ([] otherwise)."""
    if not escalated(st):
        return []
    return [dict(f) for f in J.read(st["light"]["escalation"]["carried_findings"])]


def planning_context(st):
    """Response metadata for `planning packet` on an escalated run (the proof packet is unchanged)."""
    if not escalated(st):
        return None
    record = st["light"]["escalation"]
    return {"trigger": record["trigger"], "reason": record["reason"],
            "carried_findings": J.read(record["carried_findings"]),
            "light_reviews": record["light_reviews"]}


# ---------------------------------------------------------------- approval

def approval_gaps(st):
    """The light route's own approval rules (shared guards are checked by the caller)."""
    import al_light_review as Review
    out = []
    if "integration" in st:
        out.append("a Harness-driven run cannot approve on the light route")
    try:
        authority(st)
    except SystemExit as exc:
        out.append("light authority invalid: " + str(exc.code))
    active_writers = sorted(w["id"] for w in st["writers"].values() if w["state"] == "ACTIVE")
    if active_writers:
        out.append("light route: writer(s) still ACTIVE: " + ", ".join(active_writers))
    out += Review.gaps(st)
    review = st.get("review") or {}
    if review.get("route") == "light" and review.get("candidate"):
        size = measure(st) if "diff_artifact" in review["candidate"] else measure(st, review["candidate"])
        out += ["light limit exceeded (" + trigger + "): " + reason for trigger, reason in limit_gaps(size)]
    return out


def approval_fields(st):
    review = st["review"]
    return {"route": "light", "light": review["light"], "light_authority": review["light_authority"]}


def register(sub):
    p = sub.add_parser("escalate", help="leave the light route for the full STANDARD route (recorded with its reason)")
    p.add_argument("--reason", required=True)
    p.set_defaults(fn=cmd_escalate)
