"""Benchmark gate: plain direct use against /harness, through the real entry point.

    python3 benchmarks/gate/gate.py run --task inventory --out DIR [--direct-from DIR]
    python3 benchmarks/gate/gate.py report DIR
    python3 benchmarks/gate/gate.py summary DIR... [--record]

Both arms run the host CLI with the same environment: the user's sign-in, model, effort and
permission mode, the plugin under test, and no user instructions, user plugins or MCP servers. The
direct arm is one session given the spec, with nothing else (the owner's denominator). The
harness arm starts with `/myharness:harness <spec>` and gets one fixed developer reply per question.

The direct arm runs first. The harness arm always runs to its end. The target the report checks
(owner, 2026-12-08): under 2x direct tokens, and under 10x direct wall time, both counted without
the harness arm's interview and planning (its outer session up to the launch of `harness run`),
which are reported apart. Neither is a reason to stop the arm. Its transcripts, stage
breakdown and grade are kept, so a miss can be diagnosed without running it again.

A task's `role` decides what counts. A `compare` task (the default) compares every grading
category, with the slop score against the task's reference fix lower-is-better. A `regression`
task compares only `acceptance`: it must not get worse. The overall gate (`summary`) passes when
Harness is clearly better on at least one task, worse on none, and within the target on every
task.

Before any arm runs, the grader's image and the interpreter the spec names must exist. A grade
whose container produced no result is `ungraded`, never a score. A harness arm whose tool calls
read other sessions' transcripts, the run dir, the task folder or the other arm is `contaminated`
and not counted.

A task that follows an earlier one (`after`) ships what Harness learned there (`memory`): the
harness arm's store is given it before the arm starts, the direct arm never is, and the report
says how much was given and recalled (see `memory.py`).

`report` and `summary` show what Harness itself concluded in its arm beside the grade
(`harness_result`: its status, the reviewer's verdict, the rounds and the note codes), so an
approval with a worse grade is visible. `summary --record` adds the counted runs to HISTORY.md,
one row per run: codes, scores and ratios only, never a path or the request.
"""

import argparse
import importlib.util
import json
import os
import re
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
from collections import Counter
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from statistics import median

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import memory  # noqa: E402
import meter  # noqa: E402
import oracle  # noqa: E402
import slop_score  # noqa: E402

REPO = HERE.parents[1]
PLUGIN = REPO / "plugins/myharness"
# The target (owner, 2026-12-08): tokens are the binding cost; time may run long while tokens hold.
TOKEN_LIMIT = 2.0
TIME_LIMIT = 10.0
# The outer session's call that launches the run ends its interview and planning.
LAUNCH = re.compile(r"harness[\"']?\s+run\b")
# Comments alone move the slop score by at most 1/7 (their excess is clamped to [0, 1], of seven
# measures): a slop difference decides only above this margin.
SLOP_MARGIN = 0.2
# A difference on these decides before slop: a cause fix is not beaten by a smaller symptom patch.
# A task names its own in `decides` when its grader calls them otherwise.
DECIDES = ("cause", "risk")
# Tool calls in a transcript: Claude's `tool_use`, Codex's function calls.
TOOL_CALLS = ("tool_use", "function_call", "custom_tool_call")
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


def plugin_version(plugin):
    """The version the plugin under test names in the manifest the host loads, or None when it
    names none."""
    try:
        return json.loads((Path(plugin) / ".claude-plugin/plugin.json").read_bytes()).get("version")
    except (OSError, ValueError, AttributeError):
        return None


def load_task(name):
    folder = Path(name) if Path(name).is_dir() else HERE / "tasks" / name
    task = json.loads((folder / "task.json").read_bytes())
    text = (folder / task["spec"]).read_text()
    # The interpreter the arms run the seed's tests with: the task's own, else this machine's.
    python = task.get("python") or os.environ.get("GATE_PYTHON", "")
    if "{python}" in text and not python:
        raise SystemExit(
            f"task {task['name']!r} needs an interpreter with the seed's test dependencies and "
            "has no 'python' key: set GATE_PYTHON"
        )
    spec = text.replace("{python}", python)
    spec_g = importlib.util.spec_from_file_location("grade_" + name, folder / task["grader"])
    grader = importlib.util.module_from_spec(spec_g)
    spec_g.loader.exec_module(grader)
    return folder, task, spec, grader


def preflight(folder, task):
    """Before any arm runs: the grader's image exists, and so does the interpreter the spec names.
    A run that cannot be graded would spend both arms for nothing."""
    name = task["name"]
    if image := task.get("image"):
        try:
            proc = subprocess.run(
                ["docker", "image", "inspect", image], capture_output=True, text=True, timeout=60
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise SystemExit(
                f"task {name!r}: cannot check the grader's image {image!r} with docker: {exc}"
            ) from None
        if proc.returncode:
            raise SystemExit(
                f"task {name!r}: the grader's image {image!r} is not available to docker "
                f"({proc.stderr.strip()[-300:]}); build or pull it, or fix the task's 'image' key"
            )
    if "{python}" in (folder / task["spec"]).read_text():
        if task.get("python"):
            python, source = task["python"], "the task's 'python' key"
        else:
            python, source = os.environ.get("GATE_PYTHON", ""), "GATE_PYTHON (no 'python' key)"
        if not (os.path.isfile(python) and os.access(python, os.X_OK)):
            raise SystemExit(
                f"task {name!r}: {source} names {python!r}, which is not an executable file; "
                "give an interpreter with the seed's test dependencies"
            )
    try:
        memory.load(folder, task)
    except ValueError as exc:
        raise SystemExit(f"task {name!r}: {exc}") from None


def import_memory(folder, task, plugin, product):
    """Give `product`'s Harness store the memory a follow-up task ships, written by the plugin
    under test itself. Returns the rows written, or None for a task that ships none."""
    runs = memory.load(folder, task)
    if runs is None:
        return None
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    # The interpreter the plugin's own launcher picks: Harness may need a newer one than the gate.
    check = dict(env, MYHARNESS_HARNESS_CHECK_ONLY="1")
    launcher = [sys.executable, str(plugin / "scripts/harness")]
    python = subprocess.run(launcher, env=check, capture_output=True, text=True)
    proc = subprocess.run(
        [python.stdout.strip() or sys.executable, str(HERE / "memory.py"), str(product)],
        input=json.dumps(dict(runs=runs)),
        env=dict(env, PYTHONPATH=str(plugin / "vendor/harness")),
        capture_output=True,
        text=True,
    )
    if proc.returncode or not int(proc.stdout):
        raise SystemExit(
            f"task {task['name']!r}: {task['memory']} could not be remembered: "
            f"{(python.stderr + proc.stderr).strip()[-600:] or 'no row was written'}"
        )
    return int(proc.stdout)


def rehearse_memory(folder, task, plugin):
    """Before any arm runs: the shipped memory can be written into a clone of the seed."""
    if task.get("after"):
        with tempfile.TemporaryDirectory(prefix="gate-memory-") as temp:
            seed(folder, task, Path(temp) / "product")
            import_memory(folder, task, plugin, Path(temp) / "product")


def arm_env(environ):
    """What both arms get of `environ`: no credentials the host would prefer to the user's sign-in,
    and nothing that names this repository (OLDPWD, VIRTUAL_ENV, a variable or PATH entry under
    the repository or its .venv). Each arm's PWD is set to its own product."""
    roots = {str(REPO), str(REPO.resolve())}
    venv = environ.get("VIRTUAL_ENV")
    if venv:
        roots |= {venv, str(Path(venv).resolve())}
    names = lambda value: any(root in value for root in roots)  # noqa: E731
    env = {
        k: v
        for k, v in environ.items()
        if k not in SECRETS
        and not k.startswith("CLAUDE_CODE_USE_")
        and k not in ("PWD", "OLDPWD", "VIRTUAL_ENV")
        and (k == "PATH" or not names(v))
    }
    entries = environ.get("PATH", "").split(os.pathsep)
    env["PATH"] = os.pathsep.join(p for p in entries if p and not names(p))
    return env


def needles(run_dir, task_folder, *workspaces):
    """What a harness arm's tool calls must never name: other sessions' transcripts, the run dir,
    the task folder and the other arm's workspace, each as given and resolved."""
    found = {".claude/projects"}
    for path in (run_dir, task_folder, *workspaces):
        if path:
            found |= {str(path), str(Path(path).resolve())}
    return sorted(found)


def _calls(entry):
    if isinstance(entry, dict):
        if entry.get("type") in TOOL_CALLS:
            yield entry
            return
        for value in entry.values():
            yield from _calls(value)
    elif isinstance(entry, list):
        for value in entry:
            yield from _calls(value)


def contamination(raw, names):
    """Tool calls in the transcripts under `raw` that name one of `names`: one hit per call, with
    the longest name it matched. What the model only wrote in text is not a read, and neither is
    a call on the arm's own sessions: `raw/<project folder>/` keeps the transcripts of the project
    folder the arm ran in, and `.claude/projects/<that folder>` is where its own tool output is
    spilled for it to read back (a large result), never another session's."""
    raw = Path(raw)
    hits = []
    for path in sorted(raw.rglob("*.jsonl")) if raw.is_dir() else []:
        own = f".claude/projects/{path.relative_to(raw).parts[0]}"
        for number, line in enumerate(path.read_text(errors="replace").splitlines(), 1):
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            for call in _calls(entry):
                text = json.dumps(call.get("input", call.get("arguments")), ensure_ascii=False)
                text = text.replace(own + "/", " ")
                if matched := [n for n in names if n in text]:
                    hits.append(
                        dict(
                            file=str(path.relative_to(raw)),
                            line=number,
                            needle=max(matched, key=len),
                            call=text[:300],
                        )
                    )
    return hits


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


def run_arm(name, out, folder, task, first, argv, env, home, plugin=None):
    """Run one arm and move it to `out/name`. The arm works in a fresh temporary directory outside
    the run dir, so nothing of the other arm, the task folder or the run's records is in it or on
    its path, and the run dir is closed (mode 000) while it runs, wherever it lives. The arm's
    product and evidence move into the run dir once it is done. The harness arm is the one given
    the `plugin` under test."""
    workspace = Path(tempfile.mkdtemp(prefix="gate-arm-"))
    mode = stat.S_IMODE(out.stat().st_mode)
    print(
        f"gate: the {name} arm works in {workspace}; {out} is closed (mode 000) until it ends",
        file=sys.stderr,
    )
    out.chmod(0)
    try:
        record = _run_arm(name, workspace, folder, task, first, argv, env, home, plugin)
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


def _run_arm(name, arm, folder, task, first, argv, env, home, plugin):
    harness = plugin is not None
    product = arm / "product"
    env = dict(env, PWD=str(product))
    seed(folder, task, product)
    remembered = import_memory(folder, task, plugin, product) if harness else None
    start = time.time()
    proc = None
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
            if proc.returncode or not harness or harness_results(product):
                break
            prompt = REPLY
        # A detached Harness worker may outlive the session's last turn: the arm ends with it.
        while workers(product) and time.time() - start < 3600:
            time.sleep(2)
        if workers(product):  # past the hour, a hung worker: nothing may edit the product now
            pids = stop_all(None, product)
            deadline = time.time() + 30
            while workers(product) and time.time() < deadline:
                time.sleep(1)
            stop_all(None, product, signal.SIGKILL, pids)
    except BaseException:
        # the gate is stopping: so is the arm, before its workspace moves
        pids = stop_all(proc, product)
        time.sleep(1)
        stop_all(None, product, signal.SIGKILL, pids)
        raise
    end = time.time()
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
        commit=commit,
        delivered=commit != task["base"],
        contexts=contexts(rows),
    )
    if harness:
        record["interview"] = interview(raw)
        if remembered is not None:
            record["memory"] = dict(after=task["after"], imported=remembered)
    for path in harness_results(product):
        record.setdefault("harness_results", []).append(json.loads(path.read_bytes()))
    (arm / "arm.json").write_text(json.dumps(record, indent=2))
    return record


def interview(raw):
    """The harness arm's interview and planning, {seconds, tokens}: its outer session (the one the
    `/myharness:harness` command started) from that prompt to the call that launches `harness run`,
    that call included, across resumed turns. The time is all of it. The tokens leave out the first
    call's context, the base load every session pays (the direct arm pays it too and keeps it), so
    only the interview's own work is left out. Zero when no launch is found, so nothing is left out
    by mistake."""
    for path in sorted(Path(raw).rglob("*.jsonl")):
        start, used, base = None, {}, None
        for entry in meter._lines(path):
            message = entry.get("message") or {}
            if start is None:
                content = message.get("content")
                if (
                    entry.get("type") == "user"
                    and isinstance(content, str)
                    and content.lstrip().startswith("<command-")
                    and "/myharness:harness" in content[:400]
                ):
                    start = entry.get("timestamp")
                continue
            if message.get("role") != "assistant" or not message.get("id"):
                continue
            usage = message.get("usage") or {}
            used[message["id"]] = sum(int(usage.get(k) or 0) for k in meter.CLAUDE_PARTS)
            if base is None:
                base = sum(
                    int(usage.get(k) or 0) for k in meter.CLAUDE_PARTS if k != "output_tokens"
                )
            launch = [
                b
                for b in message.get("content") or []
                if isinstance(b, dict)
                and b.get("type") == "tool_use"
                and LAUNCH.search(" ".join(map(str, (b.get("input") or {}).values())))
            ]
            if launch and entry.get("timestamp") and start:
                seconds = _at(entry["timestamp"]) - _at(start)
                tokens = sum(used.values()) - (base or 0)
                return dict(seconds=round(max(seconds, 0.0), 1), tokens=max(tokens, 0))
    return dict(seconds=0.0, tokens=0)


def _at(stamp):
    return datetime.fromisoformat(stamp.replace("Z", "+00:00")).timestamp()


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
        with oracle.recording() as failed, oracle.frozen(arm / "product", record["commit"]) as tree:
            record["quality"] = grader.grade(tree, task, oracle)
        if failed:  # a container run produced no result: the grade is no grade
            record["quality"].update(score=None, ungraded=failed)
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


def _sides(h, d, lower, decides):
    """Per compared category: (harness, direct) with higher better. A category in `lower` that
    either side lacks or left ungraded (None) is no comparison. `slop` is compared only when both
    deliveries pass `acceptance` and the arms are equal on every category in `decides`."""
    pairs = {}
    decided = any((h.get(k) or 0) != (d.get(k) or 0) for k in decides if k in h or k in d)
    slop = not decided and bool(h.get("acceptance")) and bool(d.get("acceptance"))
    for k in sorted(set(h) | set(d)):
        if k == "slop" and not slop:
            continue
        if k in lower:
            if h.get(k) is None or d.get(k) is None:
                continue
            margin = SLOP_MARGIN if k == "slop" else 0
            pairs[k] = (-h[k], -d[k], margin)
        else:
            pairs[k] = (h.get(k) or 0, d.get(k) or 0, 0)
    return pairs


def better(h, d, lower=("slop",), decides=DECIDES):
    """The harness delivery is clearly better: no grading category worse, at least one better.
    Those in `lower` are lower-is-better; the others, `decides` included, higher-is-better."""
    if not h:
        return False
    if not d:  # the direct arm delivered nothing gradable
        return any((h.get(k) or 0) > 0 for k in h if k not in lower)
    pairs = _sides(h, d, lower, decides).values()
    worse = any(a < b - m for a, b, m in pairs)
    return not worse and any(a > b + m for a, b, m in pairs)


def outcome(h, d, lower=("slop",), decides=DECIDES):
    """`better`, `worse` (any compared category worse, or nothing delivered) or `equal`."""
    if better(h, d, lower, decides):
        return "better"
    if not h:
        return "equal" if not d else "worse"
    if not d:
        return "equal"
    worse = any(a < b - m for a, b, m in _sides(h, d, lower, decides).values())
    return "worse" if worse else "equal"


def harness_result(record):
    """What Harness itself concluded in its arm, to read beside the grade: the status of the last
    task it ran, its reviewer's verdict, the writer's rounds, and the codes of its notes and of the
    stop that ended it. Codes and counts only, never a note's text. Every value is None when the
    arm kept no Harness result: an older run, or a session that never finished `harness run`."""
    results = [r for r in (record or {}).get("harness_results") or [] if isinstance(r, dict)]
    if not results:
        return dict(status=None, verdict=None, rounds=None, notes=None)
    last = results[-1]
    coded = [*(last.get("notes") or []), last.get("stop")]
    return dict(
        status=last.get("status"),
        verdict=last.get("review"),
        rounds=last.get("rounds", last.get("round")),
        notes=sorted(
            {n["code"] for n in coded if isinstance(n, dict) and isinstance(n.get("code"), str)}
        ),
    )


def memory_result(record):
    """What memory a follow-up task's harness arm had: the earlier task, the rows its store was
    given, and `recalled`, the rows of earlier tasks Harness found for its writer's packet and for
    each review's, from its last receipt (None without one). A packet's size limit may still leave
    some of those out. None for a task that ships no memory."""
    given = (record or {}).get("memory")
    if not given:
        return None
    results = [r for r in record.get("harness_results") or [] if isinstance(r, dict)]
    context = (results[-1].get("context") if results else None) or {}
    recalled = dict(
        writer=(context.get("writer") or {}).get("memory"),
        reviews=[(stats or {}).get("memory") for stats in context.get("reviewers") or []],
    )
    return dict(given, recalled=recalled if context else None)


def _read(path):
    """A JSON record, or None when it is missing or cannot be read."""
    try:
        return json.loads(path.read_bytes())
    except (OSError, ValueError):
        return None


def reported_result(run, v):
    """A reported run's Harness result. A report written before reports carried it (an older kept
    run) has none: it is read from the arm record the run keeps."""
    if "harness_result" in v:
        return v["harness_result"]
    return harness_result(_read(Path(run) / "harness/arm.json"))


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
    if h is None and setup.get("pilot"):
        return dict(task=name, role=role, direct=d, harness=None, gate="PILOT (direct arm only)")
    if h is None:
        return dict(task=name, role=role, direct=d, harness=None, gate="INCOMPLETE")
    # Interview and planning are reported apart and not counted against the target.
    # Measured from the transcripts when they are kept, so a re-report uses the current rule.
    raw = out / "harness/raw"
    spent = interview(raw) if raw.is_dir() else h.get("interview") or interview(raw)
    ratio = dict(
        tokens=round((h["tokens"] - spent["tokens"]) / max(d["tokens"], 1), 2),
        seconds=round((h["seconds"] - spent["seconds"]) / max(d["seconds"], 1), 2),
    )
    total = dict(
        tokens=round(h["tokens"] / max(d["tokens"], 1), 2),
        seconds=round(h["seconds"] / max(d["seconds"], 1), 2),
    )
    ds, hs = (d.get("quality") or {}).get("score"), (h.get("quality") or {}).get("score")
    # A grade whose container produced no result is no grade: the run fails, by name.
    ungraded = {
        arm: q["ungraded"]
        for arm, record in (("direct", d), ("harness", h))
        if (q := record.get("quality") or {}).get("ungraded")
    }
    if ungraded:
        result = "ungraded"
    elif role == "regression":
        # A no-regression check: Harness must pass acceptance itself. It is never the clear win.
        result = "equal" if (hs or {}).get("acceptance") else "worse"
    else:
        result = outcome(hs, ds, decides=task.get("decides") or DECIDES)
    within = ratio["tokens"] < TOKEN_LIMIT and ratio["seconds"] < TIME_LIMIT
    # A compare task passes on its own only when Harness is clearly better; a regression task
    # when it is not worse.
    passed = within and (result == "equal" if role == "regression" else result == "better")
    gate = "PASS" if passed else "FAIL"
    if h.get("contaminated"):
        gate = "CONTAMINATED (not counted)"  # the harness arm read what it must not
    return dict(
        task=name,
        role=role,
        outcome=result,
        within_budget=within,
        ratio=ratio,
        interview=spent,
        ratio_with_interview=total,
        direct_score=ds,
        harness_score=hs,
        harness_result=harness_result(h),
        clearly_better=result == "better",
        gate=gate,
        **(dict(memory=given) if (given := memory_result(h)) else {}),
        **(dict(ungraded=ungraded) if ungraded else {}),
        **(dict(contaminated=h["contaminated"]) if h.get("contaminated") else {}),
    )


def report(out):
    v = verdict(out)
    (out / "gate.json").write_text(json.dumps(v, indent=2))
    print(json.dumps(v, indent=2))
    return v


def task_names():
    """Every benchmark task: the folders under `tasks/` with a task.json."""
    return sorted(p.parent.name for p in (HERE / "tasks").glob("*/task.json"))


def _aggregate_rows(group):
    """Aggregate multiple counted runs of the same task using majority outcome and median ratios."""
    if len(group) == 1:
        return group[0]
    outcomes = Counter(r.get("outcome") for r in group)
    order = {"worse": 0, "equal": 1, "better": 2}
    outcome = sorted(outcomes, key=lambda o: (-outcomes[o], order.get(o, -1)))[0]
    toks = [r["ratio"]["tokens"] for r in group if (r.get("ratio") or {}).get("tokens") is not None]
    secs = [
        r["ratio"]["seconds"] for r in group if (r.get("ratio") or {}).get("seconds") is not None
    ]
    med_ratio = dict(
        tokens=round(median(toks), 3) if toks else None,
        seconds=round(median(secs), 3) if secs else None,
    )
    within = (
        med_ratio["tokens"] is not None
        and med_ratio["seconds"] is not None
        and med_ratio["tokens"] < TOKEN_LIMIT
        and med_ratio["seconds"] < TIME_LIMIT
    )
    return dict(
        runs=[r["run"] for r in group],
        count=len(group),
        role=group[0].get("role", "compare"),
        outcome=outcome,
        within_budget=within,
        ratio=med_ratio,
        gate="PASS" if within and outcome in ("better", "equal") else "FAIL",
        harness_results=[r["harness_result"] for r in group],
        **(dict(memory=[r.get("memory") for r in group]) if group[0].get("memory") else {}),
    )


def summary(runs, tasks=None, aggregate=False):
    """The overall gate over one counted run per task (or aggregated multi-run majority/median
    when `aggregate=True`, #329). Pilot, legacy diagnostic and contaminated runs are not counted."""
    rows, grouped, uncounted = {}, {}, {}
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
        if v["gate"].startswith(("PILOT", "DIAGNOSTIC")):
            continue
        name = v.get("task") or run.name
        if v["gate"].startswith("CONTAMINATED"):
            read = sorted({hit["needle"] for hit in v.get("contaminated") or []})
            uncounted[name] = dict(
                run=str(run),
                outcome="contaminated",
                within_budget=False,
                error=f"contaminated run, not counted: the harness arm read {', '.join(read)}",
            )
            continue
        row = dict(
            run=str(run),
            role=v.get("role", "compare"),
            outcome=v.get("outcome"),
            within_budget=bool(v.get("within_budget")),
            ratio=v.get("ratio"),
            interview=v.get("interview"),
            ratio_with_interview=v.get("ratio_with_interview"),
            gate=v["gate"],
            harness_result=reported_result(run, v),
            **(dict(memory=v["memory"]) if v.get("memory") else {}),
        )
        if v.get("ungraded"):
            arms = " and ".join(sorted(v["ungraded"]))
            row["error"] = f"ungraded: grading produced no result for the {arms} arm"
        if aggregate:
            grouped.setdefault(name, []).append(row)
        else:
            if name in rows:
                raise SystemExit(f"two runs for task {name!r}: give one run per task")
            rows[name] = row
    if aggregate:
        for name, group in grouped.items():
            rows[name] = _aggregate_rows(group)
    for name, row in uncounted.items():
        rows.setdefault(name, row)
    for name in task_names() if tasks is None else tasks:
        rows.setdefault(
            name, dict(run=None, outcome=None, within_budget=False, error="no counted run")
        )
    passed = (
        bool(rows)
        and all(t["within_budget"] and t["outcome"] in ("better", "equal") for t in rows.values())
        # A follow-up's win is what its harness arm was told, so it is never the clear win.
        and any(t["outcome"] == "better" and not t.get("memory") for t in rows.values())
    )
    left_out = sorted(set(task_names()) - set(tasks)) if tasks is not None else []
    return dict(tasks=rows, left_out=left_out, gate="PASS" if passed else "FAIL")


HISTORY = HERE / "HISTORY.md"
COLUMNS = (
    "Date",
    "Version",
    "Task",
    "Role",
    "Outcome",
    "Gate",
    "Direct scores",
    "Harness scores",
    "Tokens",
    "Time",
    "Harness status",
    "Review",
    "Rounds",
    "Notes",
    "Run",
)
# A report whose gate starts with one of these has no result to record: a pilot, a legacy
# diagnostic and a contaminated run are not counted, and an incomplete run has no harness arm.
UNRECORDED = ("PILOT", "DIAGNOSTIC", "CONTAMINATED", "INCOMPLETE")
HISTORY_HEAD = """\
# Gate history

One row per counted gate run, added by
`python3 benchmarks/gate/gate.py summary RUN_DIR... --record` (see `README.md`, "History"). The
command writes the table and keeps the text around it; change a row by recording its run again.

How to read a row:

- It is a single run: one direct arm and one Harness arm, each run once. One run per arm is the
  owner's decision, so a row is one result, not an average.
- Functional results are in separate columns from cost and timing. `Outcome` is Harness's
  delivery against the direct one on the external grader's scores: `better`, `equal` or `worse`
  (`ungraded` when a grade produced no result). `Direct scores` and `Harness scores` are each
  arm's scores on what decides the task: acceptance, the number of the task's cause or risk
  checks it passes, and slop (the reference fix scores 1; lower is better, and a difference under
  0.2 does not decide). A `regression` task is decided by acceptance alone. `Tokens` and `Time`
  are Harness divided by direct, without the Harness arm's interview; the target is under 2× and
  under 10×.
- `Gate` is the run's own gate: within the target, and clearly better on a `compare` task or not
  worse on a `regression` task. An `equal` run of a `compare` task fails its own gate; a release
  passes overall with one clear win, no loss and every task within the target.
- `Harness status`, `Review`, `Rounds` and `Notes` are what Harness itself reported in its arm:
  its status, the reviewer's verdict, the writer's rounds and its note codes. Read them beside
  the grade. `-` means the run kept none.
- `Run` is the name of the run's folder. The raw results stay local (`runs/` is ignored).
"""


def _cell(value):
    """One table cell: `-` for nothing, `pass` or `fail` for a check, no `|` and no line break."""
    if isinstance(value, bool):
        return "pass" if value else "fail"
    if isinstance(value, float):
        return f"{value:g}"
    if isinstance(value, list):
        value = ", ".join(map(str, value))
    text = "" if value is None else " ".join(str(value).split())
    return text.replace("|", "\\|") or "-"


def _deciding(score, role, decides):
    """An arm's scores on what decides its task: acceptance, and for a `compare` task the
    categories that decide before slop, then slop."""
    if not isinstance(score, dict):
        return None
    names = ["acceptance"] if role == "regression" else ["acceptance", *decides, "slop"]
    return ", ".join(f"{k} {_cell(score[k])}" for k in dict.fromkeys(names) if k in score)


def history_row(run, v, date=None, version=None):
    """A counted run as the cells of its history row. The date and the plugin version are the
    run's own, from its setup record; `date` and `version` stand in for a run made before the gate
    kept them. Of the run's files only the task's name and the run folder's name are written:
    never a path, the request or a note's text."""
    run = Path(run).resolve()
    setup = _read(run / "setup.json") or {}
    date, version = setup.get("date") or date, setup.get("version") or version
    lacks = [
        flag
        for flag, value in (("--date YYYY-MM-DD", date), ("--plugin-version X.Y.Z", version))
        if not value
    ]
    if lacks:
        raise SystemExit(
            f"run {run.name!r}: its setup record does not name the day it ran or the plugin's "
            f"version (an older run): give {' and '.join(lacks)}"
        )
    role = v.get("role", "compare")
    decides = (setup.get("task") or {}).get("decides") or DECIDES
    ratio, own = v.get("ratio") or {}, reported_result(run, v) or {}
    times = {k: f"{ratio[k]:.2f}×" for k in ("tokens", "seconds") if ratio.get(k) is not None}
    cells = (
        date,
        version,
        v.get("task") or run.name,
        role,
        v.get("outcome"),
        v["gate"],
        _deciding(v.get("direct_score"), role, decides),
        _deciding(v.get("harness_score"), role, decides),
        times.get("tokens"),
        times.get("seconds"),
        own.get("status"),
        own.get("verdict"),
        own.get("rounds"),
        own.get("notes"),
        run.name,
    )
    return [_cell(c) for c in cells]


def record(runs, history, date=None, version=None):
    """Add the counted runs among `runs` to the history table, one row per run. A run recorded
    again replaces its row (a run is its date, version, task and folder name), and the rows stay
    sorted by date, then task. The text around the table is kept. Returns the rows it added."""
    added = []
    for run in map(Path, runs):
        v = _read(run / "gate.json")
        if v and not v["gate"].startswith(UNRECORDED):
            added.append(history_row(run, v, date, version))
    if not added:
        return added  # nothing counted: the file is left as it is
    kept = history.read_text(encoding="utf-8") if history.exists() else HISTORY_HEAD
    lines = kept.splitlines()
    start = next((i for i, line in enumerate(lines) if line.startswith("|")), len(lines))
    end = next((i for i in range(start, len(lines)) if not lines[i].startswith("|")), len(lines))
    head = lines[:start]
    table = lines[start:end]
    tail = lines[end:]  # text, and any other table, after this one stays as it is
    rows = {}
    for number, line in enumerate(table):
        cells = [c.strip() for c in re.split(r"(?<!\\)\|", line)[1:-1]]
        if len(cells) != len(COLUMNS) or (number == 0 and cells != list(COLUMNS)):
            raise SystemExit(
                f"{history.name}: {line!r} is not a row of the table --record writes "
                f"({', '.join(COLUMNS)}); fix or remove it"
            )
        if number > 1:  # past the header and its rule
            rows[_run_key(cells)] = cells
    rows.update({_run_key(cells): cells for cells in added})
    ordered = sorted(rows.values(), key=lambda c: (c[0], c[2], c[1], c[-1]))
    if head and head[-1].strip():
        head.append("")
    table = [COLUMNS, ["---"] * len(COLUMNS), *ordered]
    text = [*head, *("| " + " | ".join(cells) + " |" for cells in table), *tail]
    history.write_text("\n".join(text) + "\n", encoding="utf-8")
    return added


def _run_key(cells):
    """What makes a row one run: its date, version, task and run folder name."""
    return (cells[0], cells[1], cells[2], cells[-1])


def _day(text):
    """A `--date` value as YYYY-MM-DD; argparse reports anything else."""
    return datetime.strptime(text, "%Y-%m-%d").strftime("%Y-%m-%d")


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
        "--direct-only",
        action="store_true",
        help="pilot a seed: run and grade only the direct arm (PILOT, never counted)",
    )
    r.add_argument("--plugin", type=Path, default=PLUGIN)
    r.add_argument("--claude", default="claude")
    r.add_argument("--home", type=Path, default=Path.home())
    p = sub.add_parser("report")
    p.add_argument("out", type=Path)
    s = sub.add_parser("summary", help="the overall gate over one run dir per task")
    s.add_argument("runs", type=Path, nargs="+")
    s.add_argument("--tasks", help="comma-separated task names (default: every task in tasks/)")
    s.add_argument(
        "--aggregate",
        action="store_true",
        help="aggregate multiple runs per task via majority outcome and median ratios (#329)",
    )
    s.add_argument(
        "--record",
        action="store_true",
        help="add the counted runs to HISTORY.md, one row per run (#379)",
    )
    s.add_argument(
        "--date",
        type=_day,
        help="with --record: the day (YYYY-MM-DD) of a run whose setup record names none",
    )
    s.add_argument(
        "--plugin-version",
        help="with --record: the plugin version of a run whose setup record names none",
    )
    args = parser.parse_args(argv)
    if args.cmd == "report":
        return 0 if report(args.out)["gate"] == "PASS" else 1
    if args.cmd == "summary":
        result = summary(
            args.runs,
            args.tasks.split(",") if args.tasks else None,
            aggregate=args.aggregate,
        )
        print(json.dumps(result, indent=2))
        if args.record:
            added = record(args.runs, HISTORY, args.date, args.plugin_version)
            print(f"gate: recorded {len(added)} run(s) in {HISTORY}", file=sys.stderr)
        return 0 if result["gate"] == "PASS" else 1
    with interruptible():
        return run_gate(args)


def run_gate(args):
    if args.direct_only and args.direct_from:
        raise SystemExit(
            "--direct-only runs the direct arm itself; it cannot combine with --direct-from"
        )
    folder, task, spec, grader = load_task(args.task)
    preflight(folder, task)
    if not args.direct_only:
        rehearse_memory(folder, task, args.plugin.resolve())
    out = args.out.resolve()
    out.mkdir(parents=True)
    env = arm_env(os.environ)
    posture = user_posture(args.home)
    if args.direct_only:
        direct_argv = host_argv(args.claude, None, posture)
        direct = run_arm("direct", out, folder, task, spec, direct_argv, env, args.home)
        setup = dict(task=task, spec=spec, direct=direct_argv, pilot=True)
        (out / "setup.json").write_text(json.dumps(setup, indent=2))
        grade_arm(out, "direct", folder, task, grader)
        report(out)
        return 0
    # While an arm runs, nothing it can reach names the task folder (which holds the oracle) or
    # holds a grade: the plugin runs from a copy outside this repository, the setup record is
    # written and both arms are graded only after both arms are done.
    with tempfile.TemporaryDirectory(prefix="gate-plugin-") as temp:
        plugin = Path(temp) / args.plugin.resolve().name
        shutil.copytree(args.plugin.resolve(), plugin, symlinks=True)
        version = plugin_version(plugin)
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
        run_arm(
            "harness",
            out,
            folder,
            task,
            "/myharness:harness " + spec,
            harness_argv,
            env,
            args.home,
            plugin=plugin,
        )
    # The guards cover what an arm reaches by accident; this catches a read that went further.
    record = json.loads((out / "harness/arm.json").read_bytes())
    record["contaminated"] = contamination(
        out / "harness/raw", needles(out, folder, direct.get("workspace"))
    )
    (out / "harness/arm.json").write_text(json.dumps(record, indent=2))
    setup = dict(
        task=task,
        spec=spec,
        direct=direct_argv,
        harness=harness_argv,
        plugin=str(args.plugin.resolve()),
        # What `summary --record` names the run by: the day it ran and the version it measured.
        date=time.strftime("%Y-%m-%d"),
        version=version,
        limits=dict(tokens=TOKEN_LIMIT, seconds=TIME_LIMIT),
    )
    (out / "setup.json").write_text(json.dumps(setup, indent=2))
    grade_arm(out, "direct", folder, task, grader)
    grade_arm(out, "harness", folder, task, grader)
    return 0 if report(out)["gate"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
