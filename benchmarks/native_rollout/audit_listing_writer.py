"""Reconcile a listing-repair writer's CLI totals and summarize its local tool trace."""

import argparse
import hashlib
import json
import re
from collections import Counter
from datetime import UTC, datetime, timedelta
from pathlib import Path

FIELDS = ("input_tokens", "cached_input_tokens", "output_tokens")


def read(path):
    return json.loads(path.read_bytes())


def hashed(value):
    return hashlib.sha256(value.encode()).hexdigest()


def session_file(root, thread, start, end):
    # Session folders use local calendar dates; a resumed call can also cross midnight.
    first = datetime.fromtimestamp(start, UTC).date() - timedelta(days=1)
    last = datetime.fromtimestamp(end, UTC).date() + timedelta(days=1)
    files = []
    while first <= last:
        files.extend((root / first.strftime("%Y/%m/%d")).glob(f"*-{thread}.jsonl"))
        first += timedelta(days=1)
    if len(files) != 1:
        raise ValueError(f"expected one session ledger, found {len(files)}")
    return files[0]


def command_actions(command, status):
    labels = []
    if re.search(r"/skills/al(?:/|\b)|/al/reference/", command):
        labels.append("AL workflow lookup")
    if "/superpowers/" in command:
        labels.append("other skill lookup")
    if re.search(r"\bgh\s+issue\b", command):
        labels.append("external issue lookup")
    if "operator_checks/" in command:
        labels.append("owner check inspection")
    if re.search(r" -m pytest\b", command):
        labels.append("pytest pass" if status == 0 else "pytest nonzero")
    if "inspect.getsource" in command or "werkzeug.routing" in command:
        labels.append("framework inspection")
    if "git diff" in command or "git status" in command:
        labels.append("git inspection")
    return labels or ["other local command"]


def trace(events, thread, meta, seen_responses):
    groups, usage = [], []
    turns = set()
    active = None
    for event in events:
        instant = datetime.fromisoformat(event["timestamp"].replace("Z", "+00:00")).timestamp()
        if not meta["start"] <= instant <= meta["end"]:
            continue
        data = event["payload"]
        kind = data.get("type")
        if event["type"] == "token_usage_record" and data["thread_id"] == thread:
            response = hashed(data["response_id"])
            if response in seen_responses:
                raise ValueError("provider response counted twice")
            seen_responses.add(response)
            turns.add(data["turn_id"])
            usage.append({"response": response, **{k: data["usage"][k] for k in FIELDS}})
        elif event["type"] == "response_item" and kind in ("custom_tool_call", "function_call"):
            if active is not None:
                raise ValueError("overlapping tool groups require explicit attribution")
            active = data["call_id"]
            call = data.get("input") or data.get("arguments") or ""
            groups.append(["tool discovery"] if "ALL_TOOLS" in call else [])
        elif event["type"] == "response_item" and kind in (
            "custom_tool_call_output",
            "function_call_output",
        ):
            if active != data["call_id"]:
                raise ValueError("unmatched tool result")
            active = None
        elif active is not None and kind == "item_completed":
            item = data["item"]
            if item["type"] == "CommandExecution":
                groups[-1].extend(command_actions(item["command"][-1], item.get("exit_code")))
            elif item["type"] == "FileChange":
                groups[-1].append("edit")
    if active is not None or len(turns) != 1 or not usage:
        raise ValueError("incomplete tool trace or provider turn")
    observed = {k: sum(u[k] for u in usage) for k in FIELDS}
    if any(observed[k] != meta["turn_usage"][k] for k in FIELDS):
        raise ValueError("per-response token usage disagrees with writer receipt")
    return {"tool_groups": groups, "responses": usage, **observed}


def audit(lane, sessions):
    stage = lane / "listing-repair"
    approval = read(stage / "approval.json")
    if approval["approval"]["status"] != "APPROVED" or approval["approval"].get(
        "passed_reviews", 0
    ):
        raise ValueError("expected approved product with zero reviews")
    attempts, identifiers, responses = [], set(), set()
    ledger = None
    for n in range(1, approval["attempts"] + 1):
        path = stage / str(n)
        if list(path.glob("review-*.json")):
            raise ValueError("unexpected reviewer call")
        meta = read(path / "writer.json")
        (thread,) = meta["threads"]
        identifiers.add(thread)
        if len(identifiers) != 1 or meta["exit"] != 0:
            raise ValueError("expected one successful writer thread per lane")
        if ledger is None:
            file = session_file(sessions, thread, meta["start"], approval["end"])
            with file.open() as stream:
                ledger = [json.loads(line) for line in stream]
        record = trace(ledger, thread, meta, responses)
        record.update(
            seconds=round(meta["end"] - meta["start"], 3),
            prompt_sha256=meta["prompt_sha256"],
            refused=(path / "refused.json").is_file(),
        )
        attempts.append(record)
    counts = Counter(
        action for a in attempts for group in a["tool_groups"] for action in set(group)
    )
    totals = {k: sum(a[k] for a in attempts) for k in FIELDS}
    return {
        "lane": lane.name,
        "product": approval["candidate"],
        "session": hashed(thread),
        "seconds": round(approval["end"] - read(lane / "setup.json")["start"], 3),
        "writer_seconds": round(sum(a["seconds"] for a in attempts), 3),
        "requests": len(responses),
        "attempts": attempts,
        "actions_by_tool_group": dict(counts),
        "tokens": totals["input_tokens"] + totals["output_tokens"],
        **totals,
        "public_checks": approval["external"],
        "delivered_suite": approval["suite"],
    }


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("lanes", type=Path, nargs="+")
    cli.add_argument("--sessions", type=Path, required=True)
    args = cli.parse_args()
    print(json.dumps([audit(lane, args.sessions) for lane in args.lanes], indent=2))
