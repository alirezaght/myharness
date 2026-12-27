"""`harness run`: the whole change in code, one compact result (#304, #313, #316–#329).

    writer → capture → slop, risk, architecture, test_quality, coordination → tests ∥ review →
    findings? → same writer → result

The run ends APPROVED when the captured commit's delivered tests pass and the reviewer approves.
Findings go back to the same writer for one correction round. A round that answers only `remove`
and `reuse` findings is a cut: it may add nothing and gets no second review. When findings
remain, the run ends NEEDS_ATTENTION with them: Harness reports instead of blocking. Mutation
testing runs only when asked (--mutants). Only a safety stop (stops.SAFETY) ends a run early.
"""

import ast
import json
import re
import shlex
import subprocess
import time
import traceback
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path, PurePosixPath

from .. import __version__
from . import (
    architecture,
    capture,
    checks,
    context,
    coordination,
    diagram,
    evolve,
    hosts,
    mutants,
    progress,
    review,
    risk,
    slop,
    test_quality,
    untrusted,
)
from . import files as classify
from .hosts import REVIEWER_MODEL, WRITER_MODEL, Session
from .parsing import (
    ANALYSIS,
    CLAIM,
    FIELDS,
    NOT_A_PROPOSAL,
    OUT_OF_SCOPE,
    analysis,
    answers,
    blocked_input,
    merged,
    out_of_scope,
    unreadable_inputs,
)
from .prompts import (
    AMBIGUOUS_COMMAND,
    AMENDED,
    BRIEF,
    CHANGE_ENDING,
    CLAIM_LINE,
    COORDINATION_FINDING,
    CORRECT,
    CUT,
    DEFECT_BRIEF,
    ENDING,
    FEATURE_BRIEF,
    FIX,
    NO_CHECK_COMMAND,
    ORDERING_BRIEF,
    OUTSIDE_LINE,
    OWNER_SIDE,
    PACKET,
    PLACEHOLDER_COMMAND,
    UNPROVEN_LIMIT,
    UNRELIABLE_FINDING,
    brief,
    correction,
    takeover,
)
from .report import compact, killed_of, verification_status
from .stops import ADVISORY, Stop

__all__ = [
    "ANALYSIS",
    "BRIEF",
    "CHANGE_ENDING",
    "CLAIM",
    "CLAIM_LINE",
    "COORDINATION_FINDING",
    "CORRECT",
    "CUT",
    "CUTS",
    "DEFECT_BRIEF",
    "ENDING",
    "FEATURE_BRIEF",
    "FIELDS",
    "FIX",
    "NOT_A_PROPOSAL",
    "ORDERING_BRIEF",
    "OUTSIDE_LINE",
    "OUT_OF_SCOPE",
    "OWNER_SIDE",
    "PACKET",
    "RESTORE",
    "REVIEWER_MODEL",
    "ROUNDS",
    "Run",
    "UNRELIABLE_FINDING",
    "WRITER_MODEL",
    "analysis",
    "brief",
    "compact",
    "correction",
    "killed_of",
    "merged",
    "out_of_scope",
    "restore",
]

ROUNDS = 2  # the first write and one correction
CUTS = ("remove", "reuse")  # the finding kinds a removal round answers
# Only the paths the cut modified or deleted, read literally (no glob or pathspec magic).
RESTORE = "git --literal-pathspecs restore --source={ref} --worktree -- {paths}"
_MENTIONED_PATH = re.compile(
    r"([\w./\\-]+\.(?:py|ts|tsx|js|jsx|mjs|cjs|vue|svelte|go|rs|java|kt|rb|cs|php|swift|scala|"
    r"ex|exs|c|cc|cpp|h|hpp))\b"
)


def restore(repo, ref, previous, commit, to):
    """How to bring the checkout back from `commit` to the capture `previous` (named by `ref`)
    after a failed cut: a command that restores only the paths the cut modified or deleted, and the
    paths it added, named for the developer to delete. None when the captures are the same."""
    out = capture.git(repo, "diff", "--name-status", "--no-renames", "-z", previous, commit)
    rows = out.split("\0")
    back, delete = [], []
    for status, path in zip(rows[0:-1:2], rows[1::2], strict=True):
        (delete if status == "A" else back).append(path)
    if not back and not delete:
        return None
    command = back and RESTORE.format(
        ref=shlex.quote(ref), paths=" ".join(shlex.quote(p) for p in back)
    )
    return dict(to=to, source=ref, command=command or None, delete=delete)


def _syntax_broken(repo, commit, changed):
    """Whether any changed Python file has a syntax error (fast-fail gate before review, #323)."""
    for path in changed:
        if not path.endswith(".py"):
            continue
        try:
            text = capture.git(repo, "show", f"{commit}:{path}")
        except subprocess.CalledProcessError:
            continue
        try:
            ast.parse(text)
        except SyntaxError:
            return True
    return False


def _mentioned_paths(tail, repo=None):
    """Repo-relative source/test paths mentioned in failing test output."""
    cleaned = re.sub(r"[^\s'\"]+/harness-check-[^/\s'\"]+/tree/?", "", tail or "")
    if repo:
        for root in {str(Path(repo).resolve()).rstrip("/"), str(Path(repo)).rstrip("/")}:
            if root and root != ".":
                cleaned = cleaned.replace(root + "/", "")
    paths = []
    for raw in _MENTIONED_PATH.findall(cleaned):
        norm = raw.replace("\\", "/").lstrip("./")
        if norm:
            paths.append(norm)
    return paths


def _tail_touches_changed(tail, changed, repo=None):
    """Whether the failing test output mentions any changed file or its package (#316, #332)."""
    mentioned = _mentioned_paths(tail, repo=repo)
    changed_set = set(changed)
    changed_dirs = {
        PurePosixPath(p).parent.as_posix() for p in changed if len(PurePosixPath(p).parts) > 1
    }
    code_changed = [p for p in changed if classify.is_source(p) or classify.is_test(p)]
    repo_path = Path(repo) if repo else None
    changed_pkg_roots = set()
    has_root_code = False
    for p in code_changed:
        pkg = checks._package_root(repo_path, p) if repo_path else None
        if pkg:
            changed_pkg_roots.add(pkg)
        else:
            has_root_code = True
    for m in mentioned:
        if m in changed_set or any(c.endswith("/" + m) for c in changed_set):
            return True
        m_dir = PurePosixPath(m).parent.as_posix()
        if m_dir != "." and m_dir in changed_dirs:
            return True
        if code_changed:
            m_pkg = checks._package_root(repo_path, m) if repo_path else None
            if m_pkg and m_pkg in changed_pkg_roots:
                return True
            if not m_pkg and has_root_code and classify.is_test(m):
                return True
    return False


def _repeats(sent, findings):
    """The first of `findings` that says what a finding the writer was just `sent` already said,
    or '' (#338): another round would send the writer the same blocker again."""
    for f in findings:
        for s in sent:
            if review._similar(dict(text=f, kind=""), dict(text=s, kind="")):
                return f
    return ""


def _normalize_tail(tail):
    """Strip ephemeral temp paths, timestamps and timing lines to compare failures."""
    cleaned = re.sub(r"[^\s'\"]+/harness-check-[^/\s'\"]+/tree/?", "", tail or "")
    cleaned = re.sub(r"\b\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?Z?\b", "TS", cleaned)
    cleaned = re.sub(r"\b\d{2}:\d{2}:\d{2}(?:\.\d+)?\b", "TS", cleaned)
    cleaned = re.sub(r"\b\d+(?:\.\d+)?\s*(?:ms|s|sec|seconds)\b", "0s", cleaned)
    return "\n".join(line.strip() for line in cleaned.splitlines() if line.strip())[-600:]


def _open_check(label, check):
    """What a receipt's failed check tells the writer of a continued attempt (#378)."""
    ran = f"`{check['command']}`, exit {check.get('exit')}"
    if check.get("env_error"):
        return f"The {label} could not run in this environment ({ran})."
    if check.get("preexisting"):
        return f"The {label} fails the same way with and without the change ({ran})."
    new = ", ".join(check.get("new_failures") or [])
    return f"The {label} did not pass ({ran}){f': {new}' if new else ''}."


def continuing(store, task, result):
    """What `run --continue` picks up (#378), as (receipt, findings, why not): the task's last
    finished receipt and what it left open for the writer, or (None, [], the reason there is
    nothing to continue). Open are its findings or, without any, each check that did not pass.
    Each request is one round, and its result can be continued in turn. A continuation that stopped
    (a signed-out or failed host) had no round, so the receipt it was continuing still counts."""
    if result and result["status"] == "stopped" and result.get("continued_from"):
        result = store.archived(task, result["continued_from"])
    if not result or result["status"] == "stopped":
        return None, [], f"no finished run; `harness run {task}` runs it"
    findings = list(result.get("open_findings") or []) or [
        _open_check(label, check)
        for key, label in (("tests", "test suite"), ("verification", "verification command"))
        if (check := result.get(key)) and not check.get("passed")
    ]
    if not findings:
        return None, [], "no open findings and no failed check"
    return result, findings, None


VERIFICATION_FAILURE_SEEN = ("verification_failed", "verification_command_replaced")


def _saw_verification_fail(store, task, notes, receipt):
    """Whether Harness saw a verification command fail on this change: in this attempt, whose
    notes these are, or in any attempt it continues, starting from `receipt`. A failure that is
    the same on the base commit leaves no note of its own; the replacement it was answered with
    does, and a replacement is only ever taken for a command Harness saw fail."""
    seen = set()
    while not any(note["code"] in VERIFICATION_FAILURE_SEEN for note in notes):
        if not receipt or receipt.get("attempt") in seen:
            return False
        seen.add(receipt.get("attempt"))
        notes = receipt.get("notes") or []
        receipt = store.archived(task, receipt.get("continued_from"))
    return True


def _captured(repo, commit):
    """Whether an earlier attempt's capture is still in the repository (Git prunes a commit no
    ref names any more)."""
    try:
        capture.git(repo, "cat-file", "-e", f"{commit}^{{commit}}")
    except subprocess.CalledProcessError:
        return False
    return True


class Run:
    def __init__(
        self,
        store,
        task,
        repo,
        host="claude",
        executable=None,
        writer_model=None,
        reviewer_model=None,
        reviewer_effort=None,
        rounds=ROUNDS,
        home=None,
        log=print,
        use_context=True,
        use_mutants=False,
        reviewer_host=None,
        reviewer_executable=None,
        writer_effort=None,
        intake=None,
        continued=False,
    ):
        self.store, self.task, self.repo = store, task, repo
        self.intake = intake or "unreported"
        self.continued = continued  # `run --continue` (#378)
        self.continuation = {}  # what both receipts record about it
        self.unverified = []
        self.unproven = []  # the unverified concerns for the writer, in the order to send (#408)
        # The last round's reported command when it was not run, and why (#418): the correction
        # prompt says so, in this run or a continued one.
        self.unused = None
        self.evidence = dict(served=[], refused=[])
        self.spec = store.get(task)["spec"]
        self.folder = store.folder(task)
        writer_adapter = hosts.get_adapter(host)
        reviewer_adapter, rev_exec = hosts.reviewer_target(
            host, executable, reviewer_host, reviewer_executable
        )
        rev_host = reviewer_adapter.name
        self.review_limitation = reviewer_adapter.review_limitation(repo, rev_exec)
        default_model, default_effort = writer_adapter.writer_model
        self._explicit_writer_model = bool(writer_model)
        resolved_writer_effort = (
            writer_effort
            if writer_effort is not None
            else (None if writer_model else default_effort)
        )
        self.writer = Session(
            host,
            "writer",
            repo,
            self.folder,
            executable,
            writer_model or default_model,
            resolved_writer_effort,
            home=home,
        )
        reviewer_model = reviewer_model or reviewer_adapter.reviewer_model
        # Agy model IDs already encode effort. A second, conflicting flag fails at startup.
        if reviewer_effort is None and rev_host in ("claude", "codex"):
            reviewer_effort = "medium"
        self.reviewer_model = reviewer_model or "your model"
        self.make_reviewer = lambda n: Session(
            rev_host,
            f"reviewer{n}",
            repo,
            self.folder,
            rev_exec,
            reviewer_model,
            reviewer_effort,
            home=home,
        )
        self.rounds = rounds
        self.log = log
        self.started = time.monotonic()
        self.stages = []
        self.notes = []
        self.reviewers = []
        self.use_context = use_context
        self.use_mutants = use_mutants
        self.raised = []
        self.analysis = ""
        self.outside = None
        self.coordination = None
        self.ownership = None
        self.review_partial = False
        self.review_shortened = False  # the last review was whole only for what #426 leaves out
        self.review_restarted = False  # the review gave up the receipt's reviewed capture
        self.removal_candidates = []
        self.restore = None
        self.round_one = None
        self.scans = {}
        self._graphs = {}  # commit -> Graph, cached per run (#321)
        self._fingerprints = {}  # Git blob and line range, shared across corrections
        self.sandbox = None  # the level its checks run at, resolved once per run (#380)
        self.base_runs = {}  # command -> its result on the base commit, run once per run (#373)
        self.context_stats = dict(writer=None, reviewers=[], remembered=0)
        self.progress_meta = dict(
            worktree=store.worktree_label(store.repo),
            host=host,
            writer_model=self.writer.model or host,
            writer_effort=self.writer.effort,
            reviewer_host=rev_host,
            reviewer_model=None if self.review_limitation else self.reviewer_model,
            review_unavailable=bool(self.review_limitation),
            reviewer_effort=reviewer_effort,
        )

    @property
    def progress(self):
        # Standalone checks may also report progress without starting a writer.
        if not hasattr(self, "_progress"):
            self._progress = progress.Progress(self.folder, meta=self.progress_meta)
        return self._progress

    def used(self):
        """What the run used (#372): after a fallback, the model each session ended on."""
        reviewer = self.reviewers[-1] if self.reviewers else self.make_reviewer(0)
        unavailable = bool(self.review_limitation)
        return dict(
            harness_version=__version__,
            host=self.writer.host,
            reviewer_host=reviewer.host,
            writer_model=self.writer.model or "default",
            writer_effort=self.writer.effort,
            reviewer_model=None if unavailable else reviewer.model or "default",
            reviewer_effort=None if unavailable else reviewer.effort,
        )

    def graph(self, commit):
        """Cached `context.Graph` for `commit` within this run (#321)."""
        if commit not in self._graphs:
            start = time.monotonic()
            self._graphs[commit] = context.Graph(self.store, self.repo, commit)
            graph = self._graphs[commit]
            graph.duplicate_fingerprints = self._fingerprints
            self.stage(
                "graph",
                start,
                parsed=graph.parsed,
                cached=graph.cached,
                shared=graph.shared,
                retained=len(self._graphs),
                commit=commit,
            )
        return self._graphs[commit]

    def stage(self, name, started, **extra):
        end = time.monotonic()
        extra.setdefault("round", getattr(self, "current_round", 0))
        self.stages.append(
            dict(
                stage=name,
                start=round(started - self.started, 3),
                end=round(end - self.started, 3),
                seconds=round(end - started, 3),
                **extra,
            )
        )
        self.store.event(self.task, name, **extra)

    def note(self, stop):
        self.notes.append(stop.record())

    def _context(self, role, build):
        """A context packet, saved with the task; never fails the run."""
        if not self.use_context:
            return ""
        started = time.monotonic()
        try:
            text, stats = build()
        except Exception as exc:  # noqa: BLE001 - context helps; it must never stop a run
            self.note(Stop("context_unavailable", f"{type(exc).__name__}: {exc}"[:300]))
            return ""
        (self.folder / f"context-{role}.md").write_text(text)
        stats = dict(stats, seconds=round(time.monotonic() - started, 2))
        self.stage("context", started, role=role, chars=stats["chars"])
        return text, stats

    def _targeted_tests(self, commit, generated):
        """Map mutated source paths to covering test paths using the cached Graph (#327)."""
        g = self.safely("graph", lambda: self.graph(commit))
        if not g:
            return {}
        by_file = {}
        for m in generated:
            if m.path in by_file:
                continue
            sids = [s.id for s in g.by_path.get(m.path, []) if not s.test]
            tests = g.tests_for(sids)
            if tests:
                by_file[m.path] = sorted({t.path for t in tests})
        return by_file

    def run_check(self, command, tree):
        """Run one check command at the sandbox level this run resolved once (#380)."""
        return checks.run_tests(command, tree, self.repo, sandbox=self.sandbox_level())

    def sandbox_level(self):
        if self.sandbox is None:
            self.sandbox, reason = checks.resolve_sandbox(self.repo)
            if reason:
                self.note(Stop("checks_sandbox_unavailable", reason))
        return self.sandbox

    def _against_base(self, base, command, outcome, changed):
        """Run `command` on `base`, once per run, as the control for a failing check (#373).

        Records the base result, the failing tests the base does not have, and whether the
        capture fails the same way: the same failing tests, or the same output when none is named.
        """
        if command not in self.base_runs:
            with checks.frozen_copy(self.repo, base, changed=changed) as tree:
                self.base_runs[command] = self.run_check(command, tree)
        on_base = outcome["base"] = self.base_runs[command]
        on_base_failed = {_normalize_tail(t) for t in on_base["failed"]}
        outcome["new_failures"] = [
            t for t in outcome["failed"] if _normalize_tail(t) not in on_base_failed
        ]
        outcome["preexisting"] = not on_base["passed"] and (
            not outcome["new_failures"]
            if outcome["failed"] and on_base["failed"]
            else _normalize_tail(on_base["tail"]) == _normalize_tail(outcome["tail"])
        )

    def check(
        self, base, commit, command, changed=None, fallbacks=(), verification=None, verified=False
    ):
        """Check the capture, keeping verification-only commands out of test evidence."""
        started = time.monotonic()
        tests = evidence = None
        if verified:
            evidence = dict(
                command=verification, exit=0, passed=True, source="writer", sandbox="none"
            )
        if command or (verification and not verified):
            with checks.frozen_copy(self.repo, commit, changed=changed) as tree:
                if verification and not verified:
                    evidence = self.run_check(verification, tree)
                if command:
                    tests = self.run_check(command, tree)
                    if tests.get("env_error") and not tests.get("container"):
                        for alternative in fallbacks:
                            if alternative == command:
                                continue
                            alt_tests = self.run_check(alternative, tree)
                            if alt_tests.get("env_error") and not alt_tests.get("container"):
                                continue
                            self.note(
                                Stop(
                                    "check_command_replaced",
                                    f"`{command[:120]}` unavailable; ran `{alternative[:120]}`",
                                )
                            )
                            command, tests = alternative, alt_tests
                            break
        denied = [d for o in (tests, evidence) if o for d in o.get("denied", ())]
        if denied:
            self.note(Stop("checks_sandbox_denied", ", ".join(dict.fromkeys(denied))))
        result = dict(
            tests=tests, verification=evidence, mutants=None, unverified=[], command=command
        )
        if commit != base and changed:
            for actual, outcome in ((command, tests), (verification, evidence)):
                if (
                    outcome
                    and not outcome["passed"]
                    and not outcome["env_error"]
                    and not outcome.get("container")
                ):
                    self.safely(
                        "preexisting",
                        lambda c=actual, o=outcome: self._against_base(base, c, o, changed),
                    )
        if self.use_mutants and tests and tests["passed"]:
            generated = mutants.generate(self.repo, base, commit)
            if generated:
                targeted = self._targeted_tests(commit, generated)
                try:
                    result["mutants"] = mutants.run(
                        self.repo,
                        commit,
                        command,
                        generated,
                        baseline_seconds=tests["seconds"],
                        targeted=targeted,
                        changed=changed,
                        sandbox=self.sandbox_level(),
                    )
                except (OSError, subprocess.SubprocessError) as exc:
                    self.note(Stop("mutants_failed", f"{type(exc).__name__}: {exc}"[:300]))
                    result["unverified"].append("mutants_failed")
                if result["mutants"] and result["mutants"]["unreliable"]:
                    self.note(
                        Stop("mutants_unreliable", ", ".join(result["mutants"]["unreliable"]))
                    )
                    result["unverified"].append("mutants_unreliable")
            else:
                self.note(Stop("mutants_unsupported"))
        self.stage(
            "checks",
            started,
            tests=tests["passed"] if tests and not tests.get("env_error") else None,
            verification=evidence and evidence["passed"],
            mutants=(result["mutants"] or {}).get("killed"),
            total=(result["mutants"] or {}).get("total"),
        )
        killed = result["mutants"] and f", mutants killed {killed_of(result['mutants'])}"
        if not tests or tests.get("env_error"):
            test_line = "tests: not run" + (" (check environment)" if tests else "")
        else:
            test_line = progress.tests(tests["tail"], not tests["passed"])
        verification_line = f", {verification_status(evidence)}" if evidence else ""
        self.progress.outcome(
            f"checks: {test_line}{verification_line}{killed or ''}"
            f" ({progress.clock(time.monotonic() - started)})"
        )
        return result

    def safely(self, name, check):
        """`check()`, or None with a note when it fails: a model-free check never stops a run."""
        try:
            return check()
        except Exception as exc:  # noqa: BLE001 - an unverified check reports, never blocks
            self.note(Stop("check_unavailable", f"{name}: {type(exc).__name__}: {exc}"[:300]))
            return None

    def signals(self, base, commit, reviewed):
        """Model-free checks on the capture, reusing cached graphs (#321–#327)."""
        if not reviewed:
            return None, None, None, None

        def safely(name, check):
            start = time.monotonic()
            result = self.safely(name, check)
            if name != "graph":
                self.stage(name, start)
            return result

        self.coordination = safely(
            "coordination", lambda: coordination.detect(self.repo, base, commit, self.spec)
        )
        if self.coordination and self.coordination["suspected"]:
            keys = ", ".join(self.coordination["keys"]) or "side channel"
            self.note(Stop("coordination_patch", keys))
        new_g = safely("graph", lambda: self.graph(commit))
        old_g = safely("graph", lambda: self.graph(base))
        start = time.monotonic()
        scan = self.scan(base, commit, new_g=new_g, old_g=old_g)
        self.stage("slop", start)
        risks = safely("risk", lambda: risk.signals(self.repo, base, commit, graph=new_g))
        arch = safely(
            "architecture",
            lambda: architecture.scan(self.store, self.repo, base, commit, new=new_g, old=old_g),
        )
        tq = safely(
            "test_quality",
            lambda: test_quality.scan(
                self.store, self.repo, base, commit, request=self.spec, new=new_g, old=old_g
            ),
        )
        return scan and scan[0], risks, arch, tq

    def scan(self, base, commit, new_g=None, old_g=None):
        """slop.scan() of a capture, computed once; None when the check failed."""
        if commit not in self.scans:
            self.scans[commit] = self.safely(
                "slop",
                lambda: slop.scan(
                    self.store,
                    self.repo,
                    base,
                    commit,
                    new=new_g or self.graph(commit),
                    old=old_g or self.graph(base),
                    request=self.spec,
                ),
            )
        return self.scans[commit]

    def lines(self, base, commit):
        """(non-test lines added, non-test lines removed, test lines added, files touched) from
        `base` to `commit`, by `git diff --numstat`; a binary file counts 0."""
        added = removed = test_added = files = 0
        rows = capture.git(self.repo, "diff", "--numstat", "--no-renames", "-z", base, commit)
        for row in filter(None, rows.split("\0")):
            plus, minus, path = row.split("\t", 2)
            plus, minus = (int(n) if n.isdigit() else 0 for n in (plus, minus))
            files += 1
            if classify.is_test(path):
                test_added += plus
            else:
                added, removed = added + plus, removed + minus
        return added, removed, test_added, files

    def size(self, base, commit):
        """How big the change from `base` to `commit` is."""
        added, removed, test_added, files = self.lines(base, commit)

        def scanned(at):  # no change has no candidates
            return ([], 0) if at == base else self.scan(base, at)

        before, final = scanned(self.round_one or commit), scanned(commit)
        return dict(
            added=added,
            removed=removed,
            test_added=test_added,
            files=files,
            new_files=final and sum(c["kind"] == "new_file" for c in final[0]),
            new_symbols=final and final[1],
            candidates_before=before and len(before[0]),
            candidates_after=final and len(final[0]),
        )

    def net(self, base, commit):
        """Non-test lines the change adds minus those it removes."""
        added, removed, _, _ = self.lines(base, commit)
        return added - removed

    def _send_review(self, session, text):
        try:
            return session.send(text)
        except Stop as stop:
            if (
                stop.code != "writer_failed"
                or not session.model
                or "model" not in stop.detail.lower()
            ):
                raise
            self.note(
                Stop("reviewer_fallback", f"{session.model} unavailable: {stop.detail[:200]}")
            )
            session.model, session.thread = None, None
            return session.send(text)

    def _review_batch(self, session, text, evidence=None):
        """One batch's reply; asked once more, by a fresh reviewer, when it had no verdict (a
        reply cut off or off-format is a failed call, not a review). `evidence` finds the code
        that the reply's unverified items name."""
        reply = self._send_review(session, text)
        if review.parse(reply)[0] is None:
            self.note(Stop("reviewer_retried", reply[:300]))
            session = self.make_reviewer(len(self.reviewers) + 1)
            self.reviewers.append(session)
            reply = self._send_review(session, text)
        return self._settle(session, text, reply, evidence) if evidence else reply

    def _settle(self, session, text, reply, evidence):
        """The reviewer's final reply (#377): when its unverified items name code in the capture,
        it is shown that code once. The first reply stands when that is not possible."""
        items = list(dict.fromkeys(review.unverified(reply)))
        found = items and self.safely("review evidence", lambda: evidence(items))
        if not found:
            return reply
        code, served, refused = found
        self.evidence["refused"] += [f"{what[:200]}: {why}" for what, why in refused.items()]
        if not served:
            return reply
        first = None
        if not session.adapter.reviewer_resumes:
            session.thread, first = None, (text, reply)
        asked = bool(self.coordination and self.coordination["suspected"])
        prompt = review.follow_up(code, refused, asked, first)
        (self.folder / f"evidence-{session.role}.md").write_text(code)
        try:
            # Not `_send_review`: its model fallback starts a session that never saw the packet.
            answer = session.send(prompt)
        except Stop as stop:
            if stop.code == "reviewer_isolation_failed":
                raise
            self.note(Stop("review_evidence_failed", stop.detail[:300]))
            return reply
        if review.parse(answer)[0] is None:
            self.note(Stop("review_evidence_failed", f"no verdict: {answer[:280]}"))
            return reply
        self.evidence["served"] += served
        detail = f"{len(served)} of {len(items)} unverified item(s) served"
        if refused:
            detail += "; not served: " + "; ".join(f"{w[:80]} ({y})" for w, y in refused.items())
        self.note(Stop("review_evidence_served", detail[:300]))
        return review.final(reply, answer)

    def review(
        self,
        base,
        commit,
        previous,
        command=None,
        candidates=None,
        risks=None,
        since=None,
        arch=None,
        tq=None,
        answered=None,
    ):
        started = time.monotonic()
        slim_recheck = bool(since) and not self.review_partial
        self.ownership = None
        self.evidence = dict(served=[], refused=[])
        given = {}  # what the reviewer gets of each diff: its size and what was cut

        def batched(name, start, why, as_git=False, **named):
            size = {}
            parts, complete = capture.review_diff_batches(
                self.repo, start, commit, size=size, **named
            )
            lines = size.get("long_lines")
            if as_git and (lines or not complete):
                return []
            given.update({f"{name}_{key}": value for key, value in size.items()})
            if lines:  # reported, and no cut: see `capture._shorten`
                self.review_shortened = True
                detail = (
                    f"the {name}: unchanged text left out of {sum(lines.values())} line(s) over "
                    f"{capture.LONG_LINE} characters, in "
                    + ", ".join(f"{path} ({count})" for path, count in lines.items())
                )
                seen = Stop("review_long_lines", detail[:300])
                if seen.record() not in self.notes:
                    self.note(seen)
            if not complete:
                self.review_partial = True
                self.note(Stop("review_partial", why))
            return parts

        # A recheck of a change reviewed whole shows the correction alone. A correction larger
        # than one packet goes in batches, as a first review does (#419).
        again = slim_recheck and self.review_shortened
        self.review_partial = self.review_shortened = False
        batches = []
        if not slim_recheck:
            batches = batched("diff", base, "the diff exceeded the review limit")
        elif again:
            # The last review was whole only without unchanged text of long lines. Before #426 it
            # was cut, so this one was given the change again: it still is when its packets now
            # hold the change as git wrote it. A continued attempt then had no reviewed capture:
            # this one shows no correction and gives up the receipt's capture, so that only its
            # own verdict leaves one (`_execute`). Otherwise the recheck stays slim, and the next
            # one tries again.
            batches = batched("diff", base, None, as_git=True)
            slim_recheck = self.review_shortened = not batches
            if batches and self.continuation:
                since, self.review_restarted = None, True
        deltas = [(None, None)]
        if since:
            why = "the correction's diff exceeded the review limit"
            deltas = batched("correction", since, why, what="correction")
        packet = self._context(
            f"reviewer{len(self.reviewers) + 1}",
            lambda: context.reviewer_packet(
                self.store,
                self.repo,
                base,
                commit,
                self.task,
                graph=self.graph(commit),
                since=since,
                concerns=[*(previous or []), *self.unverified, *[a[1] for a in answered or []]],
            ),
        )
        if packet:
            packet, stats = packet
            self.context_stats["reviewers"].append(stats)
        # A packet past the last batch of the change shows the correction under a summary of it.
        summary = None
        if len(deltas) > len(batches):
            summary = capture.stat_summary(self.repo, base, commit)

        def label(parts, idx):
            paths = parts[idx][0]
            return (
                f"batch {idx + 1}/{len(parts)}: {', '.join(paths[:5])}"
                if len(parts) > 1 and paths
                else None
            )

        count = max(len(batches), len(deltas))
        # A correction in batches: each packet judges the previous findings about the files it
        # shows, and the ones no packet shows the file of (`review.routed`).
        judged = None
        if len(deltas) > 1:
            judged = review.routed(
                previous or [],
                [
                    [*deltas[i % len(deltas)][0], *(batches[i][0] if i < len(batches) else [])]
                    for i in range(count)
                ],
            )

        prompts = []
        for idx in range(count):
            shown = idx < len(batches)
            # Each batch of the change carries one batch of the correction, taken in turn.
            turn = idx % len(deltas)
            mine = judged[idx] if judged else previous
            prompts.append(
                review.packet(
                    self.spec,
                    batches[idx][1] if shown else "",
                    analysis=self.analysis,
                    context=packet or None,
                    candidates=candidates,
                    risks=risks,
                    coordination=self.coordination,
                    outside=self.outside,
                    previous=mine,
                    command=command,
                    correction=deltas[turn][1],
                    architecture=arch,
                    test_quality=tq,
                    diff_summary=None if shown else summary,
                    batch_label=label(batches, idx) if shown else None,
                    # an answer goes where its finding goes
                    answers=[a for a in answered or [] if a[0] in mine] if judged else answered,
                    correction_label=label(deltas, turn),
                )
            )

        def evidence(items):
            return context.evidence(self.graph(commit), base, items)

        def ask(session, prompt):
            # A call that fails is that batch's outcome: the other batches keep theirs.
            try:
                return self._review_batch(session, prompt, evidence if self.use_context else None)
            except Stop as stop:
                if stop.code not in ("writer_failed", "host_signed_out", "reviewer_failed"):
                    raise
                return stop

        sessions = []
        for _ in prompts:
            s = self.make_reviewer(len(self.reviewers) + 1)
            self.reviewers.append(s)
            sessions.append(s)

        try:
            if len(sessions) == 1:
                replies = [ask(sessions[0], prompts[0])]
            else:
                with ThreadPoolExecutor(len(sessions)) as pool:
                    replies = list(pool.map(ask, sessions, prompts))
        except Stop as stop:
            if stop.code != "reviewer_isolation_failed":
                raise
            self.review_limitation = stop.detail
            self.note(stop)
            replies = [stop]
        else:
            for failed in replies:
                if isinstance(failed, Stop):
                    self.note(Stop("reviewer_failed", failed.detail[:300]))
        # The change was whole only without unchanged text of long lines. With no verdict on it,
        # the next review is given the change again, as after the cut that it was before #426.
        unanswered = "diff_long_lines" in given
        if all(isinstance(reply, Stop) for reply in replies):
            self.review_partial = self.review_partial or unanswered
            self.stage("review", started, verdict=None, findings=0, **given)
            self.progress.outcome(f"review: the reviewer failed ({replies[0].detail[:60]})")
            return None, []

        verdicts, findings, raised, ownerships = [], [], [], []
        for reply in replies:
            if isinstance(reply, Stop):
                verdicts.append(None)
                continue
            v, fs = review.parse(reply)
            if v is None:
                self.note(Stop("reviewer_unparsed", reply[:300]))
            verdicts.append(v)
            findings += fs
            raised.append(review.unverified(reply))  # by batch: each gets its turn (#425)
            if own := review.ownership(reply):
                ownerships.append(own)
        findings = review.merge(findings)
        unverified = [item for batch in raised for item in batch]
        self.unverified = list(dict.fromkeys(unverified))
        self.unproven = []
        if unverified:
            self.note(Stop("review_unverified", "; ".join(dict.fromkeys(unverified))[:300]))
            if self.use_context:
                self.unproven = (
                    self.safely(
                        "unproven concerns",
                        lambda: context.named(self.graph(commit), base, raised),
                    )
                    or []
                )

        if "coordination" in ownerships:
            self.ownership = "coordination"
        elif "owner" in ownerships:
            self.ownership = "owner"

        if any(v is None for v in verdicts):
            verdict = None
            findings = [] if len(verdicts) == 1 else findings
            # One of several batches without a verdict is a part of the change not reviewed.
            self.review_partial = self.review_partial or len(verdicts) > 1 or unanswered
        elif any(v == "REQUEST_CHANGES" for v in verdicts):
            verdict = "REQUEST_CHANGES"
        else:
            verdict = "APPROVE"

        repeated = sum(bool(_repeats(previous or [], [f["text"]])) for f in findings)
        self.stage(
            "review",
            started,
            verdict=verdict,
            findings=len(findings),
            batches=len(prompts),
            repeated=repeated,
            unverified=len(self.unverified),
            recheck=slim_recheck,
            evidence_served=len(self.evidence["served"]),
            evidence_refused=self.evidence["refused"],
            **given,
        )
        kinds = {}
        for f in findings:
            kinds[f["kind"]] = kinds.get(f["kind"], 0) + 1
        by_kind = ", ".join(f"{n} {k}" for k, n in kinds.items())
        model_label = sessions[0].model or "your model"
        self.progress.outcome(
            f"review ({model_label}): {verdict or 'no verdict'}, "
            f"{len(findings)} finding(s){f' ({by_kind})' if by_kind else ''}"
            f" ({progress.clock(time.monotonic() - started)})"
        )
        return verdict, findings

    def execute(self):
        """Run the task. A safety stop, a failed Git command or an unexpected error is recorded as
        a stopped result (with the traceback in error.txt) and raised as a Stop."""
        import fcntl

        with (self.folder / "worker.lock").open("a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise Stop("internal_error", "Another worker is running this task") from None
            try:
                return self._run_locked()
            finally:
                for session in (self.writer, *self.reviewers):
                    session.close()

    def _run_locked(self):
        self.started = time.monotonic()
        row = self.store.begin(self.task)
        self.spec = row["spec"]
        self.identity = dict(attempt=row["attempt"], revision=row["revision"], intake=self.intake)
        self.store.event(self.task, "intake", **self.identity)
        self._progress = progress.Progress(
            self.folder,
            meta={**self.progress_meta, **self.identity},
            elapsed=lambda: time.monotonic() - self.started,
        )
        try:
            try:
                self.stage("prepare", self.started)
                return self._execute(json.loads(row["result"]) if row["result"] else None)
            except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
                cmd = exc.cmd if isinstance(exc.cmd, list) else [exc.cmd]
                err = (
                    exc.stderr.decode("utf-8", "replace")
                    if isinstance(exc.stderr, bytes)
                    else exc.stderr or ""
                )
                detail = f"{' '.join(map(str, cmd))[:200]}: {err.strip()[:300]}"
                raise Stop("git_failed", detail) from None
            except Stop:
                raise
            except Exception as exc:
                (self.folder / "error.txt").write_text(traceback.format_exc())
                raise Stop("internal_error", f"{type(exc).__name__}: {exc}"[:300]) from exc
        except Stop as stop:
            finalizing = time.monotonic()
            self.progress.stage("recording why the run stopped")
            self.stage("finalize", finalizing)
            self.store.finish(
                self.task,
                dict(
                    task=self.task,
                    **self.identity,
                    **self.used(),
                    **self.continuation,
                    status="stopped",
                    round=getattr(self, "current_round", None),
                    seconds=round(time.monotonic() - self.started, 3),
                    stop=stop.record(),
                    stages=self.stages,
                    notes=self.notes,
                ),
                notify=lambda r: self.progress.emit(
                    "final", "STOPPED: " + r["stop"]["code"], elapsed=r["seconds"], receipt=r
                ),
            )
            raise

    def _resume(self, receipt, findings, outside):
        """The prompts of a continued attempt's one round (#378), as (prompt, fresh): the
        correction prompt for the earlier writer's thread, and what a fresh writer gets when the
        host will not resume that thread (the request and the earlier account of the change come
        first). With no thread to resume, the fresh writer's prompt is the only one."""
        turn = correction(
            findings,
            False,
            review.has_change_block(self.analysis),
            claims=self.use_mutants,
            outside=outside,
            unused=receipt.get("unused_command"),
        )
        fresh = takeover(self.spec, receipt.get("files") or [], self.analysis, turn)
        writer = ((receipt.get("usage") or {}).get("sessions") or {}).get("writer") or {}
        ran_on = receipt.get("host") or self.writer.host
        if not writer.get("thread") or ran_on != self.writer.host:
            why = "recorded no writer thread" if ran_on == self.writer.host else f"ran on {ran_on}"
            self.note(Stop("continue_thread_unavailable", f"the earlier attempt {why}"))
            return fresh, None
        self.writer.thread, self.writer.thread_usage = writer["thread"], writer.get("thread_usage")
        if receipt.get("revision") == self.identity["revision"]:
            return turn, fresh
        # What `harness amend` appended since the request that attempt was given.
        try:
            before = (self.folder / f"request-{receipt.get('revision')}.md").read_text().rstrip()
        except OSError:
            before = ""
        added = self.spec[len(before) :] if before and self.spec.startswith(before) else self.spec
        return AMENDED.format(amendment=added.strip()) + turn, fresh

    def _first_turn(self, prompt, turn, fresh=None):
        """The writer's reply to an attempt's first prompt. A continued thread the host will not
        resume is replaced by a fresh writer, which gets `fresh` (#378); an unavailable default
        model, by the user's model."""
        try:
            return self.writer.send(prompt, listener=turn)
        except Stop as stop:
            if stop.code != "writer_failed":
                raise
            if fresh:
                self.note(Stop("continue_thread_unavailable", stop.detail[:300]))
                self.writer.thread = None
                return self._first_turn(fresh, turn)
            if (
                self._explicit_writer_model
                or not self.writer.model
                or "model" not in stop.detail.lower()
            ):
                raise
            self.note(
                Stop("writer_fallback", f"{self.writer.model} unavailable: {stop.detail[:200]}")
            )
            self.writer.model, self.writer.effort, self.writer.thread = None, None, None
            return self.writer.send(prompt, listener=turn)

    def _execute(self, prior):
        receipt, findings = None, []
        if self.continued:
            receipt, findings, _ = continuing(self.store, self.task, prior)
        if receipt:
            # Recorded before anything can stop the run, so a stopped continuation can be continued.
            self.continuation = dict(continued_from=receipt.get("attempt") or "legacy")
            prior = receipt
        start = time.monotonic()
        self.progress.stage("capturing the starting revision")
        try:
            start_head = capture.head(self.repo)
        except subprocess.CalledProcessError:
            raise Stop("no_commits", str(self.repo)) from None
        branch = capture.branch(self.repo)
        hidden = capture.hidden_state(self.repo)
        withheld = []
        # Reuse the task's original start snapshot on an amended/retried run on the same HEAD,
        # so the reviewer and result see the whole task diff instead of just the delta (#319).
        start_ref = f"refs/myharness/{self.task}/start"
        base = capture.existing_start(self.repo, start_ref, start_head)
        if not base:
            base = capture.snapshot(
                self.repo,
                start_head,
                start_head,
                start_ref,
                f"Harness {self.task} start",
            )
        self.stage("capture", start, round=0)
        if not receipt:
            self.progress.stage("preparing the writer's context")
        packet = not receipt and self._context(
            "writer",
            lambda: context.writer_packet(
                self.store, self.repo, base, self.spec, self.task, graph=self.graph(base)
            ),
        )
        if packet:
            packet, self.context_stats["writer"] = packet
        if unreadable := unreadable_inputs(self.spec):
            self.note(Stop("request_needs_inline_content", ", ".join(unreadable)[:300]))
        prompt = brief(self.spec, packet, bool(coordination.DEFECT.search(self.spec)))
        outside = None
        commit, checked, verdict = base, None, None
        pending_verification = None
        told = set()  # checks already told they fail the same way on the base commit (#373)
        claims = {}
        last_survivors = []
        cut = False
        settled = False
        reviewed = None
        live_edited = []
        captured_edits = ()
        last_diagram = None
        fresh = None
        if receipt:
            # #378: this attempt is the earlier one's next correction round, and the only one. The
            # loop starts from what that attempt left: its account, its pending verification, its
            # surviving mutants and the capture its reviewer saw.
            self.rounds = 1
            self.analysis = receipt.get("root_cause") or ""
            outside = next(
                (
                    note["detail"]
                    for note in receipt.get("notes") or []
                    if note["code"] == "owner_fix_outside_scope"
                ),
                None,
            )
            verification = receipt.get("verification") or {}
            if not verification.get("passed", True):
                pending_verification = verification["command"]
            last_survivors = (receipt.get("mutants") or {}).get("survivors", [])
            claims = {
                (claim["path"], claim["line"], claim["mutant"]): claim["reason"]
                for claim in receipt.get("unobservable_claims") or []
            }
            # An amended request asks more of the whole change, so all of it is reviewed again.
            same = (receipt.get("base"), receipt.get("revision")) == (
                base,
                self.identity["revision"],
            )
            if same and _captured(self.repo, receipt.get("reviewed")):
                reviewed = receipt["reviewed"]
                self.review_shortened = bool(receipt.get("review_shortened"))
            prompt, fresh = self._resume(receipt, findings, outside)
        base_graph = self._graphs.get(base)

        for round_ in range(1, self.rounds + 1):
            self.current_round = round_
            self.unused = None
            started = time.monotonic()
            identity = dict(self.identity, task=self.task, round=round_)
            if round_ > 1:
                last_diagram = diagram.read(self.folder)
                diagram.publish(self.folder, identity=identity, stage="updating")
            self.log(f"harness: round {round_}: writer")
            why = ""
            if findings:
                why = f" ({'cut' if cut else 'correction'}: {len(findings)} finding(s))"
            self.progress.stage(f"writer, round {round_}{why}", writer=True, round=round_)
            live = diagram.LiveDiagram(self.folder, identity, base_graph, live_edited)
            turn = self.progress.turn(
                self.writer.host, self.repo, on_edit=live.edit, on_update=live.update
            )
            try:
                if round_ == 1:
                    reply = self._first_turn(prompt, turn, fresh)
                else:
                    reply = self.writer.send(prompt, listener=turn)
            except Stop as stop:
                if round_ == 1 or stop.code != "writer_failed":
                    raise
                if last_diagram:
                    diagram.write(self.folder, last_diagram)
                self.note(Stop("correction_failed", stop.detail[:300]))
                break
            finally:
                turn.close()
            self.stage("write", started, round=round_)
            self.progress.outcome(
                f"writer, round {round_}: done ({progress.clock(time.monotonic() - started)})"
            )
            self.progress.stage(f"capturing the change, round {round_}")
            # the findings it answered without a code change: the next review reads the answers
            answered = [
                (findings[n - 1], why)
                for n, why in sorted(answers(reply).items())
                if 1 <= n <= len(findings)
            ]
            if capture.branch(self.repo) != branch:
                raise Stop("checkout_moved", "the writer switched branches")
            if capture.advanced(self.repo, start_head) and not any(
                n["code"] == "writer_committed" for n in self.notes
            ):
                self.note(
                    Stop(
                        "writer_committed",
                        f"HEAD moved from {start_head[:12]} to {capture.head(self.repo)[:12]}",
                    )
                )
            capture_started = time.monotonic()
            previous = commit
            previous_passed = bool(checked and checked["tests"] and checked["tests"]["passed"])
            commit = capture.snapshot(
                self.repo,
                start_head,
                base,
                f"refs/myharness/{self.task}/round-{round_}",
                f"Harness {self.task} round {round_}",
                hidden_before=hidden,
                withheld=withheld,
            )
            checked = None
            self.round_one = self.round_one or commit
            if withheld:
                self.note(Stop("hidden_edit_withheld", ", ".join(sorted(set(withheld)))[:300]))
            changed = capture.changed_files(self.repo, base, commit)
            # A failed correction may emit events after the last successful snapshot.
            captured_edits = tuple(live_edited)
            self.stage("capture", capture_started, round=round_)
            if missing := blocked_input(reply):
                # The writer will not guess input it cannot read; another round would repeat the
                # blocker, so stop here and hand the question to the orchestrator (#338).
                self.note(Stop("blocked_input", missing[:300]))
                findings = [
                    f"The writer is blocked on missing input: {missing} Answer it with "
                    f"`harness amend {self.task}` (paste the content inline) and rerun."
                ]
                break
            if not changed:
                self.note(Stop("no_changes"))
                break
            command, verification = None, pending_verification
            verified = False
            reported = checks.reported_command(reply)
            if reported:
                unusable = None
                ok_cmd, bad_reason = checks.safe_test_command(reported)
                if not ok_cmd:
                    unusable = bad_reason
                    self.note(Stop("unsafe_test_command", f"{bad_reason}: {reported[:120]}"))
                elif placeholder := checks.unresolved_placeholder(reported):
                    unusable = PLACEHOLDER_COMMAND.format(placeholder=placeholder)
                    self.note(
                        Stop("test_command_placeholder", f"{placeholder} in {reported[:160]}")
                    )
                elif (kind := checks.command_kind(reported)) == "ambiguous":
                    unusable = AMBIGUOUS_COMMAND
                    self.note(Stop("check_command_ambiguous", reported[:200]))
                elif kind != "verification":
                    command = reported
                elif verification and checks.normalize_command(
                    reported, self.repo
                ) == checks.normalize_command(verification, self.repo):
                    pass  # the one that failed, however spelled: rerun, since Harness saw it fail
                elif verification and checks.checks_nothing(reported):
                    # A command that checks nothing cannot stand in for one Harness saw fail.
                    unusable = NO_CHECK_COMMAND
                    self.note(Stop("verification_replacement_ignored", reported[:200]))
                else:
                    # A different verification command replaces the one that failed before
                    # (#421), and Harness runs it. Once it has seen a verification command fail
                    # on this change, a pass is never taken from the writer's own run: not for
                    # another spelling, a later round or a continued attempt. Until then one the
                    # writer ran and passed is trusted (#332).
                    if verification:
                        self.note(
                            Stop(
                                "verification_command_replaced",
                                f"`{verification[:120]}` failed; now `{reported[:120]}`",
                            )
                        )
                    elif not _saw_verification_fail(self.store, self.task, self.notes, receipt):
                        verified = checks.already_verified(
                            turn.ran, turn._edit_seq, reported, self.repo
                        )
                    verification = reported
                    if verified:
                        self.note(Stop("heavy_build_not_rerun", reported[:200]))
                if unusable:
                    self.unused = dict(command=progress.short(reported, 200), reason=unusable)
            detected = checks.detect_for_change(self.repo, changed)
            fallbacks = checks.writer_test_commands(turn.ran, turn._edit_seq, self.repo)
            # Commands that passed before for these packages and are still fresh (#373): the
            # first runs when the writer reported none, before detection; all are fallbacks.
            remembered = self.use_context and self.safely(
                "memory",
                lambda c=commit, f=changed: context.verified(self.store, self.repo, c, f),
            )
            if remembered and not command:
                command = remembered[0]["command"]
                used = Stop(
                    "check_command_remembered",
                    f"`{command[:160]}` (task {remembered[0]['task']})",
                )
                if used.record() not in self.notes:
                    self.note(used)
            command = command or detected or next(iter(fallbacks), None)
            fallbacks += [m["command"] for m in remembered or []]
            if detected:
                fallbacks.append(detected)
            fallbacks = list(dict.fromkeys(fallbacks))
            recent = analysis(reply)
            self.analysis = merged(self.analysis, recent)
            try:
                flow = diagram.explanation(reply, self.repo, commit)
            except Exception:  # noqa: BLE001 - a malformed example cannot veto the change
                flow = None
            # Publish the writer's account before graph building or verification.
            view_args = dict(
                base=base,
                commit=commit,
                changed=changed,
                identity=identity,
                flow=flow,
                analysis=recent,
            )
            provisional = diagram.publish(self.folder, self.repo, **view_args, stage="provisional")
            self.progress.stage("analysing the captured change")
            verdict = None
            outside = self.outside = out_of_scope(reply)
            self.notes = [n for n in self.notes if n["code"] != "owner_fix_outside_scope"]
            if outside:
                self.note(Stop("owner_fix_outside_scope", outside[:300]))
            candidates, risks, arch, tq = self.signals(base, commit, reviewed=not cut)
            new_claims = {}
            for p, n, why in CLAIM.findall(reply):
                for m in last_survivors:
                    if (m["path"], m["line"]) == (p, int(n)):
                        new_claims[(p, int(n), m["description"])] = why
            claims.update(new_claims)
            to_verify = list(findings or [])
            to_verify += [
                f"The writer says the surviving mutant at {p}:{n} ({desc}) is unobservable: "
                f"{why} Raise a finding if that is wrong."
                for (p, n, desc), why in new_claims.items()
            ]
            # Fast-fail gate (#323): skip review when changed Python has a SyntaxError.
            skip_review = cut or (
                round_ < self.rounds and _syntax_broken(self.repo, commit, changed)
            )
            if not skip_review and self.review_limitation:
                # Avoid computing a packet that will never be sent.
                self.note(Stop("reviewer_failed", self.review_limitation))
                self.stage("review", time.monotonic(), verdict=None, findings=0, skipped=True)
                self.progress.outcome("review unavailable · " + self.review_limitation)
                skip_review = True
            self.log(f"harness: round {round_}: checks" + ("" if skip_review else " and review"))
            has_checks = bool(command or verification)
            self.progress.stage(
                ("checks" if has_checks else "no test command")
                + (
                    ""
                    if skip_review
                    else f"{' and ' if has_checks else '; '}review ({self.reviewer_model})"
                )
            )
            with ThreadPoolExecutor(2) as pool:
                review_job = None
                if not skip_review:
                    review_job = pool.submit(
                        self.review,
                        base,
                        commit,
                        to_verify or None,
                        command,
                        candidates,
                        risks,
                        reviewed if to_verify else None,
                        arch,
                        tq,
                        answered,
                    )
                checked = (
                    self.check(
                        base,
                        commit,
                        command,
                        changed=changed,
                        fallbacks=fallbacks,
                        verification=verification,
                        verified=verified,
                    )
                    if has_checks
                    else None
                )
                tests = checked and checked["tests"]
                evidence = checked and checked["verification"]
                diagram_tests = self._check_summary(tests) or dict(skipped=True)
                if checked and provisional:
                    try:
                        provisional["tests"] = diagram_tests
                        provisional["solution"] = diagram.solution(provisional)
                        diagram.write(self.folder, provisional)
                    except Exception:  # noqa: BLE001, S110 - continue to the real review
                        pass
                review_findings = []
                if review_job:
                    verdict, review_findings = review_job.result()
                    if verdict:
                        reviewed = commit
                    elif self.review_restarted:
                        reviewed = None  # as before #426: the next attempt reviews all again
                    try:
                        evolve.record_signals(
                            self.store,
                            self.task,
                            round_,
                            slop_cands=candidates,
                            risks=risks,
                            arch=arch,
                            tq=tq,
                            findings=review_findings,
                        )
                    except Exception:  # noqa: BLE001, S110 - telemetry never affects the run
                        pass
            try:
                diagram.write(
                    self.folder,
                    diagram.build(
                        self.repo,
                        **view_args,
                        graph=self.graph(commit),
                        review=verdict,
                        arch=arch,
                        tests=diagram_tests,
                        findings=review_findings,
                        stage="verified",
                    ),
                )
            except Exception:  # noqa: BLE001, S110 - diagram never affects the run
                pass
            last_survivors = (checked and checked["mutants"] or {}).get("survivors", [])
            if not command:
                self.note(Stop("no_test_command"))
            sent, findings, sources, kinds = findings, [], [], []
            failed_check = None
            marked = {}  # a finding that quotes output -> its text for the writer, output marked
            if evidence and evidence["passed"]:
                pending_verification = None
            for source, label, outcome in (
                ("tests", "test suite", tests),
                ("verification", "verification command", evidence),
            ):
                if not outcome or outcome["passed"]:
                    continue
                tail, on_base = outcome["tail"], outcome.get("base")
                found = None  # Harness's words and the output they quote, in turn
                if source == "tests" and outcome.get("container"):
                    code = "checks_container_unreachable"
                elif outcome.get("env_error"):
                    code = (
                        "checks_environment_failed"
                        if source == "tests"
                        else "verification_environment_failed"
                    )
                elif outcome.get("preexisting"):
                    if outcome["ran"] or on_base["ran"]:
                        code = (
                            "preexisting_test_failure"
                            if source == "tests"
                            else "preexisting_verification_failure"
                        )
                    else:
                        code = (
                            "checks_environment_failed"
                            if source == "tests"
                            else "verification_environment_failed"
                        )
                    if source not in told and _tail_touches_changed(tail, changed, self.repo):
                        told.add(source)
                        found = (
                            f"The {label} fails after your change the same way it fails on the "
                            f"base commit (`{outcome['command']}`). If your change was meant to "
                            "fix it, it has not:\n",
                            tail[-2000:],
                        )
                else:
                    code = "tests_failed" if source == "tests" else "verification_failed"
                    failed_check = failed_check or label
                    new = outcome.get("new_failures")
                    if on_base and not on_base["passed"] and new and on_base["failed"]:
                        shown = [ln for ln in tail.splitlines() if any(t in ln for t in new)]
                        found = (
                            f"The {label} has {len(new)} new failing test(s) on your change "
                            f"(`{outcome['command']}`): ",
                            ", ".join(new[:20]),
                            f". {len(outcome['failed']) - len(new)} other failure(s) also occur "
                            "on the base commit, before your change.\n",
                            "\n".join(shown)[-2000:],
                        )
                    elif on_base and not on_base["passed"]:
                        found = (
                            f"The {label} fails on your change (`{outcome['command']}`); it also "
                            "fails on the base commit, differently. The end of the base output:\n",
                            on_base["tail"][-1000:],
                            "\nOn your change:\n",
                            tail[-2000:],
                        )
                    else:
                        found = (
                            f"The {label} fails on your change (`{outcome['command']}`):\n",
                            tail[-2000:],
                        )
                if found:
                    if source == "verification":
                        pending_verification = verification
                    text = "".join(found)
                    marked[text] = untrusted.data_parts(found)
                    findings.append(text)
                    sources.append(source)
                self.note(Stop(code, tail[-300:]))
            if checked and checked["mutants"]:
                findings += [
                    f
                    for m, f in zip(
                        checked["mutants"]["survivors"], checked["mutants"]["findings"], strict=True
                    )
                    if (m["path"], m["line"], m["description"]) not in claims
                ]
                sources += ["mutants"] * (len(findings) - len(sources))
            kinds += ["requirement"] * len(findings)
            findings += [f["text"] for f in review_findings]
            sources += ["reviewer"] * len(review_findings)
            kinds += [f["kind"] for f in review_findings]
            if checked and (checked["mutants"] or {}).get("unreliable") and round_ < self.rounds:
                findings.append(
                    UNRELIABLE_FINDING.format(
                        files=", ".join(checked["mutants"]["unreliable"]),
                        command=checked["command"],
                    )
                )
                sources.append("mutants")
                kinds.append("requirement")
            if (
                not cut
                and self.coordination
                and self.coordination["suspected"]
                and self.ownership == "coordination"
                and not outside
            ):
                keys = ", ".join(self.coordination["keys"]) or "a side channel"
                cited = coordination.evidence(self.coordination)
                text = COORDINATION_FINDING.format(keys=keys, evidence=cited)
                marked[text] = COORDINATION_FINDING.format(
                    keys=keys, evidence=untrusted.data(cited)
                )
                findings.append(text)
                sources.append("coordination")
                kinds.append("cause")
            self.raised += [
                (source, text, None if source in ("tests", "verification", "mutants") else kind)
                for source, text, kind in zip(sources, findings, kinds, strict=True)
            ]
            settled = cut and not findings
            if cut:
                sizes = None
                if not failed_check:
                    sizes = self.safely(
                        "growth",
                        lambda p=previous, c=commit: (
                            self.net(base, p),
                            self.net(base, c),
                            not capture.changed_files(self.repo, p, c),
                        ),
                    )
                if failed_check or (sizes and sizes[1] > sizes[0]):
                    to = "the last passing change" if previous_passed else "the previous capture"
                    ref = f"refs/myharness/{self.task}/round-{round_ - 1}"
                    self.restore = self.safely(
                        "restore",
                        lambda r=ref, p=previous, c=commit, t=to: restore(self.repo, r, p, c, t),
                    )
                    why = (
                        f"the {failed_check} fails"
                        if failed_check
                        else f"the net non-test lines (added minus removed) grew from "
                        f"{sizes[0]} to {sizes[1]}"
                    )
                    self.note(Stop("cut_failed", f"{why} after the removal round"))
                    findings = sent + findings
                    break
                if settled and (sizes is None or sizes[2]):
                    self.removal_candidates = sent
            if not findings:
                break
            cut = all(k in CUTS for k in kinds)
            if outside and cut:
                break
            last = round_ == self.rounds
            if cut and last:
                self.note(
                    Stop("cut_skipped", f"{len(findings)} removal candidate(s), no round left")
                )
                self.removal_candidates, findings, settled = findings, [], True
                break
            if last:
                self.note(Stop("rounds_exhausted", f"{len(findings)} finding(s) remain"))
                if _repeats(sent, findings):
                    self.note(Stop("findings_repeated", _repeats(sent, findings)[:300]))
                break
            sent_unproven = [] if cut else self.unproven[:UNPROVEN_LIMIT]
            if sent_unproven:
                self.note(
                    Stop(
                        "review_unverified_forwarded",
                        f"{len(sent_unproven)} sent of {len(self.unproven)} that name code or "
                        f"the change, {len(self.unverified)} unverified in all: "
                        + "; ".join(c[:80] for c in sent_unproven),
                    )
                )
            prompt = correction(
                [marked.get(f, f) for f in findings],
                cut,
                review.has_change_block(self.analysis),
                claims=self.use_mutants and not cut,
                outside=outside,
                unproven=sent_unproven,
                unused=self.unused,
            )
        status = (
            "approved"
            if commit != base
            and not findings
            and checked
            and checked["tests"]
            and checked["tests"]["passed"]
            and (not checked["verification"] or checked["verification"]["passed"])
            and (verdict == "APPROVE" or settled)
            and not checked["unverified"]
            and not self.review_partial
            and not outside
            and not withheld
            else "needs_attention"
        )
        self.claims = [
            dict(path=p, line=n, mutant=desc, reason=why) for (p, n, desc), why in claims.items()
        ]
        self.removal_only = settled
        self.start_head = start_head
        # The capture a reviewer saw in full: what a continued attempt's re-review starts from.
        self.reviewed = None if self.review_partial else reviewed
        return self.result(status, base, commit, checked, verdict, findings, captured_edits, prior)

    @staticmethod
    def _check_summary(outcome):
        if outcome is None:
            return None
        summary = {
            k: outcome.get(k)
            for k in ("command", "exit", "passed", "env_error", "seconds", "container", "sandbox")
        }
        summary["preexisting"] = outcome.get("preexisting", False)
        if on_base := outcome.get("base"):
            summary["base"] = {k: on_base[k] for k in ("passed", "exit", "seconds")}
            summary["failed"] = outcome["failed"][:20]
            summary["new_failures"] = outcome["new_failures"][:20]
            summary["ran"] = outcome["ran"]
        if "source" in outcome:
            summary["source"] = outcome["source"]
        return summary

    def result(self, status, base, commit, checked, verdict, findings, edits, prior):
        finalizing = time.monotonic()
        self.progress.stage("preparing the final result")
        sessions = [self.writer, *self.reviewers]
        files = capture.changed_files(self.repo, base, commit) if commit != base else []
        size = self.safely("size", lambda: self.size(base, commit))
        total_bd = hosts._empty_breakdown()
        for s in sessions:
            for k, v in s.breakdown.items():
                total_bd[k] += v
        result = dict(
            **self.identity,
            **self.used(),
            **self.continuation,
            task=self.task,
            status=status,
            head=getattr(self, "start_head", None),
            base=base,
            commit=commit,
            files=files,
            possible_concurrent_files=capture.possible_concurrent_files(
                self.repo, files, edits, prior if prior and prior.get("base") == base else None
            ),
            size=size,
            rounds=len(self.writer.turns),
            tests=self._check_summary(checked and checked["tests"]),
            verification=self._check_summary(checked and checked["verification"]),
            mutants=checked
            and checked["mutants"]
            and {k: checked["mutants"][k] for k in ("total", "killed", "survivors")},
            review=verdict,
            reviewed=getattr(self, "reviewed", None),
            review_shortened=self.review_shortened,
            unobservable_claims=getattr(self, "claims", []),
            unused_command=self.unused,
            open_findings=findings,
            removal_candidates=self.removal_candidates,
            restore=self.restore,
            root_cause=self.analysis if review.has_change_block(self.analysis) else None,
            removal_only=bool(getattr(self, "removal_only", False)),
            coordination=self.coordination
            and dict(
                suspected=self.coordination["suspected"],
                keys=self.coordination["keys"],
                ownership=self.ownership,
            ),
            notes=[n for n in self.notes if n["kind"] == ADVISORY],
            usage=dict(
                tokens=sum(s.tokens for s in sessions),
                breakdown=total_bd,
                sessions={
                    s.role: dict(
                        tokens=s.tokens,
                        breakdown=s.breakdown,
                        seconds=s.seconds,
                        turns=len(s.turns),
                        thread=s.thread,
                        thread_usage=s.thread_usage,
                    )
                    for s in sessions
                },
            ),
            stages=self.stages,
            seconds=round(time.monotonic() - self.started, 3),
            context=self.context_stats,
        )
        if self.use_context:
            try:
                self.context_stats["remembered"] = context.remember(
                    self.store, self.repo, self.task, self.spec, result, self.raised
                )
                if checked and checked["tests"] and checked["tests"]["passed"]:
                    # The command Harness itself ran and saw pass in the check copy (#373).
                    self.context_stats["remembered"] += context.remember_command(
                        self.store,
                        self.repo,
                        self.task,
                        commit,
                        files,
                        checked["command"],
                    )
            except Exception as exc:  # noqa: BLE001 - memory must never fail a finished run
                self.note(Stop("context_unavailable", f"write-back: {exc}"[:300]))
                result["notes"] = [n for n in self.notes if n["kind"] == ADVISORY]

        def notify(receipt):
            message = receipt.get("pending_message") or (
                f"{receipt['rounds']} round(s) · {receipt['usage']['tokens']:,} tokens"
            )
            self.progress.emit(
                "final",
                f"{receipt['status'].upper()} · {message}",
                elapsed=receipt["seconds"],
                receipt=receipt,
            )

        self.stage("finalize", finalizing)
        result["seconds"] = round(time.monotonic() - self.started, 3)
        self.store.finish(self.task, result, notify=notify)
        return result
