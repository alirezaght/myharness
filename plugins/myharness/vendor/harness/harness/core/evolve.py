"""Self-evolving Harness (#314): mine recurring findings & noisy checks, validate via offline
replay, and propose minimal repo-local or core changes for human review (never auto-merged).

Two scopes:
- `repo`: patterns specific to one repository become `.myharness/rules.json` checks or `AGENTS.md`
  checklist suggestions (never polluting generic `myharness` core).
- `core`: cross-repo generic findings or noisy built-in checks become proposals against
  `myharness` itself, strictly gated by `IMMUTABLE_FILES` / `IMMUTABLE_PREFIXES`.
"""

import fnmatch
import hashlib
import json
import re
import subprocess
import tempfile
import time
from collections import Counter, defaultdict
from pathlib import Path, PurePosixPath

from . import files as classify
from . import risk
from .capture import git
from .coordination import added_lines
from .store import Store, task_index, toplevel

EVOLVE_SCHEMA = """
create table if not exists evolve_signals (
  task text not null, round integer not null, source text not null, rule text not null,
  path text not null, line integer not null, agreed integer not null, created real not null);
create table if not exists evolve_outcomes (
  task text primary key, commit_sha text, outcome text not null, overlap real not null,
  checked_at real not null);
create table if not exists evolve_history (
  id text primary key, scope text not null, action text not null, key text not null,
  status text not null, branch text, detail text not null, created real not null);
"""
# Columns added after the tables first shipped; rows recorded before keep the default (#375).
ADDED_COLUMNS = (
    ("evolve_signals", "agreement_rule", "integer not null default 1"),
    ("evolve_outcomes", "final", "integer not null default 0"),
    ("evolve_outcomes", "edit_added", "integer"),
    ("evolve_outcomes", "edit_removed", "integer"),
)
# 1: any finding naming the file, its base name or the symbol; 2: a finding about the same place.
AGREEMENT_RULE = 2
NEAR_LINES = 3
# The finding kinds that agree with a whole-file signal of each family.
FITTING_KINDS = {
    "slop": {"remove", "reuse"},
    "arch": {"remove", "reuse"},
    "risk": {"risk"},
    "tq": {"requirement"},
}
KEPT_SHARE = 0.9
COMMITS_PER_READ = 16  # later commits read per batch; the first containing the result stops

# Surfaces that `harness evolve` must NEVER propose edits to (#314).
IMMUTABLE_PREFIXES = ("benchmarks/",)
IMMUTABLE_FILES = frozenset(
    {
        "harness/core/stops.py",
        "harness/core/hosts.py",
        "harness/core/coordination.py",
        "harness/core/evolve.py",
    }
)

DEFAULT_MIN_PROMOTE = 3
DEFAULT_MIN_DEMOTE = 5
DEFAULT_MAX_AGREEMENT = 0.20
DEFAULT_MAX_FALSE_ALARM = 0.15

_CITE = re.compile(r"([\w./-]+\.\w+)(?::(\d+)(?:-(\d+))?)?")
_PATH_TOKEN = re.compile(r"[\w./-]+\.(?:py|ts|tsx|js|jsx|go|rs|java|rb|cs|sql)(?::\d+)?")
_BACKTICK = re.compile(r"`([^`]{2,60})`")
_NUM = re.compile(r"\b\d+\b")
_WORD = re.compile(r"[a-z][a-z0-9_]{2,}")
_STOPWORDS = {
    "the",
    "this",
    "that",
    "with",
    "from",
    "into",
    "when",
    "where",
    "should",
    "could",
    "would",
    "does",
    "not",
    "have",
    "has",
    "are",
    "was",
    "were",
    "for",
    "and",
    "but",
    "your",
    "change",
    "line",
    "file",
    "code",
    "instead",
    "without",
    "before",
    "after",
}


def is_editable(path):
    """Whether `path` is outside `#314`'s immutable surfaces and safe to target."""
    if not path or not isinstance(path, str):
        return False
    raw = PurePosixPath(path)
    if raw.is_absolute() or ".." in raw.parts:
        return False
    norm = raw.as_posix()
    while norm.startswith("./"):
        norm = norm[2:]
    if not norm or norm in IMMUTABLE_FILES:
        return False
    return not any(norm.startswith(prefix) for prefix in IMMUTABLE_PREFIXES)


def _ensure(store):
    with store._db() as db:
        db.executescript(EVOLVE_SCHEMA)

        def missing():
            return [
                (table, column, kind)
                for table, column, kind in ADDED_COLUMNS
                if column not in {row[1] for row in db.execute(f"pragma table_info({table})")}
            ]

        if missing():  # the write lock is taken only by the one call that migrates
            db.execute("begin immediate")
            for table, column, kind in missing():
                db.execute(f"alter table {table} add column {column} {kind}")


# -- telemetry: signal agreement ledger ----------------------------------------------------------
def _unless_path(match, path):
    """A blank for a cited file (so a symbol is not found inside a path), else the text itself:
    a dotted name such as `Shop.restock` is how a finding names a symbol."""
    cited = match.group(1)
    own = cited == path or path.endswith("/" + cited)
    is_path = own or "/" in cited or _PATH_TOKEN.fullmatch(cited)
    return " " if is_path else match.group(0)


def _finding_agrees(source, item, findings):
    """Whether a reviewer finding of the same round is about the place of static alarm `item`: it
    cites the file and names the symbol or a line near the alarm's; for a whole-file alarm, it
    cites the file and is of a kind that fits the alarm's family."""
    path = str(item.get("path") or "")
    symbol = str(item.get("symbol") or "").rpartition(".")[2]
    line = int(item.get("line") or 0)
    named = symbol and re.compile(rf"(?<![\w$]){re.escape(symbol)}(?![\w$])")
    for f in findings or ():
        text = f.get("text", "") if isinstance(f, dict) else str(f)
        kind = f.get("kind") if isinstance(f, dict) else None
        cited = [
            (int(first), int(last or first)) if first else None
            for cited_path, first, last in _CITE.findall(text)
            if path and (cited_path == path or path.endswith("/" + cited_path))
        ]
        if not cited:
            continue
        if named and named.search(_CITE.sub(lambda m: _unless_path(m, path), text)):
            return True
        if line and any(c and c[0] - NEAR_LINES <= line <= c[1] + NEAR_LINES for c in cited):
            return True
        if not symbol and not line and kind in FITTING_KINDS.get(source, ()):
            return True
    return False


def record_signals(
    store, task, round_, *, slop_cands=None, risks=None, arch=None, tq=None, findings=None
):
    """Record every static alarm fired in `round_` and whether the reviewer agreed (0 tokens)."""
    _ensure(store)
    rows = []
    now = time.time()
    groups = (
        ("slop", slop_cands or ()),
        ("risk", risks or ()),
        ("arch", arch or ()),
        ("tq", tq or ()),
    )
    for source, items in groups:
        for item in items:
            if not isinstance(item, dict):
                continue
            rule = item.get("rule") or f"{source}.{item.get('kind', 'unknown')}"
            path = str(item.get("path") or "")
            line = int(item.get("line") or 0)
            agreed = 1 if _finding_agrees(source, item, findings) else 0
            rows.append((task, int(round_), source, rule, path, line, agreed, now, AGREEMENT_RULE))
    if not rows:
        return 0
    with store._db() as db:
        db.executemany(
            "insert into evolve_signals "
            "(task, round, source, rule, path, line, agreed, created, agreement_rule) "
            "values (?,?,?,?,?,?,?,?,?)",
            rows,
        )
    return len(rows)


# -- telemetry: developer keep / edit / revert tracking ------------------------------------------
def _versions(repo, revs, files):
    """{rev: {path: Counter of its lines}} read in one `git cat-file --batch`; missing is empty."""
    pairs = [(rev, path) for rev in revs for path in files]
    out = subprocess.run(
        ["git", "cat-file", "--batch"],
        cwd=repo,
        input="".join(f"{rev}:{path}\n" for rev, path in pairs).encode(),
        capture_output=True,
        check=True,
        timeout=120,
    ).stdout
    versions, at = defaultdict(dict), 0
    for rev, path in pairs:
        end = out.index(b"\n", at)
        header, at, text = out[at:end].split(), end + 1, ""
        if header[-1] != b"missing":  # <object> <type> <size>, then the content
            size = int(header[2])
            text = out[at : at + size].decode("utf-8", "replace")
            at += size + 1
        versions[rev][path] = Counter(text.splitlines())
    return versions


def _share(evidence, captured, version):
    """The share of the run's line changes present in `version`: an added line counts beyond the
    capture's other copies of it, a removed line by the copies gone below the start's count."""
    present = 0
    for (path, text, sign), n in evidence.items():
        have, cap = version[path][text], captured[path][text]
        present += min(n, max(0, have - (cap - n) if sign > 0 else cap + n - have))
    return present / sum(evidence.values())


def _judge(repo, res, own_worktree):
    """(commit, outcome, share, final, edit_added, edit_removed) from the evidence, or None when
    there is none to judge by (#375)."""
    files = [f for f in (res.get("files") or []) if f]
    base, capture, start = res.get("base"), res.get("commit"), res.get("head")
    if not (files and base and capture and start):
        return None
    if not git(repo, "for-each-ref", "--count=1", "--contains", start, "refs/heads"):
        return None  # the run's start left every local branch: never guess
    evidence = Counter((p, t, 1) for p, _n, t in added_lines(repo, base, capture)) or Counter(
        (p, t, -1) for p, _n, t in added_lines(repo, capture, base)
    )
    if not evidence:
        return None
    later = git(
        repo,
        "rev-list",
        "--reverse",
        "--topo-order",
        "--ancestry-path",
        "--branches",
        f"^{start}",
        "--",
        *files,
    ).split()
    captured = _versions(repo, [capture], files)[capture]
    for at in range(0, len(later), COMMITS_PER_READ):
        chunk = later[at : at + COMMITS_PER_READ]
        versions = _versions(repo, chunk, files)
        for sha in chunk:
            share = _share(evidence, captured, versions[sha])
            if share > 0:  # the first commit containing the result decides, once
                edit = git(repo, "diff", "--numstat", "--no-renames", capture, sha, "--", *files)
                counts = [line.split("\t")[:2] for line in edit.splitlines()]
                plus = sum(int(n) for n, _ in counts if n.isdigit())
                minus = sum(int(n) for _, n in counts if n.isdigit())
                outcome = "kept" if share >= KEPT_SHARE else "edited"
                return sha, outcome, round(share, 2), 1, plus, minus
    if not own_worktree:
        return None  # another worktree's files say nothing about this run
    here = {}
    for path in files:
        full = Path(repo) / path
        text = full.read_text(encoding="utf-8", errors="replace") if full.is_file() else ""
        here[path] = Counter(text.splitlines())
    share = _share(evidence, captured, here)
    if share > 0:
        return None, "uncommitted", round(share, 2), 0, None, None
    return None, "reverted", 0.0, 0, None, None


def classify_outcomes(store, repo, tasks=None):
    """Label finished tasks `kept` or `edited` once, at the first commit containing the result;
    `uncommitted` and `reverted` stay provisional until such a commit appears (0 tokens)."""
    _ensure(store)
    counts = Counter()
    intake_counts = defaultdict(Counter)
    try:
        here = str(toplevel(repo))
    except (OSError, subprocess.SubprocessError):
        return dict(kept=0, edited=0, reverted=0, uncommitted=0, total=0, by_intake={})

    task_filter = sorted(set(tasks)) if tasks is not None else None
    if task_filter == []:
        return dict(kept=0, edited=0, reverted=0, uncommitted=0, total=0, by_intake={})

    with store._db() as db:
        query = (
            "select t.id, t.repo, t.result, o.outcome, o.final from tasks t "
            "left join evolve_outcomes o on o.task = t.id "
            "where t.status in ('approved', 'needs_attention') and t.result is not null"
        )
        params = []
        if task_filter is not None:
            marks = ",".join("?" * len(task_filter))
            query += f" and t.id in ({marks})"
            params.extend(task_filter)
        rows = db.execute(query, params).fetchall()

    now = time.time()
    updates = []
    for task_id, ran_in, raw, outcome, final in rows:
        try:
            res = json.loads(raw)
        except ValueError:
            continue
        if not final:
            try:
                judged = _judge(repo, res, ran_in == here)
            except (OSError, subprocess.SubprocessError):
                judged = None
            if judged:
                outcome = judged[1]
                updates.append((task_id, *judged, now))
        if not outcome:
            continue
        counts[outcome] += 1
        route = str(res.get("intake") or "unreported")
        intake_counts[route][outcome] += 1

    if updates:
        with store._db() as db:
            db.executemany(
                "insert or replace into evolve_outcomes (task, commit_sha, outcome, overlap, "
                "final, edit_added, edit_removed, checked_at) values (?,?,?,?,?,?,?,?)",
                updates,
            )
    by_intake = {
        route: dict(
            kept=c["kept"],
            edited=c["edited"],
            reverted=c["reverted"],
            uncommitted=c["uncommitted"],
            total=sum(c.values()),
        )
        for route, c in sorted(intake_counts.items())
    }
    return dict(
        kept=counts["kept"],
        edited=counts["edited"],
        reverted=counts["reverted"],
        uncommitted=counts["uncommitted"],
        total=sum(counts.values()),
        by_intake=by_intake,
    )


# -- mining: recurring findings & noisy checks ---------------------------------------------------
def _normalize_signature(text):
    cleaned = _PATH_TOKEN.sub("<path>", str(text or ""))
    cleaned = _BACKTICK.sub("<code>", cleaned)
    cleaned = _NUM.sub("<n>", cleaned)
    words = [w for w in _WORD.findall(cleaned.lower()) if w not in _STOPWORDS]
    return " ".join(words[:10])


def _extract_code_tokens(text):
    tokens = []
    for m in _BACKTICK.findall(str(text or "")):
        tok = m.strip()
        # Keep code-like identifiers/calls (e.g. `query(`, `tenant_id`, `.execute(`), skip sentences
        if " " not in tok and len(tok) >= 3 and not _PATH_TOKEN.fullmatch(tok):
            tokens.append(tok)
    return tokens


def _proposal_id(scope, action, key):
    digest = hashlib.sha1(f"{scope}:{action}:{key}".encode()).hexdigest()[:10]
    return f"ev-{digest}"


def _rejected_ids(store):
    _ensure(store)
    with store._db() as db:
        return {
            row[0]
            for row in db.execute(
                "select id from evolve_history where status = 'rejected'"
            ).fetchall()
        }


def _collect_stores(store, cross_repo):
    stores = [(str(store.repo), store)]
    if not cross_repo:
        return stores
    seen = {str(store.repo)}
    idx = task_index()
    if idx.is_dir():
        for entry in sorted(idx.iterdir()):
            try:
                repo_path = Path(entry.read_text().strip())
                key = str(repo_path.resolve())
                if key in seen or not repo_path.is_dir():
                    continue
                seen.add(key)
                stores.append((key, Store(repo_path)))
            except Exception:  # noqa: BLE001
                continue
    return stores


def mine(
    store,
    repo,
    *,
    cross_repo=False,
    min_promote=DEFAULT_MIN_PROMOTE,
    min_demote=DEFAULT_MIN_DEMOTE,
    max_agreement=DEFAULT_MAX_AGREEMENT,
    scope="all",
):
    """Mine demote candidates (noisy rules) and promote candidates (recurring findings)."""
    _ensure(store)
    rejected = _rejected_ids(store)
    outcomes = classify_outcomes(store, repo)
    stores = _collect_stores(store, cross_repo)

    # 1. Aggregate per-rule signal agreement across selected stores
    rule_stats = defaultdict(lambda: {"fires": 0, "judged": 0, "agreed": 0, "repos": set()})
    # 2. Aggregate reviewer findings across selected stores
    clusters = defaultdict(
        lambda: {
            "tasks": set(),
            "repos": set(),
            "examples": [],
            "tokens": Counter(),
            "kind": "requirement",
        }
    )

    for repo_key, st in stores:
        _ensure(st)
        with st._db() as db:
            for rule, agreed, judged in db.execute(
                "select rule, agreed, agreement_rule = ? from evolve_signals", (AGREEMENT_RULE,)
            ).fetchall():
                rule_stats[rule]["fires"] += 1
                if judged:  # agreement judged under an earlier rule is not comparable
                    rule_stats[rule]["judged"] += 1
                    rule_stats[rule]["agreed"] += int(agreed or 0)
                rule_stats[rule]["repos"].add(repo_key)

            # Collect reviewer findings from context_memory and task results
            seen_task_text = set()
            try:
                mem_rows = db.execute(
                    "select task, text from context_memory "
                    "where kind = 'finding' and source = 'reviewer'"
                ).fetchall()
            except Exception:  # noqa: BLE001
                mem_rows = []
            for tid, text in mem_rows:
                if (tid, text) in seen_task_text:
                    continue
                seen_task_text.add((tid, text))
                sig = _normalize_signature(text)
                if not sig:
                    continue
                c = clusters[("finding", sig)]
                c["tasks"].add(tid)
                c["repos"].add(repo_key)
                if len(c["examples"]) < 4:
                    c["examples"].append(text[:160])
                for tok in set(_extract_code_tokens(text)):
                    c["tokens"][tok] += 1

            for tid, raw in db.execute(
                "select id, result from tasks where result is not null"
            ).fetchall():
                try:
                    res = json.loads(raw)
                except ValueError:
                    continue
                for f in res.get("findings") or []:
                    text = f.get("text", "") if isinstance(f, dict) else str(f)
                    kind = f.get("kind", "requirement") if isinstance(f, dict) else "requirement"
                    if not text or (tid, text) in seen_task_text:
                        continue
                    seen_task_text.add((tid, text))
                    sig = _normalize_signature(text)
                    if not sig:
                        continue
                    c = clusters[(kind, sig)]
                    c["kind"] = kind
                    c["tasks"].add(tid)
                    c["repos"].add(repo_key)
                    if len(c["examples"]) < 4:
                        c["examples"].append(text[:160])
                    for tok in set(_extract_code_tokens(text)):
                        c["tokens"][tok] += 1

    demote = []
    for rule, st_data in sorted(rule_stats.items()):
        judged = st_data["judged"]
        agreed = st_data["agreed"]
        rate = agreed / judged if judged else 0.0
        if judged < min_demote or rate >= max_agreement:
            continue
        cand_scope = "repo" if rule.startswith("repo.") else "core"
        if scope != "all" and cand_scope != scope:
            continue
        pid = _proposal_id(cand_scope, "demote", rule)
        if pid in rejected:
            continue
        target = risk.REPO_RULES_PATH if cand_scope == "repo" else _core_target_for_rule(rule)
        demote.append(
            dict(
                id=pid,
                scope=cand_scope,
                action="demote",
                rule=rule,
                fires=st_data["fires"],
                judged=judged,
                agreed=agreed,
                agreement_rate=round(rate, 3),
                repos=len(st_data["repos"]),
                target=target,
            )
        )
    demote.sort(key=lambda d: (d["agreement_rate"], -d["fires"]))

    promote = []
    for (kind, sig), c in sorted(clusters.items()):
        task_count = len(c["tasks"])
        if task_count < min_promote:
            continue
        cand_scope = "core" if len(c["repos"]) >= 2 else "repo"
        if scope != "all" and cand_scope != scope:
            continue
        pid = _proposal_id(cand_scope, "promote", f"{kind}:{sig}")
        if pid in rejected:
            continue
        top_tok, tok_count = c["tokens"].most_common(1)[0] if c["tokens"] else (None, 0)
        has_pattern = bool(top_tok and tok_count >= max(2, int(task_count * 0.6)))
        surface = "rule" if has_pattern else "checklist"
        pattern = re.escape(top_tok) if has_pattern else None
        target = (
            (risk.REPO_RULES_PATH if surface == "rule" else "AGENTS.md")
            if cand_scope == "repo"
            else ("harness/core/risk.py" if surface == "rule" else "harness/core/review.py")
        )
        promote.append(
            dict(
                id=pid,
                scope=cand_scope,
                action="promote",
                kind=kind,
                signature=sig,
                surface=surface,
                pattern=pattern,
                tasks=sorted(c["tasks"]),
                task_count=task_count,
                repos=len(c["repos"]),
                examples=c["examples"],
                target=target,
            )
        )
    promote.sort(key=lambda p: (-p["task_count"], p["signature"]))

    return dict(
        repo=str(repo),
        cross_repo=cross_repo,
        thresholds=dict(
            min_promote=min_promote,
            min_demote=min_demote,
            max_agreement=max_agreement,
        ),
        outcomes=outcomes,
        demote=demote,
        promote=promote,
    )


def _core_target_for_rule(rule):
    prefix = rule.split(".", 1)[0]
    return {
        "slop": "harness/core/slop.py",
        "risk": "harness/core/risk.py",
        "arch": "harness/core/architecture.py",
        "tq": "harness/core/test_quality.py",
    }.get(prefix, "harness/core/risk.py")


# -- offline zero-token replay -------------------------------------------------------------------
def replay_rule(store, repo, pattern, target_tasks=None, paths=None):
    """Replay a candidate regex rule across all stored captured task diffs (0 model tokens)."""
    try:
        regex = re.compile(pattern)
    except re.error as exc:
        return dict(error=f"invalid regex: {exc}", false_alarm_rate=1.0)
    target_set = set(target_tasks or ())
    with store._db() as db:
        rows = db.execute(
            "select id, status, result from tasks where result is not null"
        ).fetchall()

    target_hits = target_total = clean_hits = clean_total = 0
    for tid, status, raw in rows:
        try:
            res = json.loads(raw)
        except ValueError:
            continue
        base, commit = res.get("base"), res.get("commit")
        if not (base and commit):
            continue
        try:
            added = added_lines(repo, base, commit)
        except Exception:  # noqa: BLE001
            continue
        matched = False
        for path, _n, text in added:
            if not classify.is_source(path) or classify.is_test(path):
                continue
            if paths and not any(fnmatch.fnmatch(path, g) for g in paths):
                continue
            if regex.search(text):
                matched = True
                break
        if tid in target_set:
            target_total += 1
            if matched:
                target_hits += 1
        elif status == "approved":
            clean_total += 1
            if matched:
                clean_hits += 1

    far = round(clean_hits / clean_total, 3) if clean_total else 0.0
    return dict(
        target_hits=target_hits,
        target_total=target_total,
        clean_hits=clean_hits,
        clean_total=clean_total,
        false_alarm_rate=far,
    )


# -- Phase B: proposal & review-branch generation (never auto-merged) ----------------------------
def _slug(text):
    slug = re.sub(r"[^a-z0-9]+", "-", str(text).lower()).strip("-")
    return (slug[:32] or "change").strip("-")


def _create_branch_with_file(repo, branch_name, rel_path, content, message):
    """Write `rel_path` on a fresh branch `branch_name` via a temporary worktree (never touches
    the developer's active checkout)."""
    if not is_editable(rel_path):
        raise ValueError(f"immutable path refused: {rel_path}")
    with tempfile.TemporaryDirectory(prefix="myharness-evolve-") as tmp:
        wt = Path(tmp) / "wt"
        git(repo, "worktree", "add", "-B", branch_name, str(wt), "HEAD")
        try:
            target = wt / rel_path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")
            git(wt, "add", rel_path)
            git(wt, "commit", "-qm", message)
        finally:
            try:
                git(repo, "worktree", "remove", "--force", str(wt))
            except Exception:  # noqa: BLE001
                pass
    return branch_name


def _updated_rules_json(repo, rule_obj):
    path = Path(repo) / risk.REPO_RULES_PATH
    try:
        data = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    except (OSError, ValueError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    rules = list(data.get("rules") or [])
    rules = [r for r in rules if not (isinstance(r, dict) and r.get("id") == rule_obj["id"])]
    rules.append(rule_obj)
    return json.dumps({"version": 1, "rules": rules}, indent=2) + "\n"


def _updated_agents_md(repo, line):
    path = Path(repo) / "AGENTS.md"
    existing = path.read_text(encoding="utf-8") if path.is_file() else "# Agent instructions\n"
    header = "## Harness learned rules"
    bullet = f"- {line}\n"
    if bullet.strip() in existing:
        return existing
    if header in existing:
        return existing.rstrip() + "\n" + bullet
    return existing.rstrip() + f"\n\n{header}\n\n{bullet}"


def propose(
    store,
    repo,
    report,
    *,
    create_branch=False,
    max_false_alarm=DEFAULT_MAX_FALSE_ALARM,
    limit=3,
):
    """Validate top candidates via replay & immutability checks and record proposals for review."""
    _ensure(store)
    out_dir = store.root / "evolve"
    out_dir.mkdir(parents=True, exist_ok=True)
    results = []
    candidates = [*(report.get("promote") or []), *(report.get("demote") or [])][:limit]

    for cand in candidates:
        target = cand.get("target") or ""
        if not is_editable(target):
            results.append(dict(id=cand["id"], status="refused_immutable", target=target))
            continue

        replay = None
        if cand["action"] == "promote" and cand.get("surface") == "rule" and cand.get("pattern"):
            replay = replay_rule(store, repo, cand["pattern"], target_tasks=cand.get("tasks"))
            if replay.get("error") or replay["false_alarm_rate"] > max_false_alarm:
                results.append(
                    dict(
                        id=cand["id"],
                        status="rejected_replay",
                        target=target,
                        replay=replay,
                    )
                )
                continue

        branch = None
        slug = _slug(cand.get("rule") or cand.get("signature") or cand["id"])
        branch_name = f"evolve/{slug}-{cand['id'][-6:]}"
        summary_line = (
            f"Check recurring {cand.get('kind', 'finding')} pattern: "
            f"{(cand.get('examples') or [cand.get('signature', '')])[0]}"
        )

        if create_branch and cand["scope"] == "repo":
            if cand["action"] == "promote" and cand.get("surface") == "rule":
                rule_obj = dict(
                    id=f"repo.{slug.replace('-', '_')}",
                    kind="risk",
                    pattern=cand["pattern"],
                    question=summary_line[:160],
                    enabled=True,
                )
                content = _updated_rules_json(repo, rule_obj)
                branch = _create_branch_with_file(
                    repo,
                    branch_name,
                    risk.REPO_RULES_PATH,
                    content,
                    f"harness evolve: add repo rule {rule_obj['id']}",
                )
            elif cand["action"] == "promote" and cand.get("surface") == "checklist":
                content = _updated_agents_md(repo, summary_line)
                branch = _create_branch_with_file(
                    repo,
                    branch_name,
                    "AGENTS.md",
                    content,
                    f"harness evolve: add learned checklist rule ({cand['id']})",
                )

        record = dict(
            id=cand["id"],
            scope=cand["scope"],
            action=cand["action"],
            target=target,
            status="proposed",
            branch=branch,
            replay=replay,
            candidate=cand,
            created=time.time(),
        )
        (out_dir / f"{cand['id']}.json").write_text(json.dumps(record, indent=2), encoding="utf-8")
        with store._db() as db:
            db.execute(
                "insert or replace into evolve_history "
                "(id, scope, action, key, status, branch, detail, created) "
                "values (?,?,?,?,?,?,?,?)",
                (
                    cand["id"],
                    cand["scope"],
                    cand["action"],
                    cand.get("rule") or cand.get("signature") or "",
                    "proposed",
                    branch,
                    json.dumps(record),
                    record["created"],
                ),
            )
        results.append(record)
    return results


def reject(store, proposal_id, reason=""):
    """Permanently reject `proposal_id` so `harness evolve` will not propose it again."""
    _ensure(store)
    with store._db() as db:
        row = db.execute(
            "select scope, action, key from evolve_history where id = ?", (proposal_id,)
        ).fetchone()
        scope, action, key = row if row else ("unknown", "reject", proposal_id)
        db.execute(
            "insert or replace into evolve_history "
            "(id, scope, action, key, status, branch, detail, created) values (?,?,?,?,?,?,?,?)",
            (
                proposal_id,
                scope,
                action,
                key,
                "rejected",
                None,
                json.dumps({"reason": reason}),
                time.time(),
            ),
        )
    return dict(id=proposal_id, status="rejected", reason=reason)


def format_report(report):
    """Compact human-readable report for `harness evolve --report`."""
    out = [f"harness evolve · {report['repo']}"]
    o = report["outcomes"]
    out.append(
        f"outcomes: {o['kept']} kept, {o['edited']} edited, "
        f"{o['reverted']} reverted, {o['uncommitted']} uncommitted ({o['total']} total)"
    )
    by_intake = o.get("by_intake") or {}
    if by_intake:
        parts = [
            f"{route} ({c['kept']} kept, {c['edited']} edited, {c['reverted']} reverted"
            + (f", {c['uncommitted']} uncommitted" if c["uncommitted"] else "")
            + ")"
            for route, c in sorted(by_intake.items())
        ]
        out.append("outcomes by intake: " + "; ".join(parts))
    if report["promote"]:
        out.append("promote candidates:")
        for p in report["promote"]:
            pat = f" pattern=/{p['pattern']}/" if p.get("pattern") else ""
            out.append(
                f"  - {p['id']} [{p['scope']}/{p['surface']}] ({p['task_count']} tasks) "
                f"{p['signature']}{pat} → {p['target']}"
            )
    else:
        out.append("promote candidates: none")
    if report["demote"]:
        out.append("demote candidates:")
        for d in report["demote"]:
            pct = int(round(d["agreement_rate"] * 100))
            out.append(
                f"  - {d['id']} [{d['scope']}] {d['rule']} "
                f"({d['agreed']}/{d['judged']} agreed, {pct}%) → {d['target']}"
            )
    else:
        out.append("demote candidates: none")
    return "\n".join(out)
