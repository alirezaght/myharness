"""Recompute #240 endpoints, terminal receipts and token totals from owner-retained evidence."""

import argparse
import collections
import gzip
import hashlib
import json
import tarfile
from pathlib import Path


def digest(data):
    return hashlib.sha256(data).hexdigest()


def member(archive, name):
    return archive.extractfile(name).read()


def read(archive, name):
    return json.loads(member(archive, name))


def audit(directory, report_path):
    if not __debug__:
        raise RuntimeError("The audit requires Python assertions; run without optimization.")
    report = json.loads(report_path.read_bytes())
    ref = report["primary_evidence"]
    primary = (report_path.parent / ref["file"]).read_bytes()
    assert digest(primary) == ref["sha256"]
    proof = json.loads(gzip.decompress(primary))
    for name, expected in proof["archives"].items():
        assert digest((directory / name).read_bytes()) == expected, name

    native = collections.defaultdict(dict)
    with gzip.open(directory / "native-request-records.jsonl.gz", "rt") as stream:
        for line in stream:
            entry = json.loads(line)
            event = entry["record"]
            assert event["type"] == "token_usage_record"
            payload = event["payload"]
            key = (digest(payload["thread_id"].encode()), digest(payload["response_id"].encode()))
            records = native[entry["arm"], entry["phase"]]
            assert key not in records
            records[key] = (event["timestamp"], payload["usage"])
    with tarfile.open(directory / "completed-pair.tar.gz") as archive:
        for phase in proof["phases"]:
            arm, stage = phase["arm"], phase["phase"]
            prefix = f"benchmark5/operator/{arm}/{stage}/"
            row = next(p for p in report["phases"] if (p["arm"], p["phase"]) == (arm, stage))
            records = native.pop((arm, stage))
            assert len(records) == row["requests"] == len(phase["native_requests"])
            for request in phase["native_requests"]:
                assert records[(request["thread_hash"], request["response_hash"])] == (
                    request["timestamp"],
                    request["usage"],
                )
            for dimension, total in row["tokens"].items():
                assert sum(usage[dimension] for _, usage in records.values()) == total
            if arm == "direct":
                begin = read(archive, prefix + "binding.json")["started"]
                elapsed = read(archive, prefix + "finish.json")["seconds"]
                end = begin + elapsed
            else:
                finish = read(archive, prefix + "driver-finish.json")
                begin = finish["started"]
                followup = prefix + "resume-review-finish.json"
                end = (
                    read(archive, followup)["finished"]
                    if followup in archive.getnames()
                    else finish["finished"]
                )
                protected = phase["protected_ledger"]
                data = member(archive, protected["path"])
                assert digest(data) == protected["sha256"]
                ledger = json.loads(data)
                assert [ledger[k] for k in ("status", "phase", "review_status")] == [
                    "APPROVED",
                    "DONE",
                    "APPROVED",
                ]
                stages = collections.defaultdict(set)
                for dispatch, binding in zip(
                    ledger["step"]["dispatches"], protected["dispatches"], strict=True
                ):
                    assert (dispatch["id"], dispatch["stage"], dispatch["status"]) == (
                        binding["id"],
                        binding["stage"],
                        binding["status"],
                    )
                    if dispatch["status"] != "consumed" or dispatch["stage"] not in {
                        "writer",
                        "review-fresh",
                        "review-compare",
                    }:
                        continue
                    ident = dispatch["agent_id"]
                    stages[dispatch["stage"]].add(ident)
                    assert digest(ident.encode()) == binding["agent_hash"]
                    host = binding["host_receipt"]
                    receipt_bytes = member(archive, host["path"])
                    assert digest(receipt_bytes) == host["sha256"]
                    receipt = json.loads(receipt_bytes)
                    assert receipt["agent_id"] == ident and receipt["parent_id"] != ident
                    authored = member(archive, binding["result"]["path"])
                    assert digest(authored) == binding["result"]["sha256"]
                    if dispatch["stage"] == "writer":
                        assert receipt["delivery"]["mode"] == "native-final"
                        assert receipt["delivery"]["attempt"] == dispatch["attempt"]
                        assert receipt["result_sha256"] == digest(authored)
                writer, fresh, compare = (
                    stages[k] for k in ("writer", "review-fresh", "review-compare")
                )
                assert (
                    writer
                    and fresh
                    and compare
                    and writer.isdisjoint(fresh | compare)
                    and fresh.isdisjoint(compare)
                )
            assert phase["epoch_seconds"] == {"begin": begin, "end": end}
            assert abs((end - begin) - row["elapsed"]) < 0.00001
            grade = read(archive, prefix + "independent-grade.json")
            assert grade == phase["actual_grader"] and grade["original_inventory_unchanged"]
            for group in ("delivered", "external"):
                assert (
                    grade[group]["exit"] == 0
                    and f"{row['grade'][group]['passed']} passed" in grade[group]["log"]
                )
    assert not native
    with tarfile.open(directory / "initial-attempts-1-to-4.tar.gz") as archive:
        for name in (
            "fast-stable.log",
            "qualification.log",
            "qualification.xml",
            "qualification-env-start.json",
            "qualification-env-after.json",
        ):
            assert digest(member(archive, name)) == proof["verification"][name]["sha256"]
        assert proof["verification"]["fast_result"].encode() in member(archive, "fast-stable.log")
        assert proof["verification"]["qualification_result"].encode() in member(
            archive, "qualification.log"
        )
        assert member(archive, "qualification-env-start.json") == member(
            archive, "qualification-env-after.json"
        )
    print(
        "Verified four endpoints, two terminal approvals, writer receipts and 231 requests."
        " Grader output and local verification logs match."
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "directory",
        type=Path,
        help="directory with the three private files named by the primary evidence",
    )
    args = parser.parse_args()
    audit(args.directory, Path(__file__).with_name("public-access-v98-2026-12-03.json"))
