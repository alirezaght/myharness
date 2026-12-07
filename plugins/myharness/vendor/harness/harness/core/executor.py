"""`harness run`: the whole change in code, one compact result (#304).

    writer → capture → (tests + mutants) ∥ review → findings? → same writer → … → result

The run ends APPROVED when the captured commit's delivered tests pass, every generated mutant is
killed and the reviewer approves. When the last correction round still leaves findings, the run
ends NEEDS_ATTENTION with them: Harness reports instead of blocking. Only a safety stop
(stops.SAFETY) ends a run early.
"""

import re
import subprocess
import time
import traceback
from concurrent.futures import ThreadPoolExecutor

from . import capture, checks, context, coordination, mutants, review
from .hosts import Session
from .stops import ADVISORY, Stop

ROUNDS = 3  # the first write and up to two corrections
# A different, stronger model reviews than the one that wrote (independent blind spots); token
# counts do not depend on the model. Falls back to the user's own model when it is unavailable.
# Each role gets the model that is best at it (owner's choice, 2026-12-07). Claude: the user's
# default (Opus) writes, Fable reviews. Codex: Sol writes, Astra reviews. (model, effort); None
# keeps the user's own setting.
WRITER_MODEL = {"claude": (None, None), "codex": ("gpt-6.2-sol", "medium")}
REVIEWER_MODEL = {"claude": "fable", "codex": "gpt-6.2-astra"}

# The writer's brief (#313): cause first, then the smallest change that reuses existing code and
# adds nothing on the slop list, keeping the four engineering qualities. Its final CHANGE block is
# one analysis; a defect (#257) adds the ordering analysis and the owner-side preference to it.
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
End your reply with this block, then the test command:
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
DEFECT_BRIEF = dict(
    target="the cause of the defect",
    tested="each stated behavior and the regression",
    defect="""
Prefer the owner-side fix, and test a follow-up message that never arrives: coordination added
between components only moves the race. If that fix lies outside what the request lets you
change, do not coordinate around it: add the line `OUT_OF_SCOPE: <the owner-side fix>` after the
block.""",
    first="CAUSE: the outcome that must hold, and why it fails today",
    owner="the component that holds the facts that outcome depends on",
    fields="""
- ORDERS: what happens when the messages involved arrive in either order, twice, or never
- OPTIONS: the owner-side fix (the owner settles the outcome when its own facts change) and the
  local patch (a new flag, cookie, header, retry or follow-up message), and what each leaves broken
- CHOICE: the one you implement, and why""",
)
PACKET = "Existing code related to this request. Use these before adding anything:"

CORRECT = """Independent checks of your last change found the problems below. Fix them within the
original request, keep every test passing, and run the tests again. A surviving mutant that cannot
change any observable behavior needs no test: instead write one line
`UNOBSERVABLE: <path>:<line> <why>` (an independent reviewer checks the claim). Finish with the
TEST_COMMAND line again.

{findings}"""

CLAIM = re.compile(r"^\s*UNOBSERVABLE:\s*(\S+?):(\d+)\s+(.+?)\s*$", re.MULTILINE)
FIELDS = (
    "CAUSE",
    "PLACE",
    "OWNER",
    "CHANGE",
    "REUSE",
    "CHOICE",
    "OUTCOME",
    "TRIGGER",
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
# "OUT_OF_SCOPE: none" or "n/a (the fix is in scope)" is not a proposal.
NOT_A_PROPOSAL = re.compile(
    r"^(none|n/?a|not applicable|nothing|nil|in scope|-+)(\W|$)|^no\W*$", re.IGNORECASE
)
COORDINATION_FINDING = (
    "Harness coordination check: the reviewer found that this defect fix coordinates components "
    "({keys}) instead of repairing the component that owns the facts:\n{evidence}\nMake the owner "
    "settle the outcome itself when its facts change, with no follow-up message, and add a test "
    "where the follow-up never arrives. If that fix is outside what the request lets you change, "
    "end with OUT_OF_SCOPE: <the owner-side fix>."
)
UNRELIABLE_FINDING = (
    "Mutation testing could not check {files}: the test command `{command}` fails on that code "
    "once it is reformatted (a format or lint check), so it cannot tell a mutant from formatting. "
    "Report a TEST_COMMAND that runs only the tests."
)


def brief(spec, packet, defect):
    """The writer's first prompt for `spec`, with the context packet framed as code to reuse."""
    context = f"\n{PACKET}\n{packet}\n" if packet else ""
    return BRIEF.format(
        request=spec.strip(), context=context, **(DEFECT_BRIEF if defect else FEATURE_BRIEF)
    )


def analysis(reply):
    """The writer's CHANGE block, in FIELDS order, one `KEY: value` per line; '' when none."""
    fields = {}
    for key, value in ANALYSIS.findall(reply or ""):
        if value := " ".join(value.replace("**", "").split()):
            fields[key] = value  # a bare `CHANGE:` header is not a value
    return "\n".join(f"{k}: {fields[k]}" for k in FIELDS if k in fields)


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
        self.raised = []  # (source, finding) across rounds, written back to the context graph
        self.analysis = ""  # the writer's CHANGE block
        self.coordination = None  # the last round's coordination report
        self.ownership = None  # the reviewer's answer to the ownership question
        self.context_stats = dict(writer=None, reviewers=[], remembered=0)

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
        if tests["passed"]:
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
        return result

    def review(self, base, commit, previous, command=None):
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
        extra = [packet] if packet else []
        if self.analysis:
            extra.append("## The writer's CHANGE block\n" + self.analysis)
        if self.coordination and self.coordination["suspected"]:
            extra.append(coordination.reviewer_section(self.coordination))
        asked = bool(self.coordination and self.coordination["suspected"])
        text = review.packet(
            self.spec,
            diff,
            previous=previous,
            context="\n\n".join(extra) or None,
            command=command,
            ownership=asked,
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
            return None, []
        verdict, findings = review.parse(reply)
        self.ownership = review.ownership(reply)
        if verdict is None:
            self.note(Stop("reviewer_unparsed", reply[:300]))
            findings = []
        self.stage("review", started, verdict=verdict, findings=len(findings))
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
        for round_ in range(1, self.rounds + 1):
            started = time.time()
            self.log(f"harness: round {round_}: writer")
            try:
                reply = self.writer.send(prompt)
            except Stop as stop:
                if round_ == 1 or stop.code != "writer_failed":
                    raise
                # A correction that did not finish leaves the last checked change and its open
                # findings: reported, not thrown away.
                self.note(Stop("correction_failed", stop.detail[:300]))
                break
            self.stage("write", started, round=round_)
            if capture.branch(self.repo) != branch:
                raise Stop("checkout_moved", "the writer switched branches")
            commit = capture.snapshot(
                self.repo,
                start_head,
                base,
                f"refs/myharness/{self.task}/round-{round_}",
                f"Harness {self.task} round {round_}",
                hidden_before=hidden,
                withheld=withheld,
            )
            if withheld:
                self.note(Stop("hidden_edit_withheld", ", ".join(sorted(set(withheld)))[:300]))
            if not capture.changed_files(self.repo, base, commit):
                self.note(Stop("no_changes"))
                break
            command = checks.reported_command(reply) or command or checks.detect_command(self.repo)
            self.analysis = analysis(reply) or self.analysis
            if proposal := out_of_scope(reply):
                outside = proposal
                self.note(Stop("owner_fix_outside_scope", outside[:300]))
            try:
                self.coordination = coordination.detect(self.repo, base, commit, self.spec)
            except (OSError, subprocess.SubprocessError) as exc:
                self.coordination = None
                self.note(Stop("context_unavailable", f"coordination check: {exc}"[:300]))
            if self.coordination and self.coordination["suspected"]:
                self.note(
                    Stop(
                        "coordination_patch", ", ".join(self.coordination["keys"]) or "side channel"
                    )
                )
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
            self.log(f"harness: round {round_}: checks and review in parallel")
            with ThreadPoolExecutor(2) as pool:
                review_job = pool.submit(self.review, base, commit, to_verify or None, command)
                checked = self.check(base, commit, command) if command else None
                verdict, review_findings = review_job.result()
            last_survivors = (checked and checked["mutants"] or {}).get("survivors", [])
            if not command:
                self.note(Stop("no_test_command"))
            findings = []
            sources = []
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
            findings += review_findings
            sources += ["reviewer"] * len(review_findings)
            if checked and (checked["mutants"] or {}).get("unreliable") and round_ < self.rounds:
                findings.append(
                    UNRELIABLE_FINDING.format(
                        files=", ".join(checked["mutants"]["unreliable"]), command=command
                    )
                )
                sources.append("mutants")
            # The detector only asks; the reviewer's answer decides.
            if (
                self.coordination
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
            self.raised += list(zip(sources, findings, strict=True))
            if not findings or outside:
                break  # an owner-side fix outside the request is the developer's decision
            if round_ == self.rounds:
                self.note(Stop("rounds_exhausted", f"{len(findings)} finding(s) remain"))
                break
            prompt = CORRECT.format(
                findings="\n".join(f"{i}. {f}" for i, f in enumerate(findings, 1))
            )
            if self.analysis:
                prompt += (
                    "\n\nEnd with the CHANGE block again, updated to the change you now deliver."
                )
        status = (
            "approved"
            if commit != base
            and not findings
            and checked
            and checked["tests"]["passed"]
            and verdict == "APPROVE"
            and not checked["unverified"]
            and not getattr(self, "review_partial", False)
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
        result = dict(
            task=self.task,
            status=status,
            head=getattr(self, "start_head", None),
            base=base,
            commit=commit,
            files=files,
            rounds=len(self.writer.turns),
            tests=checked
            and {k: checked["tests"][k] for k in ("command", "exit", "passed", "seconds")},
            mutants=checked
            and checked["mutants"]
            and {k: checked["mutants"][k] for k in ("total", "killed", "survivors")},
            review=verdict,
            unobservable_claims=getattr(self, "claims", []),
            open_findings=findings,
            root_cause=self.analysis or None,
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
        self.store.finish(self.task, result)
        return result


def compact(result):
    """The one line the conversation sees."""
    m = result.get("mutants") or {}
    t = result.get("tests") or {}
    parts = [
        f"task {result['task']}: {result['status'].upper()}",
        f"{len(result['files'])} file(s) changed (uncommitted in your checkout)",
        f"tests {'pass' if t.get('passed') else 'FAIL' if t else 'not run'}",
    ]
    if m:
        parts.append(f"mutants killed {m['killed']}/{m['total']}")
    parts.append(f"review {result['review'] or 'none'}")
    parts.append(
        f"{result['rounds']} writer round(s), {result['usage']['tokens']:,} tokens, "
        f"{result['seconds']:.0f} s"
    )
    line = "; ".join(parts)
    if result["open_findings"]:
        line += "\nopen findings:\n" + "\n".join(f"- {f[:400]}" for f in result["open_findings"])
    for n in result["notes"]:
        line += f"\nnote: {n['code']}: {n['remedy']}"
    return line
