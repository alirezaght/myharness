"""`harness run`: the whole change in code, one compact result (#304, #313).

    writer → capture → slop, risk, coordination → tests ∥ review → findings? → same writer → result

The run ends APPROVED when the captured commit's delivered tests pass and the reviewer approves.
Findings go back to the same writer for one correction round. A round that answers only `remove`
and `reuse` findings is a cut: it may add nothing and gets no second review. When findings
remain, the run ends NEEDS_ATTENTION with them: Harness reports instead of blocking. Mutation
testing runs only when asked (--mutants). Only a safety stop (stops.SAFETY) ends a run early.
"""

import re
import shlex
import subprocess
import time
import traceback
from concurrent.futures import ThreadPoolExecutor

from . import capture, checks, context, coordination, mutants, progress, review, risk, slop
from .hosts import Session
from .stops import ADVISORY, Stop

ROUNDS = 2  # the first write and one correction
CUTS = ("remove", "reuse")  # the finding kinds a removal round answers
# Only the paths the cut modified or deleted, read literally (no glob or pathspec magic).
RESTORE = "git --literal-pathspecs restore --source={ref} --worktree -- {paths}"
# A different, stronger model reviews than the one that wrote (independent blind spots); token
# counts do not depend on the model. Falls back to the user's own model when it is unavailable.
# Each role gets the model that is best at it (owner's choice, 2026-12-07). Claude: the user's
# default (Opus) writes, Fable reviews. Codex: Sol writes, Astra reviews. (model, effort); None
# keeps the user's own setting.
WRITER_MODEL = {"claude": (None, None), "codex": ("gpt-6.2-sol", "medium")}
REVIEWER_MODEL = {"claude": "fable", "codex": "gpt-6.2-astra"}

# The writer's brief (#313): cause first, then the smallest change that reuses existing code and
# adds nothing on the slop list, keeping the four engineering qualities. Its final CHANGE block is
# one analysis; a defect (#257) adds the owner-side preference, and the ordering analysis when
# its request names order, timing, retries or duplicates.
BRIEF = """{request}
{context}
Before your first edit, find {target} and the component that owns it.
Make the smallest change there, reusing existing code. Add none of this: code that does nothing;
a new helper or layer where an existing one would do; checks for cases that cannot happen;
comments or docs that restate the code; tests that mirror the implementation; edits to files the
change does not need.
Follow the code's existing patterns and names. Validate untrusted input at the boundary and keep
the existing auth, secret and injection guards. Make no query, network or paid call per item where
a batch or an existing cache would do, and no unbounded read on a request path.
Test {tested} once, through public behavior, and run the tests.{defect}
Begin with a short numbered plan, and start each step's narration with `Step N:`.
End your reply with only this block, then the test command, and no other summary:
CHANGE:
- {first}
- OWNER: {owner}{fields}
- CHANGE: the smallest change, in one or two lines
- REUSE: the existing code it uses instead of adding
TEST_COMMAND: <the shell command, run from the repository root, that runs the whole test suite>"""
FEATURE_BRIEF = dict(
    target="the place this behavior belongs",
    tested="each stated behavior",
    defect="",
    first="PLACE: where the behavior belongs",
    owner="the component that owns it",
    fields="",
)
OWNER_SIDE = """
Prefer the owner-side fix{race}. If the request rules that fix out (another service or
repository, an API or interface it says to keep, files it may not change), do not coordinate around
it: add the line `OUT_OF_SCOPE: <the owner-side fix>` after the block. A risk you can name in code
you may change is yours to fix in this change, not OUT_OF_SCOPE."""
DEFECT_BRIEF = dict(
    target="the cause of the defect",
    tested="each stated behavior and the regression",
    defect=OWNER_SIDE.format(race=""),
    first="CAUSE: the outcome that must hold, and why it fails today",
    owner="the component that holds the facts that outcome depends on",
    fields="",
)
# Only a defect whose request names order, timing, retries or duplicates gets the ordering
# analysis: asked of any other defect, it invents races and adds locks the defect does not need.
ORDERING_BRIEF = dict(
    DEFECT_BRIEF,
    defect=OWNER_SIDE.format(
        race=", and test a follow-up message that never arrives: coordination added\n"
        "between components only moves the race"
    ),
    fields="""
- ORDERS: what happens when the messages involved arrive in either order, twice (one after the
  other or at the same time), or never
- OPTIONS: the owner-side fix (the owner settles the outcome when its own facts change) and the
  local patch (a new flag, cookie, header, retry or follow-up message), and what each leaves broken
- CHOICE: the one you implement, and why; fix what it would still leave of this defect in code
  you may change, so it leaves nothing""",
)
PACKET = "Existing code related to this request. Use these before adding anything:"

CORRECT = """Independent checks of your last change found the problems below. {task} Run the
tests again.{outside}{claim}

{findings}

End your reply with {ending}"""
FIX = "Fix only what they name, within the original request, and keep every test passing."
CUT = "Make these deletions or replacements, add nothing else, and keep the suite passing."
OUTSIDE_LINE = """
For a finding that needs the change you named OUT_OF_SCOPE: if the request allows it, make it and
drop that line; if not, repeat the line and do not coordinate around it."""
CLAIM_LINE = """
A surviving mutant that cannot change any observable behavior needs no test: instead write one
line `UNOBSERVABLE: <path>:<line> <why>` (an independent reviewer checks the claim)."""
ENDING = "the TEST_COMMAND line."
CHANGE_ENDING = (
    "only the CHANGE block lines that differ for the change you now deliver (always `- CHANGE:`, "
    "and `- CHOICE:` when your choice changed), then the TEST_COMMAND line last, and no other "
    "summary."
)

CLAIM = re.compile(r"^\s*UNOBSERVABLE:\s*(\S+?):(\d+)\s+(.+?)\s*$", re.MULTILINE)
FIELDS = (
    "CAUSE",
    "PLACE",
    "OWNER",
    "CHANGE",
    "REUSE",
    "CHOICE",
    "ORDERS",
    "OPTIONS",
)
# `- OWNER: …`, `1. OWNER: …`, `**OWNER:** …` and `- **OWNER**: …` all count.
_LABEL = r"^[ \t]*(?:[-*+]|\d+[.)])?[ \t]*(?:\*\*|__)?(%s)(?:\*\*|__)?[ \t]*:(?:\*\*|__)?[ \t]*"
ANALYSIS = re.compile(
    _LABEL % "|".join(FIELDS)
    + r"(.+(?:\n(?!"
    + _LABEL.replace("(%s)", "(?:%s)") % ("|".join(FIELDS) + "|OUT_OF_SCOPE|TEST_COMMAND")
    + r"|[ \t]*$).+)*)",
    re.MULTILINE,
)
OUT_OF_SCOPE = re.compile(_LABEL % "OUT_OF_SCOPE" + r"(.+?)[ \t]*$", re.MULTILINE)
# "OUT_OF_SCOPE: none", "n/a (the fix is in scope)" or "done: made in this change" is not a
# proposal.
NOT_A_PROPOSAL = re.compile(
    r"^(none|n/?a|not applicable|nothing|nil|in scope|done|fixed|resolved|-+)(\W|$)|^no\W*$",
    re.IGNORECASE,
)
COORDINATION_FINDING = (
    "Harness coordination check: the reviewer found that this defect fix coordinates components "
    "({keys}) instead of repairing the component that owns the facts:\n{evidence}\nMake the owner "
    "settle the outcome itself when its facts change, with no follow-up message, and add a test "
    "where the follow-up never arrives. If the request rules that fix out, end with "
    "OUT_OF_SCOPE: <the owner-side fix>."
)
UNRELIABLE_FINDING = (
    "Mutation testing could not check {files}: the test command `{command}` fails on that code "
    "once it is reformatted (a format or lint check), so it cannot tell a mutant from formatting. "
    "Report a TEST_COMMAND that runs only the tests."
)


def brief(spec, packet, defect):
    """The writer's first prompt for `spec`, with the context packet framed as code to reuse."""
    context = f"\n{PACKET}\n{packet}\n" if packet else ""
    variant = FEATURE_BRIEF
    if defect:
        variant = ORDERING_BRIEF if coordination.ORDERING.search(spec) else DEFECT_BRIEF
    return BRIEF.format(request=spec.strip(), context=context, **variant)


def analysis(reply):
    """The writer's CHANGE block, in FIELDS order, one `KEY: value` per line; '' when none."""
    fields = {}
    for key, value in ANALYSIS.findall(reply or ""):
        if value := " ".join(value.replace("**", "").split()):
            fields[key] = value  # a bare `CHANGE:` header is not a value
    return "\n".join(f"{k}: {fields[k]}" for k in FIELDS if k in fields)


def merged(previous, restated):
    """The CHANGE block after a correction: the fields the writer restated replace the earlier
    ones, and the rest stay (a correction restates only what changed)."""
    fields = dict(line.split(": ", 1) for line in f"{previous}\n{restated}".splitlines() if line)
    return "\n".join(f"{k}: {fields[k]}" for k in FIELDS if k in fields)


def correction(findings, cut, change_block, claims, outside=None):
    """The writer's correction prompt: a cut (only `remove`/`reuse` findings) adds nothing; when
    the writer named an `outside` fix, a finding that needs it is made (and the line dropped) if
    the request allows it, and otherwise the line is repeated."""
    return CORRECT.format(
        task=CUT if cut else FIX,
        outside=OUTSIDE_LINE if outside else "",
        claim=CLAIM_LINE if claims else "",
        findings="\n".join(f"{i}. {f}" for i, f in enumerate(findings, 1)),
        ending=CHANGE_ENDING if change_block else ENDING,
    )


def restore(repo, ref, previous, commit, to):
    """How to bring the checkout back from `commit` to the capture `previous` (named by `ref`)
    after a failed cut: a command that restores only the paths the cut modified or deleted, and the
    paths it added, named for the developer to delete. Files the cut did not touch, such as hidden
    files with the developer's own edits, are left alone. None when the captures are the same."""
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


def out_of_scope(reply):
    """The owner-side fix the writer says lies outside the request, or None."""
    match = OUT_OF_SCOPE.search(reply or "")
    value = match and match[2].replace("**", "").strip().strip("`'\"").strip()
    return value if value and not NOT_A_PROPOSAL.match(value) else None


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
        reviewer_effort="medium",
        rounds=ROUNDS,
        home=None,
        log=print,
        use_context=True,
        use_mutants=False,
    ):
        self.store, self.task, self.repo = store, task, repo
        self.spec = store.get(task)["spec"]
        self.folder = store.folder(task)
        default_model, default_effort = WRITER_MODEL.get(host, (None, None))
        self.writer = Session(
            host,
            "writer",
            repo,
            self.folder,
            executable,
            writer_model or default_model,
            None if writer_model else default_effort,
            home=home,
        )
        reviewer_model = reviewer_model or REVIEWER_MODEL.get(host)
        self.reviewer_model = reviewer_model or "your model"
        self.make_reviewer = lambda n: Session(
            host,
            f"reviewer{n}",
            repo,
            self.folder,
            executable,
            reviewer_model,
            reviewer_effort,
            home=home,
        )
        self.rounds = rounds
        self.log = log
        self.stages = []
        self.notes = []
        self.reviewers = []
        self.use_context = use_context
        self.use_mutants = use_mutants
        # (source, finding, review kind or None) across rounds, written back to the context graph
        self.raised = []
        self.analysis = ""  # the writer's CHANGE block
        self.outside = None  # the writer's latest OUT_OF_SCOPE line, shown to the reviewer
        self.coordination = None  # the last round's coordination report
        self.ownership = None  # the reviewer's answer to the ownership question
        self.review_partial = False
        self.removal_candidates = []  # `remove`/`reuse` findings left unmade to stay in budget
        self.restore = None  # how to restore the capture before a failed cut (executor.restore)
        self.round_one = None  # round 1's capture, which the size record compares against
        self.scans = {}  # capture -> slop.scan() of it, or None when the check failed
        self.context_stats = dict(writer=None, reviewers=[], remembered=0)
        self.progress = progress.Progress(self.folder)  # live progress (#318)

    def stage(self, name, started, **extra):
        self.stages.append(dict(stage=name, seconds=round(time.time() - started, 1), **extra))
        self.store.event(self.task, name, **extra)

    def note(self, stop):
        self.notes.append(stop.record())

    def _context(self, role, build):
        """A context packet, saved with the task; never fails the run."""
        if not self.use_context:
            return ""
        started = time.time()
        try:
            text, stats = build()
        except Exception as exc:  # noqa: BLE001 - context helps; it must never stop a run
            self.note(Stop("context_unavailable", f"{type(exc).__name__}: {exc}"[:300]))
            return ""
        (self.folder / f"context-{role}.md").write_text(text)
        stats = dict(stats, seconds=round(time.time() - started, 2))
        self.stage("context", started, role=role, chars=stats["chars"])
        return text, stats

    def check(self, base, commit, command):
        started = time.time()
        with checks.frozen_copy(self.repo, commit) as tree:
            tests = checks.run_tests(command, tree, self.repo)
        result = dict(tests=tests, mutants=None, unverified=[])
        if self.use_mutants and tests["passed"]:
            generated = mutants.generate(self.repo, base, commit)
            if generated:
                try:
                    result["mutants"] = mutants.run(
                        self.repo, commit, command, generated, baseline_seconds=tests["seconds"]
                    )
                except (OSError, subprocess.SubprocessError) as exc:
                    # Mutants were due and never ran: the tests' strength is unknown.
                    self.note(Stop("mutants_failed", f"{type(exc).__name__}: {exc}"[:300]))
                    result["unverified"].append("mutants_failed")
                if result["mutants"] and result["mutants"]["unreliable"]:
                    # The test command fails on the reformatted file itself, so its mutants were
                    # dropped: the tests' strength on that file is unknown.
                    self.note(
                        Stop("mutants_unreliable", ", ".join(result["mutants"]["unreliable"]))
                    )
                    result["unverified"].append("mutants_unreliable")
            else:
                self.note(Stop("mutants_unsupported"))
        self.stage(
            "checks",
            started,
            tests=tests["passed"],
            mutants=(result["mutants"] or {}).get("killed"),
            total=(result["mutants"] or {}).get("total"),
        )
        killed = result["mutants"] and f", mutants killed {killed_of(result['mutants'])}"
        self.progress.outcome(
            f"checks: {progress.tests(tests['tail'], not tests['passed'])}{killed or ''}"
            f" ({progress.clock(time.time() - started)})"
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
        """The model-free checks on the capture, read-only and quick, for a round that is
        `reviewed`: the coordination report and the slop candidates and risk signals for the
        reviewer. A round that is not reviewed keeps the last report and the reviewer's answer."""
        if not reviewed:
            return None, None
        safely = self.safely
        self.coordination = safely(
            "coordination", lambda: coordination.detect(self.repo, base, commit, self.spec)
        )
        if self.coordination and self.coordination["suspected"]:
            keys = ", ".join(self.coordination["keys"]) or "side channel"
            self.note(Stop("coordination_patch", keys))
        scan = self.scan(base, commit)
        return scan and scan[0], safely("risk", lambda: risk.signals(self.repo, base, commit))

    def scan(self, base, commit):
        """slop.scan() of a capture, computed once; None when the check failed."""
        if commit not in self.scans:
            self.scans[commit] = self.safely(
                "slop", lambda: slop.scan(self.store, self.repo, base, commit)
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
            if coordination.TEST.search(path):
                test_added += plus
            else:
                added, removed = added + plus, removed + minus
        return added, removed, test_added, files

    def size(self, base, commit):
        """How big the change from `base` to `commit` is: its lines() split by test path; new
        non-test files and symbols; and the removal candidates on round 1's capture and on this
        one."""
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
        """Non-test lines the change adds minus those it removes: a line edited or moved in place
        is not growth."""
        added, removed, _, _ = self.lines(base, commit)
        return added - removed

    def review(self, base, commit, previous, command=None, candidates=None, risks=None, since=None):
        started = time.time()
        session = self.make_reviewer(len(self.reviewers) + 1)
        self.reviewers.append(session)
        packet = self._context(
            session.role,
            lambda: context.reviewer_packet(self.store, self.repo, base, commit, self.task),
        )
        if packet:
            packet, stats = packet
            self.context_stats["reviewers"].append(stats)
        diff, complete = capture.review_diff(self.repo, base, commit)
        self.review_partial = not complete
        if not complete:
            self.note(Stop("review_partial", "the diff exceeded the review limit"))
        self.ownership = None
        # A re-review also gets what the correction changed since the reviewed capture.
        delta = None
        if since:
            delta, whole = capture.review_diff(self.repo, since, commit)
            if not whole:
                self.review_partial = True
                self.note(Stop("review_partial", "the correction's diff exceeded the review limit"))
        text = review.packet(
            self.spec,
            diff,
            analysis=self.analysis,
            context=packet or None,
            candidates=candidates,
            risks=risks,
            coordination=self.coordination,
            outside=self.outside,
            previous=previous,
            command=command,
            correction=delta,
        )
        try:
            try:
                reply = session.send(text)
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
                reply = session.send(text)
        except Stop as stop:
            if stop.code != "writer_failed":
                raise  # a signed-out host stops the run
            # An unreviewed change is reported, never approved, and never sent back as a finding.
            self.note(Stop("reviewer_failed", stop.detail[:300]))
            self.stage("review", started, verdict=None, findings=0)
            self.progress.outcome(f"review: the reviewer failed ({stop.detail[:60]})")
            return None, []
        verdict, findings = review.parse(reply)
        self.ownership = review.ownership(reply)
        if verdict is None:
            self.note(Stop("reviewer_unparsed", reply[:300]))
            findings = []
        self.stage("review", started, verdict=verdict, findings=len(findings))
        kinds = {}
        for f in findings:
            kinds[f["kind"]] = kinds.get(f["kind"], 0) + 1
        by_kind = ", ".join(f"{n} {k}" for k, n in kinds.items())
        self.progress.outcome(
            f"review ({session.model or 'your model'}): {verdict or 'no verdict'}, "
            f"{len(findings)} finding(s){f' ({by_kind})' if by_kind else ''}"
            f" ({progress.clock(time.time() - started)})"
        )
        return verdict, findings

    def execute(self):
        """Run the task. A safety stop, a failed Git command or an unexpected error is recorded as
        a stopped result (with the traceback in error.txt) and raised as a Stop."""
        try:
            try:
                return self._execute()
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
            self.progress.emit("final", f"STOPPED: {stop.code}")
            self.store.finish(
                self.task,
                dict(
                    task=self.task,
                    status="stopped",
                    stop=stop.record(),
                    stages=self.stages,
                    notes=self.notes,
                ),
            )
            raise

    def _execute(self):
        try:
            start_head = capture.head(self.repo)
        except subprocess.CalledProcessError:
            raise Stop("no_commits", str(self.repo)) from None
        branch = capture.branch(self.repo)
        # Files the developer hid from Git (skip-worktree, assume-unchanged) as they are now:
        # only the writer's changes to them are captured.
        hidden = capture.hidden_state(self.repo)
        withheld = []  # hidden files with the developer's local edits that the writer changed
        # What was already uncommitted is the starting point, not part of the change.
        base = capture.snapshot(
            self.repo,
            start_head,
            start_head,
            f"refs/myharness/{self.task}/start",
            f"Harness {self.task} start",
        )
        self.store.set_status(self.task, "running")
        self.progress.stage("preparing the writer's context")
        packet = self._context(
            "writer",
            lambda: context.writer_packet(self.store, self.repo, base, self.spec, self.task),
        )
        if packet:
            packet, self.context_stats["writer"] = packet
        prompt = brief(self.spec, packet, bool(coordination.DEFECT.search(self.spec)))
        outside = None  # an owner-side fix the writer says lies outside the request
        findings, command, commit, checked, verdict = [], None, base, None, None
        # (path, line, mutant description) -> the writer's reason that surviving mutant is
        # unobservable. A claim covers only the survivors it answered; a new mutant on the same
        # line is a new finding.
        claims = {}
        last_survivors = []
        cut = False  # this round answers only `remove`/`reuse` findings
        settled = False  # the last review's findings were all removals, made or listed
        reviewed = None  # the last capture a review answered (a parsed verdict)
        for round_ in range(1, self.rounds + 1):
            started = time.time()
            self.log(f"harness: round {round_}: writer")
            why = ""
            if round_ > 1:
                why = f" ({'cut' if cut else 'correction'}: {len(findings)} finding(s))"
            self.progress.stage(f"writer, round {round_}{why}", writer=True)
            turn = self.progress.turn(self.writer.host, self.repo)
            try:
                reply = self.writer.send(prompt, listener=turn)
            except Stop as stop:
                if round_ == 1 or stop.code != "writer_failed":
                    raise
                # A correction that did not finish leaves the last checked change and its open
                # findings: reported, not thrown away.
                self.note(Stop("correction_failed", stop.detail[:300]))
                break
            finally:
                turn.close()
            self.stage("write", started, round=round_)
            self.progress.outcome(
                f"writer, round {round_}: done ({progress.clock(time.time() - started)})"
            )
            if capture.branch(self.repo) != branch:
                raise Stop("checkout_moved", "the writer switched branches")
            previous = commit  # the last round's capture, which a cut is measured against
            previous_passed = bool(checked) and checked["tests"]["passed"]
            commit = capture.snapshot(
                self.repo,
                start_head,
                base,
                f"refs/myharness/{self.task}/round-{round_}",
                f"Harness {self.task} round {round_}",
                hidden_before=hidden,
                withheld=withheld,
            )
            self.round_one = self.round_one or commit
            if withheld:
                self.note(Stop("hidden_edit_withheld", ", ".join(sorted(set(withheld)))[:300]))
            if not capture.changed_files(self.repo, base, commit):
                self.note(Stop("no_changes"))
                break
            command = checks.reported_command(reply) or command or checks.detect_command(self.repo)
            self.analysis = merged(self.analysis, analysis(reply))
            # The writer's latest reply decides: a correction that no longer names one clears it.
            outside = self.outside = out_of_scope(reply)
            self.notes = [n for n in self.notes if n["code"] != "owner_fix_outside_scope"]
            if outside:
                self.note(Stop("owner_fix_outside_scope", outside[:300]))
            # A cut is not reviewed again: the model-free checks only feed a review.
            candidates, risks = self.signals(base, commit, reviewed=not cut)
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
            self.log(f"harness: round {round_}: checks" + ("" if cut else " and review"))
            self.progress.stage(
                ("checks" if command else "no test command")
                + ("" if cut else f"{' and ' if command else '; '}review ({self.reviewer_model})")
            )
            with ThreadPoolExecutor(2) as pool:
                review_job = None
                if not cut:
                    review_job = pool.submit(
                        self.review,
                        base,
                        commit,
                        to_verify or None,
                        command,
                        candidates,
                        risks,
                        reviewed if to_verify else None,
                    )
                checked = self.check(base, commit, command) if command else None
                review_findings = []  # an unreviewed capture keeps the last review's answer
                if review_job:
                    verdict, review_findings = review_job.result()
                    if verdict:
                        reviewed = commit
            last_survivors = (checked and checked["mutants"] or {}).get("survivors", [])
            if not command:
                self.note(Stop("no_test_command"))
            sent, findings, sources, kinds = findings, [], [], []
            if checked and not checked["tests"]["passed"]:
                self.note(Stop("tests_failed", checked["tests"]["tail"][-300:]))
                findings.append(
                    "The test suite fails on your change (`{}`):\n{}".format(
                        checked["tests"]["command"], checked["tests"]["tail"][-2000:]
                    )
                )
                sources.append("tests")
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
                        files=", ".join(checked["mutants"]["unreliable"]), command=command
                    )
                )
                sources.append("mutants")
                kinds.append("requirement")
            # The detector only asks; the reviewer's answer on this capture decides.
            if (
                not cut
                and self.coordination
                and self.coordination["suspected"]
                and self.ownership == "coordination"
                and not outside
            ):
                findings.append(
                    COORDINATION_FINDING.format(
                        keys=", ".join(self.coordination["keys"]) or "a side channel",
                        evidence=coordination.evidence(self.coordination),
                    )
                )
                sources.append("coordination")
                kinds.append("cause")
            # Tests and mutants have no review kind; the reviewer's and the coordination check's
            # findings keep theirs.
            self.raised += [
                (source, text, None if source in ("tests", "mutants") else kind)
                for source, text, kind in zip(sources, findings, kinds, strict=True)
            ]
            settled = cut and not findings
            if cut:
                failed = bool(checked) and not checked["tests"]["passed"]
                sizes = None
                if not failed:
                    # (net non-test lines before, after, whether the cut changed nothing)
                    sizes = self.safely(
                        "growth",
                        lambda p=previous, c=commit: (
                            self.net(base, p),
                            self.net(base, c),
                            not capture.changed_files(self.repo, p, c),
                        ),
                    )
                if failed or (sizes and sizes[1] > sizes[0]):
                    # The checkout keeps the cut (Harness never rewrites it); the result names
                    # what to restore from the capture before it, and what the cut added.
                    to = "the last passing change" if previous_passed else "the previous capture"
                    ref = f"refs/myharness/{self.task}/round-{round_ - 1}"
                    self.restore = self.safely(
                        "restore",
                        lambda r=ref, p=previous, c=commit, t=to: restore(self.repo, r, p, c, t),
                    )
                    why = (
                        "the suite fails"
                        if failed
                        else f"the net non-test lines (added minus removed) grew from "
                        f"{sizes[0]} to {sizes[1]}"
                    )
                    self.note(Stop("cut_failed", f"{why} after the removal round"))
                    findings = sent + findings
                    break
                if settled and (sizes is None or sizes[2]):
                    # The cut changed nothing, or it cannot be measured: the findings stay listed.
                    self.removal_candidates = sent
            if not findings:
                break
            cut = all(k in CUTS for k in kinds)
            if outside and cut:
                # Nothing but removals to send: the owner-side fix outside the request is the
                # developer's decision. Cause, risk and requirement findings are still sent.
                break
            last = round_ == self.rounds
            # Removals alone never need attention: with no round left, they are listed and the
            # change is approved.
            if cut and last:
                self.note(
                    Stop("cut_skipped", f"{len(findings)} removal candidate(s), no round left")
                )
                self.removal_candidates, findings, settled = findings, [], True
                break
            if last:
                self.note(Stop("rounds_exhausted", f"{len(findings)} finding(s) remain"))
                break
            prompt = correction(
                findings,
                cut,
                review.has_change_block(self.analysis),
                claims=self.use_mutants and not cut,
                outside=outside,
            )
        status = (
            "approved"
            if commit != base
            and not findings
            and checked
            and checked["tests"]["passed"]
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
        self.start_head = start_head
        return self.result(status, base, commit, checked, verdict, findings)

    def result(self, status, base, commit, checked, verdict, findings):
        sessions = [self.writer, *self.reviewers]
        files = capture.changed_files(self.repo, base, commit) if commit != base else []
        size = self.safely("size", lambda: self.size(base, commit))
        result = dict(
            task=self.task,
            status=status,
            head=getattr(self, "start_head", None),
            base=base,
            commit=commit,
            files=files,
            size=size,
            rounds=len(self.writer.turns),
            tests=checked
            and {k: checked["tests"][k] for k in ("command", "exit", "passed", "seconds")},
            mutants=checked
            and checked["mutants"]
            and {k: checked["mutants"][k] for k in ("total", "killed", "survivors")},
            review=verdict,
            unobservable_claims=getattr(self, "claims", []),
            open_findings=findings,
            removal_candidates=self.removal_candidates,
            restore=self.restore,
            root_cause=self.analysis if review.has_change_block(self.analysis) else None,
            coordination=self.coordination
            and dict(
                suspected=self.coordination["suspected"],
                keys=self.coordination["keys"],
                ownership=self.ownership,
            ),
            notes=[n for n in self.notes if n["kind"] == ADVISORY],
            usage=dict(
                tokens=sum(s.tokens for s in sessions),
                sessions={
                    s.role: dict(
                        tokens=s.tokens, seconds=s.seconds, turns=len(s.turns), thread=s.thread
                    )
                    for s in sessions
                },
            ),
            stages=self.stages,
            seconds=round(sum(s["seconds"] for s in self.stages), 1),
            context=self.context_stats,
        )
        if self.use_context:
            try:
                self.context_stats["remembered"] = context.remember(
                    self.store, self.repo, self.task, self.spec, result, self.raised
                )
            except Exception as exc:  # noqa: BLE001 - memory must never fail a finished run
                self.note(Stop("context_unavailable", f"write-back: {exc}"[:300]))
                result["notes"] = [n for n in self.notes if n["kind"] == ADVISORY]
        self.progress.emit(
            "final",
            f"{status.upper()} · {result['rounds']} round(s) · "
            f"{result['usage']['tokens']:,} tokens",
        )
        self.store.finish(self.task, result)
        return result


def killed_of(m):
    return f"{m['killed']}/{m['total']}"


def compact(result):
    """The one line the conversation sees."""
    m = result.get("mutants") or {}
    t = result.get("tests") or {}
    parts = [
        f"task {result['task']}: {result['status'].upper()}",
        f"{len(result['files'])} file(s) changed (uncommitted in your checkout)",
    ]
    if result.get("size"):
        parts.append(f"+{result['size']['added']}/-{result['size']['removed']} lines")
    parts += [
        f"tests {'pass' if t.get('passed') else 'FAIL' if t else 'not run'}",
    ]
    if m:
        parts.append(f"mutants killed {m['killed']}/{m['total']}")
    review = result["review"] or "none"
    if result["status"] == "approved" and review != "APPROVE":
        review += " (removals only)"  # made in a cut round, or listed below
    parts.append(f"review {review}")
    parts.append(
        f"{result['rounds']} writer round(s), {result['usage']['tokens']:,} tokens, "
        f"{result['seconds']:.0f} s"
    )
    line = "; ".join(parts)
    if result["open_findings"]:
        line += "\nopen findings:\n" + "\n".join(f"- {f[:400]}" for f in result["open_findings"])
    if result.get("removal_candidates"):
        line += "\nremoval candidates (not made):\n" + "\n".join(
            f"- {f[:400]}" for f in result["removal_candidates"]
        )
    if restored := result.get("restore"):
        line += f"\nrestore {restored['to']} ({restored['source']}):"
        if restored["command"]:
            line += f"\n  {restored['command']}"
        if restored["delete"]:
            line += "\n  then delete the files the removal round added: " + " ".join(
                shlex.quote(p) for p in restored["delete"]
            )
    for n in result["notes"]:
        # which check failed is in the detail; the remedy alone does not say
        which = f" ({n['detail'][:200]})" if n["code"] == "check_unavailable" else ""
        line += f"\nnote: {n['code']}{which}: {n['remedy']}"
    return line
