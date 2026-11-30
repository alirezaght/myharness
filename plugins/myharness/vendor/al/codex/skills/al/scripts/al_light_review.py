"""The single AL-Architect light review of the light route (#184).

One Architect invocation reviews the whole selected change against the specification and itemises
the specification's requirements itself: each with its exact quoted text (which must appear in
the task package), a status, locations and evidence. AL validates that list (non-empty, not a
single catch-all, every package criterion covered, itemised package criteria with text quoted by
their own requirement) with the same strictness as a fresh report, against the light authority.
Blocking findings lead to one `correction` and a new light review; a second blocking light review
escalates the run to the full STANDARD route (al_light.escalate).
"""
import json
import re
import time
from pathlib import Path

import al_artifacts as A
import al_light as Light
import al_proof_json as J
import al_review_attempts as B
import al_scope as S
import al_store
import al_task
import al_traceability as T
from al_schema import refuse

STAGE = "light"
NO_FINDINGS = {"blocking": 0, "nonblocking": 0, "core": 0, "tests": 0, "both": 0}
REPORT = {"schema_version", "kind", "stage", "review_id", "reviewer_role", "model", "invocation_id",
          "candidate_hash", "task_hash", "packet_hash", "inspected_artifacts", "requirements", "findings",
          "prior_resolutions", "counterexample_search", "status"}
OPTIONAL = {"attempt_id", "effort", "policy_digest", "blocking", "nonblocking", "summary", "policy_citations"}
REQUIREMENT = {"id", "text", "status", "rationale", "locations", "evidence"}
FINDING = {"id", "source", "severity", "description"}
COUNTEREXAMPLE = {"requirement_ids", "scenario", "inspected_locations", "evidence", "result", "rationale"}
STATUSES = {"SATISFIED", "UNSATISFIED", "NOT_APPLICABLE"}
COVERAGE = 0.8  # the share of a statement its quotes must carry
MAX_NA_RATIONALE = 200
MIN_QUOTE = 8
AUTHORED_KIND = "light-review-authored-v1"
AUTHORED_FIELDS = {
    "kind": "string", "packet_hash": "string", "invocation_id": "string", "status": "string",
    "inspected_artifacts": "array of strings", "requirements": "array of objects", "findings": "array of objects",
    "prior_resolutions": "array of objects", "counterexample_search": "array of objects",
}
AUTHORED_OPTIONAL = {"policy_citations": "array of strings"}
CONTRACT = {
    "kind": AUTHORED_KIND,
    "required_fields": AUTHORED_FIELDS,
    "optional_fields": AUTHORED_OPTIONAL,
    "requirements": "itemise every requirement of the specification yourself: one row per requirement with "
                    "`id`, the exact `text` quoted from the task package, `status` SATISFIED|UNSATISFIED, "
                    "`rationale`, at least one implementation `locations` entry (path:line), and at least one "
                    "`evidence` ID from candidate_evidence_ids for every SATISFIED or UNSATISFIED row; link each task "
                    "package criterion with `criterion`; a catch-all row is refused; the rows together must "
                    "cover every statement of the specification. A statement that is not a requirement (meta "
                    "prose) is covered by a NOT_APPLICABLE row with a one-line `rationale` and no "
                    "locations or evidence",
    "findings": "`id`, `source` (a requirement id, criterion or invariant), `severity` BLOCKING|NON_BLOCKING, "
                "`description`; an UNSATISFIED requirement needs an open BLOCKING finding whose source is its id",
    "prior_resolutions": "for every earlier open blocking light finding: `id`, `source`, `status` "
                         "fixed|unresolved|deferred|disputed, `rationale`, and for fixed `locations` and `evidence`",
    "counterexample_search": "rows of `requirement_ids`, `scenario`, `inspected_locations`, `evidence`, "
                             "`result` found|none_found|blocked, `rationale`, covering every requirement",
    "binding": "Use the SHA-256 of the issued packet bytes as packet_hash and include its digest among "
               "the inspected_artifacts only after inspecting it. Use hashes of actual inspections as "
               "strings. Supply your invocation_id and status APPROVED|CHANGES_REQUIRED. "
               "The runtime fills in review identity, task, candidate, model and attempt fields.",
    "policy_citations": "Optional: use paths from repository_review_rules.sources. Keep these out of "
                        "implementation locations and passing ledger evidence.",
}


def normalize(text):
    return " ".join(str(text).split())


# ---------------------------------------------------------------- history

def reviews(st):
    return list((st.get("light") or {}).get("reviews") or [])


def prior(st, *, before=None):
    """Every finding of the earlier light reviews, each blocking one marked fixed once a later
    light review fixed it. `before` excludes that review and every later one."""
    history = []
    for entry in reviews(st):
        if before is not None and entry["review"] == before:
            break
        report = J.read(entry["report"])
        for resolution in report.get("prior_resolutions", []):
            if resolution.get("status") == "fixed":
                for finding in history:
                    if finding["id"] == resolution["id"]:
                        finding["resolution"] = resolution
        history = T.consolidate(history + [dict(f) for f in report["findings"]])
    return history


def open_blocking(st, *, before=None):
    return [f for f in prior(st, before=before)
            if f["severity"] == "BLOCKING" and f.get("resolution", {}).get("status") != "fixed"]


# ---------------------------------------------------------------- start and packet

def start(st, sid, candidate):
    """Start the light review of the current candidate (the review-start light branch)."""
    from al_render import render_line
    current = Light.authority(st)
    size = Light.measure(st, candidate)
    st["review_iteration"] += 1
    st["review"] = {"id": "R" + str(st["review_iteration"]), "route": "light", "stage": STAGE,
                    "candidate": candidate, "task_hash": al_task.task_hash(st), "packets": {},
                    "correction_consumed": False, "mode": "full",
                    "light_authority": {"hash": current["hash"], "artifact": current["artifact"]},
                    "size": {"files": size["files"], "lines": size["lines"],
                             "test_lines": size["test_lines"]}, "started_at": time.time()}
    st["findings"] = dict(NO_FINDINGS)
    st["review_status"] = "checking"
    al_store.set_phase(st, "REVIEW")
    al_store.save(sid, st)
    print(render_line(st))
    print("AL · light review " + st["review"]["id"] + " started (" + str(size["files"]) + " changed file(s), "
          + str(size["lines"]) + " changed non-test line(s), "
          + str(size["test_lines"]) + " in tests); next: " + next_step(st))


def packet(st, sid, r, binding):
    """The light review packet: task package and criteria, the full selected diff, repository
    review rules, evidence and gate results, earlier light findings and the knowledge slot."""
    from al_action_cache import annotate_packet
    from al_gates import unverified
    from al_rework_recovery_contract import lineage
    from al_service_coverage import admission_gaps, coverage_notes
    import al_review_rules
    earlier = prior(st, before=r["id"])
    import al_ledger as L
    candidate_evidence = [entry["id"] for entry in st["evidence"]["entries"]
                          if entry["status"] == "PASS" and entry.get("gate_stage") != "base"
                          and L.entry_verdict(st, entry)[0] == "VALID"]
    data = {"attempt": binding, "schema_version": 1, "kind": "light-review-packet-v1", "route": "light",
            "review_id": r["id"], "stage": STAGE, "candidate_hash": r["candidate"]["fingerprint"],
            "task_hash": r["task_hash"], "light_authority": r["light_authority"],
            "criteria": Light.authority(st)["value"]["criteria"],
            "task_package": A.read_json(st["task_package"]), "amendments": st["amendments"],
            "candidate": r["candidate"], "evidence": st["evidence"], "candidate_evidence_ids": candidate_evidence,
            "gates": st.get("gate_manifests", []),
            "escapes": st.get("escapes", []), "unverified": unverified(st),
            "coverage": {"blockers": admission_gaps(st), "notes": coverage_notes(st)},
            "prior_findings": earlier, "reserved_finding_ids": sorted({f["id"] for f in earlier}),
            "limits": {"files": Light.MAX_FILES, "lines": Light.MAX_LINES, "lines_scope": "outside test files",
                       "test_lines": Light.MAX_TEST_LINES, "measured": r.get("size")},
            "knowledge": Light.knowledge_slot(), "report_contract": CONTRACT}
    data = annotate_packet(st, data)
    data["rework_recovery_lineage"] = lineage(st)
    data["repository_review_rules"] = al_review_rules.capture(st, sid)
    return data


def issue_packet(st, sid, r, binding, output, render):
    data = packet(st, sid, r, binding)
    raw = json.dumps(data, sort_keys=True).encode()
    ref = A.snapshot_bytes(sid, raw, "review-packet-light", "runtime")
    r["packets"][STAGE] = ref
    al_store.save(sid, st)
    if output:
        Path(output).write_bytes(raw)
    print(render(ref, data))


# ---------------------------------------------------------------- validation

SMART = str.maketrans({"\u201c": '"', "\u201d": '"', "\u2018": "'", "\u2019": "'", "\u2013": "-", "\u2014": "-"})


def canon(text):
    """Text compared without markdown markup: backticks, emphasis, smart quotes and whitespace."""
    text = str(text).translate(SMART).replace("`", "")
    text = re.sub(r"\*+", "", text)
    text = re.sub(r"(?<![A-Za-z0-9])_+|_+(?![A-Za-z0-9])", "", text)
    return normalize(text)


LIST = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+")
LABEL = re.compile(r"^((?:[A-Za-z`*_][\w`*/&-]*,? ?){1,5}):\s+")  # a label of at most five words
SENTENCE = re.compile(r"(?<=[.!?])\s+(?=[A-Z`\"'(\[\u201c])")


def _blocks(text):
    """Paragraphs and list items, hard-wrapped lines joined; headings and code fences dropped."""
    blocks, current, fenced = [], [], False
    for raw in str(text).splitlines():
        line = raw.strip()
        if line.startswith("```"):
            fenced = not fenced
            if current: blocks.append(" ".join(current)); current = []
            continue
        if fenced or not line or line.startswith("#"):
            if current: blocks.append(" ".join(current)); current = []
            continue
        if LIST.match(raw):
            if current: blocks.append(" ".join(current))
            current = [LIST.sub("", raw).strip()]
        else:
            current.append(line)
    if current:
        blocks.append(" ".join(current))
    return blocks


def requirement_statements(text):
    """The specification's normative statements: the sentences of its paragraphs and list items
    (hard-wrapped lines joined) of three or more words, without headings, code, list markers or a
    leading label such as "Package and entry point: ", compared as `canon` text."""
    out = []
    for block in _blocks(text):
        for sentence in SENTENCE.split(block):
            sentence = LABEL.sub("", sentence.strip())
            if len(sentence.split()) >= 3:
                out.append(canon(sentence))
    return out


def _statements(text):
    return requirement_statements(text)


def covered(statement, quotes):
    """A statement is covered when it lies within one quote, or when quotes found inside it carry
    most of it (COVERAGE of its characters): a short quote never covers a long statement."""
    if any(statement in q for q in quotes):
        return True
    marks = bytearray(len(statement))
    for quote in quotes:
        for piece in [quote] + requirement_statements(quote):
            if len(piece) < MIN_QUOTE:
                continue
            start = statement.find(piece)
            while start >= 0:
                marks[start:start + len(piece)] = b"\1" * len(piece)
                start = statement.find(piece, start + 1)
    return sum(marks) >= COVERAGE * len(statement)


def _requirements(st, report, current):
    rows = report["requirements"]
    if not isinstance(rows, list) or not rows:
        refuse("light review requires a non-empty itemised list of the specification's requirements")
    texts = [canon(t) for t in Light.criteria_text(st)]
    criteria = current["criteria"]
    ids, quotes = [], set()
    for index, row in enumerate(rows):
        where = "requirement " + str(index + 1)
        if not isinstance(row, dict):
            refuse(where + " must be an object")
        applicable = row.get("status") != "NOT_APPLICABLE"
        missing = sorted(REQUIREMENT - set(row) - (set() if applicable else {"locations", "evidence"}))
        if missing:
            refuse(where + " lacks " + ", ".join(missing) + " (every requirement needs its text, a status and evidence)")
        unknown = sorted(set(row) - REQUIREMENT - {"criterion"})
        if unknown:
            refuse(where + " has unknown fields: " + ", ".join(unknown))
        J.text(row["id"], where + " id")
        where += " (" + row["id"] + ")"
        if row["status"] not in STATUSES:
            refuse(where + " status must be SATISFIED, UNSATISFIED or NOT_APPLICABLE")
        J.text(row["rationale"], where + " rationale")
        if not applicable and ("\n" in row["rationale"].strip() or len(row["rationale"]) > MAX_NA_RATIONALE
                               or row.get("locations") or row.get("evidence")):
            refuse(where + " NOT_APPLICABLE needs a one-line rationale and no locations or evidence")
        quote = canon(J.text(row["text"], where + " text"))
        if len(quote.replace(" ", "")) < MIN_QUOTE:
            refuse(where + " text is too short to identify a requirement; quote the specification")
        if not any(quote in text for text in texts):
            refuse(where + " text does not appear in the task package; quote the specification exactly")
        if quote in quotes:
            refuse(where + " repeats another requirement's text")
        quotes.add(quote)
        if "criterion" in row and row["criterion"] not in criteria:
            refuse(where + " links unknown criterion " + repr(row["criterion"]))
        if applicable:
            T.locations(row["locations"])
            T.evidence(st, row["evidence"])
        ids.append(row["id"])
    if len(ids) != len(set(ids)):
        refuse("duplicate light requirement IDs")
    package = A.read_json(st["task_package"])
    statements = requirement_statements(package["accepted_spec"])
    whole = {canon(package["accepted_spec"]), canon(package["original_request"])}
    if len(statements) > 1:
        quotes_ = [canon(row["text"]) for row in rows]
        if any(quote in whole for quote in quotes_) or (len(rows) == 1 and sum(s in quotes_[0] for s in statements) > 1):
            refuse("a catch-all requirement is refused: itemise each requirement of the specification")
    if not any(len(c.split()) > 1 for c in criteria):
        # ID-only criteria carry no text: the itemised list must reach every normative statement.
        quoted = [canon(row["text"]) for row in rows]
        missed = [s for s in statements if not covered(s, quoted)]
        if missed:
            refuse("the itemised requirements do not cover every statement of the specification; missing: "
                   + "; ".join(repr(m[:60]) for m in missed[:5]))
    linked = {row.get("criterion") for row in rows if row["status"] != "NOT_APPLICABLE"}
    uncovered = [c for c in criteria if c not in linked]
    if uncovered:
        refuse("the light review must cover every task package criterion; link each with `criterion`: "
               + ", ".join(uncovered))
    for criterion in criteria:
        if len(criterion.split()) > 1 and not any(
                row.get("criterion") == criterion and row["status"] != "NOT_APPLICABLE"
                and canon(row["text"]) in canon(criterion) for row in rows):
            refuse("itemised package criterion " + repr(criterion[:60]) + " needs its own requirement quoting it")
    return ids


def _findings(report, anchors, earlier):
    findings = report["findings"]
    if not isinstance(findings, list):
        refuse("light review findings must be an array")
    for finding in findings:
        if not isinstance(finding, dict):
            refuse("light finding must be an object")
        if "resolution" in finding:
            refuse("light findings carry no resolution; resolve earlier findings in prior_resolutions")
        unknown = sorted(set(finding) - FINDING - {"locations"})
        if unknown or FINDING - set(finding):
            refuse("light finding requires id, source, severity and description" +
                   (" (unknown: " + ", ".join(unknown) + ")" if unknown else ""))
        J.text(finding["id"], "light finding id")
        if finding["source"] not in anchors:
            refuse("light finding " + finding["id"] + " source must be a requirement id, criterion or invariant")
        if finding["severity"] not in {"BLOCKING", "NON_BLOCKING"}:
            refuse("light finding " + finding["id"] + " severity must be BLOCKING or NON_BLOCKING")
        J.text(finding["description"], "light finding description")
        if "locations" in finding:
            T.locations(finding["locations"])
    ids = [f["id"] for f in findings]
    if len(ids) != len(set(ids)):
        refuse("duplicate light finding IDs")
    T.consolidate(earlier + findings)
    return findings


def _resolutions(st, report, findings, earlier):
    resolutions = report["prior_resolutions"]
    if not isinstance(resolutions, list):
        refuse("prior resolutions must be an array")
    ids = [r.get("id") if isinstance(r, dict) else None for r in resolutions]
    known = {f["id"]: f for f in earlier}
    if len(ids) != len(set(ids)) or any(i not in known for i in ids):
        refuse("duplicate/unknown prior resolution IDs")
    for r in resolutions:
        if r.get("status") not in {"fixed", "unresolved", "deferred", "disputed"}:
            refuse("prior resolution status missing/unknown")
        if r.get("source") != known[r["id"]]["source"] or not r.get("rationale"):
            refuse("prior resolution lacks matching source/rationale")
        if r["status"] == "fixed":
            T.locations(r.get("locations"))
            T.evidence(st, r.get("evidence"))
    unresolved = 0
    for finding in earlier:
        if finding["severity"] != "BLOCKING" or finding.get("resolution", {}).get("status") == "fixed":
            continue
        matching = [r for r in resolutions if r["id"] == finding["id"]]
        if matching and matching[0]["status"] == "fixed":
            continue
        reraised = any(x["id"] == finding["id"] and x["severity"] == "BLOCKING" for x in findings)
        if not matching and not reraised:
            refuse("unresolved prior blocking finding " + finding["id"] + " requires an explicit prior resolution")
        if not reraised:
            unresolved += 1
    return unresolved


def _counterexamples(st, report, ids, findings):
    rows = report["counterexample_search"]
    if not isinstance(rows, list) or not rows:
        refuse("light review requires a counterexample search over the requirements")
    covered = set()
    for row in rows:
        J.closed(row, COUNTEREXAMPLE, "light counterexample search")
        names = J.strings(row["requirement_ids"], "counterexample requirement ids", nonempty=True)
        if not set(names) <= set(ids):
            refuse("counterexample search references an unknown requirement")
        covered.update(names)
        J.text(row["scenario"], "counterexample scenario")
        J.text(row["rationale"], "counterexample rationale")
        T.locations(row["inspected_locations"])
        J.strings(row["evidence"], "counterexample evidence")
        if row["evidence"]:
            T.evidence(st, row["evidence"])
        if row["result"] not in {"found", "none_found", "blocked"}:
            refuse("unknown counterexample result")
        if row["result"] != "none_found":
            if not any(f["source"] in names and f["severity"] == "BLOCKING" for f in findings):
                refuse("a found/blocked counterexample needs a linked blocking finding")
            if report["status"] == "APPROVED":
                refuse("a found/blocked counterexample cannot approve")
    required = {row["id"] for row in report["requirements"] if row["status"] != "NOT_APPLICABLE"}
    if not required <= covered:
        refuse("counterexample search omits requirement(s): " + ", ".join(sorted(required - covered)))


def _field_type(value, expected):
    if expected == "string":
        return isinstance(value, str) and bool(value.strip())
    item_type = str if expected == "array of strings" else dict
    return isinstance(value, list) and all(isinstance(item, item_type) for item in value)


def _assemble(st, authored):
    fields = AUTHORED_FIELDS | AUTHORED_OPTIONAL
    errors = [f"{key}: required" for key in sorted(AUTHORED_FIELDS.keys() - authored.keys())]
    for key, value in authored.items():
        if key not in fields:
            errors.append(f"{key}: unexpected field")
        elif not _field_type(value, fields[key]):
            errors.append(f"{key}: expected {fields[key]}")
    if _field_type(authored.get("requirements"), AUTHORED_FIELDS["requirements"]):
        for index, row in enumerate(authored["requirements"]):
            if row.get("status") in ("SATISFIED", "UNSATISFIED"):
                for key in ("locations", "evidence"):
                    items = row.get(key)
                    if not items or not _field_type(items, "array of strings"):
                        errors.append(f"requirements[{index}].{key}: expected one or more strings")
    if errors:
        refuse("light authored report fields: " + "; ".join(errors))
    packet_ref = st["review"]["packets"].get(STAGE)
    if not packet_ref or authored["packet_hash"] != packet_ref["sha256"]:
        refuse("light authored report packet_hash: does not match the issued packet")
    packet = A.read_json(packet_ref)
    attempt = packet["attempt"]
    return authored | {
        "schema_version": 1, "kind": "light-review-v1", "stage": STAGE,
        "review_id": packet["review_id"], "reviewer_role": attempt["role"],
        "candidate_hash": packet["candidate_hash"], "task_hash": packet["task_hash"],
    } | {key: attempt[key] for key in ("model", "attempt_id", "effort", "policy_digest")}


def validate(st, report):
    """(blocking, notes) of a light review report, or a refusal naming the first problem."""
    r = st["review"]
    packet_ref = r["packets"].get(STAGE)
    if not packet_ref:
        refuse("review packet must be captured before report: `review-packet --stage light`")
    packet_value = A.read_json(packet_ref)
    if not isinstance(report, dict):
        refuse("light review report must be an object")
    missing, unknown = sorted(REPORT - set(report)), sorted(set(report) - REPORT - OPTIONAL)
    if missing or unknown:
        refuse("light review report fields: " + "; ".join(
            (["missing " + ", ".join(missing)] if missing else []) + (["unexpected " + ", ".join(unknown)] if unknown else [])))
    if (report["schema_version"] != 1 or report["kind"] != "light-review-v1" or report["stage"] != STAGE
            or report["review_id"] != r["id"] or report["reviewer_role"] != "al-architect"):
        refuse("light review report schema/identity/role mismatch")
    if (report["candidate_hash"] != r["candidate"]["fingerprint"] or report["task_hash"] != packet_value["task_hash"]
            or report["packet_hash"] != packet_ref["sha256"]):
        refuse("report hashes do not match packet")
    from al_rework_recovery_contract import lineage, required_hashes
    inspected = report["inspected_artifacts"]
    if (not isinstance(inspected, list) or not all(isinstance(item, str) for item in inspected)
            or packet_ref["sha256"] not in inspected):
        refuse("report requires inspected packet provenance")
    if packet_value.get("rework_recovery_lineage") != lineage(st):
        refuse("review recovery lineage changed")
    if not required_hashes(st) <= set(inspected):
        refuse("review did not inspect recovery decisions/receipts")
    if "policy_citations" in report:
        paths = {rule["path"] for rule in packet_value.get("repository_review_rules", {}).get("sources", [])}
        cited = report["policy_citations"]
        if not _field_type(cited, AUTHORED_OPTIONAL["policy_citations"]) or any(path not in paths for path in cited):
            refuse("policy_citations must name paths captured in the issued packet")
    J.text(report["invocation_id"], "light review invocation_id")
    J.text(report["model"], "light review model")
    B.validate(st, report, STAGE, packet_ref)
    current = Light.authority(st)
    expected = {"hash": current["hash"], "artifact": current["artifact"]}
    if r.get("light_authority") != expected or packet_value.get("light_authority") != expected:
        refuse("light review authority changed")
    ids = _requirements(st, report, current["value"])
    anchors = set(ids) | set(current["value"]["criteria"]) | set(current["value"]["invariants"])
    earlier = prior(st, before=r["id"])
    findings = _findings(report, anchors, earlier)
    if report["status"] not in {"APPROVED", "CHANGES_REQUIRED"}:
        refuse("light review status must be APPROVED or CHANGES_REQUIRED")
    for row in report["requirements"]:
        if row["status"] == "UNSATISFIED" and not any(
                f["source"] == row["id"] and f["severity"] == "BLOCKING" for f in findings):
            refuse("UNSATISFIED requirement requires a linked blocking finding: " + row["id"])
    unresolved = _resolutions(st, report, findings, earlier)
    _counterexamples(st, report, ids, findings)
    blocking = sum(f["severity"] == "BLOCKING" for f in findings) + unresolved
    notes = sum(f["severity"] == "NON_BLOCKING" for f in findings)
    if report.get("blocking", blocking) != blocking or report.get("nonblocking", notes) != notes:
        refuse("supplied counts contradict derived findings")
    if report["status"] == "APPROVED" and blocking:
        refuse("contradictory review verdict")
    return blocking, notes


# ---------------------------------------------------------------- result

def save(a, sid, st):
    """`review-result --file REPORT` for a light review."""
    r = st["review"]
    if a.cmd != "review-result":
        refuse("a light review has one stage: `review-result --file REPORT`" + hint(r))
    if not a.file:
        refuse("count-only review results cannot approve; provide structured --file")
    if r.get("light") and st["phase"] == "REVIEW":
        try:
            submitted = r.get("light_authored", r["light"])
            same = Path(a.file).read_bytes() == A.read(submitted)
        except OSError:
            same = False
        if same and r["candidate"]["fingerprint"] == S.capture_candidate(st)["fingerprint"]:
            print("AL · light report already saved (identical resubmission)" + hint(r))
            return
    if st["phase"] != "REVIEW" or r["stage"] != STAGE:
        refuse("report is not allowed at this review stage" + hint(r))
    if r["candidate"]["fingerprint"] != S.capture_candidate(st)["fingerprint"]:
        refuse("candidate changed during review")
    raw = Path(a.file).read_bytes()
    data = J.loads(raw)
    authored = isinstance(data, dict) and data.get("kind") == AUTHORED_KIND
    if authored:
        data = _assemble(st, data)
    blocking, notes = validate(st, data)
    binding = B.validate(st, data, STAGE, r["packets"][STAGE])
    if binding["model"] in st.get("unavailable_models", []):
        refuse("issued attempt unavailable; replace the unsaved stage explicitly")
    if authored:
        r["light_authored"] = A.snapshot_bytes(sid, raw, AUTHORED_KIND, a.file)
        raw = json.dumps(data, sort_keys=True).encode()
    ref = A.snapshot_bytes(sid, raw, "architect-light-review", a.file)
    requirements = J.snapshot(sid, data["requirements"], "light-requirements-v1")
    r["light"] = ref
    r["stage"] = "light-saved"
    st["review_status"] = data["status"]
    st["findings"] = dict(NO_FINDINGS, blocking=blocking, nonblocking=notes)
    light = st["light"]
    light["reviews"].append({"review": r["id"], "status": data["status"], "blocking": blocking,
                             "nonblocking": notes, "report": ref, "packet": r["packets"][STAGE],
                             "requirements": requirements, "at": time.time()})
    light["requirements"] = requirements
    if blocking:
        light["blocks"] += 1
    al_store.save(sid, st)
    summary = ("AL · light review " + r["id"] + " saved (" + str(data["status"]) + ", " + str(blocking)
               + " blocking, " + str(notes) + " note(s), " + str(len(data["requirements"])) + " requirement(s))")
    if blocking and light["blocks"] >= 2:
        print(summary)
        Light.escalate(st, sid, "second-block", "the light review blocked a second time (" + r["id"] + ")",
                       command="review-result")
        return
    print(summary + "; next: " + next_step(st))


def gaps(st):
    """Why the light review does not (yet) allow FINAL_VERIFICATION and approval."""
    r = st.get("review")
    if not r or r.get("route") != "light" or r.get("stage") != "light-saved":
        return ["latest Architect light review incomplete"]
    if r["candidate"]["fingerprint"] != S.capture_candidate(st)["fingerprint"]:
        return ["review candidate changed"]
    try:
        report = J.read(r["light"])
        blocking, _ = validate(st, report)
        if blocking:
            return ["latest light review has blocking findings"]
        unsatisfied = [row["id"] for row in report["requirements"] if row["status"] not in {"SATISFIED", "NOT_APPLICABLE"}]
        if unsatisfied:
            return ["light requirements not SATISFIED: " + ", ".join(unsatisfied)]
        if J.read(st["light"]["requirements"]) != report["requirements"]:
            return ["light requirement list differs from the saved light review"]
    except (OSError, ValueError, KeyError, TypeError, SystemExit) as exc:
        return ["light review artifact invalid: " + str(getattr(exc, "code", exc))]
    return []


# ---------------------------------------------------------------- next steps

def hint(r):
    if not r:
        return " (no review started; next: `review-start`)"
    return " (light review " + str(r.get("id")) + " is at stage " + str(r.get("stage")) + ")"


def next_step(st):
    r = st.get("review") or {}
    if r.get("stage") == STAGE:
        if STAGE not in r.get("packets", {}):
            return ("`review-packet --stage light` (or `next --do`), dispatch one AL-Architect light review "
                    "with it, then `review-result --file REPORT`")
        return "dispatch the AL-Architect light review with the issued packet, then `review-result --file REPORT`"
    blocking = (st.get("findings") or {}).get("blocking", 0)
    if blocking > 0:
        return ("the light review requires changes (" + str(blocking) + " blocking finding(s)): `correction`, "
                "fix them with the writer, `verify`, and a new light review (a second blocking light review "
                "escalates to the full STANDARD route)")
    if st.get("review_status") == "CHANGES_REQUIRED":
        return "the light review requires changes in non-blocking notes: `notes-triage --file TRIAGE`"
    return "`approved`"
