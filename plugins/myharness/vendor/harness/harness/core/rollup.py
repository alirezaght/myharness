"""`harness stats` (#372): codes, counts and rates over the finished runs a store recorded, and
the memory rows it holds by kind (#375).

Stores are opened read-only and nothing is written. No request text, finding text, file path or
diff leaves this module; it makes no model or network call.
"""

import json
import math
import re
import statistics
import time
from collections import Counter, defaultdict

from .evolve import AGREEMENT_RULE
from .stops import Stop
from .store import Store, task_index

FINISHED = ("approved", "needs_attention", "stopped")
REVIEW_NOTES = ("review_partial", "reviewer_fallback", "review_unverified")
PARTS = ("input", "cache_write", "cache_read", "output")


def stores(where, everywhere=False):
    """The store of `where`, or with `everywhere` every indexed repository's store, each once."""
    if not everywhere:
        return [Store(where, read_only=True)]
    index = task_index()
    repositories = set()
    for entry in index.iterdir() if index.is_dir() else ():
        try:
            repositories.add(entry.read_text().strip())
        except OSError:
            continue
    found = {}
    for repository in sorted(repositories):
        try:
            store = Store(repository, read_only=True)
        except (Stop, OSError):
            continue  # the repository or its store no longer exists
        found.setdefault(store.path, store)
    return list(found.values())


def _rows(store, since):
    query = "select id, status, result from tasks where status in (?,?,?) and result is not null"
    params = list(FINISHED)
    after = 0 if since is None else time.time() - since * 86400
    if since is not None:
        query += " and created >= ?"
        params.append(after)
    with store._db() as db:
        rows = db.execute(query, params).fetchall()
        tables = {name for (name,) in db.execute("select name from sqlite_master")}

        def column(table, name, default):  # stores read-only may predate the column (#375)
            return (
                name
                if any(r[1] == name for r in db.execute(f"pragma table_info({table})"))
                else default
            )

        signals = (
            db.execute(
                f"select task, rule, agreed, {column('evolve_signals', 'agreement_rule', 1)} = ? "
                "from evolve_signals",
                (AGREEMENT_RULE,),
            ).fetchall()
            if "evolve_signals" in tables
            else []
        )
        outcomes = (
            db.execute(
                f"select task, outcome, {column('evolve_outcomes', 'final', 0)} "
                "from evolve_outcomes"
            ).fetchall()
            if "evolve_outcomes" in tables
            else []
        )
        memory = (  # the rows held now (#375); with `since`, those written in that time
            db.execute(
                "select kind, count(*) from context_memory where created >= ? group by kind",
                (after,),
            ).fetchall()
            if "context_memory" in tables
            else []
        )
    return rows, signals, outcomes, memory


_VERSION = re.compile(r"\s*[vV]?(\d+(?:\.\d+)*)", re.ASCII)


def version_key(version):
    """A version as numbers, for ordering: its leading dotted numbers, so `0.6.0rc1` sorts with
    `0.6.0`, and `0.5` with `0.5.0`. A run that names no version, or one without leading numbers,
    was recorded before the receipt named it and sorts before every version."""
    found = _VERSION.match(version) if isinstance(version, str) else None
    if not found:
        return ()
    try:
        parts = [int(part) for part in found.group(1).split(".")]
    except ValueError:  # more digits than an int reads
        return ()
    while len(parts) > 1 and parts[-1] == 0:
        parts.pop()
    return tuple(parts)


def _spread(values):
    if not values:
        return dict(median=None, p90=None)
    ordered = sorted(values)
    return dict(median=statistics.median(ordered), p90=ordered[math.ceil(0.9 * len(ordered)) - 1])


def _shares(counts):
    total = sum(counts.values())
    return {key: round(n / total, 3) if total else None for key, n in counts.items()}


def collect(where, everywhere=False, since=None, from_version=None, before_version=None):
    """`from_version` keeps the runs of that harness version and newer, `before_version` those
    older than it, so what a release changed can be read on each side of it."""
    floor = version_key(from_version) if from_version is not None else None
    ceiling = version_key(before_version) if before_version is not None else None
    if floor == () or ceiling == ():
        raise ValueError("a version bound must be a version such as 0.5.44")
    statuses = Counter()
    notes = defaultdict(Counter)
    review = Counter(with_verdict=0, without_verdict=0, **dict.fromkeys(REVIEW_NOTES, 0))
    rounds, multi = Counter(), Counter(runs=0, approved=0)
    tokens, seconds = [], []
    roles, parts = Counter(writer=0, reviewer=0), Counter(dict.fromkeys(PARTS, 0))
    signals = defaultdict(lambda: Counter(fires=0, judged=0, agreed=0))
    outcomes = Counter(kept=0, edited=0, reverted=0, uncommitted=0, final=0)
    by_version, by_host = defaultdict(Counter), defaultdict(Counter)
    memory = Counter()
    for store in stores(where, everywhere):
        rows, fired, classified, remembered = _rows(store, since)
        memory.update(dict(remembered))
        counted = set()
        for task, status, raw in rows:
            try:
                res = json.loads(raw)
            except ValueError:
                continue
            version = version_key(res.get("harness_version"))
            if (floor is not None and version < floor) or (
                ceiling is not None and version >= ceiling
            ):
                continue
            counted.add(task)
            statuses[status] += 1
            codes = {n.get("code") for n in res.get("notes") or [] if isinstance(n, dict)}
            for code in codes - {None}:
                notes[code][status] += 1
            review["with_verdict" if res.get("review") else "without_verdict"] += 1
            for code in REVIEW_NOTES:
                review[code] += code in codes
            n = res.get("rounds", res.get("round"))
            rounds[str(n) if n is not None else "unknown"] += 1
            if isinstance(n, int) and n >= 2:
                multi["runs"] += 1
                multi["approved"] += status == "approved"
            usage = res.get("usage")
            if usage:
                tokens.append(usage.get("tokens", 0))
                for role, session in (usage.get("sessions") or {}).items():
                    roles["writer" if role == "writer" else "reviewer"] += session.get("tokens", 0)
                for part in PARTS:
                    parts[part] += (usage.get("breakdown") or {}).get(part, 0)
            if res.get("seconds") is not None:
                seconds.append(res["seconds"])
            by_version[str(res.get("harness_version") or "unknown")][status] += 1
            by_host[str(res.get("host") or "unknown")][status] += 1
        for task, rule, agreed, judged in fired:
            if task in counted:
                signals[rule]["fires"] += 1
                if judged:  # agreement judged under an earlier rule is not comparable
                    signals[rule]["judged"] += 1
                    signals[rule]["agreed"] += int(bool(agreed))
        for task, outcome, final in classified:
            if task in counted and outcome in outcomes:
                outcomes[outcome] += 1
                outcomes["final"] += int(bool(final))
    approved = statuses["approved"]
    return dict(
        runs=dict(total=sum(statuses.values()), **{s: statuses[s] for s in FINISHED}),
        notes={code: {s: c[s] for s in FINISHED} for code, c in sorted(notes.items())},
        review=dict(review),
        rounds=dict(
            by_rounds=dict(sorted(rounds.items())),
            two_or_more=multi["runs"],
            two_or_more_approved=multi["approved"],
        ),
        usage=dict(
            tokens_per_run=_spread(tokens),
            seconds_per_run=_spread(seconds),
            tokens_by_role=_shares(roles),
            tokens_by_part=_shares(parts),
            tokens_per_approved_run=round(sum(tokens) / approved) if approved else None,
        ),
        signals={rule: dict(c) for rule, c in sorted(signals.items())},
        outcomes=dict(outcomes),
        memory=dict(total=sum(memory.values()), by_kind=dict(sorted(memory.items()))),
        by_version={
            v: {s: c[s] for s in FINISHED}
            for v, c in sorted(by_version.items(), key=lambda item: (version_key(item[0]), item[0]))
        },
        by_host={h: {s: c[s] for s in FINISHED} for h, c in sorted(by_host.items())},
        filter=dict(since=since, from_version=from_version, before_version=before_version),
    )


def text(report):
    """The same numbers as short aligned lines."""
    lines = []

    def row(label, *cells):
        lines.append(f"  {label:<28}" + "".join(f"{cell!s:>18}" for cell in cells))

    def by_status(title, groups):
        lines.append(title)
        row("", *FINISHED)
        for key, counts in groups.items():
            row(key, *(counts[s] for s in FINISHED))

    applied = {k: v for k, v in (report.get("filter") or {}).items() if v is not None}
    if applied:
        lines.append("filter")
        for key, value in applied.items():
            row(key, value)
    lines.append("runs")
    for key, n in report["runs"].items():
        row(key, n)
    by_status("notes (runs carrying each code)", report["notes"])
    lines.append("review")
    for key, n in report["review"].items():
        row(key, n)
    lines.append("rounds")
    for key, n in report["rounds"]["by_rounds"].items():
        row(f"{key} round(s)", n)
    rounds = report["rounds"]
    row("two or more, approved", f"{rounds['two_or_more_approved']}/{rounds['two_or_more']}")
    usage = report["usage"]
    lines.append("usage")
    row("", "median", "p90")
    for key in ("tokens_per_run", "seconds_per_run"):
        row(key, usage[key]["median"], usage[key]["p90"])
    for key in ("tokens_by_role", "tokens_by_part"):
        row(key, *(f"{k} {v}" for k, v in usage[key].items()))
    row("tokens_per_approved_run", usage["tokens_per_approved_run"])
    lines.append("signals")
    row("", "fires", "judged", "agreed")
    for rule, c in report["signals"].items():
        row(rule, c["fires"], c["judged"], c["agreed"])
    lines.append("outcomes")
    for key, n in report["outcomes"].items():
        row(key, n)
    versioned = any(k in applied for k in ("from_version", "before_version"))
    lines.append("memory (rows by kind" + (", of every version)" if versioned else ")"))
    row("total", report["memory"]["total"])
    for kind, n in report["memory"]["by_kind"].items():
        row(kind, n)
    by_status("by_version", report["by_version"])
    by_status("by_host", report["by_host"])
    return "\n".join(lines)
