"""Verify exported host reads and measured retrieval payloads for the public AL trial."""

import hashlib
import json
import statistics
from datetime import datetime
from pathlib import Path

DECISION_PATH = "docs/decisions/DEC-0010-dashboard-component-communication.md"
OTHER_PATH = "docs/decisions/DEC-0003-sqlite-access.md"
SPEC_PATH = "docs/SPEC.md"


def require(condition, message):
    if not condition:
        raise ValueError(message)


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def confined(root, name):
    relative = Path(name)
    require(
        not relative.is_absolute() and ".." not in relative.parts,
        "measurement path escapes artifacts",
    )
    path = (root / relative).resolve(strict=True)
    require(path.is_relative_to(root.resolve()), "measurement path resolves outside artifacts")
    return path


def observed_planning(record, source, reports, revision):
    """Reconstruct only the original named public data reads, not protocol/instruction traffic."""
    import subprocess

    require(
        record["schema_version"] == 1 and set(record["arms"]) == {"raw", "summary"},
        "invalid host read arms",
    )
    decision = (source / DECISION_PATH).read_bytes()
    other = (source / OTHER_PATH).read_bytes()
    spec = (source / SPEC_PATH).read_bytes().splitlines(keepends=True)
    numbered = b"".join(
        f"{i:6d}\t".encode() + line for i, line in enumerate(decision.splitlines(keepends=True), 1)
    )
    search = subprocess.run(
        ["rg", "-n", r"8.11|15\.|SQLite|refresh|framework|WebSocket|SSE|local server", SPEC_PATH],
        cwd=source,
        capture_output=True,
        check=False,
    )
    require(search.returncode in (0, 1), "public source search failed")
    matches = search.stdout
    expectations = {
        "summary": [
            (
                "cat " + DECISION_PATH,
                [DECISION_PATH],
                decision,
                "call_2d63b91441e44ade999091350b555a80",
            ),
            (
                "nl -ba " + DECISION_PATH,
                [DECISION_PATH],
                numbered,
                "call_3da289b476774922b354cb248375546c",
            ),
        ],
        "raw": [
            (
                "cat " + DECISION_PATH + " " + OTHER_PATH,
                [DECISION_PATH, OTHER_PATH],
                decision + other,
                "call_f904ebbcce2d425ebfc4724194023410",
            ),
            ("rg -n", [SPEC_PATH], matches, "call_f904ebbcce2d425ebfc4724194023410"),
            *[
                (
                    f"sed -n '{a},{b}p' docs/SPEC.md",
                    [SPEC_PATH],
                    b"".join(spec[a - 1 : b]),
                    "call_ebe04583a13047c1bb6e28b73553b5c3",
                )
                for a, b in ((650, 665), (833, 850), (910, 925))
            ],
        ],
    }
    verified = {}
    for arm, expected in expectations.items():
        value = record["arms"][arm]
        require(
            value["attempt_id"] == reports[arm]["attempt_id"]
            and value["public_revision"] == revision,
            "observed host trial identity changed",
        )
        require(len(value["observations"]) == len(expected), "observed read command set changed")
        for row, (command, files, raw, call_id) in zip(
            value["observations"], expected, strict=True
        ):
            require(
                row["command"] == command
                and row["files"] == files
                and row["call_id"] == call_id
                and row["tool_result_index"] == 0,
                "observed tool receipt identity changed",
            )
            require(
                row["confirmed_output_sha256"] == sha(raw)
                and row["confirmed_output_bytes"] == len(raw),
                "observed public source output differs from source bytes",
            )
        totals = {
            "additional_read_commands": len(expected),
            "additional_file_accesses": sum(len(x[1]) for x in expected),
            "distinct_additional_files": sorted({p for x in expected for p in x[1]}),
            "public_source_emitted_bytes": sum(len(x[2]) for x in expected),
        }
        require(
            all(value[k] == v for k, v in totals.items()),
            "observed read aggregates disagree with tool receipts",
        )
        elapsed = (
            datetime.fromisoformat(value["end"]) - datetime.fromisoformat(value["begin"])
        ).total_seconds() * 1000
        duration = value["host_duration_ms"]
        require(
            type(duration) is int
            and duration > 0
            and elapsed > 0
            and abs(duration - elapsed) < 1000,
            "invalid observed planning duration",
        )
        verified[arm] = {**totals, "host_duration_ms": duration, "attempt_id": value["attempt_id"]}
    return verified


def paired_retrieval(record, root, raw_expected, summary_expected, revision):
    require(
        record["schema_version"] == 1 and record["public_revision"] == revision,
        "retrieval corpus revision changed",
    )
    require(
        record["summary_id"] == summary_expected["summary_id"]
        and record["snapshot_id"] == raw_expected["snapshot_id"],
        "retrieval source identity changed",
    )
    require(
        sha(confined(root, record["source_db"]).read_bytes()) == record["source_db_sha256"],
        "retrieval database bytes changed",
    )
    require(
        record["methods"]
        == {
            "raw": "query(include_summaries=False) and canonical JSON, with receipt issuance",
            "summary": "read authorized saved summary by known ID, presentation, canonica"
            "l JSON; includes dependency revalidation",
        },
        "retrieval method changed",
    )
    samples = record["samples"]
    require(len(samples) == 12, "retrieval comparison requires six alternating pairs")
    expected_ids = {a["assertion_id"] for a in raw_expected["assertions"]}
    for index, row in enumerate(samples):
        pair, position = index // 2 + 1, index % 2 + 1
        arm = ("raw", "summary")[index % 2] if pair % 2 else ("summary", "raw")[index % 2]
        require(
            (row["pair"], row["position"], row["arm"]) == (pair, position, arm),
            "retrieval pair order changed",
        )
        require(
            type(row["nanoseconds"]) is int and row["nanoseconds"] > 0,
            "invalid measured retrieval duration",
        )
        payload = confined(root, row["payload"]).read_bytes()
        require(
            sha(payload) == row["sha256"] and len(payload) == row["bytes"],
            "measured retrieval payload hash/size changed",
        )
        value = json.loads(payload)
        require(value["snapshot_id"] == record["snapshot_id"], "measured snapshot changed")
        if arm == "raw":
            require(
                {a["assertion_id"] for a in value["assertions"]} == expected_ids
                and value["citations"] == raw_expected["citations"],
                "measured raw evidence changed",
            )
        else:
            require(
                value["summary_id"] == record["summary_id"]
                and value["evidence_identity"] == summary_expected["evidence_identity"]
                and value["claims"] == summary_expected["claims"]
                and value["freshness"] == "current",
                "measured saved explanation changed",
            )
    medians = {
        arm: statistics.median(row["nanoseconds"] for row in samples if row["arm"] == arm)
        / 1_000_000
        for arm in ("raw", "summary")
    }
    require(medians == record["median_ms"], "retrieval medians disagree with measured samples")
    return {
        "pairs": 6,
        "median_ms": medians,
        "methods": record["methods"],
        "limits": record["limits"],
    }
