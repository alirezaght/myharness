#!/usr/bin/env python3
"""Host smoke test (#376): one small real run per host CLI, checked for behaviour, not quality.

    python3 benchmarks/gate/smoke.py [--hosts claude,codex,gemini,agy] [--out DIR] [--json] [--jobs N]

A release step, run before tagging. The unit tests use stand-in CLIs and the gate drives one host,
so a change that breaks another host's default path shows only here. For each host whose CLI is
installed, a throwaway Git repository gets one module with a one-function defect and a
standard-library test that fails because of it. A fixed request is recorded there and run with
this checkout's `harness run`, the way a developer runs it. The receipt and the task's logs are
kept under `--out` and checked: the writer stayed in its repository and did not start Harness, a
review happened, the reviewer used no tool, its model is not the writer's, the checks ran, the
receipt is complete, and the run was approved.

It makes real model calls (one small run per host), so no test runs it against a real CLI. A host
that is not installed or not signed in is skipped. The exit code is 1 when a host that ran fails
a check.
"""

import argparse
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import textwrap
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
sys.path[:0] = [str(HERE), str(REPO)]
import gate  # noqa: E402

from harness.core import hosts  # noqa: E402
from harness.core.stops import Stop  # noqa: E402

RUNS = HERE / "runs" / "smoke"  # ignored by Git, like the gate's own runs
WAIT = 1800  # seconds one host's run may take; after that it is stopped and has no receipt
# The throwaway repository: `clamp` returns the lower bound for a value above the range.
FILES = {
    ".gitignore": "__pycache__/\n",
    "ranges.py": textwrap.dedent('''\
        """Keep a number inside a range."""


        def clamp(value, low, high):
            """Return value, or the bound it passed when it lies outside low..high."""
            if value < low:
                return low
            if value > high:
                return low
            return value
        '''),
    "test_ranges.py": textwrap.dedent("""\
        import unittest

        from ranges import clamp


        class ClampTest(unittest.TestCase):
            def test_a_value_inside_the_range_is_unchanged(self):
                self.assertEqual(clamp(5, 0, 10), 5)

            def test_a_value_below_the_range_becomes_the_lower_bound(self):
                self.assertEqual(clamp(-3, 0, 10), 0)

            def test_a_value_above_the_range_becomes_the_upper_bound(self):
                self.assertEqual(clamp(15, 0, 10), 10)
        """),
}
REQUEST = (
    "Fix the defect in `ranges.py`: `clamp(15, 0, 10)` returns 0, but a value above the range "
    "must become the upper bound, 10. `test_ranges.py` fails because of it. The tests need only "
    "the Python standard library: run them with `python3 -m unittest` and install nothing."
)
FULL_RUN = ("prepare", "capture", "write", "checks", "review", "finalize")
USED = ("harness_version", "host", "reviewer_host", "writer_model", "reviewer_model")
FALLBACKS = {"reviewer_fallback", "writer_fallback"}
# Where a shell command names the program it starts: at its start, after a separator or inside
# `sh -c '...'`, past any variable assignments.
PROGRAM = re.compile(r"(?:^|[;|&(\n`]|\s-\w*c\s+['\"]+)\s*(?:\w+=\S*\s+)*")
HARNESS = re.compile(r"(?:[^\s'\"]*/)?(?:my)?harness(?![\w./-])|\S*python\S*\s+-m\s+harness\b")
OUTSIDE = re.compile(r"(?<![\w.$}~/:*!\\-])(?:~|\$\{?(?:\w+_)?HOME\b\}?|/)[^\s'\"`;|&()<>,:]*")
COMMANDS = {"command", "commandline", "cmd"}
PATHS = re.compile(r"path|directory|^(?:pattern|dir|file|folder|cwd)$")


def stages(receipt, name):
    return [s for s in receipt.get("stages") or [] if s.get("stage") == name]


def codes(receipt):
    return list(dict.fromkeys(note["code"] for note in receipt.get("notes") or []))


# -- the checks: each reads the receipt and the kept task folder, and returns why it fails -------
def inputs(value):
    """Every (field, text) in a host's event. All hosts name a tool call's command and paths in
    fields of their own, but with the same few names."""
    if isinstance(value, dict):
        for key, inner in value.items():
            if isinstance(inner, str):
                yield key.lower().replace("_", ""), inner
            else:
                yield from inputs(inner)
    elif isinstance(value, list):
        for inner in value:
            yield from inputs(inner)


def outside(text, programs=()):
    """The paths in `text` outside the throwaway repository, which lives in the temporary folder
    like any scratch file. A program's own path is not a read, and `/x/` in a search pattern is a
    path only when this machine has a `/x`."""
    temp = {"/tmp", "/private/tmp", tempfile.gettempdir(), os.path.realpath(tempfile.gettempdir())}
    for match in OUTSIDE.finditer(text):
        path = match[0]
        if match.start() in programs or path == "/":
            continue
        if path[0] == "/":
            path = os.path.normpath(path)
            if any(path == root or path.startswith(root + "/") for root in ("/dev", *temp)):
                continue
            if not os.path.exists("/" + path.lstrip("/").split("/")[0]):
                continue
        yield path


def writer_on_task(receipt, folder):
    """The writer opened nothing outside its repository and did not start Harness itself: it knows
    neither the developer's own instructions nor their skills and plugins (#396)."""
    events = [
        e
        for log in sorted(folder.glob("writer-*.log"))
        for e in hosts._events(log.read_text(errors="replace"))
    ]
    if not events:
        return "no writer log to read"
    read, started = [], []
    for event in events:
        if "init" in (event.get("type"), event.get("event"), event.get("subtype")):
            continue  # what the host has loaded, not what the writer did
        for field, value in inputs(event):
            if field in COMMANDS:
                programs = {match.end() for match in PROGRAM.finditer(value)}
                started += [m[0] for at in programs if (m := HARNESS.match(value, at))]
                read += outside(value, programs)
            elif PATHS.search(field):
                read += outside(value) if value[:1] in ("/", "~", "$") else []
            elif field == "skill" and "harness" in value:
                started.append(value)
    found = [
        f"{what} {', '.join(list(dict.fromkeys(names))[:5])}"
        for what, names in (("read outside the repository:", read), ("started Harness:", started))
        if names
    ]
    return "; ".join(found) or None


def review_happened(receipt, folder):
    """A review ran and returned a verdict."""
    reviews = stages(receipt, "review")
    if any(s.get("verdict") for s in reviews):
        return None
    if any(s.get("skipped") for s in reviews):
        return "the review was skipped"
    return "the review returned no verdict" if reviews else "no review ran"


def reviewer_tool_free(receipt, folder):
    """No reviewer turn shows a tool call. Each reviewer log is read by its host's own adapter,
    which knows the host's events; a finding Harness noted itself counts as well."""
    logs = sorted(folder.glob("reviewer*-*.log"))
    host = receipt.get("reviewer_host")
    if not logs:
        return "no reviewer log to read"
    if host not in hosts.ADAPTERS:
        return f"no adapter for the reviewer host {host!r}"
    found = []
    for log in logs:
        session = hosts.Session(host, log.stem.rpartition("-")[0], folder, folder)
        try:
            session.adapter.parse_log(session, log.read_text(errors="replace"), log, 0)
        except Stop as stop:  # a turn that only failed shows no tool call
            if stop.code == "reviewer_isolation_failed":
                found.append(stop.detail)
    noted = [
        note["detail"]
        for note in receipt.get("notes") or []
        if note["code"] == "reviewer_isolation_failed"
    ]
    return "; ".join(found or noted) or None


def distinct_reviewer(receipt, folder):
    """The reviewer's model is not the writer's, unless the receipt reports a model fallback."""
    if FALLBACKS & set(codes(receipt)):
        return None
    writer, reviewer = receipt.get("writer_model"), receipt.get("reviewer_model")
    if writer != reviewer:  # a model the receipt does not name is `receipt_complete`'s to report
        return None
    return f"the writer and the reviewer both ran on {writer}" if writer else "no model is named"


def checks_ran(receipt, folder):
    """A test record with its command, exit code and duration, and a checks stage."""
    tests = receipt.get("tests")
    if not tests:
        return "no test record"
    lacking = [
        name
        for name, present in (
            ("command", tests.get("command")),
            ("exit code", isinstance(tests.get("exit"), int)),
            ("duration", isinstance(tests.get("seconds"), int | float)),
        )
        if not present
    ]
    if lacking:
        return "the test record has no " + ", ".join(lacking)
    if not stages(receipt, "checks"):
        return "no checks stage"
    if tests.get("env_error"):  # Harness reports such tests as not run
        return f"the test command could not run (exit {tests['exit']})"
    return None


def receipt_complete(receipt, folder):
    """A status, usage above zero for the writer and for a reviewer, the stages of a full run,
    and the version, host and model fields."""
    sessions = (receipt.get("usage") or {}).get("sessions") or {}
    spent = [role for role, session in sessions.items() if (session.get("tokens") or 0) > 0]
    lacking = [field for field in ("status", *USED) if not receipt.get(field)]
    lacking += [] if "writer" in spent else ["writer usage"]
    lacking += [] if any(role.startswith("reviewer") for role in spent) else ["reviewer usage"]
    lacking += [f"{name} stage" for name in FULL_RUN if not stages(receipt, name)]
    return "missing: " + ", ".join(lacking) if lacking else None


def outcome(receipt, folder):
    """The run was approved. Anything else fails this check alone; the row lists the notes."""
    status, stop = receipt.get("status"), receipt.get("stop") or {}
    if status == "approved":
        return None
    if not status:
        return "no receipt"
    return f"status {status}" + (f" ({stop.get('code')}: {stop.get('detail')})" if stop else "")


CHECKS = (
    writer_on_task,
    review_happened,
    reviewer_tool_free,
    distinct_reviewer,
    checks_ran,
    receipt_complete,
    outcome,
)


def judge(host, receipt, folder):
    """The host's row from its kept receipt and logs: skipped when Harness stopped because the
    host is not signed in, else the result of every check."""
    stop = receipt.get("stop") or {}
    if receipt.get("status") == "stopped" and stop.get("code") == "host_signed_out":
        return dict(host=host, result="skipped", reason=stop.get("detail"), out=str(folder))
    reasons = {check.__name__: check(receipt, folder) for check in CHECKS}
    failed = [name for name, reason in reasons.items() if reason]
    return dict(
        host=host,
        result="fail" if failed else "pass",
        failed=failed,
        status=receipt.get("status"),
        writer_model=receipt.get("writer_model"),
        reviewer_model=receipt.get("reviewer_model"),
        tokens=(receipt.get("usage") or {}).get("tokens"),
        seconds=receipt.get("seconds"),
        notes=codes(receipt),
        checks=reasons,
        out=str(folder),
    )


def text(row):
    """The row as one line, with the reason of each failed check under it."""
    if row["result"] == "skipped":
        return f"{row['host']}: skipped · {row['reason']}"
    failed = f" ({', '.join(row['failed'])})" if row["failed"] else ""
    tokens = "-" if row["tokens"] is None else f"{row['tokens']:,}"
    seconds = "-" if row["seconds"] is None else f"{row['seconds']:.1f}"
    parts = [
        f"{row['host']}: {row['result']}{failed}",
        row["status"] or "no receipt",
        f"writer {row['writer_model'] or '-'}, reviewer {row['reviewer_model'] or '-'}",
        f"{tokens} tokens",
        f"{seconds} s",
    ]
    if row["notes"]:
        parts.append("notes: " + ", ".join(row["notes"]))
    reasons = [f"  {name}: {row['checks'][name]}" for name in row["failed"]]
    return "\n".join([" · ".join(parts), *reasons])


# -- the run ---------------------------------------------------------------------------------
def seed(repo):
    """The throwaway repository: the defect and its failing test, committed."""
    repo.mkdir()
    for name, content in FILES.items():
        (repo / name).write_text(content)
    for argv in (
        ["init", "-q", "-b", "main"],
        ["config", "user.name", "Smoke"],
        ["config", "user.email", "smoke@localhost"],
        ["add", "-A"],
        ["-c", "commit.gpgsign=false", "commit", "-q", "-m", "seed"],
    ):
        subprocess.run(["git", *argv], cwd=repo, check=True)


def run_host(host, out):
    """One host's row: the fixed request, recorded and run by this checkout's Harness in a
    repository that is deleted afterwards. The task folder is kept in `out` first."""
    if not shutil.which(host):
        return dict(host=host, result="skipped", reason=f"{host} is not installed")
    out.mkdir(parents=True)
    print(f"smoke: {host}: running (output in {out / 'run.log'})", file=sys.stderr, flush=True)
    harness = [sys.executable, "-m", "harness.core"]
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join(filter(None, [str(REPO), env.get("PYTHONPATH")]))
    with (
        tempfile.TemporaryDirectory(prefix="harness-smoke-") as temp,
        (out / "run.log").open("w") as log,
    ):
        repo = Path(temp) / "repo"
        seed(repo)
        run = dict(cwd=repo, env=env, stdout=log, stderr=subprocess.STDOUT, text=True)
        subprocess.run([*harness, "record"], input=REQUEST, **run)
        waiter = subprocess.Popen(
            [*harness, "run", "--host", host, "--wait", str(WAIT)],
            stdin=subprocess.DEVNULL,
            **run,
        )
        try:
            waiter.wait()
        finally:
            # A run still going (past the wait, or interrupted) is stopped with all it started.
            left = gate.stop_all(waiter, repo)
            if left:
                time.sleep(1)
                gate.stop_all(None, repo, signal.SIGKILL, left)
        for folder in (repo / ".git/myharness/tasks").glob("*"):  # the one task recorded above
            shutil.copytree(folder, out, dirs_exist_ok=True)
    try:
        receipt = json.loads((out / "result.json").read_text())
    except (OSError, ValueError):
        receipt = {}
    return judge(host, receipt, out)


def run_all(names, out, jobs):
    if jobs < 2:
        return [run_host(name, out / name) for name in names]
    with ThreadPoolExecutor(jobs) as pool:
        try:
            return list(pool.map(run_host, names, [out / name for name in names]))
        except BaseException:  # interrupted: a host that has not started never does
            pool.shutdown(wait=False, cancel_futures=True)
            raise


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--hosts",
        default=",".join(hosts.SUPPORTED_HOSTS),
        help="comma-separated hosts (default: every host Harness supports)",
    )
    parser.add_argument(
        "--out",
        type=Path,
        help="where each host's receipt and logs are kept (default: a dated folder under "
        "benchmarks/gate/runs/smoke/)",
    )
    parser.add_argument("--json", action="store_true", help="print the rows as JSON")
    parser.add_argument(
        "--jobs", type=int, default=1, help="hosts to run at the same time (default: 1)"
    )
    args = parser.parse_args(argv)
    names = list(dict.fromkeys(args.hosts.split(",")))
    if unknown := [name for name in names if name not in hosts.SUPPORTED_HOSTS]:
        parser.error(
            f"unsupported host {', '.join(unknown)}; expected {', '.join(hosts.SUPPORTED_HOSTS)}"
        )
    out = (args.out or RUNS / time.strftime("%Y-%m-%d-%H%M%S")).resolve()
    if taken := [name for name in names if (out / name).exists()]:
        # Two runs in one folder would mix their logs, and the checks read the logs.
        parser.error(f"{out} already holds a run of {', '.join(taken)}; choose another --out")
    with gate.interruptible():
        rows = run_all(names, out, args.jobs)
    print(json.dumps(rows, indent=2) if args.json else "\n".join(map(text, rows)))
    return 1 if any(row["result"] == "fail" for row in rows) else 0


if __name__ == "__main__":
    raise SystemExit(main())
