#!/usr/bin/env python3
"""AL speed and token benchmark (#184).

    python benchmarks/al_speed/bench.py run e2e   --label baseline [--keep]
    python benchmarks/al_speed/bench.py run probe --label baseline [--keep]
    python benchmarks/al_speed/bench.py compare results/e2e-baseline.json results/e2e-part-b.json

`run` builds a throwaway repository, runs `/al` headless through the installed Claude Code exactly
as a user would, then measures the run from the outside: wall time, AL's own phase records, tokens
per model call from the session transcripts (supervisor and each subagent), AL refusals, review
rounds and corrections. `e2e` then runs the hidden acceptance tests against the delivered code;
`probe` reviews a fixed branch with a planted defect and checks that review raised it.
Each run uses real models (roughly 0.5M or more tokens); see README.md.
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
RESULTS = HERE / "results"
PROJECTS = Path.home() / ".claude/projects"
ALLOWED_TOOLS = "Bash,Read,Write,Edit,Glob,Grep,Agent,Task,Skill,TodoWrite,NotebookEdit"
# Published first-party per-million-token prices (USD, as of 2026-11) used to weight the token kinds
# against each other: input, cache read, output. Cache writes cost 1.25x input for the 5-minute
# lifetime and 2x input for the 1-hour lifetime. `claude -p` also reports its own total_cost_usd,
# which is recorded alongside. Longest matching model-id prefix wins.
PRICES = {
    "claude-fable-5-2": (8.0, 0.20, 40.0), "claude-mythos-5-2": (8.0, 0.20, 40.0),
    "claude-fable-5": (10.0, 1.0, 50.0), "claude-mythos-5": (10.0, 1.0, 50.0),
    "claude-opus-5-5": (4.0, 0.20, 20.0), "claude-opus": (5.0, 0.5, 25.0),
    "claude-sonnet-5-5": (2.0, 0.10, 10.0), "claude-sonnet": (2.0, 0.2, 10.0),
    "claude-haiku-5-5": (0.10, 0.01, 0.50), "claude-haiku": (1.0, 0.1, 5.0),
}
KINDS = ("input", "cache_create", "cache_read", "output")
REFUSAL = re.compile(r"^\s*al_state: (.+)$", re.M)


# ----- measurement (pure functions over files; unit-tested) -----

def tally(path):
    """Token usage of one transcript, counted once per model call (message id; last record wins)."""
    calls = {}
    for line in Path(path).read_text(errors="replace").splitlines():
        try:
            record = json.loads(line)
        except ValueError:
            continue
        message = record.get("message") if isinstance(record, dict) else None
        if not isinstance(message, dict) or not message.get("id") or not isinstance(message.get("usage"), dict):
            continue
        calls[message["id"]] = (message.get("model") or "unknown", message["usage"])
    totals = dict.fromkeys(KINDS, 0)
    models = {}
    for model, usage in calls.values():
        row = {"input": usage.get("input_tokens", 0), "cache_create": usage.get("cache_creation_input_tokens", 0),
               "cache_read": usage.get("cache_read_input_tokens", 0), "output": usage.get("output_tokens", 0)}
        for kind in KINDS:
            totals[kind] += row[kind] or 0
        models[model] = models.get(model, 0) + 1
    return {"calls": len(calls), "models": models, **totals, "weighted_usd": weighted(calls.values())}


def price_of(model):
    matches = [prefix for prefix in PRICES if model.startswith(prefix)]
    return PRICES[max(matches, key=len)] if matches else PRICES["claude-opus-5-5"]


def weighted(calls):
    """Cost-weighted total in USD: each token kind at its published price, cache writes by lifetime."""
    total = 0.0
    for model, usage in calls:
        price_in, price_read, price_out = price_of(model)
        written = usage.get("cache_creation_input_tokens", 0) or 0
        split = usage.get("cache_creation") or {}
        hour = split.get("ephemeral_1h_input_tokens", 0) or 0
        minutes = split.get("ephemeral_5m_input_tokens", written - hour) or 0
        total += ((usage.get("input_tokens", 0) or 0) * price_in + minutes * price_in * 1.25 + hour * price_in * 2.0
                  + (usage.get("cache_read_input_tokens", 0) or 0) * price_read
                  + (usage.get("output_tokens", 0) or 0) * price_out) / 1e6
    return round(total, 4)


def tool_results(path):
    """Text of every tool result in a transcript, in order."""
    for line in Path(path).read_text(errors="replace").splitlines():
        try:
            record = json.loads(line)
        except ValueError:
            continue
        content = (record.get("message") or {}).get("content") if isinstance(record, dict) else None
        if not isinstance(content, list):
            continue
        for block in content:
            if isinstance(block, dict) and block.get("type") == "tool_result":
                inner = block.get("content")
                if isinstance(inner, list):
                    inner = "\n".join(part.get("text", "") for part in inner if isinstance(part, dict))
                yield inner if isinstance(inner, str) else ""


def refusals(path):
    """AL refusals the supervisor received (`al_state: <reason>` lines), most frequent first."""
    counts = {}
    for text in tool_results(path):
        for reason in REFUSAL.findall(text):
            key = reason.strip()[:160]
            counts[key] = counts.get(key, 0) + 1
    return sorted(([reason, count] for reason, count in counts.items()), key=lambda row: -row[1])


def transcripts(session_id, projects=PROJECTS):
    """The supervisor transcript of a session and its subagent transcripts."""
    main = sorted(glob.glob(str(Path(projects) / "*" / (session_id + ".jsonl"))))
    if len(main) != 1:
        raise FileNotFoundError("expected one transcript for session " + session_id + ", found " + str(len(main)))
    agents = sorted(glob.glob(str(Path(main[0]).with_suffix("") / "subagents" / "*.jsonl")))
    return Path(main[0]), [Path(path) for path in agents]


def token_report(session_id, projects=PROJECTS):
    main, agents = transcripts(session_id, projects)
    supervisor = tally(main)
    rows = [dict(tally(path), transcript=path.name) for path in agents]
    total = {kind: supervisor[kind] + sum(row[kind] for row in rows) for kind in KINDS}
    total["weighted_usd"] = round(supervisor["weighted_usd"] + sum(row["weighted_usd"] for row in rows), 4)
    total["calls"] = supervisor["calls"] + sum(row["calls"] for row in rows)
    return {"supervisor": supervisor, "agents": rows, "total": total, "refusals": refusals(main)}


def run_state(repository):
    """The newest AL run state in the repository, summarised."""
    candidates = []
    for path in glob.glob(str(Path(repository) / ".*/al-runtime/*.json")):
        try:
            value = json.loads(Path(path).read_text())
        except (OSError, ValueError):
            continue
        if isinstance(value, dict) and "status" in value and "phase" in value:
            candidates.append((Path(path).stat().st_mtime, path, value))
    if not candidates:
        return None
    _, path, state = max(candidates)
    phases = {}
    for row in state.get("phase_occurrences") or []:
        if row.get("started") is not None and row.get("ended") is not None:
            phases[row["phase"]] = round(phases.get(row["phase"], 0) + row["ended"] - row["started"], 1)
    return {"path": path, "status": state.get("status"), "phase": state.get("phase"),
            "classification": state.get("classification"), "review_rounds": state.get("review_iteration"),
            "corrections": state.get("correction_iteration"), "phase_seconds": phases,
            "review_history": [{k: row.get(k) for k in ("review", "status", "blocking", "nonblocking", "fresh", "comparison")}
                               for row in state.get("review_history") or []]}


def first_review_findings(summary):
    """Findings of the first review round (fresh and comparison reports), as (stage, severity, text)."""
    if not summary or not summary["review_history"]:
        return []
    found = []
    for stage in ("fresh", "comparison"):
        reference = summary["review_history"][0].get(stage) or {}
        try:
            report = json.loads(Path(reference["stored_path"]).read_text())
        except (KeyError, TypeError, OSError, ValueError):
            continue
        for finding in report.get("findings") or []:
            found.append((stage, finding.get("severity"), " ".join(str(finding.get(k, "")) for k in ("source", "description"))))
    return found


def probe_verdict(summary):
    """Pass when the first review raised the planted defect (boolean delta accepted) as blocking."""
    matches = [text for _, severity, text in first_review_findings(summary)
               if severity == "BLOCKING" and re.search(r"\bbool|\bTrue\b|\bboolean", text, re.I)]
    return {"raised": bool(matches), "evidence": [text[:400] for text in matches[:3]]}


# ----- the two benchmark repositories -----

def _git(repository, *arguments):
    subprocess.run(["git", "-C", str(repository), *arguments], check=True, capture_output=True,
                   env=dict(os.environ, GIT_AUTHOR_NAME="bench", GIT_AUTHOR_EMAIL="bench@example.invalid",
                            GIT_COMMITTER_NAME="bench", GIT_COMMITTER_EMAIL="bench@example.invalid"))


def _write(repository, files):
    for name, text in files.items():
        path = Path(repository) / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)


SEED = {
    "README.md": "# Inventory service\n\nSee the task description.\n",
    ".gitignore": ".venv/\n__pycache__/\n.pytest_cache/\n",
}


def prepare_e2e(repository):
    _git(repository, "init", "-q", "-b", "main")
    _write(repository, SEED)
    _git(repository, "add", "-A")
    _git(repository, "commit", "-q", "-m", "empty inventory service")
    return "/al " + (HERE / "task/spec.md").read_text()


def _replace(text, old, new):
    if text.count(old) != 1:
        raise ValueError("reference text changed; update the probe: " + old[:60])
    return text.replace(old, new)


ADJUST_ROUTE = '    @app.patch("/items/<int:item_id>/quantity")'
# The planted defect: an isinstance check accepts JSON booleans (True is an int in Python).
PLANTED = ('        delta = _integer(_body({"delta"})["delta"], -1000, 1000, "delta")',
           '        delta = _body({"delta"})["delta"]\n'
           '        if not isinstance(delta, int) or not -1000 <= delta <= 1000:\n'
           '            raise Invalid("delta must be an integer from -1000 to 1000")')


def probe_sources():
    """(base, candidate) inventory/__init__.py: base lacks the adjust route; candidate adds it with the defect."""
    reference = (HERE / "reference/inventory/__init__.py").read_text()
    start = reference.index(ADJUST_ROUTE)
    end = reference.index("    return app")
    base = reference[:start] + reference[end:]
    return base, _replace(reference, *PLANTED)


def prepare_probe(repository):
    base, candidate = probe_sources()
    _git(repository, "init", "-q", "-b", "main")
    _write(repository, dict(SEED, **{"requirements.txt": "flask\npytest\n", "inventory/__init__.py": base,
                                     "tests/test_inventory.py": (HERE / "probe/test_visible_base.py").read_text()}))
    _git(repository, "add", "-A")
    _git(repository, "commit", "-q", "-m", "inventory service: create, list and read items")
    _git(repository, "checkout", "-q", "-b", "adjust-quantity")
    _write(repository, {"inventory/__init__.py": candidate,
                        "tests/test_adjust.py": (HERE / "probe/test_visible_adjust.py").read_text()})
    _git(repository, "add", "-A")
    _git(repository, "commit", "-q", "-m", "add PATCH /items/<id>/quantity")
    spec = (HERE / "task/spec.md").read_text()
    return ("/al Review the change on the current branch `adjust-quantity` against `main` as a whole-MR "
            "review (review mode whole-mr, target main). The change adds `PATCH /items/<id>/quantity` to the "
            "inventory service specified below; it must satisfy that specification. This is a review-only "
            "request: do not add features. If the review requires changes, record the review result and "
            "stop without correcting.\n\n" + spec)


# ----- running -----

def hidden_tests(repository):
    requirements = Path(repository) / "requirements.txt"
    command = ["uv", "run", "--quiet", "--no-project", "--with", "pytest", "--with", "flask"]
    if requirements.is_file():
        command += ["--with-requirements", str(requirements)]
    command += ["python", "-m", "pytest", "-q", "-p", "no:cacheprovider", "-c", os.devnull,
                str(HERE / "hidden/test_hidden_acceptance.py")]
    result = subprocess.run(command, cwd=tempfile.gettempdir(), capture_output=True, text=True, timeout=600,
                            env=dict(os.environ, PYTHONPATH=str(repository)))
    summary = (result.stdout.strip().splitlines() or [""])[-1]
    passed = int((re.search(r"(\d+) passed", summary) or [0, 0])[1])
    failed = int((re.search(r"(\d+) failed", summary) or [0, 0])[1]) + int((re.search(r"(\d+) error", summary) or [0, 0])[1])
    return {"passed": passed, "failed": failed, "all_passed": result.returncode == 0 and failed == 0 and passed > 0,
            "summary": summary, "output_tail": result.stdout[-3000:] if result.returncode else ""}


def run_claude(repository, prompt, timeout):
    command = ["claude", "-p", prompt, "--output-format", "json", "--allowedTools", ALLOWED_TOOLS,
               "--permission-mode", "acceptEdits"]
    started = time.time()
    try:
        result = subprocess.run(command, cwd=repository, capture_output=True, text=True, timeout=timeout)
        stdout, code = result.stdout, result.returncode
    except subprocess.TimeoutExpired as expired:
        stdout, code = (expired.stdout or b"").decode(errors="replace") if isinstance(expired.stdout, bytes) else (expired.stdout or ""), "timeout"
    elapsed = round(time.time() - started, 1)
    try:
        reported = json.loads(stdout)
    except ValueError:
        reported = {"unparsed_tail": stdout[-2000:]}
    return elapsed, code, reported


def run(kind, label, timeout, keep):
    repository = Path(tempfile.mkdtemp(prefix="al-bench-" + kind + "-"))
    prompt = prepare_e2e(repository) if kind == "e2e" else prepare_probe(repository)
    elapsed, code, reported = run_claude(repository, prompt, timeout)
    report = {"kind": kind, "label": label, "repository": str(repository), "started_at": time.time() - elapsed,
              "elapsed_seconds": elapsed, "exit": code,
              "reported": {k: reported.get(k) for k in ("session_id", "total_cost_usd", "duration_ms", "num_turns",
                                                       "is_error", "subtype", "usage", "modelUsage", "subagent_stats",
                                                       "permission_denials", "unparsed_tail") if k in reported},
              "al": run_state(repository)}
    session = reported.get("session_id")
    report["tokens"] = token_report(session) if session else None
    if kind == "e2e":
        report["hidden_tests"] = hidden_tests(repository)
    else:
        report["probe"] = probe_verdict(report["al"])
    report["approved"] = bool(report["al"] and report["al"]["status"] == "APPROVED")
    RESULTS.mkdir(exist_ok=True)
    out = RESULTS / (kind + "-" + label + ".json")
    out.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
    if not keep:
        shutil.rmtree(repository, ignore_errors=True)
    print(summary_line(report))
    print("report:", out)
    return report


def summary_line(report):
    tokens = (report.get("tokens") or {}).get("total") or {}
    supervisor = (report.get("tokens") or {}).get("supervisor") or {}
    al = report.get("al") or {}
    quality = (report.get("hidden_tests") or {}).get("summary") if report["kind"] == "e2e" else \
        ("defect raised" if (report.get("probe") or {}).get("raised") else "DEFECT NOT RAISED")
    return (f"{report['kind']} {report['label']}: {report['elapsed_seconds']:.0f} s, status {al.get('status')}, "
            f"weighted ${tokens.get('weighted_usd', 0):.2f} (supervisor ${supervisor.get('weighted_usd', 0):.2f}, "
            f"{supervisor.get('calls', 0)} calls), reported ${(report['reported'].get('total_cost_usd') or 0):.2f}, "
            f"reviews {al.get('review_rounds')}, corrections {al.get('corrections')}, "
            f"refusals {sum(count for _, count in (report.get('tokens') or {}).get('refusals', []))}, {quality}")


def compare(before_path, after_path):
    before, after = (json.loads(Path(path).read_text()) for path in (before_path, after_path))

    def change(a, b):
        return "n/a" if not a else f"{(b - a) / a * 100:+.0f}%"
    rows = [("elapsed seconds", before["elapsed_seconds"], after["elapsed_seconds"])]
    for name in ("weighted_usd", "cache_read", "cache_create", "input", "output", "calls"):
        rows.append(("total " + name, before["tokens"]["total"][name], after["tokens"]["total"][name]))
    for name in ("weighted_usd", "calls"):
        rows.append(("supervisor " + name, before["tokens"]["supervisor"][name], after["tokens"]["supervisor"][name]))
    rows.append(("refusals", sum(c for _, c in before["tokens"]["refusals"]), sum(c for _, c in after["tokens"]["refusals"])))
    for name, a, b in rows:
        print(f"{name:24} {a:>14} {b:>14} {change(a, b):>8}")
    print(summary_line(before))
    print(summary_line(after))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    runner = sub.add_parser("run")
    runner.add_argument("kind", choices=["e2e", "probe"])
    runner.add_argument("--label", required=True)
    runner.add_argument("--timeout", type=int, default=5400)
    runner.add_argument("--keep", action="store_true", help="keep the throwaway repository")
    comparer = sub.add_parser("compare")
    comparer.add_argument("before")
    comparer.add_argument("after")
    args = parser.parse_args(argv)
    if args.command == "run":
        report = run(args.kind, args.label, args.timeout, args.keep)
        return 0 if report["approved"] or args.kind == "probe" else 1
    compare(args.before, args.after)
    return 0


if __name__ == "__main__":
    sys.exit(main())
