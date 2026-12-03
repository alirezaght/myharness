"""Read-only claim, source-byte, and receipt check for the public summary use trial."""

from __future__ import annotations

import argparse
import copy
import hashlib
import json
import subprocess
import sys
from pathlib import Path

if __package__:
    from .summary_measurements import observed_planning, paired_retrieval
else:
    from summary_measurements import observed_planning, paired_retrieval

DECISION = "a02027347b6af9d29a24543360c85ae028508364736b960545a338d2bce01198"
RATIONALE = "4fdf5b74471f9c18f228abdac347a2b566f5fa3d99f8c1c5f4210109a5fbfac6"
IMPORTS = {
    "0a5342a1835d5486e93e0b1ae699f00ba62ab59e544e738427536dabfc34e0a9",
    "11a354220c9f33d433e6aab59c58ef903ef602407ac8953a381a44a4cea9f3aa",
    "185466e111b20c1c72dae67ba0f78dfc628b3250c6b24eb04cdd8f33f8627114",
}
LAYOUT = Path("58-operator-pilot4/install/repo")


def _read(root: Path, name: str):
    return json.loads((root / name).read_text(encoding="utf-8"))


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _canonical_sha(value) -> str:
    return _sha(
        json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    )


def _require(condition, message):
    if not condition:
        raise ValueError(message)


def _verify_claims(summary, raw_bundle, review, *, verify_rejection=True):
    claims = summary["claims"]
    _require(len(claims) == 8, "the independent source review must cover all eight issued claims")
    assertions = {item["assertion_id"]: item for item in raw_bundle["assertions"]}
    _require(
        set(review["generated_claims"][0].keys()) >= {"number", "grade"},
        "review claim records are malformed",
    )
    _require(
        [item["number"] for item in review["generated_claims"]] == list(range(1, 9)),
        "source review claim numbering changed",
    )

    expectations = [
        ({DECISION}, "fact", ("localhost", "in-process"), ("supported by dec-0010 decision",)),
        (
            {RATIONALE},
            "fact",
            ("manual page refreshes", "same sqlite state", "rationale"),
            ("supported by dec-0010 rationale", "not independently verified"),
        ),
        (
            {DECISION},
            "fact",
            ("one local process", "state access", "never accesses sqlite directly"),
            ("supported by dec-0010 impact",),
        ),
        ({DECISION}, "fact", ("framework", "undecided"), ("framework explicitly open",)),
        (IMPORTS, "fact", ("test", "import"), ("supported static imports",)),
        (
            IMPORTS,
            "inference",
            ("do not demonstrate", "runtime behavior"),
            ("labeled inference", "do not establish passing runs"),
        ),
        (
            set(),
            "unknown",
            ("evidence does not answer",),
            (
                "appropriately labeled unknown within inputs",
                "actually contains an sse implementation",
            ),
        ),
        (
            set(),
            "unknown",
            ("comparison",),
            (
                "documented absence of a comparative rationale",
                "not evidence of its absence everywhere",
            ),
        ),
    ]
    for index, (expected_ids, category, fragments, grade_fragments) in enumerate(expectations):
        claim = claims[index]
        text = claim["text"].casefold()
        refs = set(claim["citations"])
        _require(claim["category"] == category, f"claim {index + 1} category is not {category}")
        _require(
            refs == expected_ids,
            f"claim {index + 1} citation assertion IDs do not match the reviewed evidence",
        )
        _require(
            all(fragment in text for fragment in fragments),
            f"claim {index + 1} material wording does not match the source review",
        )
        _require(
            refs <= assertions.keys(),
            f"claim {index + 1} cites an assertion outside the raw bundle",
        )
        grade = review["generated_claims"][index]["grade"].casefold()
        _require(
            all(fragment in grade for fragment in grade_fragments),
            f"claim {index + 1} independent source-review grade changed",
        )
    # This fixture proves the evaluator rejects unsupported text and broken source linkage.
    if verify_rejection:
        changed = copy.deepcopy(summary)
        changed["claims"][0]["text"] = "The dashboard uses UDP to write directly to remote SQLite."
        try:
            _verify_claims(changed, raw_bundle, review, verify_rejection=False)
        except ValueError:
            pass
        else:
            raise ValueError("claim checker accepted a deliberately unsupported material claim")
        changed = copy.deepcopy(summary)
        changed["claims"][1]["citations"] = [DECISION]
        try:
            _verify_claims(changed, raw_bundle, review, verify_rejection=False)
        except ValueError:
            pass
        else:
            raise ValueError("claim checker accepted an altered citation identity")
    return assertions


def _verify_source_bytes(source_root: Path, raw_bundle, summary):
    refs = raw_bundle["citations"]
    excerpts = summary["subgraph"]["excerpts"]
    by_span = {(item["locator"], item["start_byte"], item["end_byte"]): item for item in excerpts}
    checked = set()
    for citation in refs:
        relative = Path(citation["locator"])
        _require(
            not relative.is_absolute() and ".." not in relative.parts,
            "citation locator escapes the public source root",
        )
        path = (source_root / relative).resolve(strict=True)
        _require(
            path.is_relative_to(source_root.resolve()),
            "citation resolves outside the public source root",
        )
        raw = path.read_bytes()
        start, end = citation["start_byte"], citation["end_byte"]
        span = raw[start:end]
        _require(len(span) == end - start, f"citation range is outside {relative}")
        _require(
            _sha(raw) == citation["content_sha256"], f"source content hash changed: {relative}"
        )
        _require(_sha(span) == citation["span_sha256"], f"source span hash changed: {relative}")
        excerpt = by_span.get((citation["locator"], start, end))
        _require(excerpt is not None, f"summary omits the cited source excerpt: {relative}")
        _require(
            excerpt["text"].encode() == span,
            f"summary excerpt differs from cited source bytes: {relative}",
        )
        checked.add(relative.as_posix())
    decision = source_root / "docs/decisions/DEC-0010-dashboard-component-communication.md"
    text = decision.read_text(encoding="utf-8")
    for required in ("## Decision", "## Rationale", "## Impact", "The exact framework stays open"):
        _require(
            required in text,
            f"public decision source omits expected section or constraint: {required}",
        )
    server = (source_root / "harness/dashboard/server.py").read_text(encoding="utf-8")
    app = (source_root / "harness/dashboard/static/app.js").read_text(encoding="utf-8")
    _require(
        'STREAM_PATH = "/api/stream"' in server,
        "public dashboard server no longer declares its SSE route",
    )
    _require(
        "text/event-stream" in server and "EventSource" in app,
        "public dashboard source no longer demonstrates server-sent events",
    )
    return sorted(checked)


def _verify_receipt(root: Path, kind: str, report):
    session = f"p45-62-use-{kind}"
    ledger_path = root / LAYOUT / ".codex/al-runtime" / f"{session}.json"
    ledger = _read(root, str(ledger_path.relative_to(root)))
    _require(ledger["session_id"] == session, f"{kind} planning receipt session mismatch")
    _require(
        ledger["run_id"] == report["binding"]["run_id"], f"{kind} planning receipt run ID mismatch"
    )
    ref = ledger["planning_authorship"]["report"]
    _require(ref["kind"] == "architect-planning-report-v1", f"{kind} report receipt kind mismatch")
    _require(ref["sha256"] == ref["id"], f"{kind} report receipt digest fields disagree")
    stored = root / LAYOUT / ".codex/al-runtime" / session / "artifacts" / ref["id"]
    payload = stored.read_bytes()
    _require(
        _sha(payload) == ref["sha256"], f"{kind} protected report bytes do not match the receipt"
    )
    captured = json.loads(payload)
    _require(captured == report, f"{kind} protected report bytes differ from the public report")
    _require(
        captured["binding"]["session_id"] == session, f"{kind} report session binding mismatch"
    )
    _require(
        captured["binding"]["run_id"] == ledger["run_id"], f"{kind} report run binding mismatch"
    )
    for name in ("attempt", "packet", "analysis_observation", "obligations"):
        artifact = ledger["planning_authorship"].get(name)
        if not artifact:
            continue
        _require(
            artifact["id"] == artifact["sha256"], f"{kind} {name} receipt digest fields disagree"
        )
        artifact_path = root / LAYOUT / ".codex/al-runtime" / session / "artifacts" / artifact["id"]
        _require(
            _sha(artifact_path.read_bytes()) == artifact["sha256"],
            f"{kind} {name} observation bytes do not match receipt",
        )
    reason = captured["specification"]["reason"]
    _require(
        DECISION in reason and RATIONALE in reason,
        f"{kind} planning answer does not cite its material evidence",
    )
    return {"session_id": session, "run_id": ledger["run_id"], "report_sha256": ref["sha256"]}


def evaluate(root: Path):
    root = root.resolve(strict=True)
    review = _read(root, "62-source-review-comparison.json")
    summary_report = _read(root, "62-summary-use-report.json")
    raw_report = _read(root, "62-raw-use-report.json")
    native = _read(root, "62-native-operator1/result.json")
    summary_cohort = _read(root, "62-cohort-summary.json")
    raw_cohort = _read(root, "62-cohort-raw.json")
    source_root = (root / LAYOUT).resolve(strict=True)

    _require(
        summary_report["kind"] == raw_report["kind"] == "architect-planning-report-v1",
        "planning report kind mismatch",
    )
    public_revision = review["public_revision"]
    revision = subprocess.run(
        ["git", "-C", str(source_root), "rev-parse", "HEAD"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    _require(
        revision == public_revision, "public source tree revision differs from independent review"
    )

    summary = native["summary"]
    raw_bundle = native["raw_bundle"]
    _require(native["status"] == "generated", "native public trial did not produce a summary")
    _require(
        summary["summary_id"] == summary_cohort["summary_id"],
        "native and cohort summary identities differ",
    )
    _require(
        summary["evidence_identity"] == summary_cohort["evidence_identity"],
        "native and cohort evidence identities differ",
    )
    _require(summary["claims"] == summary_cohort["claims"], "native and cohort claim bodies differ")
    _require(
        raw_bundle["bundle_hash"] == raw_cohort["bundle_hash"],
        "native and cohort raw bundle identities differ",
    )
    _require(
        len(review["generated_claims"]) == len(summary["claims"]),
        "source review does not cover every generated claim",
    )
    assertions = _verify_claims(summary_cohort, raw_cohort, review)
    _require(
        set(assertions) == {item["assertion_id"] for item in raw_cohort["assertions"]},
        "raw assertion identity set changed",
    )
    source_files = _verify_source_bytes(source_root, raw_bundle, summary)

    summary_receipt = _verify_receipt(root, "summary", summary_report)
    raw_receipt = _verify_receipt(root, "raw", raw_report)
    comparison = review["matched_AL_planning"]
    _require(
        comparison["source_supported_core_answers"] == {"raw": 4, "summary": 4},
        "paired reports did not answer the same four core questions",
    )
    _require(
        comparison["input_artifact_bytes"]["summary"] < comparison["input_artifact_bytes"]["raw"],
        "summary packet was not smaller than raw packet",
    )
    metrics = summary["generation"]["metrics"]
    observed = observed_planning(
        _read(root, "62-observed-planning.json"),
        source_root,
        {"raw": raw_report, "summary": summary_report},
        public_revision,
    )
    retrieval = paired_retrieval(
        _read(root, "62-paired-retrieval.json"), root, raw_cohort, summary_cohort, public_revision
    )
    return {
        "status": "PASS",
        "public_revision": public_revision,
        "summary": {
            "summary_id": summary["summary_id"],
            "claims_reviewed": len(summary["claims"]),
            "source_files_checked": source_files,
        },
        "source_review_caveats": [
            "The unknown claim is bounded to the supplied decision evidence; t"
            "he public implementation contains an SSE route and EventSource cl"
            "ient.",
            "The unknown label does not mean server-sent events are unimplemen"
            "ted or that every operational detail remains an open project deci"
            "sion.",
            "The rationale assertion quotes source documents that the independ"
            "ent reviewer did not read directly in this bundle.",
        ],
        "planning_receipts": {"summary": summary_receipt, "raw": raw_receipt},
        "paired_planning": {
            "source_supported_core_answers": comparison["source_supported_core_answers"],
            "author_named_additional_source_files": comparison["extra_sources_named_by_authors"],
            "source_read_limit": comparison["read_count_limit"],
            "input_artifact_bytes": comparison["input_artifact_bytes"],
        },
        "observed_planning": observed,
        "paired_retrieval": retrieval,
        "generation": {
            "latency_ms": review["generation_latency_ms"],
            "cost": metrics.get("cost"),
            "usage": metrics.get("usage"),
        },
        "limitations": [
            "Author-disclosed file names remain separate from host-observed pu"
            "blic data read commands/accesses and confirmed emitted bytes; the"
            "se exclude protocol, instructions, listings and Git status, and a"
            "re not physical filesystem IO totals.",
            "Input artifact bytes are planning packet size, not actual tokenized context size.",
            "Local generation fee is unavailable; cost is null.",
            "Generation latency is one native observation. Paired retrieval me"
            "asures six alternating same-corpus copies: raw question lookup pl"
            "us receipt issuance versus known-ID saved-summary reauthorization"
            "; excludes copying, connection, generation and model planning. Fi"
            "lesystem caches and host load were uncontrolled.",
            "The trial covers one public decision fixture and one planning tas"
            "k; it does not establish general usefulness or runtime quality.",
        ],
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--artifacts",
        required=True,
        type=Path,
        help="directory containing the supplied public evaluation artifacts",
    )
    args = parser.parse_args(argv)
    try:
        result = evaluate(args.artifacts)
    except (OSError, KeyError, TypeError, ValueError, subprocess.SubprocessError) as error:
        print(json.dumps({"status": "FAIL", "error": str(error)}, sort_keys=True))
        return 1
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
