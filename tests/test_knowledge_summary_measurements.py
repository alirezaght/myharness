"""Measurement evidence must bind original reads and samples, not accept supplied totals."""

import copy
import hashlib
import json

import pytest

from scripts.knowledge_evaluation.summary_measurements import observed_planning, paired_retrieval


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


@pytest.fixture
def measured_retrieval(tmp_path):
    database = tmp_path / "captured.sqlite"
    database.write_bytes(b"captured immutable database bytes")
    raw = {
        "snapshot_id": "snapshot",
        "assertions": [{"assertion_id": "purpose"}],
        "citations": [{"assertion_id": "purpose", "content_sha256": "source"}],
    }
    summary = {
        "snapshot_id": "snapshot",
        "summary_id": "summary",
        "evidence_identity": "evidence",
        "freshness": "current",
        "claims": [{"text": "Component purpose", "citations": ["purpose"]}],
    }
    samples = []
    for pair in range(1, 7):
        for position, arm in enumerate(("raw", "summary") if pair % 2 else ("summary", "raw"), 1):
            value = raw if arm == "raw" else summary
            payload = json.dumps(value).encode()
            name = f"{pair}-{arm}.json"
            (tmp_path / name).write_bytes(payload)
            samples.append(
                {
                    "pair": pair,
                    "position": position,
                    "arm": arm,
                    "payload": name,
                    "bytes": len(payload),
                    "sha256": digest(payload),
                    "nanoseconds": 20_000_000 if arm == "raw" else 10_000_000,
                }
            )
    record = {
        "schema_version": 1,
        "public_revision": "revision",
        "source_db": database.name,
        "source_db_sha256": digest(database.read_bytes()),
        "snapshot_id": "snapshot",
        "summary_id": "summary",
        "samples": samples,
        "median_ms": {"raw": 20, "summary": 10},
        "methods": {
            "raw": "query(include_summaries=False) and canonical JSON, with receipt issuance",
            "summary": "read authorized saved summary by known ID, presentation, "
            "canonical JSON; includes dependency revalidation",
        },
        "limits": "Synthetic timing samples test validation, not application performance.",
    }
    return tmp_path, record, raw, summary


def test_retrieval_oracle_recomputes_medians_and_checks_measured_payloads(measured_retrieval):
    root, record, raw, summary = measured_retrieval
    result = paired_retrieval(record, root, raw, summary, "revision")
    assert result["pairs"] == 6 and result["median_ms"] == {"raw": 20, "summary": 10}
    assert result["methods"] == record["methods"] and result["limits"] == record["limits"]


@pytest.mark.parametrize(
    "fault", ["median", "payload", "identity", "order", "duration", "database"]
)
def test_retrieval_oracle_rejects_unbound_or_invented_measurements(measured_retrieval, fault):
    root, record, raw, summary = measured_retrieval
    record = copy.deepcopy(record)
    if fault == "median":
        record["median_ms"]["raw"] = 1
    elif fault == "payload":
        (root / record["samples"][0]["payload"]).write_text('{"fabricated":true}')
    elif fault == "identity":
        record["summary_id"] = "foreign-summary"
    elif fault == "order":
        record["samples"][0]["arm"] = "summary"
    elif fault == "duration":
        record["samples"][0]["nanoseconds"] = 0
    else:
        (root / record["source_db"]).write_bytes(b"changed database")
    with pytest.raises(ValueError):
        paired_retrieval(record, root, raw, summary, "revision")


@pytest.fixture
def host_reads(tmp_path):
    decision = "docs/decisions/DEC-0010-dashboard-component-communication.md"
    other = "docs/decisions/DEC-0003-sqlite-access.md"
    spec = "docs/SPEC.md"
    values = {
        decision: b"Decision\n",
        other: b"Local state\n",
        spec: b"SQLite\n" + b"ordinary\n" * 924,
    }
    for name, value in values.items():
        p = tmp_path / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(value)
    cat_call = "call_f904ebbcce2d425ebfc4724194023410"
    sed_call = "call_ebe04583a13047c1bb6e28b73553b5c3"
    entries = {
        "summary": [
            (
                "cat " + decision,
                [decision],
                values[decision],
                "call_2d63b91441e44ade999091350b555a80",
            ),
            (
                "nl -ba " + decision,
                [decision],
                b"     1\tDecision\n",
                "call_3da289b476774922b354cb248375546c",
            ),
        ],
        "raw": [
            (
                "cat " + decision + " " + other,
                [decision, other],
                b"Decision\nLocal state\n",
                cat_call,
            ),
            ("rg -n", [spec], b"1:SQLite\n", cat_call),
            ("sed -n '650,665p' docs/SPEC.md", [spec], b"ordinary\n" * 16, sed_call),
            ("sed -n '833,850p' docs/SPEC.md", [spec], b"ordinary\n" * 18, sed_call),
            ("sed -n '910,925p' docs/SPEC.md", [spec], b"ordinary\n" * 16, sed_call),
        ],
    }
    reports = {arm: {"attempt_id": f"attempt-{arm}"} for arm in entries}
    record = {"schema_version": 1, "arms": {}}
    for arm, rows in entries.items():
        record["arms"][arm] = {
            "attempt_id": reports[arm]["attempt_id"],
            "public_revision": "revision",
            "begin": "2026-12-03T10:00:00+00:00",
            "end": "2026-12-03T10:00:01+00:00",
            "host_duration_ms": 1000,
            "additional_read_commands": len(rows),
            "additional_file_accesses": sum(len(row[1]) for row in rows),
            "distinct_additional_files": sorted({name for row in rows for name in row[1]}),
            "public_source_emitted_bytes": sum(len(row[2]) for row in rows),
            "observations": [
                {
                    "command": command,
                    "files": files,
                    "call_id": call,
                    "tool_result_index": 0,
                    "confirmed_output_sha256": digest(output),
                    "confirmed_output_bytes": len(output),
                }
                for command, files, output, call in rows
            ],
        }
    return tmp_path, record, reports


def test_observed_reads_are_reconstructed_from_public_source_bytes(host_reads):
    root, record, reports = host_reads
    result = observed_planning(record, root, reports, "revision")
    assert result["raw"]["additional_read_commands"] == 5
    assert result["raw"]["additional_file_accesses"] == 6
    assert len(result["raw"]["distinct_additional_files"]) == 3
    assert result["summary"]["additional_read_commands"] == 2
    assert result["summary"]["additional_file_accesses"] == 2
    assert len(result["summary"]["distinct_additional_files"]) == 1


@pytest.mark.parametrize("fault", ["totals", "source", "receipt", "attempt", "duration"])
def test_observed_reads_reject_forged_counts_sources_and_trial_identity(host_reads, fault):
    root, record, reports = host_reads
    record = copy.deepcopy(record)
    value = record["arms"]["raw"]
    if fault == "totals":
        value["additional_read_commands"] = 0
    elif fault == "source":
        (root / "docs/SPEC.md").write_text("replaced source\n")
    elif fault == "receipt":
        value["observations"][0]["call_id"] = "different-call"
    elif fault == "attempt":
        value["attempt_id"] = "foreign-attempt"
    else:
        value["host_duration_ms"] = -1
    with pytest.raises(ValueError):
        observed_planning(record, root, reports, "revision")
