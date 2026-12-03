"""Frozen public, independently supplied development probes; no held-out cases."""

import argparse
import json
import os
import tempfile
from collections import Counter
from pathlib import Path
from time import monotonic

from harness.db import connect
from harness.knowledge.context_request import candidate_context
from harness.knowledge.models import ContextRequest, QueryLimits, canonical, digest
from harness.knowledge.policy import current_operator_scope
from harness.knowledge.query import _candidates, query

CASES = (
    (
        "sqlite-wait",
        "Which production code maps a locked dashboard SQLite read into a retryable wait response?",
        "implementation",
        "harness/dashboard/server.py",
        "read_failure",
    ),
    (
        "refresh-rounds",
        "How does a public refresh settle a repository that needs multiple publication rounds?",
        "implementation",
        "harness/knowledge/integration.py",
        "refresh_until_settled",
    ),
    (
        "sqlite-wait-tests",
        (
            "Which regression tests verify locked dashboard SQLite reads "
            "return a retryable wait response?"
        ),
        "verification",
        "tests/test_dashboard_busy.py",
        "test_dashboard_view_reports_busy_db_as_retryable_wait",
    ),
    (
        "dashboard-decision",
        (
            "Which approved architecture decision specifies server-pushed live updates "
            "for the dashboard?"
        ),
        "planning",
        "docs/decisions/DEC-0010-dashboard-component-communication.md",
        "live updates",
    ),
)


def measure(database, repository):
    """Use equal explicit limits and retain exact bundles, source checks and negative results."""
    conn = connect(database)
    results = []
    try:
        scope = current_operator_scope(conn, repository)
        for case, question, stage, expected_source, expected_anchor in CASES:
            request = ContextRequest(
                question,
                objective=question,
                stage=stage,
                limits=QueryLimits(bytes=8192, assertions=12, examined_edges=80),
            )
            start = monotonic()
            bundle = query(conn, scope, request).to_dict()
            elapsed = monotonic() - start
            exclusions = Counter()
            rows, ordered, _, _ = _candidates(conn, scope, request, exclusions)
            located = candidate_context(conn, rows, 2000)
            candidate_diagnosis = {
                "count": len(rows),
                "exclusions": dict(exclusions),
                "expected_source_ranks": [
                    rank
                    for rank, aid in enumerate(ordered, 1)
                    if expected_source in located.get(aid, ())
                ],
                "top_candidates": [
                    {
                        "rank": rank,
                        "sources": sorted(located.get(aid, ())),
                        "subject": rows[aid]["subject"],
                        "predicate": rows[aid]["predicate"],
                        "object": rows[aid]["object"],
                        "text": rows[aid]["text"][:180],
                    }
                    for rank, aid in enumerate(ordered[:10], 1)
                ],
            }
            sources, citation_errors, expected = [], [], []
            for citation in bundle["citations"]:
                path = citation["locator"]
                raw = (repository / path).read_bytes()
                span = raw[citation["start_byte"] : citation["end_byte"]]
                if (
                    digest(raw) != citation["content_sha256"]
                    or digest(span) != citation["span_sha256"]
                ):
                    citation_errors.append(citation["assertion_id"])
                if path not in sources:
                    sources.append(path)
                if path == expected_source and expected_anchor.encode() in span:
                    expected.append(citation["assertion_id"])
            results.append(
                {
                    "candidate_diagnosis": candidate_diagnosis,
                    "case": case,
                    "question": question,
                    "expected_source": expected_source,
                    "expected_anchor": expected_anchor,
                    "expected_anchor_cited": bool(expected),
                    "selected_sources": sources,
                    "citation_errors": citation_errors,
                    "query_seconds": elapsed,
                    "serialized_bytes": len(canonical(bundle).encode()),
                    "bundle": bundle,
                }
            )
    finally:
        conn.close()
    return {"kind": "public-context-development-observation-v1", "cases": results}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", required=True, type=Path)
    parser.add_argument("--repository", required=True, type=Path)
    destination = parser.add_mutually_exclusive_group(required=True)
    destination.add_argument("--output", type=Path)
    destination.add_argument("--output-dir", type=Path)
    args = parser.parse_args()
    value = measure(args.database, args.repository)
    if args.output_dir:
        args.output_dir.mkdir(parents=True, exist_ok=True)
        descriptor, name = tempfile.mkstemp(
            prefix="observation-", suffix=".json", dir=args.output_dir
        )
        path = Path(name)
        with os.fdopen(descriptor, "w") as output:
            json.dump(value, output, indent=2)
    else:
        path = args.output
        with path.open("x") as output:
            json.dump(value, output, indent=2)
    print("Retained observation: " + str(path))
    for case in value["cases"]:
        print(
            case["case"],
            "anchor=" + str(case["expected_anchor_cited"]),
            "citations=" + str(len(case["bundle"]["citations"])),
            "errors=" + str(len(case["citation_errors"])),
            "bytes=" + str(case["serialized_bytes"]),
            "sources=" + ",".join(case["selected_sources"]),
        )
    print("These source-anchor observations do not establish overall answer quality or model use.")


if __name__ == "__main__":
    main()
