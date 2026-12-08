"""Benchmark gate: plain direct use against /harness, through the real entry point.

    python3 benchmarks/gate/gate.py run --task inventory --out DIR [--direct-from DIR]
    python3 benchmarks/gate/gate.py report DIR
    python3 benchmarks/gate/gate.py summary DIR...

Both arms run the host CLI with the same environment: the user's sign-in, model, effort and
permission mode, the plugin under test, and no user instructions, user plugins or MCP servers. The
direct arm is one session given the spec, with nothing else (the owner's denominator). The
harness arm starts with `/myharness:harness <spec>` and gets one fixed developer reply per question.

The direct arm runs first. The harness arm is metered live from the host's transcripts and stopped
as soon as it passes 2x direct tokens or 2x direct wall time; whatever it produced is kept, graded
and broken down, so a miss can be diagnosed without running it again.

A task's `role` decides what counts. A `compare` task (the default) compares every grading
category, with the slop score against the task's reference fix lower-is-better. A `regression`
task compares only `acceptance`: it must not get worse. The overall gate (`summary`) passes when
Harness is clearly better on at least one task, worse on none, and within 2x on every task.
"""

import argparse
import importlib.util
import json
import os
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time
from contextlib import contextmanager
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import meter  # noqa: E402
import oracle  # noqa: E402
import slop_score  # noqa: E402

REPO = HERE.parents[1]
PLUGIN = REPO / "plugins/myharness"
LIMIT = 2.0
# Comments alone move the slop score by at most 1/7 (their excess is clamped to [0, 1], of seven
# measures): a slop difference decides only above this margin.
SLOP_MARGIN = 0.2
# A difference on these decides before slop: a cause fix is not beaten by a smaller symptom patch.
SLOP_DEFERS_TO = ("cause", "risk")
MAX_TURNS = 4
REPLY = (
    "Developer: the request is the complete specification and I have nothing to add. Take your "
    "recommendation for every question, and proceed through implementation to the result."
)
SECRETS = {
    "ANTHROPIC_API_KEY",
    "ANTHROPIC_AUTH_TOKEN",
    "ANTHROPIC_BASE_URL",
    "OPENAI_API_KEY",
    "CODEX_API_KEY",
    "OPENAI_BASE_URL",
    "CLAUDE_CODE_OAUTH_TOKEN",
}


def user_posture(home):
    """The user's own model, effort and permission mode, applied identically to both arms. The
    user's global instruction files are excluded from both: they would steer one arm toward tools
    the other does not have."""
    try:
        settings = json.loads((home / ".claude/settings.json").read_bytes())
    except (OSError, ValueError):
        settings = {}
    posture = {
        k: settings[k]
        for k in ("model", "effortLevel", "skipAutoPermissionPrompt")
        if k in settings
    }
    mode = (settings.get("permissions") or {}).get("defaultMode")
    # The same default Harness gives its writer, so neither arm is refused edits the other gets.
    posture["permissions"] = {"defaultMode": mode or "acceptEdits"}
    posture["claudeMdExcludes"] = [
        str(home / ".claude/CLAUDE.md"),
        str(home / ".claude/rules/**"),
    ]
    return posture


def host_argv(claude, plugin, posture):
    """The command for one arm. Only the harness arm loads the plugin: the direct arm is one
    plain session, with nothing of Harness in its context."""
    plugin_args = ["--plugin-dir", str(plugin)] if plugin else []
    return [
        claude,
        "-p",
        "--output-format",
        "json",
        "--setting-sources",
        "project,local",
        "--strict-mcp-config",
        "--mcp-config",
        '{"mcpServers":{}}',
        *plugin_args,
        "--settings",
        json.dumps(posture),
    ]


def load_task(name):
    folder = Path(name) if Path(name).is_dir() else HERE / "tasks" / name
    task = json.loads((folder / "task.json").read_bytes())
    text = (folder / task["spec"]).read_text()
    # The interpreter the arms run the seed's tests with: the task's own, else this machine's.
    python = task.get("python") or os.environ.get("GATE_PYTHON", "")
    if "{python}" in text and not python:
        raise SystemExit(
            f"task {task['name']!r} needs an interpreter with the seed's test dependencies: "
            "set GATE_PYTHON"
        )
    spec = text.replace("{python}", python)
    spec_g = importlib.util.spec_from_file_location("grade_" + name, folder / task["grader"])
    grader = importlib.util.module_from_spec(spec_g)
    spec_g.loader.exec_module(grader)
    return folder, task, spec, grader


def seed(folder, task, product):
    """A clone of the task's seed at `base` that names nothing outside it. Arms are not sandboxed
    and the task folder holds the oracle: the clone is made from a temporary copy of the bundle,
    and its reflog (which records the clone's source) is dropped."""
    with tempfile.TemporaryDirectory(prefix="gate-seed-") as temp:
        bundle = Path(temp) / "seed.bundle"
        shutil.copyfile(folder / task["seed"], bundle)
        subprocess.run(["git", "clone", "-q", str(bundle), str(product)], check=True)
    subprocess.run(["git", "checkout", "-q", "-B", "main", task["base"]], cwd=product, check=True)
    for key, value in (("user.name", "Benchmark"), ("user.email", "bench@localhost")):
        subprocess.run(["git", "config", key, value], cwd=product, check=True)
    subprocess.run(["git", "remote", "remove", "origin"], cwd=product, check=True)
    shutil.rmtree(product / ".git" / "logs", ignore_errors=True)


def harness_results(product):
    git = product / ".git" / "myharness" / "tasks"
    return sorted(git.glob("*/result.json")) if git.is_dir() else []


def is_worker(pid, task):
    """A live Harness worker for `task`: a stale pid file may name a process that reused it."""
    try:
        os.kill(pid, 0)
        command = subprocess.run(
            ["ps", "-o", "command=", "-p", str(pid)], capture_output=True, text=True, timeout=10
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return False
    return "harness.core run" in command and f" {task} " in f"{command} "


def workers(product):
    """Process groups of Harness workers running for this arm (each runs in its own group)."""
    pids = []
    for path in (product / ".git/myharness/tasks").glob("*/worker.pid"):
        try:
            pid = int(path.read_text())
        except (OSError, ValueError):
            continue
        if is_worker(pid, path.parent.name):  # never a process that reused a stale pid
            pids.append(pid)
    return pids


def tree(pid):
    """`pid` and every process below it: agents a worker starts may run in their own groups."""
    try:
        table = subprocess.run(
            ["ps", "-A", "-o", "pid=,ppid="], capture_output=True, text=True, timeout=10
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return [pid]
    children = {}
    for row in table.split("\n"):
        if len(row.split()) == 2:
            child, parent = map(int, row.split())
            children.setdefault(parent, []).append(child)
    found, todo = [], [pid]
    while todo:
        current = todo.pop()
        found.append(current)
        todo += children.get(current, [])
    return found


def stop_all(proc, product, sig=signal.SIGTERM, pids=None):
    """Signal the session's turn and every worker, with everything they started. Returns the
    processes signalled, so a later SIGKILL reaches them even after their parents are gone."""
    if pids is None:
        roots = ([proc.pid] if proc and proc.poll() is None else []) + workers(product)
        pids = [p for root in roots for p in tree(root)]
    for pid in pids:
        for kill in (os.killpg, os.kill):
            try:
                kill(pid, sig)
            except OSError:
                pass
    return pids


class Watch(threading.Thread):
    """Poll the arm's transcripts; stop the running turn once the arm passes its budget."""

    def __init__(self, root, start, budget, home):
        super().__init__(daemon=True)
        self.root, self.start_at, self.budget, self.home = root, start, budget, home
        self.proc = None
        self.over = None
        self.done = threading.Event()
        self.peak = 0

    def run(self):
        while not self.done.wait(2.0):
            elapsed = time.time() - self.start_at
            tokens = meter.measure(self.root, self.start_at - 5, home=self.home, quick=True)[
                "tokens"
            ]
            self.peak = max(self.peak, tokens)
            if self.budget and not self.over:
                if tokens > self.budget["tokens"]:
                    self.over = dict(reason="tokens", tokens=tokens, seconds=round(elapsed, 1))
                elif elapsed > self.budget["seconds"]:
                    self.over = dict(reason="time", tokens=tokens, seconds=round(elapsed, 1))
                if self.over:
                    stop_all(self.proc, self.root / "product")


def run_arm(name, out, folder, task, first, argv, env, home, budget=None, harness=False):
    """Run one arm and move it to `out/name`. The arm works in a fresh temporary directory outside
    the run dir, so nothing of the other arm, the task folder or the run's records is in it or on
    its path, and the run dir is closed (mode 000) while it runs, wherever it lives. The arm's
    product and evidence move into the run dir once it is done."""
    workspace = Path(tempfile.mkdtemp(prefix="gate-arm-"))
    mode = stat.S_IMODE(out.stat().st_mode)
    print(
        f"gate: the {name} arm works in {workspace}; {out} is closed (mode 000) until it ends",
        file=sys.stderr,
    )
    out.chmod(0)
    try:
        record = _run_arm(name, workspace, folder, task, first, argv, env, home, budget, harness)
    except BaseException:
        _land(out, mode, workspace, name, raise_error=False)  # the arm's own error goes on
        raise
    _land(out, mode, workspace, name, raise_error=True)
    return record


def _land(out, mode, workspace, name, raise_error):
    """Reopen the run dir, then move the arm's workspace into it. A failed move names the
    workspace, where the arm's evidence stays."""
    out.chmod(mode)
    try:
        shutil.move(str(workspace), str(out / name))
    except OSError as exc:
        print(
            f"gate: could not move the {name} arm into {out} ({exc}); it stays in {workspace}",
            file=sys.stderr,
        )
        if raise_error:
            raise


class Interrupted(BaseException):
    """SIGTERM or SIGHUP reached the gate: it unwinds, so each arm is stopped, the run dir
    reopened and the arm's workspace moved into it."""


@contextmanager
def interruptible():
    def stop(signum, frame):
        raise Interrupted(signal.Signals(signum).name)

    previous = {s: signal.signal(s, stop) for s in (signal.SIGTERM, signal.SIGHUP)}
    try:
        yield
    finally:
        for s, handler in previous.items():
            signal.signal(s, handler)


def _run_arm(name, arm, folder, task, first, argv, env, home, budget, harness):
    product = arm / "product"
    seed(folder, task, product)
    start = time.time()
    watch = Watch(arm, start, budget, home)
    watch.start()
    session = None
    turns = []
    prompt = first
    try:
        for turn in range(MAX_TURNS if harness else 1):
            args = argv + (["--resume", session] if session else [])
            began = time.time()
            with (
                (arm / f"turn{turn}.json").open("w") as stdout,
                (arm / f"turn{turn}.err").open("w") as stderr,
            ):
                proc = subprocess.Popen(
                    args,
                    cwd=product,
                    env=env,
                    stdin=subprocess.PIPE,
                    stdout=stdout,
                    stderr=stderr,
                    text=True,
                    start_new_session=True,
                )
                watch.proc = proc
                try:
                    proc.communicate(prompt, timeout=3600)
                except subprocess.TimeoutExpired:
                    os.killpg(proc.pid, signal.SIGKILL)
                    proc.wait()
            try:
                result = json.loads((arm / f"turn{turn}.json").read_text())
            except ValueError:
                result = {}
            session = result.get("session_id") or session
            turns.append(
                dict(
                    turn=turn,
                    seconds=round(time.time() - began, 1),
                    rc=proc.returncode,
                    subtype=result.get("subtype"),
                    is_error=result.get("is_error"),
                    result=(result.get("result") or "")[:4000],
                )
            )
            if watch.over or proc.returncode or not harness or harness_results(product):
                break
            prompt = REPLY
        # A detached Harness worker may outlive the session's last turn: the arm ends with it.
        while workers(product) and not watch.over and time.time() - start < 3600:
            time.sleep(2)
        if workers(product):  # over budget or past the hour: nothing may edit the product now
            pids = stop_all(None, product)
            deadline = time.time() + 30
            while workers(product) and time.time() < deadline:
                time.sleep(1)
            stop_all(None, product, signal.SIGKILL, pids)
    except BaseException:
        # the gate is stopping: so is the arm, before its workspace moves
        pids = stop_all(watch.proc, product)
        time.sleep(1)
        stop_all(None, product, signal.SIGKILL, pids)
        watch.done.set()
        raise
    end = time.time()
    watch.done.set()
    watch.join()
    subprocess.run(["git", "add", "-A"], cwd=product, check=True)
    if subprocess.run(["git", "diff", "--cached", "--quiet"], cwd=product).returncode:
        subprocess.run(["git", "commit", "-qm", "Delivery"], cwd=product, check=True)
    commit = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=product, text=True).strip()
    files = meter.claude_files(home / ".claude/projects", arm, start - 5)
    raw = arm / "raw"
    raw.mkdir()
    for path in files:
        target = raw / path.relative_to(home / ".claude/projects")
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, target)
    rows = meter.claude_usage(files)
    usage = meter.summary(rows)
    record = dict(
        arm=name,
        workspace=str(arm),
        seconds=round(end - start, 1),
        tokens=usage["tokens"],
        usage=usage,
        turns=turns,
        stopped=watch.over,
        commit=commit,
        delivered=commit != task["base"],
        contexts=contexts(rows),
    )
    for path in harness_results(product):
        record.setdefault("harness_results", []).append(json.loads(path.read_bytes()))
    (arm / "arm.json").write_text(json.dumps(record, indent=2))
    return record


def contexts(rows):
    """Per session: calls, tokens, and the context size of each call in order."""
    by = {}
    for r in sorted(rows, key=lambda r: r.get("at") or ""):
        s = by.setdefault(r["session"], dict(model=r["model"], calls=0, tokens=0, context=[]))
        s["calls"] += 1
        s["tokens"] += sum(r[k] for k in meter.CLAUDE_PARTS)
        s["context"].append(
            r["input_tokens"] + r["cache_creation_input_tokens"] + r["cache_read_input_tokens"]
        )
    return by


def grade_arm(out, name, folder, task, grader):
    arm = out / name
    record = json.loads((arm / "arm.json").read_bytes())
    if not record["delivered"]:
        record["quality"] = dict(score=None, reason="nothing delivered")
    else:
        with oracle.frozen(arm / "product", record["commit"]) as tree:
            record["quality"] = grader.grade(tree, task, oracle)
        score = record["quality"].get("score")
        if task.get("reference") and isinstance(score, dict):
            try:
                slop = slop_score.compare(
                    arm / "product", task["base"], record["commit"], folder / task["reference"]
                )
            except (subprocess.CalledProcessError, OSError, ValueError) as exc:
                # A grading failure is no comparison, never a crash of the gate.
                record["quality"]["slop_error"] = str(getattr(exc, "stderr", "") or exc)[-2000:]
                score["slop"] = None
            else:
                record["quality"]["slop"] = slop
                score["slop"] = slop["score"]
    (arm / "arm.json").write_text(json.dumps(record, indent=2))
    return record


def _sides(h, d, lower, keys):
    """Per compared category: (harness, direct) with higher better. A category in `lower` that
    either side lacks or left ungraded (None) is no comparison, and so is `slop` when the arms
    differ on `cause` or `risk`."""
    pairs = {}
    decided = any((h.get(k) or 0) != (d.get(k) or 0) for k in SLOP_DEFERS_TO if k in h or k in d)
    for k in sorted(set(keys) if keys is not None else set(h) | set(d)):
        if k == "slop" and decided:
            continue
        if k in lower:
            if h.get(k) is None or d.get(k) is None:
                continue
            margin = SLOP_MARGIN if k == "slop" else 0
            pairs[k] = (-h[k], -d[k], margin)
        else:
            pairs[k] = (h.get(k) or 0, d.get(k) or 0, 0)
    return pairs


def better(h, d, lower=("slop",), keys=None):
    """The harness delivery is clearly better: no grading category worse, at least one better.
    `keys` limits the categories compared; those in `lower` are lower-is-better (`cause` and
    `risk` are ordinary higher-is-better categories)."""
    if not h:
        return False
    if not d:  # the direct arm delivered nothing gradable
        wanted = set(keys) if keys is not None else set(h)
        return any((h.get(k) or 0) > 0 for k in wanted if k not in lower)
    pairs = _sides(h, d, lower, keys).values()
    worse = any(a < b - m for a, b, m in pairs)
    return not worse and any(a > b + m for a, b, m in pairs)


def outcome(h, d, lower=("slop",), keys=None):
    """`better`, `worse` (any compared category worse, or nothing delivered) or `equal`."""
    if better(h, d, lower, keys):
        return "better"
    if not h:
        return "equal" if not d else "worse"
    if not d:
        return "equal"
    worse = any(a < b - m for a, b, m in _sides(h, d, lower, keys).values())
    return "worse" if worse else "equal"


def verdict(out):
    d = json.loads((out / "direct/arm.json").read_bytes())
    h = (
        json.loads((out / "harness/arm.json").read_bytes())
        if (out / "harness/arm.json").exists()
        else None
    )
    setup = json.loads((out / "setup.json").read_bytes()) if (out / "setup.json").exists() else {}
    task = setup.get("task") or {}
    name, role = task.get("name") or out.name, task.get("role", "compare")
    if h is None:
        return dict(task=name, role=role, direct=d, harness=None, gate="INCOMPLETE")
    ratio = dict(
        tokens=round(h["tokens"] / max(d["tokens"], 1), 2),
        seconds=round(h["seconds"] / max(d["seconds"], 1), 2),
    )
    ds, hs = (d.get("quality") or {}).get("score"), (h.get("quality") or {}).get("score")
    if role == "regression":
        # A no-regression check: Harness must pass acceptance itself. It is never the clear win.
        result = "equal" if (hs or {}).get("acceptance") else "worse"
    else:
        result = outcome(hs, ds)
    within = not h["stopped"] and ratio["tokens"] < LIMIT and ratio["seconds"] < LIMIT
    # A compare task passes on its own only when Harness is clearly better; a regression task
    # when it is not worse.
    passed = within and (result == "equal" if role == "regression" else result == "better")
    gate = "PASS" if passed else "FAIL"
    return dict(
        task=name,
        role=role,
        outcome=result,
        within_budget=within,
        ratio=ratio,
        direct_score=ds,
        harness_score=hs,
        stopped=h["stopped"],
        clearly_better=result == "better",
        # A run without the live stop measures the full cost; it is never a gate pass.
        gate=f"DIAGNOSTIC (would {gate})" if setup.get("diagnostic") else gate,
    )


def report(out):
    v = verdict(out)
    (out / "gate.json").write_text(json.dumps(v, indent=2))
    print(json.dumps(v, indent=2))
    return v


def task_names():
    """Every benchmark task: the folders under `tasks/` with a task.json."""
    return sorted(p.parent.name for p in (HERE / "tasks").glob("*/task.json"))


def summary(runs, tasks=None):
    """The overall gate over one counted run per task (each run dir's `gate.json`; diagnostic runs
    are left out). Every task in `tasks` (default: all of `tasks/`) needs one. Harness must be
    clearly better on at least one task, worse on none, and within 2x tokens and time on every
    task."""
    rows = {}
    for run in map(Path, runs):
        try:
            v = json.loads((run / "gate.json").read_bytes())
        except (OSError, ValueError) as exc:
            setup = run / "setup.json"
            name = run.name
            if setup.exists():
                name = (json.loads(setup.read_bytes()).get("task") or {}).get("name") or name
            rows[name] = dict(run=str(run), outcome=None, within_budget=False, error=str(exc))
            continue
        if v["gate"].startswith("DIAGNOSTIC"):
            continue
        name = v.get("task") or run.name
        if name in rows:
            raise SystemExit(f"two runs for task {name!r}: give one run per task")
        rows[name] = dict(
            run=str(run),
            role=v.get("role", "compare"),
            outcome=v.get("outcome"),
            within_budget=bool(v.get("within_budget")),
            ratio=v.get("ratio"),
            gate=v["gate"],
        )
    for name in task_names() if tasks is None else tasks:
        rows.setdefault(
            name, dict(run=None, outcome=None, within_budget=False, error="no counted run")
        )
    passed = (
        bool(rows)
        and all(t["within_budget"] and t["outcome"] in ("better", "equal") for t in rows.values())
        and any(t["outcome"] == "better" for t in rows.values())
    )
    return dict(tasks=rows, gate="PASS" if passed else "FAIL")


def main(argv=None):
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = parser.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("--task", required=True)
    r.add_argument("--out", type=Path, required=True)
    r.add_argument(
        "--direct-from", type=Path, help="reuse a finished direct arm instead of running it"
    )
    r.add_argument(
        "--no-stop",
        action="store_true",
        help="diagnostic: let the harness arm finish past the budget (never a gate pass)",
    )
    r.add_argument("--plugin", type=Path, default=PLUGIN)
    r.add_argument("--claude", default="claude")
    r.add_argument("--home", type=Path, default=Path.home())
    p = sub.add_parser("report")
    p.add_argument("out", type=Path)
    s = sub.add_parser("summary", help="the overall gate over one run dir per task")
    s.add_argument("runs", type=Path, nargs="+")
    s.add_argument("--tasks", help="comma-separated task names (default: every task in tasks/)")
    args = parser.parse_args(argv)
    if args.cmd == "report":
        return 0 if report(args.out)["gate"] == "PASS" else 1
    if args.cmd == "summary":
        result = summary(args.runs, args.tasks.split(",") if args.tasks else None)
        print(json.dumps(result, indent=2))
        return 0 if result["gate"] == "PASS" else 1
    with interruptible():
        return run_gate(args)


def run_gate(args):
    folder, task, spec, grader = load_task(args.task)
    out = args.out.resolve()
    out.mkdir(parents=True)
    env = {
        k: v
        for k, v in os.environ.items()
        if k not in SECRETS and not k.startswith("CLAUDE_CODE_USE_")
    }
    posture = user_posture(args.home)
    # While an arm runs, nothing it can reach names the task folder (which holds the oracle) or
    # holds a grade: the plugin runs from a copy outside this repository, the setup record is
    # written and both arms are graded only after both arms are done.
    with tempfile.TemporaryDirectory(prefix="gate-plugin-") as temp:
        plugin = Path(temp) / args.plugin.resolve().name
        shutil.copytree(args.plugin.resolve(), plugin, symlinks=True)
        direct_argv = host_argv(args.claude, None, posture)
        harness_argv = host_argv(args.claude, plugin, posture)
        if args.direct_from:
            shutil.copytree(args.direct_from.resolve() / "direct", out / "direct", symlinks=True)
            shutil.rmtree(out / "direct/product/.git/logs", ignore_errors=True)
            direct = json.loads((out / "direct/arm.json").read_bytes())
            direct.pop("quality", None)
            (out / "direct/arm.json").write_text(json.dumps(direct, indent=2))
        else:
            direct = run_arm("direct", out, folder, task, spec, direct_argv, env, args.home)
        budget = dict(tokens=LIMIT * direct["tokens"], seconds=LIMIT * direct["seconds"])
        run_arm(
            "harness",
            out,
            folder,
            task,
            "/myharness:harness " + spec,
            harness_argv,
            env,
            args.home,
            budget=None if args.no_stop else budget,
            harness=True,
        )
    setup = dict(
        task=task,
        spec=spec,
        direct=direct_argv,
        harness=harness_argv,
        plugin=str(args.plugin.resolve()),
        limit=LIMIT,
        diagnostic=args.no_stop,
    )
    (out / "setup.json").write_text(json.dumps(setup, indent=2))
    grade_arm(out, "direct", folder, task, grader)
    grade_arm(out, "harness", folder, task, grader)
    return 0 if report(out)["gate"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
