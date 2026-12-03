"""Verify retained #240 public snapshots, native accounting, and terminal review outcomes."""

import hashlib
import json
import tarfile
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
REPORT = HERE / "public-access-v98-2026-12-03.json"


def digest(data):
    return hashlib.sha256(data).hexdigest()


@pytest.fixture(scope="module")
def result():
    return json.loads(REPORT.read_bytes())


def test_native_delivery_and_approval(result):
    for phase in (p for p in result["phases"] if p["arm"] == "governed"):
        workflow = phase["workflow"]
        assert (workflow["status"], workflow["phase"], workflow["review_status"]) == (
            "APPROVED",
            "DONE",
            "APPROVED",
        )
        consumed = [d for d in workflow["dispatches"] if d["status"] == "consumed"]
        writers = [d for d in consumed if d["stage"] == "writer"]
        assert writers
        for writer in writers:
            assert writer["delivery"]["mode"] == "native-final"
            assert writer["delivery"]["dispatch"] == writer["id"]
            assert writer["result_digest_matches"]
            assert any(
                r["verdict"] == "PASS" and not r["diagnostic_only"] for r in writer["startup"]
            )
        writer_ids = {d["agent_hash"] for d in writers}
        fresh = {d["agent_hash"] for d in consumed if d["stage"] == "review-fresh"}
        compare = {d["agent_hash"] for d in consumed if d["stage"] == "review-compare"}
        assert (
            fresh
            and compare
            and writer_ids.isdisjoint(fresh | compare)
            and fresh.isdisjoint(compare)
        )
        assert phase["planning"] and all(
            0 < view["compact_bytes"] < view["prior_required_read_bytes"]
            for view in phase["planning"]
        )


def test_comparison_and_immutable_products(result):
    archive = HERE / result["public_replay"]["archive"]
    assert digest(archive.read_bytes()) == result["public_replay"]["sha256"]
    phases = result["phases"]
    assert sorted((p["arm"], p["phase"]) for p in phases) == [
        ("direct", "initial"),
        ("direct", "maintenance"),
        ("governed", "initial"),
        ("governed", "maintenance"),
    ]
    with tarfile.open(archive, "r:gz") as payload:
        for stage, count in (("initial", 21), ("maintenance", 36)):
            pair = [p for p in phases if p["phase"] == stage]
            assert len({p["request_sha256"] for p in pair}) == 1
            if stage == "initial":
                assert len({p["baseline_tree"] for p in pair}) == 1
            assert (
                digest(payload.extractfile(f"grader/{stage}-request.txt").read())
                == pair[0]["request_sha256"]
            )
            for row in pair:
                grade = row["grade"]
                assert grade["external"] == {"exit": 0, "passed": count}
                assert grade["delivered"]["exit"] == 0 and grade["delivered"]["passed"] > 0
                assert grade["original_inventory_unchanged"]
                for name, obj in row["files"].items():
                    content = payload.extractfile(f"snapshots/{row['arm']}/{stage}/{name}").read()
                    assert len(content) == obj["bytes"] and digest(content) == obj["sha256"]
                sessions = row["sessions"]
                assert sessions and len({s["thread_hash"] for s in sessions}) == len(sessions)
                assert sum(s["requests"] for s in sessions) == row["requests"]
                for key in ("input_tokens", "cached_input_tokens", "output_tokens", "total_tokens"):
                    assert sum(s["tokens"][key] for s in sessions) == row["tokens"][key]
                assert (
                    row["tokens"]["total_tokens"]
                    == row["tokens"]["input_tokens"] + row["tokens"]["output_tokens"]
                )


def test_interrupted_trials_retained_outside_completed_totals(result):
    failures = result["earlier_attempts"]
    assert failures
    for attempt in failures:
        assert attempt["terminal"] != "APPROVED" and not attempt["complete_approval"]
        assert (
            attempt["requests"] > 0
            and attempt["elapsed"] > 0
            and attempt["tokens"]["total_tokens"] > 0
        )
    for arm, totals in result["completed_totals"].items():
        rows = [p for p in result["phases"] if p["arm"] == arm]
        assert sum(p["elapsed"] for p in rows) == pytest.approx(totals["elapsed"])
        assert sum(p["requests"] for p in rows) == totals["requests"]
        assert sum(p["tokens"]["total_tokens"] for p in rows) == totals["tokens"]["total_tokens"]


def test_public_seed_and_protocol_reproduce_measured_inputs(result, tmp_path):
    import subprocess

    archive = HERE / result["public_replay"]["archive"]
    with tarfile.open(archive, "r:gz") as payload:
        seed_files = [m for m in payload.getmembers() if m.isfile() and m.name.startswith("seed/")]
        for member in seed_files:
            payload.extract(member, tmp_path, filter="data")
        protocol = json.load(payload.extractfile("grader/trial-protocol.json"))
        for stage, expected in protocol["request_hashes"].items():
            data = payload.extractfile(f"grader/{stage}-request.txt").read()
            pair = [p for p in result["phases"] if p["phase"] == stage]
            assert len(pair) == 2 and all(
                p["request_sha256"] == digest(data) == expected for p in pair
            )
    seed = tmp_path / "seed"
    subprocess.run(["git", "init", "-q", "--object-format=sha1"], cwd=seed, check=True)
    subprocess.run(["git", "add", "--all"], cwd=seed, check=True)
    tree = subprocess.check_output(["git", "write-tree"], cwd=seed, text=True).strip()
    assert {p["baseline_tree"] for p in result["phases"] if p["phase"] == "initial"} == {tree}


def test_primary_evidence_matches_completed_phases(result):
    import gzip

    bound = result["primary_evidence"]
    data = (HERE / bound["file"]).read_bytes()
    assert digest(data) == bound["sha256"]
    proof = json.loads(gzip.decompress(data))
    for actual, expected in zip(proof["phases"], result["phases"], strict=True):
        assert (actual["arm"], actual["phase"]) == (expected["arm"], expected["phase"])
        requests = actual["native_requests"]
        assert (
            len({(r["thread_hash"], r["response_hash"]) for r in requests}) == expected["requests"]
        )
        for dimension, total in expected["tokens"].items():
            assert sum(r["usage"][dimension] for r in requests) == total
        times = actual["epoch_seconds"]
        assert times["end"] - times["begin"] == pytest.approx(expected["elapsed"])
        for group in ("delivered", "external"):
            tests = actual["actual_grader"][group]
            assert (
                tests["exit"] == 0
                and f"{expected['grade'][group]['passed']} passed" in tests["log"]
            )
        if actual["arm"] == "governed":
            ledger = actual["protected_ledger"]
            assert (ledger["status"], ledger["phase"], ledger["review_status"]) == (
                "APPROVED",
                "DONE",
                "APPROVED",
            )
            accepted = [
                d
                for d in ledger["dispatches"]
                if d["status"] == "consumed" and d["stage"] == "writer"
            ]
            assert accepted
            for d in accepted:
                assert d["host_receipt"]["agent_hash"] == d["agent_hash"]
                assert d["host_receipt"]["result_sha256"] == d["result"]["sha256"]
                assert d["host_receipt"]["delivery_mode"] == "native-final"
