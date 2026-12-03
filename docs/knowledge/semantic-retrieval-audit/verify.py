#!/usr/bin/env python3
"""Read-only, offline audit of published recorded observations; no inference."""

import argparse
import hashlib
import json
import math
import statistics
import subprocess
import sys
from pathlib import Path, PurePosixPath

ARMS = ("lexical", "graph", "semantic", "hybrid")
UPSTREAM = "c26e4c5a8b06ab782c2b6381299e9bbef358fc8b"
CORPUS = "4c3cb4845a857012dd575992d7edcc9ffbf3ba2a"


CHECKS = [
    [
        ("storage-lifecycle.md", "owner and all\nrelevant descendants"),
        ("storage-lifecycle.md", "group completion only"),
        ("storage-lifecycle.md", "immutable evidence has been published"),
    ],
    [
        ("test_remote_github.py", "def test_missing_dependency_refuses"),
        (
            "test_remote_github.py",
            "assert inventory(repo)['obligations'][0]['applicability']=='UNRESOLVED'",
        ),
    ],
    [
        ("consumers.py", "Static importers and runtime (HTTP endpoint) callers"),
        ("consumers.py", "scope may see in its active snapshot"),
        ("consumers.py", "rather than guessing edges"),
    ],
    [
        ("run_templates.py", 'run_state("implemented")'),
        ("run_templates.py", "restores a fresh, private copy"),
        ("run_templates.py", "byte-identical"),
    ],
    [
        ("al/README.md", "uv run python al/verify_changed.py "),
        ("al/README.md", "--list"),
        ("al/README.md", "--tier all"),
    ],
    [
        ("consumers.py", "must be opted in"),
        ("consumers.py", "through `alctl run`"),
        ("consumers.py", "scope may see in its active snapshot"),
        ("consumers.py", "al-facts-unavailable"),
        ("consumers.py", "not-indexed"),
    ],
]


def require(condition, message):
    if not condition:
        raise ValueError(message)


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def safe_path(value):
    path = PurePosixPath(value)
    require(
        isinstance(value, str)
        and value
        and not path.is_absolute()
        and ".." not in path.parts
        and "\\" not in value
        and str(path) == value,
        "unsafe relative path: " + str(value),
    )
    return value


def read_json(root, relative):
    path = root / safe_path(relative)
    require(path.resolve().is_relative_to(root.resolve()), "input escapes bundle: " + relative)
    require(path.is_file(), "missing input: " + relative)
    return json.loads(path.read_bytes())


def same(actual, expected, label):
    if isinstance(expected, float):
        ok = isinstance(actual, (int, float)) and math.isclose(
            actual, expected, rel_tol=0, abs_tol=1e-12
        )
    else:
        ok = actual == expected
    require(ok, "inconsistent " + label + ": " + repr(actual) + " != " + repr(expected))


def coverage(rows, label):
    keys = [(row["case"], row["arm"]) for row in rows]
    require(
        len(keys) == 24
        and len(set(keys)) == 24
        and set(keys) == {(case, arm) for case in range(1, 7) for arm in ARMS},
        "case/arm coverage: " + label,
    )


def audit(root, repository):
    manifest = read_json(root, "manifest.json")
    same(manifest["upstream_source"], UPSTREAM, "upstream revision")
    same(manifest["corpus"], CORPUS, "corpus identity")
    for relative, expected in manifest["public_files"].items():
        read_json(root, relative)
        same(sha((root / relative).read_bytes()), expected, "public hash: " + relative)
    sources = read_json(root, "semantic-evaluation-slice-manifest.json")
    same(sources["upstream_source"], UPSTREAM, "source revision")
    same(sources["corpus"], CORPUS, "source corpus")
    same(len(sources["sources"]), 86, "source count")
    raw_sources = {}
    for relative, digest in sources["sources"].items():
        safe_path(relative)
        process = subprocess.run(
            ["git", "-C", str(repository), "show", UPSTREAM + ":" + relative],
            capture_output=True,
            check=False,
        )
        require(process.returncode == 0, "missing pinned Git source: " + UPSTREAM + ":" + relative)
        same(sha(process.stdout), digest, "public source hash: " + relative)
        raw_sources[relative] = process.stdout

    def spans(data):
        found = []
        for citation in data["citations"]:
            path = safe_path(citation["locator"])
            require(path in raw_sources, "citation outside public source manifest: " + path)
            raw = raw_sources[path]
            start, end = citation["start_byte"], citation["end_byte"]
            require(
                type(start) is int and type(end) is int and 0 <= start < end <= len(raw),
                "citation byte bounds: " + path,
            )
            same(sha(raw), citation["content_sha256"], "citation source hash: " + path)
            chunk = raw[start:end]
            same(sha(chunk), citation["span_sha256"], "citation span hash: " + path)
            found.append((path, chunk.decode("utf-8", "replace"), citation["assertion_id"]))
        return found

    labels = read_json(root, "heldout-source-labels.json")["rows"]
    same(len(labels), 6, "held-out cases")
    results = read_json(root, "four-arm-semantic-frozen2/results.json")
    review = read_json(root, "61-final-span-review.json")
    coverage(results, "measurements")
    coverage(review["cases"], "span review")
    grades = {}
    reviews = {(row["case"], row["arm"]): row for row in review["cases"]}
    for row in results:
        case, arm = row["case"], row["arm"]
        data = read_json(root, f"four-arm-semantic-frozen2/{case}-{arm}.json")
        for field, measured in [("receipt_id", "receipt"), ("snapshot_id", "snapshot")]:
            same(data[field], row[measured], field)
        for field in ["effective_mode", "model_calls"]:
            same(data["retrieval"][field], row[field], "retrieval " + field)
        seen = spans(data)
        same(len(seen), row["citation_count"], "citation count")
        expected = labels[case - 1][1]
        cited = list(dict.fromkeys(path for path, _, _ in seen))
        ranks = [i + 1 for i, path in enumerate(cited) if path in expected]
        same(len(expected), row["expected_sources"], "expected sources")
        same(len(ranks), row["matched_sources"], "file hits")
        same(min(ranks, default=None), row["first_expected_rank"], "first expected rank")
        components = []
        for source, quote in CHECKS[case - 1]:
            ids = [
                aid
                for path, text, aid in seen
                if path in expected and path.endswith(source) and quote in text
            ]
            components.append({"source": source, "source_text": quote, "matched_by": ids})
        matched = sum(bool(item["matched_by"]) for item in components)
        grade = "full" if matched == len(components) else "partial" if matched else "absent"
        same(components, reviews[(case, arm)]["component_checks"], "reviewed components")
        same(grade, reviews[(case, arm)]["source_support"], "span grade")
        grades[(case, arm)] = grade
    recorded = read_json(root, "recorded-summary.json")
    computed = {}
    for arm in ARMS:
        rows = [row for row in results if row["arm"] == arm]
        summary = {
            "expected_file_hits": sum(row["matched_sources"] for row in rows),
            "expected_files_total": sum(len(label[1]) for label in labels),
            "full_span_support_cases": [i for i in range(1, 7) if grades[(i, arm)] == "full"],
            "partial_span_support_cases": [i for i in range(1, 7) if grades[(i, arm)] == "partial"],
            "verified_citations": sum(row["citation_count"] for row in rows),
            "median_seconds": statistics.median(row["elapsed"] for row in rows),
            "sum_seconds": sum(row["elapsed"] for row in rows),
            "total_native_bundle_bytes": sum(row["bytes"] for row in rows),
            "model_calls_in_six_queries": sum(row["model_calls"] for row in rows),
        }
        for key, value in summary.items():
            same(value, recorded["arm_results"][arm][key], arm + " recorded " + key)
            same(value, review["arm_results"][arm][key], arm + " review " + key)
        computed[arm] = summary
    warmup = read_json(root, "four-arm-semantic-frozen2/warmup.json")
    require(len(warmup) == 28, "warm-up coverage")
    totals = {
        "queries": len(warmup),
        "seconds": sum(row["time"] for row in warmup),
        "vectors": warmup[-1]["vectors"],
        "logical_vector_bytes": warmup[-1]["diagnostic"]["indexed_vector_bytes"],
        "sources_marked": warmup[-1]["progress"],
    }
    for key, value in totals.items():
        same(value, recorded["warmup"][key], "warm-up " + key)
    proposal = read_json(root, "proposal.json")["proposal"]
    for key, value in {
        "id": 1,
        "task_id": "t-f07a4849",
        "question_id": 27,
        "status": "pending",
        "response": None,
    }.items():
        same(proposal[key], value, "proposal " + key)
    checklist = read_json(root, "61-decision-checklist.json")
    same(checklist["blocking"], True, "blocking proposal")
    same(checklist["counts"]["decided"], 0, "decided count")
    same(checklist["counts"]["unresolved"], 27, "unresolved count")
    use = read_json(root, "al-use-report.json")
    packet = read_json(root, "al-packet.json")
    capture = read_json(root, "al-capture.json")
    issued = read_json(root, "al-issued-evidence.json")
    same(use["binding"], packet["binding"], "AL binding")
    same(use["attempt_id"], packet["attempt_id"], "AL attempt")
    same(use["packet_sha256"], packet["packet_sha256"], "AL packet")
    same(
        use["binding"]["source_observation_sha256"],
        packet["source_observation_sha256"],
        "AL observation",
    )
    task_entry = next(
        item for item in manifest["original_inputs"] if item.get("public_file") == "al-task.json"
    )
    same(task_entry["source_sha256"], packet["task_sha256"], "AL task artifact identity")
    task = read_json(root, "al-task.json")
    for field in ["receipt_id", "snapshot_id"]:
        require(issued[field] in task["accepted_spec"], "task missing issued " + field)
    for key in ["session_id", "run_id"]:
        same(use["binding"][key], capture[key], "AL captured " + key)
    same(capture["status"], "RUNNING", "captured status")
    same(capture["phase"], "PLANNING", "captured phase")
    same(capture["agent"], "AL-Architect", "captured agent")
    same(capture["model"], use["model"], "captured model")
    same(use["binding"]["repository_identity"]["target_oid"], CORPUS, "AL corpus")
    for field in ["receipt_id", "snapshot_id"]:
        require(issued[field] in use["reason"], "AL report missing issued " + field)
    issued_spans = spans(issued)
    require(
        any(aid in use["reason"] for _, _, aid in issued_spans),
        "AL report missing public assertion",
    )
    delivery = read_json(root, "61-public-delivery-observation.json")
    same(delivery["live"]["effective_mode"], "hybrid", "fixture live mode")
    same(delivery["fallback"]["effective_mode"], "graph", "fixture fallback mode")
    require(
        bool(delivery["live_receipt"]) and bool(delivery["offline_receipt"]),
        "missing fixture receipts",
    )
    return {
        "status": "PASS",
        "public_sources_verified": len(raw_sources),
        "four_arm_outputs_verified": len(results),
        "source_span_citations_verified": sum(row["citation_count"] for row in results),
        "al_issued_citations_verified": len(issued_spans),
        "metrics": computed,
        "warmup": totals,
        "proposal_status": proposal["status"],
        "al_captured_status": capture["status"],
        "al_captured_phase": capture["phase"],
        "limits": (
            "Recorded timings/native byte counts only; withheld originals and native execution "
            "not independently authenticated."
        ),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repository", type=Path, default=Path(__file__).resolve().parents[3])
    args = parser.parse_args()
    try:
        print(
            json.dumps(
                audit(Path(__file__).resolve().parent, args.repository.resolve()), sort_keys=True
            )
        )
    except (ValueError, KeyError, TypeError, IndexError, OSError) as exc:
        print("FAIL: " + str(exc), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
