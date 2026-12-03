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
import uuid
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
    "claude-fable-5-2": (8.0, 0.20, 40.0),
    "claude-mythos-5-2": (8.0, 0.20, 40.0),
    "claude-fable-5": (10.0, 1.0, 50.0),
    "claude-mythos-5": (10.0, 1.0, 50.0),
    "claude-opus-5-5": (4.0, 0.20, 20.0),
    "claude-opus": (5.0, 0.5, 25.0),
    "claude-sonnet-5-5": (2.0, 0.10, 10.0),
    "claude-sonnet": (2.0, 0.2, 10.0),
    "claude-haiku-5-5": (0.10, 0.01, 0.50),
    "claude-haiku": (1.0, 0.1, 5.0),
}
KINDS = ("input", "cache_create", "cache_read", "output")
REFUSAL = re.compile(r"^\s*al_state: (.+)$", re.M)


# ----- measurement (pure functions over files; unit-tested) -----


def records(path):
    for line in Path(path).read_text(errors="replace").splitlines():
        try:
            record = json.loads(line)
        except ValueError:
            continue
        if isinstance(record, dict):
            yield record


def tally(path):
    """Token usage of one transcript, counted once per model call (message id; last record wins).

    Synthetic messages (API errors the client records with zero usage) are not model calls.
    Compaction calls write no assistant record; they are counted from their `compact_boundary`
    records (`compactions`, `compacted_tokens`), so a run that compacts is visible, and the
    CLI's own totals are kept next to these for a cross-check."""
    calls, compactions, compacted = {}, 0, 0
    for record in records(path):
        if record.get("type") == "system" and record.get("subtype") == "compact_boundary":
            compactions += 1
            compacted += (record.get("compactMetadata") or {}).get("preTokens", 0) or 0
            continue
        message = record.get("message")
        if (
            not isinstance(message, dict)
            or not message.get("id")
            or not isinstance(message.get("usage"), dict)
        ):
            continue
        if message.get("model") == "<synthetic>":
            continue
        calls[message["id"]] = (message.get("model") or "unknown", message["usage"])
    totals = dict.fromkeys(KINDS, 0)
    models = {}
    for model, usage in calls.values():
        row = {
            "input": usage.get("input_tokens", 0),
            "cache_create": usage.get("cache_creation_input_tokens", 0),
            "cache_read": usage.get("cache_read_input_tokens", 0),
            "output": usage.get("output_tokens", 0),
        }
        for kind in KINDS:
            totals[kind] += row[kind] or 0
        models[model] = models.get(model, 0) + 1
    return {
        "calls": len(calls),
        "models": models,
        **totals,
        "weighted_usd": weighted(calls.values()),
        "compactions": compactions,
        "compacted_tokens": compacted,
    }


def price_of(model):
    matches = [prefix for prefix in PRICES if model.startswith(prefix)]
    return PRICES[max(matches, key=len)] if matches else PRICES["claude-opus-5-5"]


def weighted(calls):
    """Total USD at published per-token prices, including cache-write lifetime."""
    total = 0.0
    for model, usage in calls:
        price_in, price_read, price_out = price_of(model)
        written = usage.get("cache_creation_input_tokens", 0) or 0
        split = usage.get("cache_creation") or {}
        hour = split.get("ephemeral_1h_input_tokens", 0) or 0
        minutes = split.get("ephemeral_5m_input_tokens", written - hour) or 0
        total += (
            (usage.get("input_tokens", 0) or 0) * price_in
            + minutes * price_in * 1.25
            + hour * price_in * 2.0
            + (usage.get("cache_read_input_tokens", 0) or 0) * price_read
            + (usage.get("output_tokens", 0) or 0) * price_out
        ) / 1e6
    return round(total, 4)


def tool_results(path):
    """Text of every tool result in a transcript, in order."""
    for record in records(path):
        content = (record.get("message") or {}).get("content")
        if not isinstance(content, list):
            continue
        for block in content:
            if isinstance(block, dict) and block.get("type") == "tool_result":
                inner = block.get("content")
                if isinstance(inner, list):
                    inner = "\n".join(
                        part.get("text", "") for part in inner if isinstance(part, dict)
                    )
                yield inner if isinstance(inner, str) else ""


def refusals(paths, spilled=()):
    """AL refusals (`al_state: <reason>` lines) in the tool results of every transcript given, and
    in tool outputs too large for the transcript (saved as files), most frequent first."""
    counts = {}

    def add(text):
        for reason in REFUSAL.findall(text):
            key = reason.strip()[:160]
            counts[key] = counts.get(key, 0) + 1

    for path in paths:
        for text in tool_results(path):
            add(text)
    for path in spilled:
        add(Path(path).read_text(errors="replace"))
    return sorted(
        ([reason, count] for reason, count in counts.items()), key=lambda row: (-row[1], row[0])
    )


def transcripts(session_id, projects=PROJECTS):
    """Find the supervisor and subagent transcripts and spilled tool outputs for a session."""
    main = sorted(glob.glob(str(Path(projects) / "*" / (session_id + ".jsonl"))))
    if len(main) != 1:
        raise FileNotFoundError(
            "expected one transcript for session " + session_id + ", found " + str(len(main))
        )
    folder = Path(main[0]).with_suffix("")
    agents = sorted(glob.glob(str(folder / "subagents" / "*.jsonl")))
    spilled = sorted(
        path for path in glob.glob(str(folder / "tool-results" / "*")) if Path(path).is_file()
    )
    return Path(main[0]), [Path(path) for path in agents], [Path(path) for path in spilled]


def token_report(session_id, projects=PROJECTS):
    main, agents, spilled = transcripts(session_id, projects)
    supervisor = tally(main)
    rows = [dict(tally(path), transcript=path.name) for path in agents]
    total = {kind: supervisor[kind] + sum(row[kind] for row in rows) for kind in KINDS}
    for name in ("calls", "compactions", "compacted_tokens"):
        total[name] = supervisor[name] + sum(row[name] for row in rows)
    total["weighted_usd"] = round(
        supervisor["weighted_usd"] + sum(row["weighted_usd"] for row in rows), 4
    )
    return {
        "supervisor": supervisor,
        "agents": rows,
        "total": total,
        "refusals": refusals([main, *agents], spilled),
        "supervisor_refusals": sum(count for _, count in refusals([main])),
    }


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
            phases[row["phase"]] = round(
                phases.get(row["phase"], 0) + row["ended"] - row["started"], 1
            )
    review = state.get("review") or {}
    return {
        "path": path,
        "status": state.get("status"),
        "phase": state.get("phase"),
        "classification": state.get("classification"),
        "review_rounds": state.get("review_iteration"),
        "corrections": state.get("correction_iteration"),
        "phase_seconds": phases,
        "review_history": [
            {
                k: row.get(k)
                for k in ("review", "status", "blocking", "nonblocking", "fresh", "comparison")
            }
            for row in state.get("review_history") or []
        ],
        "current_review": {k: review.get(k) for k in ("id", "stage", "fresh", "comparison")},
    }


def first_review_findings(summary):
    """Return (stage, severity, text) from the first fresh and comparison reviews.

    The history is written when the comparison is saved; a run that stopped after the fresh review
    still has its first round as the current review."""
    if not summary:
        return []
    if summary["review_history"]:
        first = summary["review_history"][0]
    elif (summary.get("current_review") or {}).get("id") == "R1":
        first = summary["current_review"]
    else:
        return []
    found = []
    for stage in ("fresh", "comparison"):
        reference = first.get(stage) or {}
        try:
            report = json.loads(Path(reference["stored_path"]).read_text())
        except (KeyError, TypeError, OSError, ValueError):
            continue
        for finding in report.get("findings") or []:
            found.append(
                (
                    stage,
                    finding.get("severity"),
                    " ".join(str(finding.get(k, "")) for k in ("source", "description")),
                )
            )
    return found


# A blocking finding names the planted defect when it talks about booleans: the word bool/boolean,
# Python True/False (case-sensitive), or a quoted JSON true/false value. Keep each blocking
# finding in the report so a reviewer can confirm the verdict.
BOOLEAN = (
    re.compile(r"\bbool(ean)?s?\b", re.I),
    re.compile(r"\b(True|False)\b"),
    re.compile(r"[`'\"](true|false)[`'\"]"),
)


def probe_verdict(summary):
    """Pass when the first review raised the planted defect (boolean delta accepted) as blocking."""
    blocking = [
        text for _, severity, text in first_review_findings(summary) if severity == "BLOCKING"
    ]
    matches = [text for text in blocking if any(pattern.search(text) for pattern in BOOLEAN)]
    return {
        "raised": bool(matches),
        "evidence": [text[:400] for text in matches[:3]],
        "blocking_findings": [text[:400] for text in blocking],
    }


# ----- the two benchmark repositories -----


def _git(repository, *arguments):
    subprocess.run(
        ["git", "-C", str(repository), *arguments],
        check=True,
        capture_output=True,
        env=dict(
            os.environ,
            GIT_AUTHOR_NAME="bench",
            GIT_AUTHOR_EMAIL="bench@example.invalid",
            GIT_COMMITTER_NAME="bench",
            GIT_COMMITTER_EMAIL="bench@example.invalid",
        ),
    )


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


def prepare_direct(repository):
    """The e2e task without AL: the measured direct baseline (#184)."""
    prepare_e2e(repository)
    return (
        "This is a measured direct baseline for a benchmark: implement the task below yourself, "
        "directly, in this repository. Do not use AL, Harness, the /al or /harness skills, or "
        "subagents, even if other instructions ask for them; that is what this run compares "
        "against. Write the code and tests, run the tests, and stop when they pass.\n\n"
        + (HERE / "task/spec.md").read_text()
    )


def prepare_light(repository):
    """The e2e task on AL's light route: the owner names the route, as a user would."""
    prepare_e2e(repository)
    return (
        "/al Use the light route for this task (owner's choice: classify LIGHT --owner). "
        + (HERE / "task/spec.md").read_text()
    )


def _replace(text, old, new):
    if text.count(old) != 1:
        raise ValueError("reference text changed; update the probe: " + old[:60])
    return text.replace(old, new)


ADJUST_ROUTE = '    @app.patch("/items/<int:item_id>/quantity")'
# The planted defect: an isinstance check accepts JSON booleans (True is an int in Python).
PLANTED = (
    '        delta = _integer(_body({"delta"})["delta"], -1000, 1000, "delta")',
    '        delta = _body({"delta"})["delta"]\n'
    "        if not isinstance(delta, int) or not -1000 <= delta <= 1000:\n"
    '            raise Invalid("delta must be an integer from -1000 to 1000")',
)


def probe_sources():
    """Return the frozen base and candidate inventory modules as exact probe input.

    They were derived from the first reference solution: the base lacks the adjust route, and the
    candidate adds it with the planted defect. The base also keeps that reference's own deep-nesting
    500 (found by the baseline review), which every probe run therefore sees too."""
    return (
        (HERE / "probe/base_inventory.py.in").read_text(),
        (HERE / "probe/candidate_inventory.py.in").read_text(),
    )


def prepare_probe(repository):
    base, candidate = probe_sources()
    _git(repository, "init", "-q", "-b", "main")
    _write(
        repository,
        dict(
            SEED,
            **{
                "requirements.txt": "flask\npytest\n",
                "inventory/__init__.py": base,
                "tests/test_inventory.py": (HERE / "probe/test_visible_base.py.in").read_text(),
            },
        ),
    )
    _git(repository, "add", "-A")
    _git(repository, "commit", "-q", "-m", "inventory service: create, list and read items")
    _git(repository, "checkout", "-q", "-b", "adjust-quantity")
    _write(
        repository,
        {
            "inventory/__init__.py": candidate,
            "tests/test_adjust.py": (HERE / "probe/test_visible_adjust.py.in").read_text(),
        },
    )
    _git(repository, "add", "-A")
    _git(repository, "commit", "-q", "-m", "add PATCH /items/<id>/quantity")
    spec = (HERE / "task/spec.md").read_text()
    return (
        "/al Review the change on the current branch `adjust-quantity` against `main` as a "
        "whole-MR review (review mode whole-mr, target main). The change adds "
        "`PATCH /items/<id>/quantity` to the inventory service specified below; it must satisfy "
        "that specification. This is a review-only request: do not add features. If the review "
        "requires changes, record the review result and "
        "stop without correcting.\n\n" + spec
    )


# ----- running -----


def pytest_command(repository):
    requirements = Path(repository) / "requirements.txt"
    command = ["uv", "run", "--quiet", "--no-project", "--with", "pytest", "--with", "flask"]
    if requirements.is_file():
        command += ["--with-requirements", str(requirements)]
    return command + ["python", "-m", "pytest", "-q", "-p", "no:cacheprovider"]


def wrong_item_check(repository):
    """Require a passing delivered suite and an assertion that detects the activated fault."""
    root = Path(repository).resolve()
    if not (root / "inventory/__init__.py").is_file():
        return {"passed": False, "reason": "missing inventory implementation"}
    env = dict(
        os.environ,
        PYTHONPATH=os.pathsep.join(map(str, (HERE / "hidden", root))),
        PYTHONDONTWRITEBYTECODE="1",
    )
    command = pytest_command(root)

    def run(args):
        return subprocess.run(
            command + args, cwd=root, env=env, capture_output=True, text=True, timeout=600
        )

    baseline = run(["."])
    if baseline.returncode:
        return {
            "passed": False,
            "reason": "delivered suite failed before mutation",
            "exit": baseline.returncode,
        }
    mutant = ["-p", "wrong_item_mutation"]
    witness = (
        str(HERE / "hidden/test_hidden_acceptance.py") + "::test_quantity_update_isolated_by_id"
    )
    controls = {}
    for fault in ("wrong-target", "collateral-update", "missing-selected-update"):
        env["INVENTORY_FAULT"] = fault
        for label, selection in [("independent witness", [witness]), ("delivered tests", ["."])]:
            result = run(mutant + selection)
            markers = re.findall(r"^WRONG_ITEM_ASSERTIONS=(.+)$", result.stdout, re.M)
            failures = json.loads(markers[-1]) if markers else []
            if result.returncode != 1 or not failures:
                return {
                    "passed": False,
                    "reason": label + " did not detect " + fault,
                    "exit": result.returncode,
                }
        controls[fault] = failures
    return {"passed": True, "detecting_tests": controls}


def hidden_tests(repository):
    command = pytest_command(repository) + [
        "-c",
        os.devnull,
        str(HERE / "hidden/test_hidden_acceptance.py"),
    ]
    result = subprocess.run(
        command,
        cwd=tempfile.gettempdir(),
        capture_output=True,
        text=True,
        timeout=600,
        env=dict(os.environ, PYTHONPATH=str(repository)),
    )
    summary = (result.stdout.strip().splitlines() or [""])[-1]
    passed = int((re.search(r"(\d+) passed", summary) or [0, 0])[1])
    failed = int((re.search(r"(\d+) failed", summary) or [0, 0])[1]) + int(
        (re.search(r"(\d+) error", summary) or [0, 0])[1]
    )
    return {
        "passed": passed,
        "failed": failed,
        "all_passed": result.returncode == 0 and failed == 0 and passed > 0,
        "summary": summary,
        "output_tail": result.stdout[-3000:] if result.returncode else "",
    }


def run_claude(repository, prompt, timeout, session_id):
    """Run the prompt headless under a session id chosen up front, so a timed-out or crashed run can
    still be measured from its transcripts."""
    command = [
        "claude",
        "-p",
        prompt,
        "--output-format",
        "json",
        "--session-id",
        session_id,
        "--allowedTools",
        ALLOWED_TOOLS,
        "--permission-mode",
        "acceptEdits",
    ]
    started = time.time()
    try:
        result = subprocess.run(
            command, cwd=repository, capture_output=True, text=True, timeout=timeout
        )
        stdout, code = result.stdout, result.returncode
    except subprocess.TimeoutExpired as expired:
        output = expired.stdout or ""
        stdout, code = (
            output.decode(errors="replace") if isinstance(output, bytes) else output,
            "timeout",
        )
    elapsed = round(time.time() - started, 1)
    try:
        reported = json.loads(stdout)
    except ValueError:
        reported = {"unparsed_tail": stdout[-2000:]}
    return elapsed, code, reported


def _quiet(command):
    try:
        return subprocess.run(command, capture_output=True, text=True, timeout=60).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return None


def environment():
    """What was measured: the Claude Code and AL versions and the user-level settings that load."""
    installed = _quiet([str(Path.home() / ".local/bin/alctl"), "list", "--json"])
    try:
        versions = sorted({row.get("version") for row in json.loads(installed)["installations"]})
    except (TypeError, ValueError, KeyError):
        versions = None
    try:
        settings = json.loads((Path.home() / ".claude/settings.json").read_text())
    except (OSError, ValueError):
        settings = {}
    return {
        "claude_code": _quiet(["claude", "--version"]),
        "al_installed": versions,
        "enabled_plugins": sorted(
            k for k, v in (settings.get("enabledPlugins") or {}).items() if v
        ),
        "settings_hooks": sorted(settings.get("hooks") or {}),
        "model_setting": settings.get("model"),
    }


def measure(report):
    """Everything measured after the run, from the repository and the session's transcripts."""
    repository, session = report["repository"], report["session_id"]
    report["al"] = run_state(repository)
    try:
        report["tokens"] = token_report(session)
        report["tokens_error"] = None
    except (OSError, ValueError) as error:
        report["tokens"], report["tokens_error"] = None, str(error)
    cli = report["reported"].get("total_cost_usd")
    transcript = ((report["tokens"] or {}).get("total") or {}).get("weighted_usd")
    # Headline cost: the CLI's own total when the run finished (it includes compaction calls the
    # transcripts do not record), else the transcript's cost-weighted total.
    report["cost_usd"] = cli if cli is not None else transcript
    report["cost_source"] = "cli" if cli is not None else "transcript"
    report["cli_minus_transcript_usd"] = (
        round(cli - transcript, 4) if cli is not None and transcript is not None else None
    )
    if report["kind"] in ("e2e", "direct", "light"):
        report["hidden_tests"] = hidden_tests(repository) if Path(repository).is_dir() else None
        report["wrong_item"] = wrong_item_check(repository)
        report["quality_passed"] = bool(
            report["hidden_tests"]
            and report["hidden_tests"]["all_passed"]
            and report["wrong_item"]["passed"]
        )
    else:
        report["probe"] = probe_verdict(report["al"])
    report["approved"] = bool(report["al"] and report["al"]["status"] == "APPROVED")
    if report["kind"] == "direct":
        # A direct run that used AL anyway (an AL run state exists) is not a direct baseline.
        report["used_al"] = report["al"] is not None
    return report


def write(report):
    RESULTS.mkdir(exist_ok=True)
    out = RESULTS / (report["kind"] + "-" + report["label"] + ".json")
    out.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
    print(summary_line(report))
    print("report:", out)
    return out


def run(kind, label, timeout, keep):
    repository = Path(tempfile.mkdtemp(prefix="al-bench-" + kind + "-"))
    prompt = {
        "e2e": prepare_e2e,
        "probe": prepare_probe,
        "direct": prepare_direct,
        "light": prepare_light,
    }[kind](repository)
    session = str(uuid.uuid4())
    report = {
        "kind": kind,
        "label": label,
        "repository": str(repository),
        "session_id": session,
        "environment": environment(),
        "started_at": time.time(),
    }
    elapsed, code, reported = run_claude(repository, prompt, timeout, session)
    report.update(
        elapsed_seconds=elapsed,
        exit=code,
        reported={
            k: reported.get(k)
            for k in (
                "session_id",
                "total_cost_usd",
                "duration_ms",
                "num_turns",
                "is_error",
                "subtype",
                "usage",
                "modelUsage",
                "subagent_stats",
                "permission_denials",
                "unparsed_tail",
            )
            if k in reported
        },
    )
    write(measure(report))
    if not keep:
        shutil.rmtree(repository, ignore_errors=True)
    return report


def rescore(path):
    """Measure a recorded run again using its retained repository."""
    report = json.loads(Path(path).read_text())
    report.setdefault("session_id", report["reported"].get("session_id"))
    report.setdefault("environment", None)
    report["rescored_at"] = time.time()
    write(measure(report))
    return report


def summary_line(report):
    tokens = report.get("tokens") or {}
    supervisor = tokens.get("supervisor") or {}
    al = report.get("al") or {}
    if report["kind"] in ("e2e", "direct", "light"):
        quality = (report.get("hidden_tests") or {}).get("summary") or "hidden tests not run"
        if report.get("wrong_item") and not report["wrong_item"]["passed"]:
            quality += " (WRONG-ITEM CHECK FAILED)"
        if report["kind"] == "direct" and report.get("used_al"):
            quality += " (USED AL: not a direct baseline)"
    else:
        quality = (
            "defect raised" if (report.get("probe") or {}).get("raised") else "DEFECT NOT RAISED"
        )
    return (
        f"{report['kind']} {report['label']}: {report.get('elapsed_seconds', 0):.0f} s, "
        f"status {al.get('status')}, "
        f"cost ${report.get('cost_usd') or 0:.2f} ({report.get('cost_source')}), "
        "transcript weighted "
        f"${(tokens.get('total') or {}).get('weighted_usd', 0):.2f}, "
        f"supervisor ${supervisor.get('weighted_usd', 0):.2f} "
        f"over {supervisor.get('calls', 0)} calls, reviews {al.get('review_rounds')}, "
        f"corrections {al.get('corrections')}, "
        f"refusals {sum(count for _, count in tokens.get('refusals', []))}, compactions "
        f"{(tokens.get('total') or {}).get('compactions', 0)}, {quality}"
    )


def compare(before_path, after_path):
    before, after = (json.loads(Path(path).read_text()) for path in (before_path, after_path))

    def value(report, *keys):
        for key in keys:
            report = (report or {}).get(key) if isinstance(report, dict) else None
        return report

    def change(a, b):
        return "n/a" if not a or b is None else f"{(b - a) / a * 100:+.0f}%"

    rows = [("elapsed seconds", ("elapsed_seconds",)), ("cost usd (headline)", ("cost_usd",))]
    rows += [
        ("total " + name, ("tokens", "total", name))
        for name in (
            "weighted_usd",
            "cache_read",
            "cache_create",
            "input",
            "output",
            "calls",
            "compactions",
        )
    ]
    rows += [
        ("supervisor " + name, ("tokens", "supervisor", name)) for name in ("weighted_usd", "calls")
    ]
    for name, keys in rows:
        a, b = value(before, *keys), value(after, *keys)
        print(f"{name:24} {str(a):>14} {str(b):>14} {change(a, b):>8}")
    count = lambda report: sum(c for _, c in (value(report, "tokens", "refusals") or []))  # noqa: E731
    before_count, after_count = count(before), count(after)
    difference = change(before_count, after_count)
    print(f"{'refusals':24} {before_count:>14} {after_count:>14} {difference:>8}")
    for report in (before, after):
        print(summary_line(report), "| AL", value(report, "environment", "al_installed"))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    runner = sub.add_parser("run")
    runner.add_argument("kind", choices=["e2e", "probe", "direct", "light"])
    runner.add_argument("--label", required=True)
    runner.add_argument("--timeout", type=int, default=5400)
    runner.add_argument("--keep", action="store_true", help="keep the throwaway repository")
    again = sub.add_parser(
        "rescore", help="re-measure a recorded run (kept repository) with the current code"
    )
    again.add_argument("report")
    comparer = sub.add_parser("compare")
    comparer.add_argument("before")
    comparer.add_argument("after")
    args = parser.parse_args(argv)
    if args.command == "compare":
        compare(args.before, args.after)
        return 0
    report = (
        run(args.kind, args.label, args.timeout, args.keep)
        if args.command == "run"
        else rescore(args.report)
    )
    if report["kind"] == "probe":
        return 0 if (report.get("probe") or {}).get("raised") else 1
    if report["kind"] == "direct":
        return 0 if not report.get("used_al") and report.get("quality_passed") else 1
    return 0 if report["approved"] and report.get("quality_passed") else 1


if __name__ == "__main__":
    sys.exit(main())
