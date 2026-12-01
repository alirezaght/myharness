"""Count observed edit/test groups in the time-ordered Codex tool ledger."""

import argparse
import hashlib
import json
import re
from pathlib import Path

from paired import BUILD, MAINTENANCE

TEST = re.compile(
    r"(?:^|[;&|])\s*(?:[\w]+=[^\s]+\s+)*python(?:3)?\s+(?:-B\s+)?-m\s+unittest\s+discover\b", re.M
)
EDIT = re.compile(
    r"(?:^|[;&|])\s*git\s+apply\b(?![^\n]*--check)|\bwrite_text\(|\bwrite_bytes\(|(?:^|\n)cat\s*>",
    re.M,
)
RAN = re.compile(r"Ran [1-9]\d* tests? in ")


def executable_lines(command):
    """Omit literal patch payloads, whose added test code is not shell execution."""
    lines = []
    delimiter = None
    for line in command.splitlines():
        if delimiter is not None:
            if line == delimiter:
                delimiter = None
            continue
        lines.append(line)
        patch_input = re.search(r"\bgit\s+apply\b.*?<<\s*['\"]?(\w+)['\"]?", line)
        if patch_input:
            delimiter = patch_input[1]
    return "\n".join(lines)


def inspect(log):
    groups, prompts = [], []
    active = None
    for line in log.read_text().splitlines():
        payload = json.loads(line)["payload"]
        if payload.get("type") == "custom_tool_call":
            if active is not None:
                raise ValueError("overlapping calls require manual attribution")
            active = payload["call_id"]
            groups.append([])
            continue
        if payload.get("type") == "custom_tool_call_output":
            if active != payload["call_id"]:
                raise ValueError("tool output did not match the active call")
            active = None
            continue
        if payload.get("type") != "item_completed":
            continue
        item = payload["item"]
        if item["type"] == "UserMessage":
            prompts.extend(part["text"] for part in item["content"] if part["type"] == "text")
        if active is None:
            continue
        if item["type"] == "FileChange" and item["status"] == "completed":
            groups[-1].append("edit")
        if item["type"] != "CommandExecution":
            continue
        command, output = item["command"][-1], item["aggregated_output"]
        command = executable_lines(command)
        edit = EDIT.search(command)
        test = TEST.search(command) if RAN.search(output) else None
        actions = []
        if edit:
            label = "edit" if item["exit_code"] == 0 or test else "unsuccessful edit command"
            actions.append((edit.start(), label))
        if test:
            actions.append(
                (test.start(), "test passed" if "OK" in output.splitlines() else "test failed")
            )
        groups[-1].extend(label for _, label in sorted(actions))
    return prompts, [group for group in groups if group]


def record(row, root, sessions, protocol):
    name = f"{row['trial']}-{row['arm']}"
    folder = root / name / row["phase"]
    first = json.loads((folder / "writer.jsonl").read_text().splitlines()[0])
    logs = list(sessions.glob("*/*/*/*-" + first["thread_id"] + ".jsonl"))
    if len(logs) != 1:
        raise ValueError("ambiguous session")
    prompts, groups = inspect(logs[0])
    user = [s for s in prompts if s.startswith("Work directly as the sole writer")]
    if len(user) != 1 or hashlib.sha256(user[0].encode()).hexdigest() != row["prompt_sha256"]:
        raise ValueError("writer prompt mismatch")
    request = BUILD if row["phase"] == "build" else MAINTENANCE
    suffix = request
    if row["arm"] == "native-off":
        suffix += "\n" + protocol["native_guidance"]
    if not user[0].endswith(suffix):
        raise ValueError("writer instruction drift")
    edits = [g for g in groups if "edit" in g]
    return {
        "arm": row["arm"],
        "trial": row["trial"],
        "phase": row["phase"],
        "groups": groups,
        "edit_groups": len(edits),
        "tested_in_same_call": sum(
            any(a.startswith("test ") for a in g[g.index("edit") + 1 :]) for g in edits
        ),
    }


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("root", type=Path)
    cli.add_argument("--sessions", required=True, type=Path)
    args = cli.parse_args()
    protocol = args.root / "protocol.json"
    digest = hashlib.sha256(protocol.read_bytes()).hexdigest()
    for line in (args.root / "summary.jsonl").read_text().splitlines():
        row = json.loads(line)
        if row["protocol_sha256"] != digest:
            raise ValueError("trial does not belong to recorded protocol")
        print(json.dumps(record(row, args.root, args.sessions, json.loads(protocol.read_bytes()))))
