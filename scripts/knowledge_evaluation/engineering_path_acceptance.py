#!/usr/bin/env python3
"""Read-only acceptance checks for the public engineering-path demonstration."""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
from contextlib import redirect_stdout
from pathlib import Path
from typing import Any

EVENT = "event:sse:/api/stream#failure"
REQUIRED_PATH = {
    ("produces", "symbol:harness.dashboard.server:DashboardHandler._frame"),
    ("consumes", "file:harness/dashboard/static/app.js"),
    ("governed-by", "decision:DEC-0010"),
    ("governed-by", "decision:DEC-0017"),
    (
        "relevant-test",
        "symbol:tests.test_dashboard_stream:test_read_failure_is_one_frame_and_recovers",
    ),
}


class AcceptanceError(Exception):
    pass


def require(condition: bool, message: str) -> None:
    if not condition:
        raise AcceptanceError(message)


def load_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise AcceptanceError(f"cannot read valid JSON {path}: {exc}") from exc


def pairs(document: dict[str, Any], entity: str = EVENT) -> set[tuple[str, str]]:
    result: set[tuple[str, str]] = set()
    for row in document.get("assertions", []):
        if row.get("subject") == entity:
            result.add((row.get("predicate", ""), row.get("object", "")))
        elif row.get("object") == entity:
            result.add((row.get("predicate", ""), row.get("subject", "")))
    return result


def cite_lines(
    path: Path,
    citations: list[dict[str, Any]],
    assertions: list[dict[str, Any]],
    *,
    superseded: Path | None = None,
    deleted_locators: frozenset[str] = frozenset(),
) -> None:
    """Resolve whole source versions locally before checking their cited spans."""
    root = path.resolve()
    require((root / ".git").exists(), f"no Git fixture at {path}")
    checked = working_tree = historical = unavailable = 0
    rows = {row.get("assertion_id"): row for row in assertions}
    for citation in citations:
        locator = citation.get("locator")
        require(
            isinstance(locator, str)
            and bool(locator)
            and not Path(locator).is_absolute()
            and ".." not in Path(locator).parts,
            "citation is missing a safe source locator",
        )
        source_path = root / locator
        require(source_path.resolve().is_relative_to(root), f"source escapes fixture: {locator}")
        try:
            observation = json.loads(citation.get("observation_json", "{}"))
        except (TypeError, json.JSONDecodeError) as exc:
            raise AcceptanceError(f"invalid source observation for {locator}") from exc
        require(isinstance(observation, dict), f"invalid source observation for {locator}")
        mode = observation.get("mode")
        require(mode in {"working-tree", "commit", None}, f"unknown source mode for {locator}")
        result = subprocess.run(
            ["git", "-C", str(root), "show", f"HEAD:{locator}"],
            check=False,
            capture_output=True,
        )
        candidates: list[tuple[str, bytes]] = []
        if mode == "working-tree":
            try:
                candidates.append(("working-tree", source_path.read_bytes()))
            except FileNotFoundError:
                pass
            except OSError as exc:
                raise AcceptanceError(f"cannot read fixture source {locator}: {exc}") from exc
            # Historical working-tree versions may survive in HEAD, a retained
            # full assertion, or the lifecycle's explicit superseded capture.
            if result.returncode == 0:
                candidates.append(("historical", result.stdout))
            text = rows.get(citation.get("assertion_id"), {}).get("text")
            if isinstance(text, str):
                candidates.append(("historical", text.encode("utf-8")))
            capture = superseded / Path(locator).name if superseded else None
            if capture is not None and capture.exists():
                require(
                    capture.resolve().is_relative_to(superseded.resolve()),
                    f"superseded source escapes capture directory: {locator}",
                )
                candidates.append(("historical", capture.read_bytes()))
        else:
            require(result.returncode == 0, f"Git fixture has no HEAD:{locator}")
            candidates.append(("git", result.stdout))

        matched = next(
            (
                (kind, blob)
                for kind, blob in candidates
                if hashlib.sha256(blob).hexdigest() == citation.get("content_sha256")
            ),
            None,
        )
        if matched is None:
            # Missing superseded bytes are an explicit verification limitation,
            # never a substitute for rejecting a present but corrupted source.
            if (
                mode == "working-tree"
                and locator in deleted_locators
                and not source_path.exists()
                and not (superseded and (superseded / Path(locator).name).exists())
            ):
                unavailable += 1
                continue
            raise AcceptanceError(f"whole-source hash mismatch for {locator}")
        kind, blob = matched
        start, end = citation.get("start_byte"), citation.get("end_byte")
        require(
            type(start) is int and type(end) is int and 0 <= start <= end <= len(blob),
            f"invalid byte span for {locator}: {start}:{end}",
        )
        require(
            hashlib.sha256(blob[start:end]).hexdigest() == citation.get("span_sha256"),
            f"citation span hash mismatch for {locator}:{start}:{end}",
        )
        checked += kind == "git"
        working_tree += kind == "working-tree"
        historical += kind == "historical"
    require(checked + working_tree + historical > 0, "no source citations were checked")
    print(
        f"source citations: {checked} immutable Git-object, {working_tree} "
        f"working-tree and {historical} historical whole/span hashes verified; "
        f"{unavailable} superseded citations lack captured full bytes"
    )


def verify_lifecycle(artifacts: Path) -> None:
    root = artifacts / "58-engineering-lifecycle"
    repo = root / "install/repo"
    summary = load_json(root / "summary.json")
    head = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "HEAD"],
        check=False,
        capture_output=True,
        text=True,
    )
    require(
        head.returncode == 0 and head.stdout.strip() == summary.get("corpus_sha"),
        "lifecycle checkout does not match the retained corpus identity",
    )
    before = load_json(root / "event.json")
    changed = load_json(root / "changed-before-refresh.json")
    old_event = load_json(root / "changed-old-event.json")
    new_event = load_json(root / "changed-new-event.json")
    deleted = load_json(root / "deleted-consumer.json")
    refreshed = load_json(root / "refresh-after-delete.json")
    staged = load_json(root / "staged-deleted-consumer.json")
    staged_refresh = load_json(root / "refresh-after-staged-delete.json")

    require(
        REQUIRED_PATH <= pairs(before),
        "initial event bundle lacks a required producer/consumer/decision/test link",
    )
    print(
        "initial bundle: producer, consumer, DEC-0010/0017, and direct stream regression are cited"
    )
    require(
        before["snapshot_id"] == changed["snapshot_id"],
        "pre-refresh query artifacts do not share the retained snapshot",
    )
    require(
        old_event["snapshot_id"] == new_event["snapshot_id"] == deleted["snapshot_id"],
        "post-edit query artifacts do not share the refreshed snapshot",
    )
    require(
        ("produces", "symbol:harness.dashboard.server:DashboardHandler._frame") in pairs(changed),
        "changed-before-refresh no longer retains the prior producer evidence",
    )
    require(
        ("consumes", "file:harness/dashboard/static/app.js") not in pairs(changed),
        "changed-before-refresh still reports the old listener edge",
    )
    require(
        ("produces", "symbol:harness.dashboard.server:DashboardHandler._frame") in pairs(old_event),
        "changed-old-event did not retain the original producer edge",
    )
    require(
        ("consumes", "file:harness/dashboard/static/app.js") not in pairs(old_event),
        "changed-old-event still reports the old listener edge",
    )
    new_entity = new_event.get("entity_refs", [None])[0]
    require(
        new_entity != EVENT
        and ("consumes", "file:harness/dashboard/static/app.js") in pairs(new_event, new_entity),
        "changed-new-event did not record the changed route to its consumer",
    )
    deleted_entity = deleted.get("entity_refs", [None])[0]
    require(
        deleted_entity == new_entity
        and ("consumes", "file:harness/dashboard/static/app.js")
        not in pairs(deleted, deleted_entity),
        "deleted-consumer fixture still returns the removed consumer edge",
    )
    require(
        refreshed.get("status") == "incomplete",
        "post-delete refresh did not report incomplete coverage",
    )
    require(
        any(
            row.get("status") == "unreadable"
            and row.get("locator") == "harness/dashboard/static/app.js"
            for row in refreshed.get("coverage", [])
        ),
        "post-delete refresh failed to withhold the deleted routing edge",
    )
    print(
        "refresh: producer evidence persists, changed event routes to the consumer, then deletion "
        "withholds that edge and marks coverage incomplete"
    )
    require(
        staged_refresh.get("status") == "published-partial"
        and staged_refresh.get("snapshot_id") == staged.get("snapshot_id"),
        "staged-deletion refresh did not publish the retained staged snapshot",
    )
    require(
        staged.get("snapshot_id") != refreshed.get("snapshot_id"),
        "staged deletion did not advance beyond the incomplete uncommitted-deletion snapshot",
    )
    require(
        ("consumes", "file:harness/dashboard/static/app.js")
        not in pairs(staged, staged.get("entity_refs", [""])[0]),
        "staged-deleted consumer query still contains the deleted routing edge",
    )
    print(
        "staged deletion: separate Git-index refresh publishes a new snapshot without the "
        "consumer edge"
    )

    db = (root / "state.sqlite").resolve()
    conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    try:
        for document in (before, changed, old_event, new_event, deleted, staged):
            receipt = conn.execute(
                "SELECT bundle_hash,snapshot_id FROM knowledge_receipts WHERE receipt_id=?",
                (document.get("receipt_id"),),
            ).fetchone()
            require(
                receipt is not None,
                f"receipt {document.get('receipt_id')} is absent from read-only SQLite",
            )
            require(
                receipt == (document.get("bundle_hash"), document.get("snapshot_id")),
                f"receipt/bundle identity mismatch for {document.get('receipt_id')}",
            )
            bundle = conn.execute(
                "SELECT payload,snapshot_id FROM knowledge_bundles WHERE bundle_hash=?",
                (document.get("bundle_hash"),),
            ).fetchone()
            require(
                bundle is not None and bundle[1] == document.get("snapshot_id"),
                f"bundle {document.get('bundle_hash')} is absent or snapshot-mismatched",
            )
            payload = json.loads(bundle[0])
            require(
                hashlib.sha256(bundle[0].encode("utf-8")).hexdigest()
                == document.get("bundle_hash"),
                f"bundle payload hash mismatch for {document.get('bundle_hash')}",
            )
            envelope = {
                key: value
                for key, value in document.items()
                if key not in {"bundle_hash", "receipt_id"}
            }
            require(
                payload == envelope,
                f"retained presentation differs from stored bundle {document.get('bundle_hash')}",
            )
            citations = document.get("citations", [])
            require(citations, f"bundle {document.get('bundle_hash')} has no source citations")
            cite_lines(
                repo,
                citations,
                document.get("assertions", []),
                superseded=root / "superseded-source",
                deleted_locators=frozenset({"harness/dashboard/static/app.js"}),
            )
    finally:
        conn.close()

    manual = (artifacts / "58-manual-independent.txt").read_text(encoding="utf-8")
    for anchor in (
        "def _frame(",
        'addEventListener("failure"',
        "tests/test_dashboard_stream.py",
        "DEC-0010",
        "DEC-0017",
    ):
        require(anchor in manual, f"independent source inspection is missing {anchor!r}")
    print(
        "independent check: retained source excerpts name the producer, listener, decisions and "
        "direct regression tests"
    )

    operator = load_json(artifacts / "58-operator-pilot4/summary.json")
    require(
        "failure event" in operator.get("question", "")
        and operator.get("refresh_status") == "published-partial",
        "pilot4 summary does not retain the real operator question and partial refresh result",
    )
    repo = artifacts / "58-operator-pilot4/install/repo"
    source = (repo / "harness/dashboard/server.py").read_text(encoding="utf-8")
    client = (repo / "harness/dashboard/static/app.js").read_text(encoding="utf-8")
    stream_test = (repo / "tests/test_dashboard_stream.py").read_text(encoding="utf-8")
    busy_test = (repo / "tests/test_dashboard_busy.py").read_text(encoding="utf-8")
    require(
        "def _frame(" in source and "event: failure\\ndata:" in source,
        "installed pilot source lacks the actual failure-frame producer",
    )
    require(
        'addEventListener("failure"' in client,
        "installed pilot source lacks the literal failure listener",
    )
    require(
        "test_read_failure_is_one_frame_and_recovers" in stream_test
        and "test_dashboard_view_reports_busy_db_as_retryable_wait" in busy_test,
        "installed pilot source lacks one of the independently inspected direct regression tests",
    )
    print(
        "operator fixture: installed pilot4 source lines independently confirm producer, "
        "listener, and both direct regression tests"
    )


def verify_planning(artifacts: Path) -> None:
    result = load_json(artifacts / "60-D1-result.json")
    repo = artifacts / "explorer60"
    admission_path = (
        repo / ".codex/al-runtime/p45-60-01a23bfc/step/planning-0840a392d68c65085127424c.json"
    )
    admission = load_json(admission_path)
    binding = result.get("binding", {})
    require(
        result.get("kind") == "architect-planning-report-v1",
        "#60 result is not a real Architect planning report",
    )
    require(
        binding.get("session_id") == "p45-60-01a23bfc",
        "planning report session differs from protected admission",
    )
    template = admission.get("report_template", {})
    protected = template.get("authored_obligations", {}).get("binding", {})
    require(
        binding.get("run_id") == protected.get("run_id"),
        "planning report run differs from protected admission",
    )
    require(
        result.get("attempt_id") == template.get("attempt_id"),
        "planning report attempt differs from protected admission",
    )
    require(
        binding.get("document_hash") == protected.get("document_hash_at_authoring")
        and binding.get("requirement_lineage_hash") == protected.get("requirement_lineage_hash"),
        "planning report scope differs from protected admission",
    )
    require(
        binding.get("repository_identity", {}).get("target_oid")
        == protected.get("repository_identity", {}).get("target_oid"),
        "planning report repository snapshot differs from protected admission",
    )
    require(
        result.get("packet_sha256") == admission.get("packet", {}).get("sha256"),
        "planning report packet hash differs from the protected issued packet",
    )
    reason = result.get("specification", {}).get("reason", "")
    require(
        "event bundle is truncated" in reason
        and "test-helper/import relationships are not proof" in reason,
        "Architect report does not discuss bounded event evidence and its limits",
    )
    require(
        "tests/test_dashboard_stream.py:93" in reason
        and "tests/test_dashboard_busy.py:11" in reason,
        "Architect report does not identify the missing direct regression tests",
    )
    require(
        "Pilot the explorer" in reason and "producer→failure-event←consumer" in reason,
        "Architect report does not ground the follow-up in the retrieved event evidence",
    )
    print(
        "planning: protected #60 Architect report matches session, run, attempt and Git snapshot; "
        "event limits and missing coverage are recorded"
    )


def source_hashes(artifacts: Path) -> dict[str, str]:
    repo = artifacts / "58-operator-pilot4/install/repo"
    paths = (
        "harness/dashboard/server.py",
        "harness/dashboard/static/app.js",
        "tests/test_dashboard_stream.py",
        "tests/test_dashboard_busy.py",
    )
    hashes = {
        f"pilot/{path}": hashlib.sha256((repo / path).read_bytes()).hexdigest() for path in paths
    }
    lifecycle = artifacts / "58-engineering-lifecycle"
    retained = list(lifecycle.glob("*.json")) + [lifecycle / "state.sqlite"]
    for document in lifecycle.glob("*.json"):
        for citation in load_json(document).get("citations", []):
            retained.append(lifecycle / "install/repo" / citation["locator"])
    retained.extend((lifecycle / "superseded-source").glob("*"))
    for path in retained:
        if path.is_file():
            hashes[str(path.relative_to(lifecycle))] = hashlib.sha256(path.read_bytes()).hexdigest()
    return hashes


def verify_tampered_receipt_rejected(artifacts: Path) -> None:
    # Temporary audit links must still reach a caller-supplied relative artifact directory.
    artifacts = artifacts.resolve()
    original = artifacts / "58-engineering-lifecycle/changed-before-refresh.json"
    before = hashlib.sha256(original.read_bytes()).hexdigest()
    with tempfile.TemporaryDirectory(prefix="engineering-path-acceptance-") as temp:
        candidate = Path(temp)
        source_dir = artifacts / "58-engineering-lifecycle"
        target_dir = candidate / "58-engineering-lifecycle"
        target_dir.mkdir()
        for item in source_dir.iterdir():
            target = target_dir / item.name
            if item.name == original.name:
                document = json.loads(item.read_text(encoding="utf-8"))
                document["receipt_id"] = "tampered-receipt"
                target.write_text(json.dumps(document), encoding="utf-8")
            else:
                os.symlink(item, target, target_is_directory=item.is_dir())
        for name in (
            "58-operator-pilot4",
            "58-manual-independent.txt",
            "explorer60",
            "60-D1-result.json",
        ):
            os.symlink(
                artifacts / name, candidate / name, target_is_directory=(artifacts / name).is_dir()
            )
        try:
            with redirect_stdout(io.StringIO()):
                verify_lifecycle(candidate)
        except AcceptanceError as exc:
            rejected = (
                "receipt/bundle identity mismatch" in str(exc)
                or "receipt" in str(exc)
                and "is absent" in str(exc)
            )
            require(rejected, f"tampered receipt failed for the wrong reason: {exc}")
        else:
            raise AcceptanceError("tampered receipt was accepted")
    after = hashlib.sha256(original.read_bytes()).hexdigest()
    require(before == after, "negative tamper check modified the original retained evidence")
    print(
        "negative check: tampered receipt rejected from a temporary copy; original evidence "
        "hash unchanged"
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--artifacts",
        type=Path,
        required=True,
        help="directory containing retained public artifacts",
    )
    args = parser.parse_args()
    try:
        initial_source_hashes = source_hashes(args.artifacts)
        verify_lifecycle(args.artifacts)
        verify_planning(args.artifacts)
        verify_tampered_receipt_rejected(args.artifacts)
        require(
            initial_source_hashes == source_hashes(args.artifacts),
            "proof runner modified a public source file",
        )
        print("source mutation check: public source file hashes unchanged")
    except (AcceptanceError, OSError) as exc:
        print(f"FAIL: {exc}", file=sys.stderr)
        return 1
    print("PASS: public engineering-path acceptance artifacts are internally consistent")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
