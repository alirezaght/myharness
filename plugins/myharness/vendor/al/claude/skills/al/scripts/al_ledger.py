#!/usr/bin/env python3
"""AL evidence ledger — the record of every verification run, tied to the code
it actually tested.

A ledger entry is evidence only while all of this still holds:

  * the command ran through `evidence run` (argv, cwd, exit status and the full
    output were captured by AL, not retyped by an agent),
  * its log file still exists and still has the hash recorded at the end of the
    run,
  * its status is PASS (exit 0 and, for tests, a non-zero test count),
  * the source fingerprint of its declared scope is unchanged since the run —
    and did not move DURING the run either.

The scope is what the command depends on: the implementation, the fixtures, the
contracts, the dependency manifests and the runtime configuration files. A
change outside the scope leaves the entry valid (a web-only edit does not void a
service test run); a change inside it makes the entry STALE. Environment
variables named with `--env` are folded in as hashes — their values are never
stored or printed.

Reuse (`evidence run` skipping a re-run) is stricter than validity: a check also
reads files it does not declare (a browser test runs against a build of `src/`).
Each run records an inputs fingerprint over every repository file in the check's
package — the nearest directory at or above its cwd holding a project manifest,
else the repository root — plus its scope. A PASS is reused only while that
fingerprint is unchanged; otherwise the check runs again (issue #21).

Pure helpers over the state dict plus the fingerprint/log I/O; the CLI lives in
al_evidence.py.
"""
import hashlib
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import al_store  # noqa: E402
import al_sources as Sources
import al_scope as S
import al_runner_output as RunnerOutput
from al_environment_observation import ENV_SCHEMES, env_scheme  # noqa: E402,F401  (re-exported scheme API)

STATUSES = ("PASS", "FAIL", "EMPTY", "INFRA", "TORN", "RUNNING")
TIERS = ("focused", "broad", "preflight")
KINDS = ("test", "typecheck", "lint", "build", "check", "preflight")
# Exit statuses that say "the command could not run", not "the code is wrong".
INFRA_EXIT = {126: "command not executable", 127: "command not found"}
COUNT_RE = re.compile(r"(?<![\w.+-])(\d+)\s+(passed|failed|skipped|errors?|flaky|todo)\b", re.I)
# Verbose pytest node IDs can contain digits and summary-like parameter values.
# Their terminal status is not an aggregate runner summary.
PYTEST_NODE_STATUS_RE = re.compile(
    r"^\s*.+\.py::.+\s+(PASSED|FAILED|SKIPPED|ERROR|XFAIL|XPASS)"
    r"(?:\s+\[\s*\d+%\])?\s*$", re.I)
# File/suite-level summaries ("Test Files  2 passed", "Test Suites: 1 passed") say
# nothing about how many tests ran; AL's own log header is not runner output.
LINTER_LOCATION_RE = re.compile(r"(?:^|:\s)\s*\d+:\d+\s+(?:error|warning)\b", re.I)
NOT_TEST_COUNT_RE = re.compile(r"\bTest (?:Files|Suites)\b")  # anywhere: Turbo prefixes lines


def ledger(st):
    ev = st.setdefault("evidence", {})
    ev.setdefault("seq", 0)
    ev.setdefault("entries", [])
    ev.setdefault("plan", {})
    return ev


def log_dir(sid):
    d = al_store.RUNTIME_DIR / sid / "logs"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _hash_file(h, path):
    """Content plus the executable bit. An unreadable file is not hashed as a
    constant — that would keep stale evidence VALID — it raises."""
    try:
        h.update(b"\0x" if os.stat(path).st_mode & 0o111 else b"\0-")
        with open(path, "rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                h.update(chunk)
    except OSError as exc:
        raise FingerprintError(f"cannot read {path}: {exc.strerror}") from exc


def file_sha(path):
    h = hashlib.sha256()
    _hash_file(h, path)
    return h.hexdigest()


def norm_scope(raw):
    """Repository-relative, normalised scope paths. An absolute path inside the
    repository becomes relative; one outside it is kept as given so
    check_scope reports it."""
    root = al_store.REPO_ROOT.resolve()
    out = []
    for chunk in (raw or "").replace("\n", ",").split(","):
        p = chunk.strip().strip('"').strip("'").rstrip("/")
        if not p:
            p = "." if chunk.strip() else ""
        elif os.path.isabs(p):
            target = Path(os.path.normpath(p))
            p = target.relative_to(root).as_posix() or "." if (target == root or root in target.parents) else p
        else:
            p = os.path.normpath(p)
        if p and p not in out:
            out.append(p)
    return out


class FingerprintError(RuntimeError):
    """git could not describe the scope — the result must not count as evidence."""


def _git_bytes(*args):
    import al_retry_control
    controlled=al_retry_control.git(args,root=al_store.REPO_ROOT)
    if controlled is not None:return controlled
    try:
        r = subprocess.run(["git", "--literal-pathspecs", "-c", "core.fsmonitor=false", "-c", "core.hooksPath=/dev/null", *args], cwd=al_store.REPO_ROOT, capture_output=True, timeout=300)
    except (OSError, subprocess.SubprocessError) as exc:
        raise FingerprintError(f"git {args[0]} failed: {exc.__class__.__name__}") from exc
    if r.returncode != 0:
        raise FingerprintError(f"git {args[0]} exited {r.returncode}: "
                               f"{r.stderr.decode(errors='replace').strip()[:200]}")
    return r.stdout


def _literal_exists(root, p):
    if Path(p).is_absolute() or '..' in Path(p).parts:return False
    return (root / p).exists() or bool(_git_bytes("ls-files", "-z", "--", p)) or bool(_git_bytes("ls-tree", "-r", "--name-only", "HEAD", "--", p))


def check_scope(scope, sources=(), cwd='.', require_matches=True):
    root = al_store.REPO_ROOT.resolve()
    problems = []
    for p in scope:
        # A real file may carry glob characters (Astro routes like `[id].ts`); only a path that
        # names nothing literally is a pattern.
        if p.startswith(":") or (any(c in p for c in "*?[") and not _literal_exists(root, p)):
            problems.append(f"{p} is a pattern — list the files or directories (overlap checks compare paths)")
            continue
        target = (root / p).resolve()
        if not Path(p).is_absolute() and any((root / q).is_symlink() for q in _prefixes(p)):
            problems.append(f"{p} is or passes through a symlink — declare the real path")
        elif target != root and root not in target.parents:
            problems.append(f"{p} is outside the repository")
        elif require_matches and not target.exists() and not _git_bytes("ls-files", "-z", "--", p):
            # A deleted Git entry can still be an explicit dependency.
            if not _git_bytes('ls-tree','-r','--name-only','HEAD','--',p):problems.append(f"{p} matches nothing in the worktree or the index")
    if problems:return problems
    try:
        rows=S.source_rows()
        return Sources.capability_gaps(scope,sources,rows,cwd,root=root)
    except (Sources.SourceError,SystemExit) as exc:
        raise FingerprintError(str(exc)) from exc

def _prefixes(p):
    parts = Path(p).parts
    return [Path(*parts[: i + 1]) for i in range(len(parts))] if p != "." else []


def issuer_gaps(compute):
    """Gaps in records an issuing runtime made, judged by the one scheme that reproduces them.

    `compute` returns the gaps of the whole run. Current gaps are returned unless a single older scheme
    leaves none: an issuer records every fingerprint with its own scheme, and a record matches only the
    scheme that made it, so a newer runtime's records never pass under an older scheme."""
    gaps=compute()
    for name in ENV_SCHEMES[:-1] if gaps else ():
        with env_scheme(name):
            if not compute():return []
    return gaps


def _env_names(env_names):
    from al_environment_observation import default_names
    return sorted(set(env_names or ()) | default_names())


def scope_fingerprint(scope, env_names=(), sources=(), cwd='.'):
    from al_analysis_cache import CURRENT
    from al_environment_observation import current_scheme
    from al_profile import span
    from al_verification_policy import execution_policy
    policy=execution_policy()
    env_names=_env_names(env_names)
    context=CURRENT.get()
    with span('scope-hashing'):
        if context is None:return _scope_fingerprint(scope,env_names,sources,cwd)
        from al_environment_observation import value_digest
        environment={name:value_digest(name) for name in env_names}
        return context.get_or_compute('fingerprint',[scope,list(env_names),sources,cwd,environment,policy,current_scheme()],lambda:_scope_fingerprint(scope,env_names,sources,cwd))


def baseline_fingerprint(entry):
    """Fingerprint a selected scope of the immutable base commit, separately from candidate evidence."""
    oid = entry["base_input"]
    if not isinstance(oid, str) or not re.fullmatch(r"[a-f0-9]{40}|[a-f0-9]{64}", oid):
        raise FingerprintError("invalid pinned base input")
    _git_bytes("cat-file", "-e", oid + "^{commit}")
    inputs = ["pinned-base", oid, sorted(entry["scope"]), entry["cwd"], entry.get("sources", [])]
    return _env_digest(hashlib.sha256(json.dumps(inputs, sort_keys=True).encode()), entry["env"])


def _scope_fingerprint(scope, env_names=(), sources=(), cwd='.'):

    root = al_store.REPO_ROOT
    h = hashlib.sha256(json.dumps(sorted(scope)).encode())
    if not scope:
        return _env_digest(h, env_names)
    try:
        rows=S.source_rows()
        normalized=Sources.validate_sources(sources)
        gaps=Sources.capability_gaps(scope,normalized,rows,cwd,root=root)
        if gaps:raise FingerprintError('; '.join(gaps))
    except (Sources.SourceError,SystemExit) as exc:
        raise FingerprintError(str(exc)) from exc
    if normalized:
        h.update(b'\0sources:'+json.dumps(normalized,sort_keys=True).encode())
        h.update(b'\0pointers:'+json.dumps(Sources.pointer_dependencies(scope,normalized,rows),sort_keys=True).encode())
    links=Sources.boundaries(rows)
    # Different evidence declarations can cover the same literal Git paths.
    # Share only the membership query inside the current checked read.
    from al_analysis_cache import CURRENT
    context = CURRENT.get()
    def members():
        return _git_bytes('ls-files', '-z', '--cached', '--others', '--exclude-standard', '--', *scope)
    listed = (context.get_or_compute('evidence-scope-members', [str(root), scope], members)
              if context is not None else members())
    for rel in sorted(set(x for x in listed.split(b'\0') if x)):
        name=os.fsdecode(rel).rstrip('/')
        if any(Sources.contains(path,name) for path in links):continue
        h.update(b'\0file:'+rel)
        path=root/name
        if path.is_symlink():
            # A link to a directory inside the repository is identified by its text, as Git tracks it; the
            # content behind it is listed under its real path. One leading outside stays refused, since
            # changes behind it would not change the fingerprint.
            if path.is_dir():
                real=path.resolve();base=root.resolve()
                if real!=base and base not in real.parents:
                    raise FingerprintError(name+' is a symlinked directory outside the repository — declare its real path in the scope')
            h.update(b'\0link:'+os.fsencode(os.readlink(path)))
            if path.is_file():_hash_file(h,path)
        elif path.is_file():_hash_file(h,path)
        elif path.is_dir():raise FingerprintError(name+' is an unsupported listed directory')
        else:h.update(b'\0deleted')
    for p in sorted(scope):
        target=root/p
        if p!='.' and target.is_file() and not any(Sources.contains(path,p) for path in links):
            h.update(b'\0named:'+p.encode());_hash_file(h,target)
    return _env_digest(h,env_names)

def scope_snapshot(scope):
    """{path: (size, mtime_ns) or None} for every file the scope fingerprint lists (tracked or
    untracked, not ignored), so a torn run can name the files that changed during it. Cheap: one
    listing and a stat per file, no content read. None when the worktree cannot be listed."""
    if not scope:
        return None
    root = al_store.REPO_ROOT
    try:
        listed = _git_bytes('ls-files', '-z', '--cached', '--others', '--exclude-standard', '--', *scope)
    except FingerprintError:
        return None
    names = {os.fsdecode(rel).rstrip('/') for rel in listed.split(b'\0') if rel}
    names.update(p for p in scope if p != '.' and (root / p).is_file())
    out = {}
    for name in names:
        try:
            info = (root / name).lstat()
            out[name] = (info.st_size, info.st_mtime_ns)
        except OSError:
            out[name] = None
    return out


def snapshot_changes(before, after):
    """Sorted paths whose presence, size or modification time differ between two snapshots."""
    if before is None or after is None:
        return []
    return sorted(p for p in set(before) | set(after) if before.get(p) != after.get(p))


def files_text(files, limit=5):
    shown = ", ".join(files[:limit])
    return shown + (f" and {len(files) - limit} more" if len(files) > limit else "")


def self_mutation_note(area, files, concurrent):
    """The TORN note of a run whose own scope changed while it ran, naming the files and, when no
    other AL check or writer was active meanwhile, the check itself as the writer."""
    names = files_text(files)
    noun = "file" if len(files) == 1 else "files"
    if concurrent:
        head = (f"{noun} {names} in the scope changed while check {area} ran, and "
                f"{', '.join(concurrent)} ran at the same time: one of them modified it")
    else:
        head = f"check {area} modified tracked {noun} {names} in its own scope during its run"
    return (head + " — the result describes no single tree. Make the command non-mutating (for example "
            "a --frozen/--locked option of the tool that rewrites the file) and plan it again, or keep the "
            f"change deliberately; restore an unintended change (`git checkout -- {' '.join(files[:5])}`). "
            "Checks that share this scope are affected until then")


def mutation_source(st, e):
    """The first other run that recorded changing a file inside `e`'s scope at or after `e` started:
    the run whose write made `e` stale or torn. None when no recorded run did."""
    for other in ledger(st)["entries"]:
        change = other.get("scope_changes")
        if (not change or other["id"] == e["id"] or other.get("run") != e.get("run")
                or (other.get("ended_at") or 0) < (e.get("started_at") or 0)):
            continue
        hit = [f for f in change.get("files", ()) if any(Sources.contains(p, f) for p in e.get("scope") or ())]
        if hit:
            return other, hit
    return None


def _env_digest(h, env_names):
    from al_environment_observation import current_scheme
    if current_scheme()=='policy':
        from al_verification_policy import execution_policy
        h.update(b'\0execution_policy:'+json.dumps(execution_policy(),sort_keys=True,separators=(',',':')).encode())
    from al_environment_observation import value_digest
    for name in _env_names(env_names):
        digest = value_digest(name)
        h.update(f"\0env:{name}={digest}".encode())
    return h.hexdigest()[:16]


def parse_counts(text):
    """Best-effort test counts from a runner's output (pytest, vitest, jest,
    playwright). The last summary wins for each count, except failures and
    errors: any reported anywhere in the output are kept, so a composite command
    whose final suite passes cannot hide an earlier failure. Returns {} when no
    summary was recognised — 'unknown', never a guess."""
    counts, worst, summary_lines = {}, {}, []
    output_was_empty = not text.strip()
    for line in text.splitlines():
        line = RunnerOutput.ANSI.sub('', line)
        node = PYTEST_NODE_STATUS_RE.fullmatch(line)
        if node:
            # A visible failed case still prevents a later passing summary from
            # hiding the failure; never extract counts from its identifier.
            status = node.group(1).upper()
            if status in ('FAILED', 'ERROR'):
                key = 'failed' if status == 'FAILED' else 'error'
                worst[key] = max(worst.get(key, 0), 1)
            continue
        if LINTER_LOCATION_RE.search(line):
            continue
        summary_lines.append(line)
        suite_line = bool(NOT_TEST_COUNT_RE.search(line))
        go = RunnerOutput.gotestsum_counts(line)
        if go is not None:
            # DONE is a complete summary. Omitted categories are zero in this
            # summary; earlier failures remain separately in worst.
            for key in ('passed', 'skipped', 'failed', 'error'):
                counts.pop(key, None)
            counts.update(go)
            for key in ('failed', 'error'):
                if go.get(key):worst[key] = max(worst.get(key, 0), go[key])
            continue
        if RunnerOutput.GO_PREFIX.match(RunnerOutput.ANSI.sub('', line).strip()):
            continue  # Malformed known summaries are not invented zero counts.
        for n, word in COUNT_RE.findall(line):
            key = word.lower().rstrip("s") if word.lower().startswith("error") else word.lower()
            if key in ("failed", "error"):  # a failed suite or file is a failure, wherever reported
                worst[key] = max(worst.get(key, 0), int(n))
            if not suite_line:  # but suite/file passes are not test counts
                counts[key] = int(n)
    text = '\n'.join(summary_lines)
    counts.update(worst)
    for key, value in _other_runner_counts(text).items():
        counts.setdefault(key, value)
        if key in ("failed", "error"):counts[key] = max(counts[key], value)
    recognised = bool(counts) or bool(NOT_TEST_COUNT_RE.search(text))
    if not counts.get("passed") and not counts.get("failed") and (
            NOTHING_RAN_RE.search(text) or recognised or output_was_empty):
        # A recognised runner that reports no passed test, an explicit "nothing ran", or no output
        # at all: no test ran. Only an unfamiliar runner's summary stays "count unknown".
        counts["passed"] = 0
    return counts


# Summaries of other ecosystems' runners: (pattern, passed group or None, failed group, error group).
OTHER_RUNNERS = (
    (re.compile(r"Tests run:\s*(\d+),\s*Failures:\s*(\d+),\s*Errors:\s*(\d+)"), "run", 2, 3),      # Maven/Gradle/JUnit
    (re.compile(r"(\d+) examples?,\s*(\d+) failures?"), "run", 2, None),                            # rspec
    (re.compile(r"test result: \w+\.\s*(\d+) passed;\s*(\d+) failed"), 1, 2, None),                # cargo
    (re.compile(r"Failed:\s*(\d+),\s*Passed:\s*(\d+)"), 2, 1, None),                                # dotnet
    (re.compile(r"OK \((\d+) tests?"), 1, None, None),                                               # PHPUnit
    (re.compile(r"Ran (\d+) tests? in"), "run", None, None),                                          # unittest
)
# Explicit statements that nothing ran, in any ecosystem.
NOTHING_RAN_RE = re.compile(r"no tests ran|no tests collected|Ran 0 tests|\b0 examples\b|No tests found|no test files|testing: warning: no tests to run", re.I)


def _other_runner_counts(text):
    found = {}
    for pattern, passed, failed, error in OTHER_RUNNERS:
        for match in pattern.finditer(text):
            fails = int(match.group(failed)) if failed else 0
            errors = int(match.group(error)) if error else 0
            total = int(match.group(1)) if passed == "run" else int(match.group(passed))
            found["passed"] = found.get("passed", 0) + (total - fails - errors if passed == "run" else total)
            if fails:found["failed"] = found.get("failed", 0) + fails
            if errors:found["error"] = found.get("error", 0) + errors
    go = re.findall(r"^(ok|FAIL)\s+\S+", text, re.M)                                               # go test
    if go and "passed" not in found:
        found["passed"] = go.count("ok")
        if go.count("FAIL"):found["failed"] = go.count("FAIL")
    return found


def classify(kind, exit_code, counts, timed_out, before, after, *, output=None):
    """(status, note) for a finished run."""
    if timed_out:
        return "INFRA", "timed out"
    if exit_code in INFRA_EXIT:
        return "INFRA", INFRA_EXIT[exit_code]
    if before != after:
        return "TORN", "the scope changed while the command ran — the result describes no single tree"
    if output is not None:
        problem = RunnerOutput.output_problem(output)
        if problem:return "INFRA", problem
    if exit_code != 0:
        if kind == "test" and exit_code == 5 and not counts:
            return "EMPTY", "no tests collected"
        return "FAIL", f"exit {exit_code}"
    if kind == "test" and (counts.get("failed") or counts.get("error")):
        return "FAIL", "exit 0 but the runner reported failed tests or errors"
    if kind == "test" and not (counts.get("passed") or counts.get("failed") or counts.get("flaky")):
        if "passed" in counts and counts["passed"] == 0:
            return "EMPTY", "the runner reported that no tests ran"
        # An unfamiliar runner's summary is not proof of emptiness: exit 0 passes, count unknown.
        return "PASS", "exit 0; test count not recognised for this runner"
    return "PASS", ""


def new_entry(st, *, area, kind, tier, argv, cwd, scope, env_names, preflight=None, needs=(), sources=(), storage=None, recipe=None, recipe_assignment=None, recipe_context=None, purpose="verification"):
    import al_evidence_storage
    storage = al_evidence_storage.normalize_declaration(storage)
    import al_evidence_recipe
    recipe = al_evidence_recipe.normalize_recipe(recipe)
    recipe_assignment = al_evidence_recipe.validate_assignment_binding(recipe_assignment)
    ev = ledger(st)
    ev["seq"] += 1
    entry = {
        "id": f"E{ev['seq']}", "area": area, "kind": kind, "tier": tier, "purpose": purpose,
        "argv": list(argv), "cwd": cwd or ".", "scope": list(scope), "sources": Sources.validate_sources(sources),
        "env": sorted(env_names or ()), "preflight": preflight, "needs": list(needs),
        "status": "RUNNING", "exit": None, "note": "", "counts": {},
        "started_at": time.time(), "ended_at": None, "pid": None,
        "owner_pid": os.getpid(),  # the verifier itself: alive from allocation to the final write
        "log": None, "log_sha256": None, "fp_before": None, "fp_after": None,
        "phase": st.get("phase"), "correction_iteration": st.get("correction_iteration", 0),
        "run": st.get("run_id"),
    }
    if storage is not None: entry["storage"] = storage
    if recipe is not None: entry["recipe"] = recipe
    if recipe_context is not None:
        al_evidence_recipe.modules()[1].validate_task_recipe(recipe_context)
        entry["recipe_context"] = recipe_context
    if recipe_assignment is not None: entry["recipe_assignment"] = recipe_assignment
    ev["entries"].append(entry)
    return entry


def find(st, entry_id):
    for e in ledger(st)["entries"]:
        if e["id"] == entry_id:
            return e
    return None


# A directory holding one of these is a project of its own (as al_gate_inventory.MANIFESTS).
INPUT_MANIFESTS = ('package.json', 'pyproject.toml', 'setup.py', 'go.mod', 'Cargo.toml', 'pom.xml',
                   'build.gradle', 'build.gradle.kts', 'Gemfile', 'composer.json', 'mix.exs',
                   'Package.swift', 'CMakeLists.txt', 'pubspec.yaml', 'deno.json')


def inputs_root(cwd='.'):
    """The check's package: the nearest directory at or above cwd holding a project
    manifest, else the repository root ('.')."""
    MANIFESTS = INPUT_MANIFESTS
    root = al_store.REPO_ROOT
    relative = Path(cwd or '.')
    for candidate in (relative, *relative.parents):
        if candidate.as_posix() != '.' and any((root / candidate / name).is_file() for name in MANIFESTS):
            return candidate.as_posix()
    return '.'


def inputs_fingerprint(entry):
    """Digest of every repository file (tracked or untracked, not ignored) under the
    check's package or its scope, or None when the worktree cannot be observed."""
    try:
        package = inputs_root(entry.get('cwd', '.'))
        within = [package, *(entry.get('scope') or ())]
        rows = [[row['path'], row.get('worktree')] for row in S.records('HEAD')
                if any(Sources.contains(prefix, row['path']) for prefix in within)]
    except (OSError, ValueError, KeyError, TypeError, SystemExit):
        return None
    return hashlib.sha256(json.dumps([package, rows], sort_keys=True).encode()).hexdigest()[:16]


def inputs_current(entry):
    """True when no file in the check's package or scope changed since its run.
    An entry without a recorded inputs fingerprint is never reused."""
    recorded = {entry.get('inputs_before'), entry.get('inputs_after')} - {None}
    return bool(recorded) and inputs_fingerprint(entry) in recorded


def same_command(e, spec):
    import al_evidence_storage
    import al_evidence_recipe
    return (al_evidence_recipe.normalize_recipe(e.get("recipe")) == al_evidence_recipe.normalize_recipe(spec.get("recipe"))
            and e.get("recipe_assignment") == spec.get("recipe_assignment")
            and e.get("recipe_context") == spec.get("recipe_context")
            and e["area"] == spec["area"] and e["argv"] == list(spec["argv"])
            and e["cwd"] == (spec.get("cwd") or ".") and e["scope"] == list(spec["scope"])
            and e.get("kind") == spec.get("kind", e.get("kind"))
            and sorted(e.get("env") or ()) == sorted(spec.get("env") or ())
            and e.get("sources", []) == spec.get("sources", [])
            and al_evidence_storage.normalize_declaration(e.get("storage")) == al_evidence_storage.normalize_declaration(spec.get("storage"))
            and e.get("purpose", "verification") == spec.get("purpose", "verification")
            and e.get("preflight") == spec.get("preflight")
            and sorted(e.get("needs") or ()) == sorted(spec.get("needs") or ()))


def latest(st, area, spec=None, kind=None):
    for e in reversed(ledger(st)["entries"]):
        if e["area"] != area or (kind and e["kind"] != kind):
            continue
        if spec is None or same_command(e, spec):
            return e
    return None


def assess(e):
    """(verdict, why). Only verdict VALID is evidence of a pass on today's tree."""
    if e["status"] == "RUNNING":
        import al_process_observation
        observed = al_process_observation.observe(e)
        if 'live' in observed.values():return 'RUNNING', 'still running'
        if 'unknown' in observed.values():return 'UNCONFIRMED', 'original process ownership is unavailable'
        return 'INTERRUPTED', 'run never finished'
    if not e.get("log") or not Path(e["log"]).is_file():
        return "LOG_MISSING", "the log file is gone — no proof of the result"
    try:
        log_sha = file_sha(e["log"])
    except FingerprintError as exc:
        return "LOG_MISSING", str(exc)
    if log_sha != e.get("log_sha256"):
        return "LOG_ALTERED", "the log no longer matches the hash recorded at the end of the run"
    if e["status"] != "PASS":
        return e["status"], e.get("note") or ""
    if e.get("storage"):
        import al_evidence_storage
        try: al_evidence_storage.validate_outputs(e)
        except (OSError, ValueError, KeyError, TypeError):
            return "OUTPUT_MISSING", "declared managed output is unavailable or changed"
    if e.get('recipe'):
        # A typed coordinator has no child process or subprocess exit/output.
        if (e.get('argv') != [] or e.get('exit') is not None
                or e.get('pid') is not None or e.get('process') is not None):
            return 'RECIPE_UNVERIFIED', 'recipe coordinator cannot be an ordinary process receipt'
        import al_evidence_recipe
        try:al_evidence_recipe.assess_recipe(e)
        except (OSError, ValueError, KeyError, TypeError):
            return 'RECIPE_UNVERIFIED', 'recipe source, child artifacts or complete aggregate are unavailable or changed'
    else:
        try:
            raw = Path(e["log"]).read_text(errors='replace')
        except OSError:
            return "LOG_MISSING", "the captured output cannot be read"
        body = RunnerOutput.captured_body(e, raw)
        if body is not None:
            current_counts = parse_counts(body) if e['kind']=='test' else e.get('counts', {})
            # A preflight has no scope: its fp_after is the declared-environment fingerprint the
            # STALE check below compares, not the end of a scope tree that could have torn.
            before = e.get('fp_after') if e['kind'] == 'preflight' else e.get('fp_before')
            current, note = classify(e['kind'], e.get('exit'), current_counts, False,
                                     before, e.get('fp_after'), output=body)
            if current != 'PASS':
                return current, 'stored PASS is unusable under current output classification: '+note
        else:
            # Unknown historical header formats are not guessed. A closed launcher
            # diagnostic still cannot support a pass; retain the original receipt.
            problem = RunnerOutput.output_problem(raw)
            if problem:return 'INFRA', problem
    if e.get("base_input") or e.get("gate_stage") == "base":
        return "STALE", "this gate ran against the pinned base; candidate evidence requires its own result"
    try:
        now = scope_fingerprint(e["scope"], e.get("env"), e.get("sources", []), e.get("cwd", "."))
    except FingerprintError as exc:
        return "UNVERIFIABLE", str(exc)
    if now != e["fp_after"]:
        if e["kind"] == "preflight":
            return "STALE", "a declared environment variable changed since the preflight"
        return "STALE", "the scope changed since this run (code, fixtures, contracts, deps or config)"
    return "VALID", ""


def counts_text(e):
    c = e.get("counts") or {}
    return " ".join(f"{k}={v}" for k, v in sorted(c.items())) or "counts=unknown"


def row(e, verdict=None, why=""):
    verdict = verdict or assess(e)[0]
    cmd = " ".join(e["argv"])
    tail = f" — {why}" if why else ""
    return (f"{e['id']:<4} {e['area']:<18} {e['tier']:<9} {verdict:<11} "
            f"{counts_text(e):<28} `{cmd}` (cwd {e['cwd']}){tail}")


def unmet(st, spec, _seen=()):
    """Prerequisites a check needs: a VALID preflight and VALID `needs` checks,
    each matched against its CURRENT plan and itself checked recursively (a
    prerequisite whose own prerequisite broke is not valid either)."""
    missing = []
    if spec.get("preflight"):
        pre = latest(st, spec["preflight"], kind="preflight")
        if not pre or pre['area'] in _seen or entry_verdict(st, pre, (*_seen, pre['area']))[0] != "VALID":
            missing.append(f"preflight `{spec['preflight']}` has not passed in this run")
    sets = ledger(st).get("shard_sets", {})
    # A sharded area is needed as the set of all of its shards.
    needs = [name for area in spec.get("needs") or () for name in sets.get(area, {}).get("areas", [area])]
    for area in needs:
        if area in _seen:
            missing.append(f"`{area}` is part of a `needs` cycle")
            continue
        verdict = planned_verdict(st, area, ledger(st)["plan"].get(area), (*_seen, area))[1]
        if verdict != "VALID":
            missing.append(f"`{area}` must be a VALID PASS first (now {verdict})")
    return missing


def planned_verdict(st, area, spec, _seen=()):
    """(entry, verdict, why) for a planned check: its own run must be VALID AND
    its prerequisites must still hold — a broad PASS whose focused prerequisite
    later failed or changed is not evidence."""
    if not spec: return None, "PLAN_MISSING", "dependency has no current plan"
    e = latest(st, area, spec)
    if not e:
        return None, "NOT_RUN", "no run recorded"
    return (e, *entry_verdict(st, e, _seen or (area,)))


def entry_verdict(st, e, _seen=()):
    """assess() plus the prerequisites this run recorded (its plan's, when it
    matches one), checked recursively."""
    from al_agent_exchange import consume_verification
    consume_verification(st, e)
    verdict, why = assess(e)
    if verdict == "STALE" and e.get("kind") != "preflight":
        source = mutation_source(st, e)
        if source:
            other, hit = source
            did = "modified" if other["scope_changes"].get("attributed") else "saw a change to"
            why = (f"affected-by-{other['area']}: check {other['area']} ({other['id']}) {did} {files_text(hit)} "
                   f"during its run; rerun this check once {other['area']} no longer rewrites it")
    for invalidation in ledger(st).get('scope_invalidations', []):
        from al_execution_tasks import _overlap
        if e.get('started_at', 0) < invalidation['at'] and any(_overlap(a,b) for a in e['scope'] for b in invalidation['scope']):
            return "STALE", "scoped developer amendment invalidated evidence"
    if e.get("started_at",0) < ledger(st).get("invalidated_at",0): return "STALE", "task amendment invalidated evidence"
    current = ledger(st)["plan"].get(e["area"])
    if current and not same_command(e,current): return "PLAN_CHANGED", "entry differs from current evidence plan"
    if verdict == "VALID" and "reuse" in e:
        import al_gate_reuse
        gaps = al_gate_reuse.reuse_gaps(st, e)
        if gaps:return "REUSE_INVALID", "; ".join(gaps)
    if verdict == "VALID" and 'action_cache' in e:
        import al_action_cache
        gaps = al_action_cache.environment_gaps(e)
        if gaps:return "STALE", "reused result: " + "; ".join(gaps)
    if verdict == "VALID" and 'execution_association' in e:
        import al_execution_receipts
        gaps=al_execution_receipts.validate_association(st,e)
        if gaps:return 'REUSE_INVALID', '; '.join(gaps)
    if verdict == "VALID":
        missing = unmet(st, e, _seen or (e["area"],))
        if missing:
            return "PREREQ_INVALID", "; ".join(missing)
    if verdict == "VALID":
        from al_writers import provisional_gap
        pending = provisional_gap(st, e)
        if pending:
            return "PROVISIONAL", pending
    return verdict, why


def current_pass(st, e):
    """True when `e` is a PASS that is evidence on today's tree: exactly the runs `evidence
    status` prints VALID (an executed run, an unchanged-fingerprint reuse or an action-cache
    replay alike). Every command that accepts "a current passing run" asks this."""
    return bool(e) and e.get("status") == "PASS" and entry_verdict(st, e)[0] == "VALID"


def repro_gaps(st):
    """[(label, verdict)] for every rework repro whose command is not yet a
    VALID PASS on the current tree: the loop that went red must go green."""
    out = []
    for item in (st.get("rework") or {}).get("history", []):
        red = find(st, item.get("repro") or "")
        if not red:
            out.append(("repro missing", "MISSING_REPRO"))
            continue
        e = latest(st, red["area"], red)
        verdict = entry_verdict(st, e)[0] if e is not red else "STILL_RED"
        if verdict != "VALID":
            out.append((f"repro {red['id']} ({red['area']})", verdict))
    return out


def gaps(st, tier="broad"):
    """raw_gaps less the ones a developer override covers (al_overrides, #298)."""
    from al_overrides import waive
    return waive(st, "verification", raw_gaps(st, tier))


def raw_gaps(st, tier="broad"):
    """[(area, verdict)] for every planned check of `tier` that is not a VALID
    PASS (with valid prerequisites) on the current tree, plus — for `broad` —
    every rework repro that has not gone green. Empty when nothing was planned
    (older runs)."""
    out = repro_gaps(st) if tier == "broad" else []
    if not any(v["tier"] == tier for v in ledger(st)["plan"].values()): out.append(("evidence plan", "EMPTY"))
    for area, spec in (ledger(st)["plan"] or {}).items():
        if spec["tier"] != tier:
            continue
        _, verdict, _ = planned_verdict(st, area, spec)
        if verdict != "VALID":
            out.append((area, verdict))
    return out
