"""The memory a follow-up task ships (#404): what earlier Harness runs in its repository learned.

A task that names an earlier one in `after` names in `memory` a JSON file of those earlier runs, in
the order they ran:

    {"runs": [{"task": id, "commit": sha of what the run delivered, "request": text,
               "clarified": [one text per answer the developer confirmed],
               "status": "approved", "change": the writer's CHANGE block,
               "raised": [{"source": who raised it, "kind": kind or null, "text": text}],
               "open_findings": [texts of `raised` still open]}]}

`task`, `commit` and `request` are required. The file holds what a run hands to Harness's own
write-back, not database rows: `remember` gives it to `context.remember`, so the rows, their files,
blob hashes and order are the ones that version of Harness writes at the end of a run.

As a program it remembers the runs given on stdin in the repository it is given, with the
`harness` package on PYTHONPATH (the gate names the plugin under test), and prints the row count:

    python3 memory.py REPOSITORY < runs.json
"""

import json
import subprocess
import sys

TEXTS = dict(task=True, commit=True, request=True, status=False, change=False)  # name: required


def load(folder, task):
    """The runs the task ships, or None for a task that follows none. Raises ValueError when the
    file is missing or is not what `remember` needs."""
    if not (task.get("after") or task.get("memory")):
        return None
    if not (task.get("after") and task.get("memory")):
        raise ValueError("'after' and 'memory' in task.json go together")
    path = folder / task["memory"]
    try:
        data = json.loads(path.read_bytes())
    except (OSError, ValueError) as exc:
        raise ValueError(f"cannot read {path.name}: {exc}") from None
    runs = data.get("runs") if isinstance(data, dict) else None
    if not isinstance(runs, list) or not runs:
        raise ValueError(f"{path.name} needs a non-empty list 'runs'")
    for number, run in enumerate(runs, 1):
        if problem := _problem(run):
            raise ValueError(f"{path.name}, run {number}: {problem}")
    return runs


def _problem(run):
    """What is wrong with one shipped run, or None."""
    if not isinstance(run, dict):
        return "must be an object"
    if unknown := set(run) - {*TEXTS, "clarified", "raised", "open_findings"}:
        return f"unknown key {sorted(unknown)[0]!r}"
    for name, required in TEXTS.items():
        value = run.get(name)
        if (required or value is not None) and not (isinstance(value, str) and value.strip()):
            return f"{name!r} must be text"
    for name in ("clarified", "open_findings"):
        value = run.get(name, [])
        if not isinstance(value, list) or not all(isinstance(t, str) and t.strip() for t in value):
            return f"{name!r} must be a list of texts"
    raised = run.get("raised", [])
    if not isinstance(raised, list) or not all(
        isinstance(r, dict) and all(isinstance(r.get(k), str) for k in ("source", "text"))
        for r in raised
    ):
        return "'raised' must be a list of findings with 'source' and 'text'"
    return None


def remember(repo, runs):
    """Write the runs into the repository's Harness store as each run's own end would have.
    Returns the number of rows written."""
    from harness.core import capture, context
    from harness.core.store import Store

    store, rows = Store(repo), 0
    for run in runs:
        commit = run["commit"]
        ancestor = ["git", "merge-base", "--is-ancestor", commit, "HEAD"]
        if subprocess.run(ancestor, cwd=repo, capture_output=True).returncode:
            raise ValueError(f"run {run['task']}: commit {commit} is not in the seed's history")
        # The request as `harness amend` leaves it after each answer.
        spec = run["request"].rstrip() + "".join(
            f"\n\nClarified with the developer:\n{text.strip()}\n"
            for text in run.get("clarified", [])
        )
        result = dict(
            commit=commit,
            files=capture.changed_files(repo, f"{commit}^", commit),
            status=run.get("status", "approved"),
            root_cause=run.get("change"),
            open_findings=run.get("open_findings", []),
        )
        raised = [(r["source"], r["text"], r.get("kind")) for r in run.get("raised", [])]
        rows += context.remember(store, repo, run["task"], spec, result, raised)
    return rows


if __name__ == "__main__":
    try:
        print(remember(sys.argv[1], json.load(sys.stdin)["runs"]))
    except ValueError as exc:
        raise SystemExit(str(exc)) from None
