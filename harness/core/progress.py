"""Live progress of a run (#318): what Harness and its writer are doing, as it happens.

The writer's turn streams events (Claude `stream-json`, Codex `--json`); `Turn` folds them into
short lines: the writer's plan and current step when it gives them (`Step N:`; the brief does not
ask, so no prompt line is paid for it), its one-line narration, each edit and command, and for a
test run its result with the first failing test. Harness adds its own stages.
Every line goes to `progress.log` in the task folder (one JSON object per line); `harness run`
prints them as they arrive and `harness watch` renders the step list. No model reads any of it,
and a progress failure never affects the run.
"""

import json
import os
import re
import shlex
import shutil
import textwrap
import threading
import time
from pathlib import Path

from . import diagram, parsing
from .checks import is_test_command

LOG = "progress.log"
VIEW = "progress.view.json"  # the step list as of the last line, for a client that draws it
DIAGRAM = "progress.diagram.json"  # live logical architecture diagram (#330)
SEEN = "progress.seen"  # how far the last wait printed the log, so `wait` goes on from there
WIDTH = 100  # a printed line's text is cut here, so the run's output stays small

READS = {"Read", "Glob", "Grep", "LS", "NotebookRead"}
EDITS = {"Edit", "Write", "MultiEdit", "NotebookEdit"}
PLAN_ITEM = re.compile(r"^\s*(\d+)[.)]\s+(.+?)\s*$")
STEP = re.compile(r"^\W*step\s+(\d+)\s*[:.)-]\s*(.*)", re.IGNORECASE)
REPORT = re.compile(
    r"^\+?\s*(?:__)?(?:"
    + "|".join(parsing.FIELDS)
    + r"|FLOW|TEST_COMMAND|OUT_OF_SCOPE|BLOCKED_INPUT|UNOBSERVABLE|ANSWER \d+)(?:__)?\s*:"
)


def short(text, width=WIDTH):
    text = " ".join(str(text or "").split())
    return text if len(text) <= width else text[: width - 1].rstrip() + "…"


def first_line(text):
    for line in (text or "").splitlines():
        line = line.strip().lstrip("#>*-• ").replace("**", "").replace("`", "")
        if line:
            return line
    return ""


def sentence(text):
    """The first sentence of the first non-empty line, without Markdown emphasis."""
    return re.split(r"(?<=[.!?])\s", first_line(text), maxsplit=1)[0]


def clock(seconds):
    seconds = int(max(seconds, 0))
    return f"{seconds // 60}:{seconds % 60:02d}"


# -- test output ---------------------------------------------------------------------------------
_COUNT = re.compile(
    r"(\d+)[ \t]+(failed|failing|failures?|errors?|passed|passing)\b", re.IGNORECASE
)
_FAILURES = (
    # pytest: `FAILED path::test - reason`
    re.compile(r"^(?:FAILED|ERROR)[ \t]+([^\s(]\S*?)(?:[ \t]+-[ \t]+(.+))?$", re.MULTILINE),
    # unittest: `FAIL: test_x (module.Class)`
    re.compile(r"^(?:FAIL|ERROR):[ \t]+(\w+)[ \t]+\([\w.]+\)", re.MULTILINE),
    # go: `--- FAIL: TestX (0.00s)`
    re.compile(r"^\s*--- FAIL:\s+(\S+)", re.MULTILINE),
    # cargo: `test path::name ... FAILED`
    re.compile(r"^test\s+(\S+)\s+\.\.\.\s+FAILED", re.MULTILINE),
    # jest, vitest: `● Suite › name`, `✕ name`
    re.compile(r"^[ \t]*(?:●|✕|×)[ \t]+(.+?)[ \t]*$", re.MULTILINE),
)
# The first line after the failure that says why: an error, an assertion, an expectation, a panic.
_REASON = re.compile(
    r"(\w*(?:Error|Exception)\b.*|\bassert(?:ion)?\b.*|\bexpected\s.*|\bexpect\(.*|"
    r"\bpanicked at\b.*)$",
    re.IGNORECASE | re.MULTILINE,
)


def tests(output, failed=None, known=False):
    """One line for a test run's output: `tests: pass (12 passed)` or `tests: 1 failed, 11 passed
    — test_x: AssertionError: …`. `failed` is the exit status when the caller knows it; counts or a
    failing test in the output outrank it (`pytest | tail` exits 0). With `known`, output that
    shows no test result at all (`grep pytest`) gives None."""
    output = output or ""
    counts = {}
    # The last line with counts is the run's summary (Jest prints a suites line before it).
    for row in reversed(output.splitlines()):
        found = _COUNT.findall(row)
        for n, word in found:
            key = "passed" if word.lower().startswith("pass") else "failed"
            counts[key] = counts.get(key, 0) + int(n)
        if found:
            break
    first = reason = None
    for pattern in _FAILURES:
        match = pattern.search(output)
        if match:
            first = match[1]
            reason = match.groups()[1] if len(match.groups()) > 1 else None
            if not reason:
                after = _REASON.search(output, match.end())
                reason = after and after[1]
            break
    if known and not counts and not first:
        return None
    failed = bool(failed or counts.get("failed") or first)
    if not failed:
        return f"tests: pass ({counts['passed']} passed)" if counts.get("passed") else "tests: pass"
    tally = ", ".join(f"{counts[k]} {k}" for k in ("failed", "passed") if counts.get(k))
    line = "tests: " + (tally or "failed")
    if first:
        name = re.sub(r"^.*\.\w+::", "", first)  # pytest's file part
        line += f" — {name}" + (f": {reason.strip()}" if reason else "")
    return short(line)


# -- the log -------------------------------------------------------------------------------------
class Progress:
    """Appends progress lines to the task's `progress.log`. Thread-safe; never raises."""

    def __init__(self, folder, clock=time.time, meta=None, *, elapsed=None):
        self.path = Path(folder) / LOG
        # Wall time locates this run in another process. Worker durations use
        # its monotonic clock, including the work done before this log opened.
        self.started = clock() - (elapsed() if elapsed else 0)
        self.elapsed = elapsed or (lambda: clock() - self.started)
        self.meta = dict(meta) if meta else None
        self.lock = threading.Lock()
        self.records = []
        try:
            self.path.write_text("")  # a run starts its own log, read from its start
            (self.path.parent / SEEN).unlink(missing_ok=True)
            (self.path.parent / VIEW).unlink(missing_ok=True)
            (self.path.parent / DIAGRAM).unlink(missing_ok=True)
        except OSError:
            pass

    def emit(self, kind, text, *, elapsed=None, receipt=None, **data):
        try:
            seconds = round(self.elapsed(), 3) if elapsed is None else elapsed
            record = dict(t=seconds, kind=kind, text=short(text))
            record.update((key, value) for key, value in data.items() if key not in record)
            with self.lock:
                with self.path.open("a") as out:
                    out.write(json.dumps(record) + "\n")
                self.records.append(record)
                shown = dict(view(self.records), task=self.path.parent.name, started=self.started)
                if receipt and receipt.get("receipt_unavailable"):
                    shown["receipt"] = receipt
                shown["pid"] = os.getpid()  # so a client can tell a run still working (#335)
                if self.meta:
                    shown["meta"] = self.meta
                tmp = self.path.parent / (VIEW + ".tmp")
                tmp.write_text(json.dumps(shown))
                tmp.replace(self.path.parent / VIEW)
        except Exception:  # noqa: BLE001, S110 - progress is a view; it never stops the run
            pass

    def stage(self, text, **data):
        """A Harness stage starts (`writer, round 1`, `review (fable)`)."""
        self.emit("stage", text, **data)

    def outcome(self, text, **data):
        """A Harness stage's result (`checks: tests pass`, `review: APPROVE`)."""
        self.emit("outcome", text, **data)

    def turn(self, host, repo, on_edit=None, on_update=None):
        return Turn(self, host, repo, on_edit=on_edit, on_update=on_update)


class Turn:
    """One writer turn: feed it the host's events as they arrive; `close()` when it ends."""

    def __init__(self, progress, host, repo, on_edit=None, on_update=None):
        self.progress, self.host, self.repo = progress, host, str(repo).rstrip("/") + "/"
        self.on_edit = on_edit
        self.on_update = on_update
        self.plan = []
        self.listed = []  # a numbered list, the plan once a `Step N:` line follows it
        self.reads = self.searches = 0
        self.commands = {}  # tool id -> command, for the result that follows
        self._cmd_started = {}  # tool id -> (monotonic start, edit_seq)
        self._edit_seq = 0
        self.ran = []  # completed commands with pass/duration/edit_seq (#332)
        self._seen_tools = set()  # step keys already counted across ACTIVE -> DONE
        self._agy_text = {}  # step_index -> accumulated agent_response text_delta chunks
        self._gemini_text = []
        self.closed = False

    def __call__(self, event):
        if self.closed:
            return  # a process the writer left running still writes after the turn
        try:
            handler = getattr(self, f"_{self.host}", self._codex)
            handler(event)
        except Exception:  # noqa: BLE001, S110 - progress must never affect the run
            pass

    def close(self):
        self._flush_reads()
        self.closed = True

    # -- shared ----------------------------------------------------------------------------------
    def emit(self, kind, text, **data):
        if kind != "read":
            self._flush_reads()
        self.progress.emit(kind, text, **data)

    def _flush_reads(self):
        if self.reads or self.searches:
            parts = [f"{self.reads} file(s)" if self.reads else "", f"{self.searches} search(es)"]
            parts = [p for p in parts if p and not p.startswith("0 ")]
            self.progress.emit("read", "read " + ", ".join(parts))
            self.reads = self.searches = 0

    def path(self, path):
        path = str(path or "")
        return path[len(self.repo) :] if path.startswith(self.repo) else path

    def text(self, text):
        """The writer's words: a `Step N:` line, or one line of narration. A numbered list counts
        as the writer's plan only once a `Step N:` line follows it (a list of causes is not)."""
        lines = (text or "").splitlines()
        items = [m for m in map(PLAN_ITEM.match, lines) if m]
        if not self.plan and len(items) >= 2 and [int(m[1]) for m in items[:2]] == [1, 2]:
            self.listed = [short(m[2], 70) for m in items if int(m[1]) <= len(items)]
        for line in lines:
            step = STEP.match(line)
            if step:
                if not self.plan and self.listed:
                    self.plan = self.listed
                    self.emit("plan", f"plan: {len(self.plan)} steps", steps=self.plan)
                n, title = int(step[1]), sentence(step[2])
                total = f"/{len(self.plan)}" if n <= len(self.plan) else ""  # past the plan
                self.emit("step", f"step {n}{total}: {title}", n=n, title=title)
                self._update(step[2])
                return
        # a list's own items are not narration; the line that introduces it is
        narration = "\n".join(line for line in lines if not PLAN_ITEM.match(line))
        if said := sentence(narration):
            if not re.match(r"^(CHANGE|TEST_COMMAND|OUT_OF_SCOPE|BLOCKED_INPUT)\b", said):
                self.emit("say", said)
                self._update(narration)

    def _plan_update(self, items, field):
        """Publish one public checklist title, never the tool payload or its output."""
        if not isinstance(items, list):
            return
        for n, item in enumerate(items, 1):
            if not isinstance(item, dict):
                continue
            # Codex exec collapses pending and in-progress into completed=false.
            if self.host == "codex":
                if item.get("completed") is not False:
                    continue
                label = "Plan"
            elif item.get("status") == "in_progress":
                label = "Step"
            else:
                continue
            title = item.get(field)
            if isinstance(title, str):
                self._update(title, prefix=f"{label} {n}/{len(items)} · ")
            return

    def _update(self, text, prefix=""):
        """Filter the writer's words before adding any display label."""
        if not self.on_update or text.lstrip().startswith(("```", "~~~")):
            return
        line = first_line(text)
        if not line or line.endswith(":") or REPORT.match(line):
            return
        line = short(prefix + line, 320)
        if line.isprintable():
            try:
                self.on_update(line)
            except Exception:  # noqa: BLE001, S110 - keep processing tools in the same event
                pass

    def command(self, key, command):
        command = str(command or "").strip()
        # Codex wraps commands as `bash -lc '…'`; retain the inner shell syntax in history.
        if re.match(r"^(?:/bin/)?(?:ba|z)?sh\s+-l?c\s+", command):
            try:
                args = shlex.split(command)
            except ValueError:
                args = []
            if len(args) == 3:
                command = args[2]
        self.commands[key] = command
        self._cmd_started[key] = (time.monotonic(), self._edit_seq)
        self.emit("run", "run " + " ".join(command.split()))

    def result(self, key, output, failed):
        command = self.commands.pop(key, "")
        started = self._cmd_started.pop(key, None)
        if command:
            elapsed = (time.monotonic() - started[0]) if started else 0.0
            edit_seq = started[1] if started else self._edit_seq
            self.ran.append(
                dict(
                    command=command,
                    passed=not failed,
                    seconds=round(elapsed, 2),
                    edit_seq=edit_seq,
                )
            )
        if is_test_command(command) and (line := tests(output, failed, known=True)):
            self.emit("tests", line)

    # -- Claude stream-json ----------------------------------------------------------------------
    def _claude(self, event):
        kind = event.get("type")
        content = (event.get("message") or {}).get("content") or []
        if kind == "assistant":
            for block in content:
                if block.get("type") == "text":
                    self.text(block.get("text"))
                elif block.get("type") == "tool_use":
                    self._tool(block.get("id"), block.get("name") or "", block.get("input") or {})
        elif kind == "user":
            for block in content:
                if block.get("type") == "tool_result" and block.get("tool_use_id") in self.commands:
                    output = block.get("content")
                    if isinstance(output, list):
                        output = "\n".join(str(p.get("text") or "") for p in output)
                    failed = bool(block.get("is_error"))
                    self.result(block["tool_use_id"], str(output or ""), failed)

    def _edited(self, raw_path):
        self._edit_seq += 1
        rel = self.path(raw_path)
        self.emit("edit", f"edit {rel}")
        if self.on_edit and rel:
            try:
                self.on_edit(rel)
            except Exception:  # noqa: BLE001, S110 - diagram callback never stops progress
                pass

    def _tool(self, key, name, args):
        if name == "TodoWrite":
            self._plan_update(args.get("todos"), "content")
        elif name in READS:
            if name == "Read":
                self.reads += 1
            else:
                self.searches += 1
        elif name in EDITS:
            path = args.get("file_path") or args.get("notebook_path")
            self._edited(path)
        elif name == "Bash":
            self.command(key, args.get("command"))
        elif name in ("Agent", "Task", "Skill"):
            what = args.get("description") or args.get("skill") or args.get("subagent_type")
            self.emit("agent", f"{name.lower()}: {what or ''}".strip(": "))

    # -- Codex --json ----------------------------------------------------------------------------
    def _codex(self, event):
        item = event.get("item") or {}
        kind, started = item.get("type"), event.get("type") == "item.started"
        done = event.get("type") == "item.completed"
        if kind == "command_execution":
            if started or (done and item.get("id") not in self.commands):
                self.command(item.get("id"), item.get("command"))
            if done:
                code = item.get("exit_code")
                self.result(item.get("id"), item.get("aggregated_output"), code not in (0, None))
        elif kind == "file_change" and done:
            for change in item.get("changes") or []:
                self._edited(change.get("path"))
        elif kind == "agent_message" and done:
            self.text(item.get("text"))
        elif kind == "todo_list" and (started or event.get("type") == "item.updated"):
            self._plan_update(item.get("items"), "text")

    # -- Gemini CLI / Antigravity stream-json (#320) ---------------------------------------------
    def _gemini(self, event):
        kind = event.get("type")
        if kind == "message" and event.get("role") == "assistant" and event.get("delta"):
            if isinstance(chunk := event.get("content"), str):
                self._gemini_text.append(chunk)
            return
        if self._gemini_text:
            self.text("".join(self._gemini_text))
            self._gemini_text.clear()
        if kind == "message" and event.get("role") == "assistant":
            self.text(event.get("content"))
        elif kind == "tool_use":
            name = event.get("tool_name") or event.get("name") or ""
            args = event.get("parameters") or event.get("input") or {}
            key = event.get("tool_id") or event.get("id") or name
            self._generic_tool(key, name, args)
        elif kind == "tool_result":
            key = event.get("tool_id") or event.get("id")
            if key in self.commands:
                failed = event.get("status") == "error" or bool(event.get("is_error"))
                self.result(key, str(event.get("output") or ""), failed)

    def _agy(self, event):
        if event.get("event") == "step_update":
            upd = event.get("step_update") or {}
            step_type = upd.get("step_type")
            state = upd.get("state")
            step_idx = upd.get("step_index")
            if step_type == "agent_response":
                delta = upd.get("text_delta") or ""
                if delta:
                    self._agy_text[step_idx] = self._agy_text.get(step_idx, "") + str(delta)
                if state == "DONE":
                    text = self._agy_text.pop(step_idx, "")
                    if text:
                        self.text(text)
            elif step_type == "tool":
                info = upd.get("tool_info") or {}
                name = upd.get("tool_name") or info.get("name") or ""
                args = info.get("parameters") or {}
                # An ACTIVE notification may precede the checklist payload on DONE.
                if name == "update_steps" and (state == "ERROR" or not args.get("steps")):
                    return
                key = f"step-{step_idx}"
                if key not in self._seen_tools:
                    self._seen_tools.add(key)
                    self._generic_tool(key, name, args)
                if state in ("DONE", "ERROR") and key in self.commands:
                    err = info.get("error") or {}
                    output = info.get("output") or (
                        err.get("message") if isinstance(err, dict) else err
                    )
                    failed = state == "ERROR" or bool(err)
                    self.result(key, str(output or ""), failed)
            return
        kind = event.get("type")
        if kind in ("message", "assistant") and event.get("role") in (None, "assistant"):
            if event.get("message"):
                self._claude(event)
            else:
                self.text(event.get("content") or event.get("text"))
        elif kind == "tool_use":
            self._generic_tool(
                event.get("id") or event.get("tool_id") or "t",
                event.get("name") or event.get("tool_name") or "",
                event.get("input") or event.get("args") or {},
            )
        elif kind == "tool_result":
            key = event.get("tool_use_id") or event.get("tool_id") or event.get("id")
            if key in self.commands:
                failed = bool(event.get("is_error")) or event.get("status") == "error"
                self.result(key, str(event.get("output") or event.get("content") or ""), failed)

    def _generic_tool(self, key, name, args):
        lower = name.lower()
        if lower == "update_steps":
            self._plan_update(args.get("steps"), "title")
        elif lower == "write_todos":
            self._plan_update(args.get("todos"), "description")
        elif lower in ("read_file", "read", "view_file", "view_file_outline", "view_code_item"):
            self.reads += 1
        elif lower in (
            "glob",
            "grep",
            "search_file_content",
            "grep_search",
            "find_by_name",
            "list_dir",
            "search_web",
        ):
            self.searches += 1
        elif lower in (
            "write_file",
            "write_to_file",
            "edit_file",
            "replace",
            "replace_file_content",
            "edit",
            "write",
            "multi_replace_file_content",
        ):
            path = (
                args.get("file_path")
                or args.get("path")
                or args.get("Path")
                or args.get("TargetFile")
            )
            self._edited(path)
        elif lower in ("run_shell_command", "run_command", "shell", "bash"):
            cmd = args.get("command") or args.get("CommandLine")
            self.command(key, cmd)
        elif lower in ("invoke_subagent", "swarm", "agent", "task", "skill"):
            what = (
                args.get("Role")
                or args.get("description")
                or args.get("name")
                or args.get("action")
                or args.get("skill")
            )
            self.emit("agent", f"{lower}: {what or ''}".strip(": "))


# -- reading -------------------------------------------------------------------------------------
def read(folder, offset=0):
    """(records, offset, restarted): the complete records in `progress.log` from byte `offset`,
    and the offset after them. A log shorter than `offset` was restarted by a new run, and is read
    from its start."""
    path = Path(folder) / LOG
    restarted = False
    try:
        with path.open("rb") as f:
            if offset > path.stat().st_size:
                offset, restarted = 0, True
            f.seek(offset)
            data = f.read()
    except OSError:
        return [], offset, False
    end = data.rfind(b"\n") + 1
    records = []
    for line in data[:end].splitlines():
        try:
            records.append(json.loads(line))
        except ValueError:
            pass
    return records, offset + end, restarted


def line(record):
    """One printed line: elapsed time, then the text; the writer's own lines are indented."""
    indent = "" if record.get("kind") in ("stage", "outcome", "final") else "  "
    return f"{clock(record.get('t', 0))} {indent}{record.get('text', '')}"


def view(records):
    """The step list as of `records`: `head` (the current step, or the final status), the finished
    stages (`done`), the stage still running (`stage`, with its start `t`), then the writer's plan
    with the current step and its latest action, and the last test result (`rest`); `t` is the
    last record's time. `render` draws it, and so does a client that adds a live clock."""
    stages, plan, latest_plan, step, action, tested, final = [], [], [], None, None, None, None
    current_round = None
    for r in records:
        kind = r.get("kind")
        if kind == "stage":
            stages.append([r["text"], r["t"], None])
            action, tested = None, None  # the last stage's; its outcome line says how it ended
            if r.get("writer"):
                plan, step = [], None
                current_round = r.get("round")
        elif kind == "outcome":
            stages.append([r["text"], r["t"], r["t"]])
        elif kind == "final":
            final = r
        elif kind == "plan":
            plan = r.get("steps") or []
            if plan:
                latest_plan = list(plan)
        elif kind == "step":
            step, action = r, None
        elif kind == "tests":
            tested = r["text"]
        elif kind in ("say", "edit", "run", "read", "agent"):
            action = r["text"]
    head = ""
    if final:
        head = final["text"]
    elif step:
        total = f" of {len(plan)}" if step["n"] <= len(plan) else ""
        head = f"step {step['n']}{total}: {step.get('title', '')}"
    current = None if final or not stages or stages[-1][2] is not None else stages[-1]
    rest = []
    n = len(plan) + 1 if final else step["n"] if step else 0  # a final run did every step
    action = None if final else action
    for i, title in enumerate(plan, 1):
        mark = "✓" if i < n else "→" if i == n else " "
        tail = f" — {action}" if i == n and action else ""
        rest.append(f"    {mark} " + short(f"{i} {title}{tail}"))
    if action and not (plan and step):
        rest.append(f"    {action}")
    if tested:
        rest.append(f"  {tested}")
    out = dict(
        head=head,
        done=[f"  ✓ {s[0]}" for s in stages if s[2] is not None],
        stage=current and dict(text=current[0], t=current[1]),
        rest=rest,
        final=bool(final),
        t=final["t"] if final else records[-1]["t"] if records else 0,
    )
    if latest_plan:
        out["plan"] = latest_plan
    if current_round is not None:
        out["round"] = current_round
    return out


def render(task, records, now=None):
    """The step list `harness watch` shows (see `view`). `now` is seconds since the run started
    (None: the last record's time)."""
    v = view(records)
    elapsed = v["t"] if v["final"] or now is None else now
    head = f"harness {task} · {clock(elapsed)}" + (f" · {v['head']}" if v["head"] else "")
    out = [short(head, WIDTH + 30), *v["done"]]
    if v["stage"]:
        out.append(f"  → {v['stage']['text']} · {clock(elapsed - v['stage']['t'])}")
    return out + v["rest"]


def result_summary(res):
    """The result fields shown in both live and saved progress views."""
    if not isinstance(res, dict):
        return None
    usage = res.get("usage") or {}
    size = res.get("size") or {}
    findings = (
        res.get("open_findings")
        if isinstance(res.get("open_findings"), list)
        else (res.get("findings") or [])
    )
    change = res.get("change") or diagram._parse_change(res.get("root_cause"))
    return dict(
        status=res.get("status"),
        solution=res.get("solution"),
        attempt=res.get("attempt"),
        continued_from=res.get("continued_from"),
        revision=res.get("revision"),
        task=res.get("task"),
        commit=res.get("commit"),
        round=res.get("round", res.get("rounds")),
        tests=res.get("tests"),
        verification=res.get("verification"),
        review=res.get("review"),
        notes=res.get("notes"),
        rounds=res.get("rounds"),
        added=size.get("added", res.get("added")),
        removed=size.get("removed", res.get("removed")),
        files=res.get("files") if isinstance(res.get("files"), list) else [],
        possible_concurrent_files=res.get("possible_concurrent_files") or [],
        tokens=usage.get("tokens"),
        breakdown=usage.get("breakdown"),
        findings=findings,
        removal_candidates=res.get("removal_candidates") or [],
        restore=res.get("restore"),
        stop=res.get("stop"),
        removal_only=res.get("removal_only"),
        pending_revision=res.get("pending_revision"),
        pending_message=res.get("pending_message"),
        change=change or None,
    )


def status_of(v):
    """Derive a clean status string (`running` | `approved` | `needs_attention` | `stopped`) from a
    `view()` dict."""
    if not v or not v.get("final"):
        return "running"
    status = re.split(r"[\s:]", str(v.get("head") or ""), maxsplit=1)[0].lower()
    return status if status in ("approved", "needs_attention", "stopped") else "unknown"


def render_box(
    task,
    records,
    now=None,
    diagram_data=None,
    meta=None,
    color=True,
    waiting=None,
    spec=None,
    result=None,
):
    """Native terminal rounded-box card for `harness watch` (#330), matching Claude Code's Ink card
    look & feel with semantic ANSI colors and an inline logical flow block."""
    c_reset = "\x1b[0m" if color else ""
    c_bold = "\x1b[1m" if color else ""
    c_dim = "\x1b[2m" if color else ""
    c_green = "\x1b[32m" if color else ""
    c_cyan = "\x1b[36m" if color else ""
    c_yellow = "\x1b[33m" if color else ""
    c_red = "\x1b[31m" if color else ""

    v = view(records)
    elapsed = v["t"] if v["final"] or now is None else now
    st = status_of(v)
    badge_color = {
        "running": c_cyan,
        "approved": c_green,
        "needs_attention": c_yellow,
        "stopped": c_red,
        "unknown": c_yellow,
    }[st]
    badge_label = st.replace("_", " ").upper()

    models = ""
    if isinstance(meta, dict) and (meta.get("writer_model") or meta.get("reviewer_model")):
        w = meta.get("writer_model") or meta.get("host") or ""
        r = (
            "Review unavailable"
            if meta.get("review_unavailable")
            else meta.get("reviewer_model") or ""
        )
        models = f" · {w} → {r}" if w and r else f" · {w or r}"

    head_plain = short(
        f"harness {task}{models} · {clock(elapsed)}"
        + (f" · {v['head']}" if v["head"] else f" · {badge_label}"),
        WIDTH + 20,
    )
    body = []  # list of (plain_text, colored_text)
    colored_badge = f"{badge_color}{badge_label}{c_reset}{c_bold}"
    body.append((head_plain, f"{c_bold}{head_plain.replace(badge_label, colored_badge)}{c_reset}"))

    if spec and (task_line := sentence(spec)):
        t_txt = short(f"  task: {task_line}", WIDTH + 16)
        body.append((t_txt, f"{c_dim}{t_txt}{c_reset}"))

    if waiting and not records and not v["final"]:
        msg = f"  waiting for the run to start ({waiting})"
        body.append((msg, f"{c_dim}{msg}{c_reset}"))

    for item in v["done"]:
        col = c_red if "failed" in item.lower() else c_green
        body.append((item, f"{col}{item}{c_reset}"))

    if v["stage"]:
        line_txt = f"  → {v['stage']['text']} · {clock(elapsed - v['stage']['t'])}"
        body.append((line_txt, f"{c_cyan}{line_txt}{c_reset}"))

    for item in v["rest"]:
        if item.lstrip().startswith("tests:"):
            col = c_green if "tests: pass" in item else c_red
            body.append((item, f"{col}{item}{c_reset}"))
        elif "→" in item[:8]:
            body.append((item, f"{c_cyan}{item}{c_reset}"))
        elif "✓" in item[:8]:
            body.append((item, f"{c_green}{item}{c_reset}"))
        else:
            body.append((item, f"{c_dim}{item}{c_reset}"))

    available = max(16, min(shutil.get_terminal_size((WIDTH + 28, 24)).columns - 4, WIDTH + 24))
    identity = dict(meta) if isinstance(meta, dict) else {}
    identity["task"] = task
    if result and not diagram.matches_attempt(identity, result):
        result = None
    if not v["final"]:
        identity["round"] = v.get("round")
    if diagram_data and not diagram.matches_capture(identity, diagram_data):
        diagram_data = None
    if diagram_data or result:
        sol = diagram.solution(
            diagram_data, result or (dict(status=status_of(v)) if v["final"] else None)
        )
        if sol["ready"]:
            for row in diagram.solution_lines(sol):
                for chunk in textwrap.wrap(
                    row, available, initial_indent="  ", subsequent_indent="    "
                ):
                    body.append((chunk, f"{c_dim}{chunk}{c_reset}"))

    wrapped = []
    for plain, styled in body:
        if len(plain) <= available:
            wrapped.append((plain, styled))
        else:
            for part in textwrap.wrap(plain, available, subsequent_indent="  "):
                wrapped.append((part, part))
    body = wrapped
    width = min(available, max(44, max(len(p) for p, _ in body)))
    top = f"{c_dim}╭{'─' * (width + 2)}╮{c_reset}"
    bot = f"{c_dim}╰{'─' * (width + 2)}╯{c_reset}"
    rows = [top]
    for plain, styled in body:
        pad = " " * max(0, width - len(plain))
        rows.append(f"{c_dim}│{c_reset} {styled}{pad} {c_dim}│{c_reset}")
    rows.append(bot)
    return rows
