"""One store for a task from request to result (#312): SQLite inside the repository's Git folder.

Tasks live in `<git common dir>/myharness/state.db`, so they follow the repository, never dirty
the working tree, and are shared by every worktree of it. Each task also gets a folder for its
logs and a `result.json` written when the run ends.
"""

import json
import os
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
    def __init__(self, path):
        self.db = sqlite3.connect(path, timeout=30)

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
    def __init__(self, repo):
        self.root = git_dir(repo) / "myharness"
        self.repo = toplevel(repo)
        self.root.mkdir(parents=True, exist_ok=True)
        self.path = self.root / "state.db"
        with self._db() as db:
            db.executescript(SCHEMA)
            columns = {row[1] for row in db.execute("pragma table_info(tasks)")}
            if "repo" not in columns:  # tasks recorded before worktrees were told apart
                db.execute("alter table tasks add column repo text")

    def _db(self):
        """A connection used as `with`: commits on success, then closes."""
        return _Connection(self.path)

    def folder(self, task):
        path = self.root / "tasks" / task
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
        (self.folder(task) / "spec.md").write_text(spec)
        index = task_index()
        index.mkdir(parents=True, exist_ok=True)
        (index / task).write_text(str(self.repo))
        return task

    def amend(self, task, text):
        """Append the developer's answers or decisions to the request the writer will get."""
        spec = (
            self.get(task)["spec"].rstrip()
            + "\n\nClarified with the developer:\n"
            + text.strip()
            + "\n"
        )
        with self._db() as db:
            db.execute("update tasks set spec=? where id=?", (spec, task))
            # A finished task runs again with the answers; a running one keeps its status.
            db.execute(
                "update tasks set status='amended' where id=? and status in "
                "('approved', 'needs_attention', 'stopped')",
                (task,),
            )
        (self.folder(task) / "spec.md").write_text(spec)
        return spec

    def get(self, task):
        with self._db() as db:
            row = db.execute(
                "select id, created, spec, status, session, result from tasks where id=?", (task,)
            ).fetchone()
        if not row:
            raise Stop("unknown_task", task)
        return dict(zip(("id", "created", "spec", "status", "session", "result"), row, strict=True))

    def latest(self, session=None):
        """The newest task of this worktree (worktrees share one store), or of `session`."""
        query, params = "select id from tasks where (repo=? or repo is null)", [str(self.repo)]
        if session:
            query, params = query + " and session=?", [*params, session]
        with self._db() as db:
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

    def finish(self, task, result):
        with self._db() as db:
            db.execute(
                "update tasks set status=?, result=? where id=?",
                (result["status"], json.dumps(result), task),
            )
        path = self.folder(task) / "result.json"
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(result, indent=2))
        tmp.replace(path)

    def set_status(self, task, status):
        with self._db() as db:
            db.execute("update tasks set status=? where id=?", (status, task))
