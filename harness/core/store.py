"""One store for a task from request to result (#312): SQLite inside the repository's Git folder.

Tasks live in `<git common dir>/myharness/state.db`, so they follow the repository, never dirty
the working tree, and are shared by every worktree of it. Each task also gets a folder for its
logs and a `result.json` written when the run ends.
"""

import hashlib
import json
import os
import re
import sqlite3
import subprocess
import time
import uuid
from contextlib import closing
from pathlib import Path

from .stops import Stop

SCHEMA = """
create table if not exists tasks (
  id text primary key, created real not null, spec text not null, status text not null,
  session text, result text);
create table if not exists events (
  task text not null, at real not null, stage text not null, data text not null);
"""


def git_dir(repo):
    try:
        out = subprocess.check_output(
            ["git", "rev-parse", "--path-format=absolute", "--git-common-dir"],
            cwd=repo,
            text=True,
            stderr=subprocess.DEVNULL,
            timeout=15,
        )
    except (subprocess.CalledProcessError, OSError):
        raise Stop("not_a_repository", str(repo)) from None
    return Path(out.strip())


def toplevel(repo):
    out = subprocess.check_output(
        ["git", "rev-parse", "--show-toplevel"],
        cwd=repo,
        text=True,
        stderr=subprocess.DEVNULL,
        timeout=15,
    )
    return Path(out.strip())


class _Connection:
    def __init__(self, path, read_only=False):
        target = path.as_uri() + "?mode=ro" if read_only else path
        self.db = sqlite3.connect(target, timeout=30, uri=read_only)

    def __enter__(self):
        return self.db

    def __exit__(self, kind, value, trace):
        with closing(self.db):
            if kind is None:
                self.db.commit()


def task_index():
    """Where each task's repository is recorded, so `harness run <task>` acts on that repository
    whatever directory it is started from."""
    base = os.environ.get("XDG_STATE_HOME") or str(Path.home() / ".local/state")
    return Path(base) / "myharness" / "tasks"


def repository_of(task):
    path = task_index() / task
    try:
        return Path(path.read_text().strip())
    except OSError:
        return None


class Store:
    def __init__(self, repo, *, read_only=False):
        self.root = git_dir(repo) / "myharness"
        self.repo = toplevel(repo)
        self.path = self.root / "state.db"
        self.read_only = read_only
        if read_only:
            # A restricted waiter must never create a database or run migrations.
            try:
                self.path.stat()
            except FileNotFoundError:
                raise Stop("unknown_task", "no tasks yet") from None
            return
        self.root.mkdir(parents=True, exist_ok=True)
        with self._db() as db:
            db.executescript(SCHEMA)
            db.execute("begin immediate")
            columns = {row[1] for row in db.execute("pragma table_info(tasks)")}
            if "repo" not in columns:  # tasks recorded before worktrees were told apart
                db.execute("alter table tasks add column repo text")

            if "revision" not in columns:
                db.execute("alter table tasks add column revision integer not null default 1")
            if "attempt" not in columns:
                db.execute("alter table tasks add column attempt text")

    def _db(self):
        """A connection used as `with`: commits on success, then closes."""
        return _Connection(self.path, self.read_only)

    def folder(self, task):
        path = self.root / "tasks" / task
        if not self.read_only:
            path.mkdir(parents=True, exist_ok=True)
        return path

    def create(self, spec, session=None):
        task = time.strftime("t%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:6]
        with self._db() as db:
            db.execute(
                "insert into tasks (id, created, spec, status, session, result, repo) "
                "values (?,?,?,?,?,null,?)",
                (task, time.time(), spec, "new", session, str(self.repo)),
            )
            # A failed record must not become the latest task on a later retry.
            (self.folder(task) / "spec.md").write_text(spec)
            index = task_index()
            index.mkdir(parents=True, exist_ok=True)
            (index / task).write_text(str(self.repo))
        return task

    def amend(self, task, text):
        """Append the developer's answers or decisions to the request the writer will get."""
        with self._db() as db:
            db.execute("begin immediate")
            row = self._row(db, task)
            spec = (
                row["spec"].rstrip() + "\n\nClarified with the developer:\n" + text.strip() + "\n"
            )
            db.execute("update tasks set spec=?,revision=revision+1 where id=?", (spec, task))
            folder = self.folder(task)
            if row["result"] and row["status"] not in ("running", "queued"):
                prior = json.loads(row["result"])
                prior.setdefault("revision", row["revision"])
                self._archive(task, prior)
                self._pending(prior, row["revision"] + 1)
                self._publish(db, task, prior, "amended")
                # The finished progress view is the notification channel for native clients.
                path = folder / "progress.view.json"
                if path.exists():
                    try:
                        view = json.loads(path.read_text())
                        view.update(head=f"{prior['status'].upper()} · {prior['pending_message']}")
                        if prior.get("receipt_unavailable"):
                            view["receipt"] = prior
                        else:
                            view.pop("receipt", None)
                        self._replace(path, view)
                        # The terminal also follows the append-only log. Keep the
                        # duration of the completed worker when announcing the edit.
                        if (folder / "progress.log").is_symlink():
                            raise OSError("invalid progress log")
                        with (folder / "progress.log").open("a") as out:
                            event = dict(kind="final", text=view["head"], t=view.get("t", 0))
                            out.write(json.dumps(event) + "\n")
                    except (OSError, ValueError, AttributeError):
                        pass
            tmp = folder / "spec.tmp"
            tmp.write_text(spec)
            tmp.replace(folder / "spec.md")
        return spec

    def _row(self, db, task):
        cursor = db.execute("select * from tasks where id=?", (task,))
        row = cursor.fetchone()
        if not row:
            raise Stop("unknown_task", task)
        # Legacy readers may encounter a database the next writer will migrate.
        return {
            "revision": 1,
            "attempt": None,
            **dict(zip((c[0] for c in cursor.description), row, strict=True)),
        }

    def get(self, task):
        with self._db() as db:
            return self._row(db, task)

    def begin(self, task):
        """Freeze the request and retire the last receipt before publishing new progress."""
        with self._db() as db:
            db.execute("begin immediate")
            row = self._row(db, task)
            row["attempt"] = uuid.uuid4().hex
            db.execute(
                "update tasks set attempt=?,status='running',result=null where id=?",
                (row["attempt"], task),
            )
            folder = self.folder(task)
            if row["result"]:
                self._archive(task, json.loads(row["result"]))
            (folder / "result.json").unlink(missing_ok=True)
            (folder / f"request-{row['revision']}.md").write_text(row["spec"])
            (folder / "attempt.md").write_text(row["spec"])
            try:
                self._replace(folder / "scope.json", self._scope(row))
                if isinstance(row["session"], str) and row["session"]:
                    # The Antigravity pane can open before the command. Follow new starts,
                    # never a later wait on an old task or the machine-wide latest note.
                    sessions = task_index().parent / "live" / "sessions"
                    sessions.mkdir(parents=True, exist_ok=True)
                    key = hashlib.sha256(row["session"].encode()).hexdigest()
                    tmp = sessions / f".{row['attempt']}"
                    tmp.write_text(
                        json.dumps(dict(task=task, view=str(folder / "progress.view.json")))
                    )
                    tmp.replace(sessions / f"{key}.json")
                    self._import_history(db, row)
            except (OSError, ValueError, RecursionError, OverflowError):
                pass  # the optional history must never prevent a run
            return row

    def _scope(self, row):
        # The common Git directory already isolates repositories. Keep the original
        # private key for hosts without a conversation ID.
        identity = (
            ["session", row["session"]] if row["session"] else [str(self.repo), "task", row["id"]]
        )
        return hashlib.sha256(json.dumps(identity).encode()).hexdigest()

    def worktree_label(self, repo):
        path = Path(repo)
        main = self.root.parent.parent
        # Worktree managers often use <branch>/<repository> for every checkout.
        if path != main and path.name == main.name:
            return f"{path.parent.name}/{path.name}"
        return path.name

    def _import_history(self, db, row):
        """Seed a conversation's first shared index from its pre-upgrade worktrees."""
        history = self.root / "history" / self._scope(row)
        index = history / "index.json"
        if (
            history.parent.is_symlink()
            or history.is_symlink()
            or index.is_symlink()
            or index.exists()
        ):
            return
        history.mkdir(parents=True, exist_ok=True)
        session = row["session"]
        tasks = dict(db.execute("select id, repo from tasks where session=?", (session,)))
        runs = []
        for repo in set(tasks.values()) - {None}:
            key = hashlib.sha256(json.dumps([repo, "session", session]).encode()).hexdigest()
            old = history.parent / key
            source = old / "index.json"
            if old.is_symlink() or source.is_symlink() or not source.is_file():
                continue
            try:
                entries = json.loads(source.read_text())
            except (OSError, ValueError):
                continue
            for entry in entries if isinstance(entries, list) else []:
                if not isinstance(entry, dict) or tasks.get(str(entry.get("task"))) != repo:
                    continue
                attempt = entry.get("attempt")
                if not isinstance(attempt, str) or not re.fullmatch("[0-9a-f]{32}", attempt):
                    continue
                saved = old / f"{attempt}.json"
                if saved.is_symlink() or not saved.is_file():
                    continue
                try:
                    snapshot = json.loads(saved.read_text())
                    if snapshot["task"] != entry["task"] or snapshot["meta"]["attempt"] != attempt:
                        continue
                    run = dict(
                        entry, worktree=self.worktree_label(repo), started=float(entry["started"])
                    )
                    self._replace(history / saved.name, snapshot)
                    runs.append(run)
                except (OSError, ValueError, KeyError, TypeError):
                    continue
        self._replace(index, sorted(runs, key=lambda run: run["started"], reverse=True))

    def _remember(self, row, result):
        """Freeze only the displayed fields. The SQLite write lock also serializes the index."""
        from . import diagram, progress

        task, attempt = row["id"], row["attempt"]
        if not attempt or not attempt.isalnum():
            return
        folder = self.folder(task)
        if (folder / progress.VIEW).is_symlink() or (folder / "attempt.md").is_symlink():
            return
        view = json.loads((folder / progress.VIEW).read_text())
        if not view.get("final") or (view.get("meta") or {}).get("attempt") != attempt:
            return
        spec = (folder / "attempt.md").read_text().strip()
        history = self.root / "history" / self._scope(row)
        if history.parent.is_symlink() or history.is_symlink():
            return
        history.mkdir(parents=True, exist_ok=True)
        index = history / "index.json"
        if index.is_symlink():
            return
        runs = json.loads(index.read_text()) if index.exists() else []
        if any(run["attempt"] == attempt for run in runs):
            return
        saved = dict(
            task=task,
            meta=view["meta"],
            started=view["started"],
            elapsed=view["t"],
            status=result["status"],
            waiting=False,
            final=True,
            head=view["head"],
            done=view["done"],
            rest=view["rest"],
            plan=view.get("plan", []),
            spec=spec if len(spec) <= 16000 else spec[:15999].rstrip() + "…",
            summary=progress.result_summary(result),
        )
        graph = diagram.read(folder)
        if graph and diagram.matches_capture(result, graph):
            saved["diagram"] = {k: v for k, v in graph.items() if k not in ("solution", "flow")}
        self._replace(history / f"{attempt}.json", saved)
        runs.insert(
            0,
            dict(
                task=task,
                attempt=attempt,
                revision=result["revision"],
                status=result["status"],
                title=spec.partition("\n")[0][:80],
                worktree=self.worktree_label(self.repo),
                elapsed=view["t"],
                started=view["started"],
            ),
        )
        self._replace(index, runs)

    def latest(self, session=None):
        """The newest task of this worktree (worktrees share one store), or of `session`."""
        with self._db() as db:
            query, params = "select id from tasks where 1", []
            if not self.read_only or any(
                r[1] == "repo" for r in db.execute("pragma table_info(tasks)")
            ):
                query += " and (repo=? or repo is null)"
                params.append(str(self.repo))
            if session:
                query += " and session=?"
                params.append(session)
            row = db.execute(query + " order by created desc limit 1", params).fetchone()
        return row[0] if row else None

    def event(self, task, stage, **data):
        with self._db() as db:
            db.execute(
                "insert into events values (?,?,?,?)", (task, time.time(), stage, json.dumps(data))
            )

    def events(self, task):
        with self._db() as db:
            rows = db.execute(
                "select at, stage, data from events where task=? order by rowid", (task,)
            ).fetchall()
        return [dict(at=a, stage=s, **json.loads(d)) for a, s, d in rows]

    @staticmethod
    def _replace(path, data):
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=2))
        tmp.replace(path)

    def _archive(self, task, result):
        if result.get("pending_revision"):
            return
        key = result.get("attempt") or "legacy"
        if not isinstance(key, str) or not key.isalnum():
            return
        path = self.folder(task) / f"receipt-{key}.json"
        if not path.exists():
            self._replace(path, result)

    def archived(self, task, attempt):
        """The receipt `_archive` kept for an earlier attempt of the task, or None."""
        if not isinstance(attempt, str) or not attempt.isalnum():
            return None
        try:
            return json.loads((self.folder(task) / f"receipt-{attempt}.json").read_text())
        except (OSError, ValueError):
            return None

    @staticmethod
    def _pending(result, revision):
        result["pending_revision"] = revision
        if result["status"] != "stopped":
            result["status"] = "needs_attention"
        result["pending_message"] = (
            f"Request revision {revision} pending. Run harness run {result['task']} again."
        )

    def _publish(self, db, task, result, status):
        from . import diagram

        data = diagram.read(self.folder(task))
        try:
            result["solution"] = diagram.solution(data, result)
        except Exception:  # noqa: BLE001 - a damaged optional view cannot invalidate a receipt
            result["solution"] = None
        result.pop("receipt_unavailable", None)
        try:
            self._replace(self.folder(task) / "result.json", result)
        except OSError:
            # Keep the authoritative receipt in SQLite. Notify file readers
            # explicitly so they never wait indefinitely or show an old result.
            result["receipt_unavailable"] = True
        db.execute(
            "update tasks set status=?, result=? where id=?", (status, json.dumps(result), task)
        )

    def finish(self, task, result, notify=None):
        with self._db() as db:
            db.execute("begin immediate")
            row = self._row(db, task)
            if result.get("attempt") != row["attempt"]:
                raise Stop("internal_error", "Superseded attempt cannot publish a receipt")
            result.setdefault("revision", row["revision"])
            if row["revision"] != result["revision"]:
                self._archive(task, result)
                self._pending(result, row["revision"])
            self._publish(db, task, result, result["status"])
            if notify:
                notify(result)
            try:
                self._remember(row, result)
            except (OSError, ValueError, TypeError, KeyError, AttributeError):
                pass  # an unavailable progress view never invalidates the receipt

    def set_status(self, task, status):
        with self._db() as db:
            db.execute("update tasks set status=? where id=?", (status, task))
