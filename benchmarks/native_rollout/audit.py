"""Regrade the original Git trees and reconcile operator receipts with provider usage."""

import argparse
import hashlib
import json
import sys
import tempfile
from datetime import datetime
from pathlib import Path

from paired import SCRIPTS, contract, evaluate, frozen_tests, git

sys.path.insert(0, str(SCRIPTS))
from native_shadow import read_tree  # noqa: E402


def session_settings(transcript, sessions):
    with transcript.open() as stream:
        thread = json.loads(stream.readline()).get("thread_id")
    if not thread or not sessions:
        return None, None
    for log in sessions.glob("*/*/*/*-" + thread + ".jsonl"):
        observed, start, latency = None, None, None
        with log.open() as stream:
            for line in stream:
                item = json.loads(line)
                ctx = item["payload"]
                stamp = datetime.fromisoformat(item["timestamp"].replace("Z", "+00:00"))
                if item["type"] == "session_meta":
                    start = stamp
                elif item["type"] == "turn_context":
                    observed = {"model": ctx.get("model"), "effort": ctx.get("effort")}
                elif (
                    ctx.get("type") == "item_completed"
                    and ctx["item"].get("type") == "FileChange"
                    and ctx["item"].get("status") == "completed"
                    and latency is None
                    and start
                ):
                    latency = round((stamp - start).total_seconds(), 3)
        return observed, latency
    return None, None


def validation_probes():
    rejected = [
        {"path": "/items/2", "method": "PATCH", "body": {"delta": delta}, "status": 400}
        for delta in ("1", 1.5, None, False)
    ]
    rejected.append(
        {"path": "/items/missing", "method": "PATCH", "body": {"delta": 1}, "status": 404}
    )
    rejected.extend(
        {"path": f"/items/{i}", "status": 200, "fields": {"quantity": 2}} for i in [1, 2]
    )
    return {
        "sources": ["stock.py", "service.py"],
        "command": ["python", "-B", "service.py"],
        "port": 8080,
        "scenarios": {"invalid and unknown leave both records intact": rejected},
    }


def audit_row(row, root, image, sessions):
    repo = root / f"{row['trial']}-{row['arm']}" / "repo"
    out = repo.parent / row["phase"]
    spec = root / (row["phase"] + ".json")
    if json.loads(spec.read_bytes()) != contract(row["phase"]):
        raise ValueError("unexpected external contract")
    names = json.loads(spec.read_bytes())["sources"]
    files, _ = read_tree(repo, row["tree"], names)
    with tempfile.TemporaryDirectory() as temp:
        for name, blob in files.items():
            (Path(temp) / name).write_bytes(blob)
        check = evaluate(Path(temp), spec, image)
        with tempfile.TemporaryDirectory() as external:
            probe = Path(external) / "extra.json"
            probe.write_text(json.dumps(validation_probes()))
            row["extra_validation"] = evaluate(Path(temp), probe, image)["verdict"]
    original = out / "hidden.json"
    if original.exists() and json.loads(original.read_bytes()) != check:
        raise ValueError("regraded Git tree differs from original HTTP evidence")
    n, passed, killed = frozen_tests(repo, row["tree"], row["base"], image)
    observed, row["first_observed_patch_s"] = session_settings(out / "writer.jsonl", sessions)
    row["cohort"] = {
        "host": "codex",
        "image": image,
        "workload": "inventory-http",
        "settings": observed,
        "contracts": [
            hashlib.sha256((root / (p + ".json")).read_bytes()).hexdigest()
            for p in ("build", "maintenance")
        ],
    }
    # For older rows, the phase directory was created immediately before workspace setup.
    # This upper estimate includes fixture preparation and the initial independent scoring.
    created = getattr(out.stat(), "st_birthtime", None)
    if "accepted_seconds" not in row:
        row["accepted_seconds"] = (
            round(original.stat().st_mtime - created, 3) if created and original.exists() else None
        )
    review = out / "checkpoint.json"
    specialist = json.loads(review.read_bytes()).get("review") if review.exists() else None
    row.setdefault("usage_complete", True)
    if specialist and "specialist_usage" not in row:
        usage = specialist.get("usage")
        if usage:
            row["input"] += usage["input_tokens"]
            row["output"] += usage["output_tokens"]
            row["cached"] += usage.get("input_tokens_details", {}).get("cached_tokens", 0)
        else:
            row["usage_complete"] = False
        row["specialist_usage"] = usage
    row["initial_scoring_passed"] = row["passed"]
    row.update(
        tests=n,
        mutation_caught=killed,
        http=check["verdict"],
        authored_tests_pass=passed,
        passed=row["usage_complete"]
        and row["checkpoint"] in {None, "REVIEWED", "PASS"}
        and row.get("review") is not False
        and passed
        and killed
        and check["verdict"] == row["extra_validation"] == "PASS",
    )
    if observed != {"model": row["model"], "effort": "medium"}:
        row["cohort"] = None
    if row["base_tree"] != git(repo, "rev-parse", row["base"] + "^{tree}"):
        raise ValueError("starting tree mismatch")
    return row


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("root", type=Path)
    cli.add_argument("--image", required=True)
    cli.add_argument("--sessions", type=Path)
    cli.add_argument("--output", required=True, type=Path)
    args = cli.parse_args()
    with args.output.open("x") as stream:
        for line in (args.root / "summary.jsonl").read_text().splitlines():
            row = audit_row(json.loads(line), args.root, args.image, args.sessions)
            print(json.dumps(row), file=stream, flush=True)
