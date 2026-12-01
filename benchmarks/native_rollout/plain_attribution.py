"""Audit the frozen plain arms and reconcile their Codex request meters."""

import argparse
import json
from pathlib import Path

from audit import audit_row


def reconcile(row, folder, sessions):
    transcripts = [folder / "writer.jsonl"]
    if (folder / "repair.jsonl").exists():
        transcripts.append(folder / "repair.jsonl")
    requests = []
    completed = []
    owner = None
    fields = ("input_tokens", "cached_input_tokens", "output_tokens")
    for filename in transcripts:
        events = [json.loads(line) for line in filename.read_text().splitlines()]
        thread = next(e["thread_id"] for e in events if e["type"] == "thread.started")
        turns = [e["usage"] for e in events if e["type"] == "turn.completed"]
        if len(turns) != 1 or (owner is not None and thread != owner):
            raise ValueError("incomplete or unrelated writer transcript")
        owner = thread
        completed.extend(turns)
        # A resumed repair shares the writer's session log.
        if filename != transcripts[0]:
            continue
        logs = list(sessions.glob("*/*/*/*-" + thread + ".jsonl"))
        if len(logs) != 1:
            raise ValueError("ambiguous or missing provider ledger")
        with logs[0].open() as stream:
            for line in stream:
                item = json.loads(line)
                if item["type"] == "token_usage_record":
                    requests.append(item["payload"]["usage"])
    totals = [sum(r[f] for r in requests) for f in fields]
    if totals != [sum(r[f] for r in completed) for f in fields] or totals != [
        row["input"],
        row["cached"],
        row["output"],
    ]:
        raise ValueError("request meters disagree with writer total")
    row["recorded_usage_complete"] = row["usage_complete"]
    row["usage_complete"] = bool(requests) and len(completed) == len(transcripts)
    row["requests"] = [{f: r[f] for f in fields} for r in requests]
    return row


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("root", type=Path)
    cli.add_argument("--sessions", required=True, type=Path)
    cli.add_argument("--image", required=True)
    cli.add_argument("--output", required=True, type=Path)
    args = cli.parse_args()
    with args.output.open("x") as stream:
        for line in (args.root / "summary.jsonl").read_text().splitlines():
            row = json.loads(line)
            if row["arm"] not in {"native-off", "direct-off"} or row["knowledge"] is not None:
                raise ValueError("unexpected arm in plain comparison")
            folder = args.root / f"{row['trial']}-{row['arm']}" / row["phase"]
            reconcile(row, folder, args.sessions)
            delivered = row["passed"]
            result = audit_row(row, args.root, args.image, args.sessions)
            result["passed"] = delivered and result["passed"]
            print(json.dumps(result), file=stream, flush=True)
