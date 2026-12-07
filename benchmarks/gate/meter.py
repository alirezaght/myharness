"""Count every token a benchmark arm made the model process, from the host's own transcripts.

An arm owns every session whose working directory lies under the arm's folder: the main session,
its subagents, and any CLI child Harness starts (writer, reviewer). Tokens are input + cache writes
+ cache reads + output. Each Claude API response is counted once (streamed transcript lines repeat
the message id). Codex sessions report cumulative totals; the last one counts.
"""

import json
import os
import re
from collections import defaultdict
from pathlib import Path

CLAUDE_PARTS = (
    "input_tokens",
    "cache_creation_input_tokens",
    "cache_read_input_tokens",
    "output_tokens",
)


def _under(path, root):
    try:
        return Path(path).resolve().is_relative_to(root)
    except (OSError, ValueError, TypeError):
        return False


def _lines(path):
    try:
        text = path.read_text(errors="replace")
    except OSError:
        return
    for line in text.splitlines():
        try:
            entry = json.loads(line)
        except ValueError:
            continue  # the host may be mid-write on the last line
        if isinstance(entry, dict):
            yield entry


def claude_files(projects, root, since, quick=False):
    """Transcripts (main and subagent) written since `since` by sessions working under `root`.

    quick=True only looks in the project folders Claude names after `root` and its subfolders (cheap
    enough to poll); the full scan also finds a session started from any other folder whose
    recorded working directory is under `root`.
    """
    root = Path(root).resolve()
    if quick:
        prefix = re.sub(r"[^A-Za-z0-9]", "-", os.path.realpath(root))
        folders = [d for d in Path(projects).glob(prefix + "*") if d.is_dir()]
        candidates = [f for d in folders for f in d.rglob("*.jsonl")]
    else:
        candidates = Path(projects).rglob("*.jsonl")
    owned = set()
    for path in candidates:
        if path.parent.name == "subagents":
            continue  # a subagent belongs to its parent session, whatever folder it worked in
        cwd = _first(path, lambda e: e.get("cwd"))
        if cwd and _under(cwd, root):
            owned.add(path)
    for path in list(owned):
        owned.update((path.parent / path.stem / "subagents").glob("*.jsonl"))
    return sorted(p for p in owned if _mtime(p) >= since)


def _first(path, pick, limit=262144):
    """The first non-empty `pick(entry)` among the opening lines of a transcript."""
    try:
        with path.open("rb") as stream:
            head = stream.read(limit).decode(errors="replace")
    except OSError:
        return None
    for line in head.splitlines():
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        value = pick(entry) if isinstance(entry, dict) else None
        if value:
            return value
    return None


def _mtime(path):
    try:
        return path.stat().st_mtime
    except OSError:
        return 0


def claude_usage(files):
    seen = {}
    for path in files:
        session = (
            path.stem
            if path.parent.name != "subagents"
            else path.parent.parent.name + "/" + path.stem
        )
        for entry in _lines(path):
            message = entry.get("message")
            if not isinstance(message, dict) or message.get("role") != "assistant":
                continue
            usage, mid = message.get("usage"), message.get("id")
            if not isinstance(usage, dict) or not mid:
                continue
            parts = {k: int(usage.get(k) or 0) for k in CLAUDE_PARTS}
            seen[mid] = dict(
                session=session,
                model=message.get("model"),
                cwd=entry.get("cwd"),
                at=entry.get("timestamp"),
                **parts,
            )
    return list(seen.values())


def codex_files(sessions, root, since):
    root = Path(root).resolve()
    found = []
    for path in Path(sessions).rglob("rollout-*.jsonl"):
        try:
            if path.stat().st_mtime < since:
                continue
        except OSError:
            continue
        cwd = _first(
            path, lambda e: e.get("type") == "session_meta" and (e.get("payload") or {}).get("cwd")
        )
        if cwd and _under(cwd, root):
            found.append(path)
    return sorted(found)


def codex_usage(files):
    rows = []
    for path in files:
        last = None
        for entry in _lines(path):
            payload = entry.get("payload") or {}
            info = payload.get("info") if isinstance(payload, dict) else None
            if payload.get("type") == "token_count" and isinstance(info, dict):
                last = info.get("total_token_usage") or last
        if last:
            cached = int(last.get("cached_input_tokens") or 0)
            fresh = int(last.get("input_tokens") or 0) - cached
            rows.append(
                dict(
                    session=path.stem,
                    model="codex",
                    input_tokens=max(fresh, 0),
                    cache_creation_input_tokens=0,
                    cache_read_input_tokens=cached,
                    output_tokens=int(last.get("output_tokens") or 0),
                )
            )
    return rows


def total(rows):
    return sum(sum(r[k] for k in CLAUDE_PARTS) for r in rows)


def summary(rows):
    by_session = defaultdict(int)
    by_model = defaultdict(int)
    calls = defaultdict(int)
    for r in rows:
        t = sum(r[k] for k in CLAUDE_PARTS)
        by_session[r["session"]] += t
        by_model[r["model"]] += t
        calls[r["session"]] += 1
    parts = {k: sum(r[k] for r in rows) for k in CLAUDE_PARTS}
    return dict(
        tokens=total(rows),
        parts=parts,
        responses=len(rows),
        by_session=dict(by_session),
        calls=dict(calls),
        by_model=dict(by_model),
    )


def measure(root, since, host="claude", home=None, quick=False):
    home = Path(home or Path.home())
    if host == "codex":
        return summary(codex_usage(codex_files(home / ".codex/sessions", root, since)))
    return summary(claude_usage(claude_files(home / ".claude/projects", root, since, quick)))
