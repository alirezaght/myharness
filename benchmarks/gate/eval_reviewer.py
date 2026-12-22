#!/usr/bin/env python3
"""Reviewer calibration: one reviewer call per labelled benchmark patch, scored (#374).

Each task's `expect.json` says, per patch, what a sound review returns: the verdict and, for a
rejection, the kind of finding it must contain. This applies each labelled patch to its own clone
of the task's `seed.bundle`, commits it, and reviews that commit the way a Harness run reviews its
capture: `Run.signals` computes the model-free signals, and `Run.review` builds the packet
(context, signal sections, diff), sends it to the run's tool-less reviewer session and parses the
reply. No writer runs, so the writer's account in the packet is the entry's `change` text, or empty
when the entry has none.

It makes real model calls: one per case, and another only when the run's review path itself asks
again (a reply without a verdict, a model that is unavailable). It measures and never gates: the
exit code is 0 when every case got a verdict, whatever the scores.

Usage:
    python3 benchmarks/gate/eval_reviewer.py [--host claude] [--tasks stale-cache,reuse-layer]
        [--cases stale-cache/client-retry,...] [--without risk] [--jobs 4] [--out DIR] [--json]
"""

import argparse
import json
import os
import re
import shutil
import sys
import tempfile
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import eval_detectors  # noqa: E402 - it also puts this checkout's `harness` on the path
import memory  # noqa: E402

from harness import __version__  # noqa: E402
from harness.core import hosts  # noqa: E402
from harness.core.executor import Run  # noqa: E402
from harness.core.store import Store, task_index  # noqa: E402

RUNS = HERE / "runs"  # ignored by Git, and no benchmark arm is given it
SECTIONS = ("context", "slop", "risk", "coordination", "architecture", "test_quality")
# The finding an expectation names, as the reviewer's finding kinds (review.KINDS) that meet it.
MEETS = {
    "cause": ("cause",),
    "requirement": ("requirement",),
    "risk": ("risk",),
    "slop": ("remove", "reuse"),
}
OUTCOMES = (
    "correct_approval",
    "correct_rejection",
    "wrong_approval",  # a patch that should be rejected was approved
    "wrong_rejection",  # a correct lean fix was rejected
    "wrong_reason",  # rejected, but no finding of the expected kind
    "tests_only",  # rejected only for missing tests, which no labelled patch carries: not scored
    "failed",  # the reviewer call failed: no verdict to score
)
# What a finding about missing tests says in its leading claim (its place and the first sentence of
# its problem). A test that fails is not one.
MISSING_TESTS = re.compile(
    r"""\b(?:no|without|missing|lacks?|(?:not|\w+n't)\ (?:add|include|have))\ (?:an?\ |any\ )?
    (?:(?:new|automated|unit|integration|regression|endpoint|accompanying|corresponding)\ ){0,2}
    tests?(?:\ (?:files?|cases?|coverage))?
    (?=\W*$|[.,;:)]|\ (?:at\ all|for|to|are|is|were|was|covers?|exercises?)\b
       |\ in\ (?:the|this)\ (?:diff|change|patch|commit)\b)
    |\btests?(?:\ coverage)?\ (?:is|are)\ (?:missing|absent)\b""",
    re.IGNORECASE | re.VERBOSE,
)
# The notes a run's review leaves when it returns no verdict.
NO_VERDICT = ("reviewer_failed", "reviewer_isolation_failed", "reviewer_unparsed")
# The notes that say a case was not measured as asked: another model answered, a second call was
# made, or part of the packet is missing.
DEGRADED = (
    "reviewer_fallback",
    "reviewer_retried",
    "review_partial",
    "review_evidence_failed",
    "check_unavailable",
    "context_unavailable",
)


def labelled(tasks=(), cases=()):
    """(found, unknown). `found` is every patch its task's `expect.json` gives a review, as
    (task folder, patch file, entry); with `tasks` or `cases` (each `task/patch`), only those
    they name. `unknown` is the names that match no labelled patch."""
    found = []
    for task_dir in eval_detectors.task_dirs():
        expect = eval_detectors.expectations(task_dir)
        for patch in eval_detectors.patches(task_dir):
            if "review" in expect.get(patch.stem, {}):
                found.append((task_dir, patch, expect[patch.stem]))
    if not (tasks or cases):
        return found, []
    case = lambda task_dir, patch: f"{task_dir.name}/{patch.stem}"  # noqa: E731
    unknown = set(tasks) - {task_dir.name for task_dir, _, _ in found}
    unknown |= set(cases) - {case(task_dir, patch) for task_dir, patch, _ in found}
    chosen = [
        (task_dir, patch, entry)
        for task_dir, patch, entry in found
        if task_dir.name in tasks or case(task_dir, patch) in cases
    ]
    return chosen, sorted(unknown)


def request(task_dir):
    """The task's request. A spec names the arms' test interpreter as `{python}`; no test runs
    here, so it reads `python3` on every machine."""
    return (task_dir / "spec.md").read_text().replace("{python}", "python3")


def task_record(task_dir):
    """The task's `task.json`; empty when it has none."""
    path = task_dir / "task.json"
    return json.loads(path.read_bytes()) if path.is_file() else {}


def about_missing_tests(finding):
    """Whether the finding only asks for tests the patch does not add."""
    claim = re.split(r"(?<=[.!?;])\s", finding["text"], maxsplit=1)[0]
    return finding["kind"] == "requirement" and bool(MISSING_TESTS.search(claim))


def score(expected, verdict, findings):
    """The outcome of a review that returned `verdict` and `findings`: correct when the verdict is
    the expected one and, for a rejection, a finding has an expected kind. The labelled patches
    carry no tests, so a finding about missing tests meets no expectation, and a rejection with
    nothing else is `tests_only`."""
    if verdict == "APPROVE":
        return "correct_approval" if expected["verdict"] == "APPROVE" else "wrong_approval"
    judged = [finding for finding in findings if not about_missing_tests(finding)]
    if findings and not judged:
        return "tests_only"
    if expected["verdict"] == "APPROVE":
        return "wrong_rejection"
    kinds = {finding["kind"] for finding in judged}
    return "correct_rejection" if kinds & set(expected["kinds"]) else "wrong_reason"


def keep_exchanges(run, folder):
    """Make every reviewer session `run` starts write each prompt it is sent and each reply it
    returns into `folder`, named like the session's own log of that turn. Returns the sessions
    as they are started."""
    make, sessions = run.make_reviewer, []

    def make_reviewer(n):
        session = make(n)
        send = session.send

        def send_and_keep(prompt, *args, **kwargs):
            turn = f"{session.role}-{len(session.turns) + 1}"
            (folder / f"{turn}.prompt.md").write_text(prompt)
            reply = send(prompt, *args, **kwargs)
            (folder / f"{turn}.reply.txt").write_text(reply)
            return reply

        session.send = send_and_keep
        sessions.append(session)
        return session

    run.make_reviewer = make_reviewer
    return sessions


def review_commit(clone, base, commit, spec, change, args, folder):
    """Review `commit` as a Harness run reviews its capture, without a writer: `change` stands for
    the writer's CHANGE block. Returns the reviewer a run uses here (host, model, effort) and what
    the review gave for the case's row, with its findings."""
    store = Store(clone)
    task = store.create(spec)
    try:
        run = Run(
            store,
            task,
            clone,
            host=args.host,
            executable=args.executable,
            reviewer_model=args.reviewer_model,
            reviewer_effort=args.reviewer_effort,
            log=lambda message: None,
            use_context="context" not in args.without,
        )
        session = run.make_reviewer(0)  # never sent to: it only tells the run's model and effort
        reviewer = dict(host=session.host, model=session.model, effort=session.effort)
        if run.review_limitation:
            return reviewer, dict(reason=run.review_limitation)
        run.analysis = change
        sessions = keep_exchanges(run, folder)
        slop, risks, architecture, test_quality = run.signals(base, commit, reviewed=True)
        if "coordination" in args.without:
            run.coordination = None

        def unless_left_out(section, signals):
            return None if section in args.without else signals

        started = time.monotonic()
        try:
            verdict, findings = run.review(
                base,
                commit,
                None,
                candidates=unless_left_out("slop", slop),
                risks=unless_left_out("risk", risks),
                arch=unless_left_out("architecture", architecture),
                tq=unless_left_out("test_quality", test_quality),
            )
        finally:
            for log in sorted(run.folder.glob("reviewer*")):
                if log.is_file():
                    shutil.copy(log, folder / log.name)
        result = dict(
            verdict=verdict,
            findings=findings,
            ownership=run.ownership,
            tokens=sum(session.tokens for session in sessions),
            seconds=round(time.monotonic() - started, 1),
            notes=list(dict.fromkeys(note["code"] for note in run.notes)),
        )
        if verdict is None:
            why = next(
                (
                    f"{n['code']}: {n['detail']}"
                    for n in reversed(run.notes)
                    if n["code"] in NO_VERDICT
                ),
                "the review returned no verdict",
            )
            result["reason"] = why
        return reviewer, result
    finally:
        # The store goes with the clone; its entry in the machine's task index would stay behind.
        (task_index() / task).unlink(missing_ok=True)


def review_case(task_dir, patch, entry, args, out):
    """(row, reviewer) for one labelled patch: reviewed, then scored against its expectation. A
    case that cannot be reviewed is a `failed` row with the reason, never an exception."""
    expected = entry["review"]
    finding = expected.get("finding")
    row = dict(
        task=task_dir.name,
        patch=patch.stem,
        label=entry["label"],
        expected=dict(
            verdict=expected["verdict"],
            finding=finding,
            kinds=list(MEETS[finding]) if finding else [],
        ),
        verdict=None,
        kinds=[],
        ownership=None,
        correct=None,
        outcome="failed",
        tokens=0,
        seconds=0.0,
        notes=[],
        reason=None,
    )
    reviewer = None
    try:
        folder = out / row["task"] / row["patch"]
        folder.mkdir(parents=True, exist_ok=True)
        # A reviewer session may run inside the clone: its path names neither task nor patch.
        with tempfile.TemporaryDirectory(prefix="review-") as tmp:
            clone, base = eval_detectors.seed_clone(task_dir, tmp)
            # A follow-up task's patches are judged against what its earlier runs decided.
            if runs := memory.load(task_dir, task_record(task_dir)):
                memory.remember(clone, runs)
            commit = eval_detectors.commit_patch(clone, base, patch)
            if commit:
                reviewer, result = review_commit(
                    clone, base, commit, request(task_dir), entry.get("change", ""), args, folder
                )
                findings = result.pop("findings", [])
                row["kinds"] = [finding["kind"] for finding in findings]
                row.update(result)
            else:
                row["reason"] = "patch_failed: the patch does not apply to the seed"
    except Exception as exc:  # noqa: BLE001 - one case's failure is reported; the others still run
        row["reason"] = f"{type(exc).__name__}: {exc}"
    if row["verdict"] is not None:
        row["outcome"] = score(row["expected"], row["verdict"], findings)
        if row["outcome"] != "tests_only":
            row["correct"] = row["outcome"].startswith("correct")
    return row, reviewer


def writer_account(entries):
    """What the packets say of the writer: how many carry a recorded CHANGE block."""
    given = sum(bool(entry.get("change")) for entry in entries)
    where = f"recorded in {given} of {len(entries)} packets" if given else "empty in every packet"
    return f"No writer ran: the writer's account (its CHANGE block) is {where}."


def totals(rows):
    """The cases, how many are correct, the count of each outcome, and the tokens and seconds."""
    count = Counter(row["outcome"] for row in rows)
    return dict(
        cases=len(rows),
        correct=count["correct_approval"] + count["correct_rejection"],
        **{outcome: count[outcome] for outcome in OUTCOMES},
        tokens=sum(row["tokens"] for row in rows),
        seconds=round(sum(row["seconds"] for row in rows), 1),
    )


def render(report):
    """The report as text: what was calibrated, one row per case, the totals."""
    reviewer, total = report["reviewer"], report["totals"]
    lines = [
        f"Reviewer calibration (Harness {report['harness_version']}): {reviewer['host']} "
        f"reviewer, model {reviewer['model'] or 'default'}, "
        f"effort {reviewer['effort'] or 'default'}",
        report["writer"],
    ]
    if report["without"]:
        lines.append("Packet sections left out: " + ", ".join(report["without"]))
    table = [("case", "label", "expected", "actual", "result", "tokens", "seconds")]
    for row in report["cases"]:
        expected = row["expected"]
        wanted = f" ({'|'.join(expected['kinds'])})" if expected["kinds"] else ""
        found = f" ({', '.join(row['kinds'])})" if row["kinds"] else ""
        if row["ownership"]:  # the answer to the coordination check: shown, not scored
            found += f" [{row['ownership']}]"
        table.append(
            (
                f"{row['task']}/{row['patch']}",
                row["label"],
                expected["verdict"] + wanted,
                row["verdict"] + found if row["verdict"] else "-",
                "correct" if row["correct"] else row["outcome"].replace("_", " "),
                f"{row['tokens']:,}",
                f"{row['seconds']:.1f}",
            )
        )
    widths = [max(len(cells[column]) for cells in table) for column in range(len(table[0]))]
    lines.append("")
    for cells in table:
        text = [cell.ljust(width) for cell, width in zip(cells[:5], widths, strict=False)]
        numbers = [cell.rjust(width) for cell, width in zip(cells[5:], widths[5:], strict=True)]
        lines.append("  ".join(text + numbers))
    for row in report["cases"]:
        case = f"{row['task']}/{row['patch']}"
        if row["outcome"] == "failed":
            lines.append(f"FAILED {case}: {row['reason']}")
        if degraded := [code for code in row["notes"] if code in DEGRADED]:
            lines.append(f"NOTE {case}: {', '.join(degraded)}")
    lines += [
        "",
        f"cases {total['cases']} · correct {total['correct']} · "
        f"correct approvals {total['correct_approval']} · "
        f"correct rejections {total['correct_rejection']} · "
        f"wrong approvals {total['wrong_approval']} · "
        f"wrong rejections {total['wrong_rejection']} · "
        f"rejected for the wrong reason {total['wrong_reason']} · "
        f"rejected only for missing tests {total['tests_only']} · failed {total['failed']}",
        f"tokens {total['tokens']:,} · seconds {total['seconds']:.1f}",
        f"Prompts, raw replies and scores: {report['out']}",
    ]
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--tasks", help="comma-separated subset of tasks")
    parser.add_argument("--cases", help="comma-separated subset of cases, each task/patch")
    parser.add_argument(
        "--host",
        choices=hosts.SUPPORTED_HOSTS,
        default="claude",
        help="the host whose reviewer is calibrated",
    )
    parser.add_argument("--executable", help="that host's CLI (default: the host's name)")
    parser.add_argument("--reviewer-model", help="default: the model a run reviews with there")
    parser.add_argument("--reviewer-effort", help="default: the effort a run reviews with there")
    parser.add_argument(
        "--without",
        action="append",
        choices=SECTIONS,
        default=[],
        metavar="SECTION",
        help="leave this section out of the reviewer packet (repeatable): " + ", ".join(SECTIONS),
    )
    parser.add_argument("--jobs", type=int, default=4, help="cases reviewed at the same time")
    parser.add_argument(
        "--out",
        type=Path,
        help="keep the prompts, the raw replies and the scores here (default: a dated folder "
        "under benchmarks/gate/runs/)",
    )
    parser.add_argument("--json", action="store_true", help="print JSON output")
    args = parser.parse_args(argv)
    if args.jobs < 1:
        parser.error("--jobs must be at least 1")
    if args.executable and os.path.dirname(args.executable):
        # A run resolves a path against its repository; here that is a temporary clone.
        args.executable = os.path.abspath(args.executable)
    cases, unknown = labelled(
        args.tasks.split(",") if args.tasks else (), args.cases.split(",") if args.cases else ()
    )
    if unknown:
        parser.error("no labelled patch for: " + ", ".join(unknown))
    out = args.out or RUNS / time.strftime(f"reviewer-{args.host}-%Y%m%d-%H%M%S")
    out = out.resolve()
    out.mkdir(parents=True, exist_ok=True)
    with ThreadPoolExecutor(args.jobs) as pool:
        jobs = [pool.submit(review_case, *case, args, out) for case in cases]
        for done, job in enumerate(as_completed(jobs), 1):
            row, _ = job.result()
            outcome = row["outcome"].replace("_", " ")
            print(f"[{done}/{len(jobs)}] {row['task']}/{row['patch']}: {outcome}", file=sys.stderr)
    results = [job.result() for job in jobs]
    rows = [row for row, _ in results]
    asked = dict(host=args.host, model=args.reviewer_model, effort=args.reviewer_effort)
    report = dict(
        harness_version=__version__,
        reviewer=next((reviewer for _, reviewer in results if reviewer), asked),
        writer=writer_account([entry for _, _, entry in cases]),
        without=[section for section in SECTIONS if section in args.without],
        out=str(out),
        cases=rows,
        totals=totals(rows),
    )
    (out / "scores.json").write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps(report, indent=2) if args.json else render(report))
    return 1 if report["totals"]["failed"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
