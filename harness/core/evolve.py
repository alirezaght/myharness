"""Self-evolving Harness (#314): mine recurring findings & noisy checks, validate via offline
replay on tasks held out of mining (#375), and propose minimal repo-local or core changes for
human review (never auto-merged).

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
from datetime import UTC, datetime, timedelta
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
HELD_OUT_PARTS = 3  # the newest third of a candidate's tasks is held out of mining its pattern
MIN_HELD_OUT_HITS = 0.5  # the share of the held-out tasks a mined pattern must hit (and one)
REVIEW_DAYS = 90  # a proposal, and the rule written from it, is looked at again after this long
LINE_CHARS = 160
LEARNED_HEADER = "## Harness learned rules"
_LEARNED_SECTION = re.compile(rf"(?ms)^{re.escape(LEARNED_HEADER)}[ \t]*$(.*?)(?=^#{{1,6}} |\Z)")
_LEARNED_NOTE = re.compile(r"\s*\(from tasks? ([^()]*); review after ([\d-]+)\)\s*$")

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


def _one_line(text):
    return " ".join(str(text).split())[:LINE_CHARS]


def _day(at):
    return datetime.fromtimestamp(at, UTC).date()


def _date(value):
    """`value` as an ISO date, or None when it is not one."""
    try:
        return datetime.strptime(value, "%Y-%m-%d").date().isoformat()
    except (TypeError, ValueError):
        return None


def _agreement(votes):
    """Reviewer agreement over `votes`, the 0 or 1 of each judged alarm of a rule."""
    rate = round(sum(votes) / len(votes), 3) if votes else None
    return dict(judged=len(votes), agreed=sum(votes), agreement_rate=rate)


def _rule_objects(repo):
    """The rule objects of the repository's rules file as written, unknown fields included."""
    path = Path(repo) / risk.REPO_RULES_PATH
    try:
        data = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    except (OSError, ValueError):
        return []
    rules = data.get("rules") if isinstance(data, dict) else None
    return [rule for rule in rules if isinstance(rule, dict)] if isinstance(rules, list) else []


def _learned_rules(repo):
    """The repository's learned rules: each rule of the rules file that loads and each line under
    the learned-rules heading of AGENTS.md, with its review date (None when it has none) and the
    tasks it came from."""
    live = {rule["id"] for rule in risk.load_repo_rules(repo)}
    found = []
    for obj in _rule_objects(repo):
        rule = str(obj.get("id") or "").strip()
        if rule not in live:
            continue
        incident = obj.get("incident")
        tasks = incident.get("tasks") if isinstance(incident, dict) else None
        found.append(
            dict(
                rule=rule,
                source=risk.REPO_RULES_PATH,
                review_after=_date(obj.get("review_after")),
                tasks=[str(task) for task in tasks] if isinstance(tasks, list) else [],
            )
        )
    try:
        text = (Path(repo) / "AGENTS.md").read_text(encoding="utf-8")
    except (OSError, ValueError):
        text = ""
    section = _LEARNED_SECTION.search(text)
    for row in section[1].splitlines() if section else ():
        if not row.startswith("- "):
            continue
        note = _LEARNED_NOTE.search(row)
        found.append(
            dict(
                rule=row[2 : note.start() if note else None].strip(),
                source="AGENTS.md",
                review_after=_date(note[2]) if note else None,
                tasks=note[1].split(", ") if note else [],
            )
        )
    return found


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
    """Mine demote candidates (noisy rules) and promote candidates (recurring findings), and list
    the repository's learned rules to look at again.

    A promote candidate's tasks are split by age (#375): its pattern comes from the older part
    (`mined_tasks`) only, and the newest third (`held_out_tasks`) is left for `propose` to replay
    it on. A demote candidate carries its agreement in the older and the newer half of its fires.
    """
    _ensure(store)
    rejected = _rejected_ids(store)
    outcomes = classify_outcomes(store, repo)
    stores = _collect_stores(store, cross_repo)

    # 1. Aggregate per-rule signal agreement across selected stores
    rule_stats = defaultdict(lambda: {"fires": 0, "judged": [], "repos": set()})
    here = defaultdict(list)  # this store's judged votes per rule, for its learned rules
    # 2. Aggregate reviewer findings across selected stores
    clusters = defaultdict(
        lambda: {
            "tasks": set(),
            "repos": set(),
            "examples": [],
            "tokens": defaultdict(set),  # per task, the code its findings name
            "kind": "requirement",
        }
    )
    created = {}  # when each task was recorded

    for repo_key, st in stores:
        _ensure(st)
        with st._db() as db:
            created.update(db.execute("select id, created from tasks").fetchall())
            for rule, agreed, judged, task, at in db.execute(
                "select rule, agreed, agreement_rule = ?, task, created from evolve_signals",
                (AGREEMENT_RULE,),
            ).fetchall():
                rule_stats[rule]["fires"] += 1
                if judged:  # agreement judged under an earlier rule is not comparable
                    rule_stats[rule]["judged"].append((at, task, int(agreed or 0)))
                    if st is store:
                        here[rule].append(int(agreed or 0))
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
                c["tokens"][tid].update(_extract_code_tokens(text))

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
                    c["tokens"][tid].update(_extract_code_tokens(text))

    demote = []
    for rule, st_data in sorted(rule_stats.items()):
        # Oldest first; alarms of one round share a time and keep the order they were recorded in.
        fired = sorted(st_data["judged"], key=lambda fire: fire[0])
        votes = [vote for _at, _task, vote in fired]
        judged, agreed = len(votes), sum(votes)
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
                older=_agreement(votes[: judged // 2]),
                newer=_agreement(votes[judged // 2 :]),
                tasks=list(dict.fromkeys(task for _at, task, _vote in fired)),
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
        tasks = sorted(c["tasks"], key=lambda task: (created.get(task, 0.0), task))
        mined = tasks[: task_count - task_count // HELD_OUT_PARTS]
        named = Counter(tok for task in mined for tok in c["tokens"].get(task, ()))
        top_tok, tok_count = min(
            named.items(), key=lambda item: (-item[1], item[0]), default=(None, 0)
        )
        has_pattern = bool(top_tok and tok_count >= max(2, int(len(mined) * 0.6)))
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
                tasks=tasks,
                mined_tasks=mined,
                held_out_tasks=tasks[len(mined) :],
                task_count=task_count,
                repos=len(c["repos"]),
                examples=c["examples"],
                target=target,
            )
        )
    promote.sort(key=lambda p: (-p["task_count"], p["signature"]))

    learned = _learned_rules(repo)
    today = _day(time.time()).isoformat()
    low_agreement = []
    for rule in learned:
        votes = here.get(rule["rule"]) or []
        if len(votes) >= min_demote and sum(votes) / len(votes) < max_agreement:
            low_agreement.append(
                dict(rule=rule["rule"], source=rule["source"], **_agreement(votes))
            )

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
        review_due=[r for r in learned if not r["review_after"] or r["review_after"] < today],
        low_agreement=low_agreement,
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
def replay_rule(stores, pattern, mined=(), held_out=(), paths=None):
    """Replay a candidate regex rule across the captured task diffs of `stores`, pairs of a
    repository and its store (0 model tokens): its hits on the tasks it was `mined` from, on the
    tasks `held_out` of mining, and on every other approved task (false alarms). A total counts
    the tasks whose diff could be read."""
    try:
        regex = re.compile(pattern)
    except re.error as exc:
        return dict(error=f"invalid regex: {exc}", false_alarm_rate=1.0)
    groups = {task: "mined" for task in mined} | {task: "held_out" for task in held_out}
    counts = Counter()
    rows = []
    for repo, store in stores:
        with store._db() as db:
            rows += [
                (repo, *row)
                for row in db.execute(
                    "select id, status, result from tasks where result is not null"
                )
            ]

    for repo, tid, status, raw in rows:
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
        group = groups.get(tid) or ("clean" if status == "approved" else None)
        if group:
            counts[f"{group}_total"] += 1
            counts[f"{group}_hits"] += matched

    clean = counts["clean_total"]
    return dict(
        mined_tasks=list(mined),
        held_out_tasks=list(held_out),
        mined_hits=counts["mined_hits"],
        mined_total=counts["mined_total"],
        held_out_hits=counts["held_out_hits"],
        held_out_total=counts["held_out_total"],
        clean_hits=counts["clean_hits"],
        clean_total=clean,
        false_alarm_rate=round(counts["clean_hits"] / clean, 3) if clean else 0.0,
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
    rules = [r for r in _rule_objects(repo) if r.get("id") != rule_obj["id"]]
    rules.append(rule_obj)
    return json.dumps({"version": 1, "rules": rules}, indent=2) + "\n"


def _updated_agents_md(repo, line, note=""):
    """AGENTS.md with `line` and its `note` at the end of the learned-rules section (started at
    the end of the file when missing); a line already there is left as it is."""
    path = Path(repo) / "AGENTS.md"
    existing = path.read_text(encoding="utf-8") if path.is_file() else "# Agent instructions\n"
    bullet = f"- {line}{note}\n"
    if f"- {line}" in existing:
        return existing
    section = _LEARNED_SECTION.search(existing)
    if not section:
        return existing.rstrip() + f"\n\n{LEARNED_HEADER}\n\n{bullet}"
    rest = existing[section.end() :]
    return existing[: section.end()].rstrip() + "\n" + bullet + (f"\n{rest}" if rest else "")


def propose(
    store,
    repo,
    report,
    *,
    create_branch=False,
    max_false_alarm=DEFAULT_MAX_FALSE_ALARM,
    limit=3,
):
    """Validate the top candidates and record those that pass as proposals for review (#375).

    A pattern rule is replayed on the tasks held out of mining it: it must hit at least half of
    them, and one, and stay under `max_false_alarm` on approved tasks. A demotion needs agreement
    under the threshold in both halves of the rule's fires. A checklist line has no pattern to
    replay and is recorded as recurrence only. A candidate without the evidence to judge is
    returned as `needs_evidence`; like a refused or rejected one it gets no record and no branch.
    Each record carries its incident and the date to look at it again."""
    _ensure(store)
    out_dir = store.root / "evolve"
    out_dir.mkdir(parents=True, exist_ok=True)
    results = []
    candidates = [*(report.get("promote") or []), *(report.get("demote") or [])][:limit]
    max_agreement = (report.get("thresholds") or {}).get("max_agreement", DEFAULT_MAX_AGREEMENT)

    for cand in candidates:
        target = cand.get("target") or ""
        if not is_editable(target):
            results.append(dict(id=cand["id"], status="refused_immutable", target=target))
            continue

        tasks = cand.get("tasks") or []
        status, replay, recurrence, missing = "proposed", None, None, None
        if cand["action"] == "demote":
            evidence = "low agreement in both halves"
            halves = [cand.get(half) or {} for half in ("older", "newer")]
            if not all(
                h.get("judged") and h["agreed"] / h["judged"] < max_agreement for h in halves
            ):
                older, newer = (f"{h.get('agreed', 0)}/{h.get('judged', 0)}" for h in halves)
                status = "needs_evidence"
                missing = (
                    f"agreement is under {max_agreement:.0%} overall but not in both halves of "
                    f"its fires (older {older}, newer {newer} agreed)"
                )
        elif cand.get("surface") == "rule" and cand.get("pattern"):
            evidence = "held-out replay"
            held_out = cand.get("held_out_tasks") or []
            recurred = f"recurred in {len(tasks)} tasks"
            if not held_out:
                status = "needs_evidence"
                missing = f"{recurred}; none after the rule could have been mined"
            else:
                # A core rule's tasks are in every repository it was mined from.
                stores = _collect_stores(
                    store, report.get("cross_repo") and cand["scope"] == "core"
                )
                replay = replay_rule(
                    stores, cand["pattern"], cand.get("mined_tasks") or [], held_out
                )
                measured = replay.get("held_out_total", 0)
                if replay.get("error"):
                    status = "rejected_replay"
                elif not measured:
                    status = "needs_evidence"
                    missing = f"{recurred}; no held-out task has a captured diff to replay"
                elif (
                    replay["held_out_hits"] < max(1, MIN_HELD_OUT_HITS * measured)
                    or replay["false_alarm_rate"] > max_false_alarm
                ):
                    status = "rejected_replay"
        else:
            evidence = "recurrence only"
            recurrence = dict(
                tasks=len(tasks),
                first_task=tasks[0] if tasks else None,
                last_task=tasks[-1] if tasks else None,
            )
        if status != "proposed":
            result = dict(id=cand["id"], status=status, target=target)
            if missing:
                result["missing"] = missing
            if replay:
                result["replay"] = replay
            results.append(result)
            continue

        branch = None
        made = time.time()
        review_after = (_day(made) + timedelta(days=REVIEW_DAYS)).isoformat()
        examples = [_one_line(text) for text in (cand.get("examples") or [])[:3]]
        slug = _slug(cand.get("rule") or cand.get("signature") or cand["id"])
        branch_name = f"evolve/{slug}-{cand['id'][-6:]}"
        kind = cand.get("kind", "finding")
        example = (cand.get("examples") or [cand.get("signature", "")])[0]
        summary_line = " ".join(f"Check recurring {kind} pattern: {example}".split())

        if create_branch and cand["scope"] == "repo":
            if cand["action"] == "promote" and cand.get("surface") == "rule":
                rule_obj = dict(
                    id=f"repo.{slug.replace('-', '_')}",
                    kind="risk",
                    pattern=cand["pattern"],
                    question=summary_line[:LINE_CHARS],
                    enabled=True,
                    incident=dict(
                        tasks=tasks,
                        reason=_one_line(f"{kind} finding in {len(tasks)} tasks: {example}"),
                    ),
                    review_after=review_after,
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
                note = f" (from tasks {', '.join(tasks)}; review after {review_after})"
                content = _updated_agents_md(repo, summary_line, note)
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
            evidence=evidence,
            replay=replay,
            incident=dict(tasks=tasks, examples=examples),
            review_after=review_after,
            candidate=cand,
            created=made,
        )
        if recurrence:
            record["recurrence"] = recurrence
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
                f"  - {p['id']} [{p['scope']}/{p['surface']}] ({p['task_count']} tasks: "
                f"{len(p['mined_tasks'])} mined, {len(p['held_out_tasks'])} held out) "
                f"{p['signature']}{pat} → {p['target']}"
            )
    else:
        out.append("promote candidates: none")
    if report["demote"]:
        out.append("demote candidates:")
        for d in report["demote"]:
            pct = int(round(d["agreement_rate"] * 100))
            older, newer = (f"{h['agreed']}/{h['judged']}" for h in (d["older"], d["newer"]))
            out.append(
                f"  - {d['id']} [{d['scope']}] {d['rule']} "
                f"({d['agreed']}/{d['judged']} agreed, {pct}%; older {older}, newer {newer}) "
                f"→ {d['target']}"
            )
    else:
        out.append("demote candidates: none")
    if report["review_due"]:
        out.append("learned rules to review:")
        for r in report["review_due"]:
            when = f"review after {r['review_after']}" if r["review_after"] else "undated"
            out.append(f"  - {r['rule']} [{r['source']}] {when}")
    else:
        out.append("learned rules to review: none")
    if report["low_agreement"]:
        out.append("learned rules with low reviewer agreement:")
        for r in report["low_agreement"]:
            pct = int(round(r["agreement_rate"] * 100))
            out.append(
                f"  - {r['rule']} [{r['source']}] ({r['agreed']}/{r['judged']} agreed, {pct}%)"
            )
    else:
        out.append("learned rules with low reviewer agreement: none")
    return "\n".join(out)


def format_proposal(item):
    """One line for a `propose` result: its status, target and branch, and what it rests on."""
    line = f"proposal {item['id']}: {item['status']} → {item['target']}"
    if item.get("branch"):
        line += f" (branch {item['branch']})"
    replay, recurrence = item.get("replay") or {}, item.get("recurrence")
    if item.get("missing"):
        line += f": {item['missing']}"
    elif replay.get("error"):
        line += f": {replay['error']}"
    elif replay:
        line += (
            f": hit {replay['held_out_hits']}/{replay['held_out_total']} held-out and "
            f"{replay['mined_hits']}/{replay['mined_total']} mined tasks, "
            f"{replay['clean_hits']}/{replay['clean_total']} approved tasks (false alarms)"
        )
    elif recurrence:
        line += (
            f": recurrence only ({recurrence['tasks']} tasks, {recurrence['first_task']} to "
            f"{recurrence['last_task']})"
        )
    return line
