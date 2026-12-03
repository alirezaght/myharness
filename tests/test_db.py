import json
import os
import shutil
import sqlite3
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from harness.controller import HarnessController
from harness.db import MIGRATIONS_DIR, connect, default_db_path

REPO_ROOT = Path(__file__).resolve().parent.parent
posix_only = pytest.mark.skipif(os.name != "posix", reason="POSIX permissions")

WRITER = """
import sys
from harness.controller import HarnessController
from harness.db import connect
conn = connect(sys.argv[1])
c = HarnessController(conn)
task = c.create_task("Add CSV export")
ws = c.workspace(task.id)
q = ws.ask("scope", "Which formats?")
ws.answer(q.id, "CSV only")
ws.ask("storage", "Where?")
p = ws.propose("Disk", "Use local files", "Simplest", question_id=q.id)
ws.resolve(p.id, "modified", "use a temp dir")
ws.record_event("note", {"k": [1, 2]})
c.advance(task.id)
ws.checkpoint("interview started", {"open": 1})
conn.close()
print(task.id)
"""

READER = """
import json, sys
from dataclasses import asdict
from harness.controller import HarnessController
from harness.db import connect
c = HarnessController(connect(sys.argv[1]))
[task] = c.list_tasks()
ws = c.workspace(task.id)
print(json.dumps({
    "task": asdict(task),
    "history": [asdict(h) for h in c.history(task.id)],
    "questions": [asdict(q) for q in ws.questions()],
    "open": [q.id for q in ws.open_questions()],
    "proposals": [asdict(p) for p in ws.proposals()],
    "events": [[e.kind, e.payload] for e in ws.events()],
    "latest": asdict(ws.latest_checkpoint()),
}))
"""


def _run(script, *args):
    result = subprocess.run(
        [sys.executable, "-c", script, *args],
        capture_output=True,
        text=True,
        check=True,
        cwd=REPO_ROOT,
    )
    return result.stdout.strip()


def test_state_survives_process_restart(tmp_path):
    db = tmp_path / "state" / "state.db"
    task_id = _run(WRITER, str(db))
    state = json.loads(_run(READER, str(db)))
    assert state["task"]["id"] == task_id and state["task"]["phase"] == "interview"
    assert [h["to_phase"] for h in state["history"]] == ["investigation", "interview"]
    [answered, open_q] = state["questions"]
    assert (answered["status"], answered["answer"]) == ("answered", "CSV only")
    assert state["open"] == [open_q["id"]]
    [proposal] = state["proposals"]
    assert (proposal["status"], proposal["response"], proposal["question_id"]) == (
        "modified",
        "use a temp dir",
        answered["id"],
    )
    assert [kind for kind, _ in state["events"]] == [
        "task.created",
        "note",
        "phase.changed",
    ]
    assert state["events"][1] == ["note", {"k": [1, 2]}]
    assert (state["latest"]["phase"], state["latest"]["payload"]) == ("interview", {"open": 1})


def test_existing_0001_database_upgrades_keeping_rows(tmp_path, expected_migration_names):
    db = tmp_path / "old.db"
    raw = sqlite3.connect(db, autocommit=True)
    raw.executescript((MIGRATIONS_DIR / "0001_tasks.sql").read_text(encoding="utf-8"))
    raw.executescript(
        "CREATE TABLE schema_migrations "
        "(version INTEGER PRIMARY KEY, name TEXT NOT NULL, applied_at TEXT NOT NULL);"
        "INSERT INTO schema_migrations VALUES (1, '0001_tasks.sql', 'then');"
        "INSERT INTO tasks VALUES ('t-old00001', 'Old task', 'simple', 'proposed',"
        " 'design', 'then', 'then');"
    )
    raw.close()

    conn = connect(db)
    try:
        names = [r[0] for r in conn.execute("SELECT name FROM schema_migrations ORDER BY version")]
        assert names == expected_migration_names
        controller = HarnessController(conn)
        assert controller.get_task("t-old00001").request == "Old task"
        cp = controller.workspace("t-old00001").checkpoint("after upgrade")
        assert cp.phase == "design"
    finally:
        conn.close()


def test_upgrade_applies_only_the_new_migration(tmp_path, monkeypatch, expected_migration_names):
    from harness import db as db_module

    db = tmp_path / "old.db"
    only_first = [m for m in db_module._migrations() if m[0] == 1]
    monkeypatch.setattr(db_module, "_migrations", lambda: only_first)
    connect(db).close()
    monkeypatch.undo()
    raw = sqlite3.connect(db, autocommit=True)
    try:
        assert db_module.apply_migrations(raw) == expected_migration_names[1:]
    finally:
        raw.close()


@posix_only
def test_new_database_is_private_to_the_owner(tmp_path):
    db = tmp_path / "fresh" / "state.db"
    connect(db).close()
    assert stat.S_IMODE(db.parent.stat().st_mode) == 0o700
    assert stat.S_IMODE(db.stat().st_mode) == 0o600


@posix_only
def test_default_location_directory_is_tightened(isolated_home, tmp_path):
    db = default_db_path(tmp_path / "repo")
    db.parent.mkdir(parents=True, mode=0o755)
    os.chmod(db.parent, 0o755)
    connect(db).close()
    assert stat.S_IMODE(db.parent.stat().st_mode) == 0o700


@posix_only
def test_foreign_existing_directory_is_left_alone(tmp_path):
    shared = tmp_path / "shared"
    shared.mkdir()
    os.chmod(shared, 0o755)
    connect(shared / "state.db").close()
    assert stat.S_IMODE(shared.stat().st_mode) == 0o755
    assert stat.S_IMODE((shared / "state.db").stat().st_mode) == 0o600


def test_default_db_path_is_outside_the_repository(isolated_home):
    path = default_db_path(REPO_ROOT)
    assert not path.resolve().is_relative_to(REPO_ROOT)
    assert path.is_relative_to(isolated_home)


@pytest.mark.skipif(shutil.which("git") is None, reason="git not installed")
@pytest.mark.parametrize("name", ["state.db", "state.db-wal", "state.db-shm"])
def test_state_files_are_git_ignored(name):
    result = subprocess.run(
        ["git", "check-ignore", "-q", name], cwd=REPO_ROOT, capture_output=True, check=False
    )
    assert result.returncode == 0


def test_0002_database_upgrades_questions_with_interview_columns(
    tmp_path, monkeypatch, expected_migration_names
):
    from harness import db as db_module

    db = tmp_path / "old.db"
    first_two = [m for m in db_module._migrations() if m[0] <= 2]
    monkeypatch.setattr(db_module, "_migrations", lambda: first_two)
    old = connect(db)
    task = HarnessController(old).create_task("Old task")
    question_id = old.execute(
        "INSERT INTO questions (task_id, topic, text, source, status, created_at, updated_at)"
        " VALUES (?, 'scope', 'Which formats?', 'interview', 'open', 'then', 'then')",
        (task.id,),
    ).lastrowid
    old.close()
    monkeypatch.undo()

    conn = connect(db)
    try:
        names = [r[0] for r in conn.execute("SELECT name FROM schema_migrations ORDER BY version")]
        assert names == expected_migration_names
        upgraded = HarnessController(conn).workspace(task.id).question(question_id)
        assert (upgraded.kind, upgraded.asked_at, upgraded.skip_source) == ("question", None, None)
        assert upgraded.catalogue_key is None and upgraded.text == "Which formats?"
    finally:
        conn.close()


def test_0003_database_upgrades_with_design_entries(
    tmp_path, monkeypatch, expected_migration_names
):
    from harness import db as db_module

    db = tmp_path / "old.db"
    first_three = [m for m in db_module._migrations() if m[0] <= 3]
    monkeypatch.setattr(db_module, "_migrations", lambda: first_three)
    old = connect(db)
    task = HarnessController(old).create_task("Old task")
    question = HarnessController(old).workspace(task.id).ask("scope", "Which formats?")
    assert (
        old.execute("SELECT name FROM sqlite_master WHERE name = 'design_entries'").fetchone()
        is None
    )
    old.close()
    monkeypatch.undo()

    conn = connect(db)
    try:
        assert db_module.apply_migrations(conn) == []
        names = [r[0] for r in conn.execute("SELECT name FROM schema_migrations ORDER BY version")]
        assert names == expected_migration_names
        ws = HarnessController(conn).workspace(task.id)
        assert ws.question(question.id).text == "Which formats?"
        assert ws.design_entries() == []
        entry = ws.state_design("components", "an Exporter")
        assert ws.design_entries() == [entry]
    finally:
        conn.close()


def test_0004_database_upgrades_with_decision_changes(tmp_path, monkeypatch):
    from harness import db as db_module

    db = tmp_path / "old.db"
    first_four = [m for m in db_module._migrations() if m[0] <= 4]
    monkeypatch.setattr(db_module, "_migrations", lambda: first_four)
    old = connect(db)
    task = HarnessController(old).create_task("Old task")
    proposal = (
        HarnessController(old)
        .workspace(task.id)
        .conn.execute(
            "INSERT INTO proposals (task_id, title, recommendation, rationale, status, created_at)"
            " VALUES (?, 'T', 'R', 'W', 'pending', 'then')",
            (task.id,),
        )
        .lastrowid
    )
    old.close()
    monkeypatch.undo()

    conn = connect(db)
    try:
        ws = HarnessController(conn).workspace(task.id)
        assert ws.proposal(proposal).impact is None
        assert ws.decision_changes() == []
        change = ws.propose_change("DEC-0001", 1, "T", "D", "R", "", "")
        assert (change.ref, change.status, change.scope, change.impact) == (
            "C1",
            "pending",
            "not stated",
            "not stated",
        )
        assert ws.decision_changes("pending") == [change]
    finally:
        conn.close()


def test_0005_database_upgrades_with_spec_versions(tmp_path, monkeypatch, expected_migration_names):
    from harness import db as db_module

    db = tmp_path / "old.db"
    first_five = [m for m in db_module._migrations() if m[0] <= 5]
    monkeypatch.setattr(db_module, "_migrations", lambda: first_five)
    old = connect(db)
    task = HarnessController(old).create_task("Old task")
    change = HarnessController(old).workspace(task.id).propose_change("DEC-1", 1, "T", "D", "R")
    assert (
        old.execute("SELECT name FROM sqlite_master WHERE name = 'spec_versions'").fetchone()
        is None
    )
    old.close()
    monkeypatch.undo()

    conn = connect(db)
    try:
        names = [r[0] for r in conn.execute("SELECT name FROM schema_migrations ORDER BY version")]
        assert names == expected_migration_names
        ws = HarnessController(conn).workspace(task.id)
        assert ws.decision_change(change.id) == change
        assert ws.spec_versions() == [] and ws.current_spec_version() is None
        row = ws.record_spec_version(1, "docs/specs/x/v1.md", "abc", "clean", "sha256:00")
        assert (row.version, row.status, row.superseded_by) == (1, "approved", None)
        assert ws.current_spec_version() == row
    finally:
        conn.close()


def test_0006_database_upgrades_with_test_plan(tmp_path, monkeypatch, expected_migration_names):
    from harness import db as db_module

    db = tmp_path / "old.db"
    first_six = [m for m in db_module._migrations() if m[0] <= 6]
    monkeypatch.setattr(db_module, "_migrations", lambda: first_six)
    old = connect(db)
    task = HarnessController(old).create_task("Old task")
    old_ws = HarnessController(old).workspace(task.id)
    row = old_ws.record_spec_version(1, "docs/specs/x/v1.md", "abc", "clean", "sha256:00")
    assert (
        old.execute("SELECT name FROM sqlite_master WHERE name = 'test_scenarios'").fetchone()
        is None
    )
    old.close()
    monkeypatch.undo()

    conn = connect(db)
    try:
        names = [r[0] for r in conn.execute("SELECT name FROM schema_migrations ORDER BY version")]
        assert names == expected_migration_names
        ws = HarnessController(conn).workspace(task.id)
        assert HarnessController(conn).get_task(task.id).request == "Old task"
        assert ws.current_spec_version() == row
        assert ws.scenarios() == []
        assert ws.latest_plan_approval() is None
        scenario = ws.state_scenario("unit", "x")
        assert ws.scenarios() == [scenario]
    finally:
        conn.close()


def test_0007_database_upgrades_with_approvals(tmp_path, monkeypatch, expected_migration_names):
    from harness import db as db_module

    db = tmp_path / "old.db"
    first_seven = [m for m in db_module._migrations() if m[0] <= 7]
    monkeypatch.setattr(db_module, "_migrations", lambda: first_seven)
    old = connect(db)
    task = HarnessController(old).create_task("Old task")
    old_ws = HarnessController(old).workspace(task.id)
    row = old_ws.record_spec_version(1, "docs/specs/x/v1.md", "abc", "clean", "sha256:00")
    assert old.execute("SELECT name FROM sqlite_master WHERE name = 'approvals'").fetchone() is None
    old.close()
    monkeypatch.undo()

    conn = connect(db)
    try:
        names = [r[0] for r in conn.execute("SELECT name FROM schema_migrations ORDER BY version")]
        assert names == expected_migration_names
        assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        ws = HarnessController(conn).workspace(task.id)
        assert ws.current_spec_version() == row
        assert ws.approvals() == [] and ws.latest_approval() is None
        approval = ws.record_approval(1, "docs/specs/x/v1.md", "abc", "sha256:00", "sha256:11")
        assert (approval.spec_version, approval.review_state_hash) == (1, "sha256:11")
        assert ws.latest_approval() == approval
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO approvals (task_id, spec_version, path, revision, content_hash,"
                " review_state_hash, created_at) VALUES (?, 2, 'p', 'r', 'c', 's', 'then')",
                (task.id,),
            )
    finally:
        conn.close()


def test_0008_database_upgrades_with_diagram_versions(
    tmp_path, monkeypatch, expected_migration_names
):
    from harness import db as db_module

    db = tmp_path / "old.db"
    first_eight = [m for m in db_module._migrations() if m[0] <= 8]
    monkeypatch.setattr(db_module, "_migrations", lambda: first_eight)
    old = connect(db)
    task = HarnessController(old).create_task("Old task")
    entry = HarnessController(old).workspace(task.id).state_design("components", "component A")
    assert (
        old.execute("SELECT name FROM sqlite_master WHERE name = 'diagram_versions'").fetchone()
        is None
    )
    old.close()
    monkeypatch.undo()

    conn = connect(db)
    try:
        names = [r[0] for r in conn.execute("SELECT name FROM schema_migrations ORDER BY version")]
        assert names == expected_migration_names
        assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        ws = HarnessController(conn).workspace(task.id)
        assert ws.design_entries() == [entry]
        assert ws.diagram_versions() == [] and ws.latest_diagram_version() is None
        first = ws.record_diagram_version('{"schema":1}', "sha256:00")
        second = ws.record_diagram_version('{"schema":1,"x":[]}', "sha256:11")
        assert (first.version, second.version) == (1, 2)
        assert ws.diagram_versions() == [first, second] and ws.latest_diagram_version() == second
        insert = (
            "INSERT INTO diagram_versions (task_id, version, model, content_hash, created_at)"
            " VALUES (?, ?, '{}', 'sha256:22', 'then')"
        )
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(insert, (task.id, 2))
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(insert, ("t-00000000", 1))
    finally:
        conn.close()


def test_0009_database_upgrades_with_comments(tmp_path, monkeypatch, expected_migration_names):
    from harness import db as db_module

    db = tmp_path / "old.db"
    first_nine = [m for m in db_module._migrations() if m[0] <= 9]
    monkeypatch.setattr(db_module, "_migrations", lambda: first_nine)
    old = connect(db)
    task = HarnessController(old).create_task("Old task")
    version = HarnessController(old).workspace(task.id).record_diagram_version("{}", "sha256:00")
    assert old.execute("SELECT name FROM sqlite_master WHERE name = 'comments'").fetchone() is None
    old.close()
    monkeypatch.undo()

    conn = connect(db)
    try:
        names = [r[0] for r in conn.execute("SELECT name FROM schema_migrations ORDER BY version")]
        assert names == expected_migration_names
        ws = HarnessController(conn).workspace(task.id)
        assert ws.diagram_versions() == [version] and ws.comments() == []
        comment = ws.insert_comment(1, "component:a", "correction", "wrong", "req-00000001")
        assert (comment.status, comment.diagram_version, comment.element_id) == (
            "open",
            1,
            "component:a",
        )
        assert ws.comments() == [comment] and ws.comment_by_request("req-00000001") == comment
        insert = (
            "INSERT INTO comments (task_id, diagram_version, element_id, kind, text, status,"
            " request_id, created_at, updated_at) VALUES (?, ?, 'e', ?, 't', ?, ?, 'then', 'then')"
        )
        for values in (
            (task.id, 1, "correction", "open", "req-00000001"),
            (task.id, 2, "correction", "open", "req-00000002"),
            ("t-00000000", 1, "correction", "open", "req-00000003"),
            (task.id, 1, "note", "open", "req-00000004"),
            (task.id, 1, "correction", "done", "req-00000005"),
        ):
            with pytest.raises(sqlite3.IntegrityError):
                conn.execute(insert, values)
    finally:
        conn.close()


def test_deferred_commit_failure_rolls_back_and_connection_remains_usable(conn):
    from harness.db import transaction

    conn.execute("CREATE TABLE deferred_parent(id INTEGER PRIMARY KEY)")
    conn.execute(
        "CREATE TABLE deferred_child(parent_id INTEGER REFERENCES deferred_parent(id) "
        "DEFERRABLE INITIALLY DEFERRED)"
    )
    with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"):
        with transaction(conn):
            conn.execute("INSERT INTO deferred_child VALUES (1)")
    assert not conn.in_transaction
    assert conn.execute("SELECT count(*) FROM deferred_child").fetchone()[0] == 0
    with transaction(conn):
        conn.execute("INSERT INTO deferred_parent VALUES (1)")
        conn.execute("INSERT INTO deferred_child VALUES (1)")
    assert conn.execute("SELECT count(*) FROM deferred_child").fetchone()[0] == 1


def test_knowledge_extensions_upgrade_without_backfill(
    tmp_path, monkeypatch, expected_migration_names
):
    from harness import db

    migrations = db._migrations()
    with monkeypatch.context() as patch:
        patch.setattr(db, "_migrations", lambda: [m for m in migrations if m[0] <= 25])
        conn = connect(tmp_path / "schema25.db")
    try:
        task = HarnessController(conn).create_task("Retain knowledge on upgrade")
        conn.execute("INSERT INTO knowledge_projects VALUES ('p', 'repo', NULL, 0)")
        conn.execute("INSERT INTO knowledge_sources VALUES ('s', 'p', 'a.py', 'file', 'public')")
        conn.execute(
            "INSERT INTO knowledge_source_versions VALUES "
            "('v', 's', 'hash', 'python', '1', '{}', 'complete')"
        )
        conn.execute("INSERT INTO knowledge_entities VALUES ('e', 'p', 'component', 'module')")
        conn.execute(
            "INSERT INTO knowledge_assertions VALUES "
            "('a', 'p', 'e', 'has', NULL, '{}', '{}', 'source', 'verified', 1, 'fact')"
        )
        factual_before = tuple(conn.execute("SELECT * FROM knowledge_assertions").fetchone())
        assert db.apply_migrations(conn) == expected_migration_names[25:]
        assert HarnessController(conn).get_task(task.id) == task
        assert (
            tuple(conn.execute("SELECT * FROM knowledge_assertions").fetchone()) == factual_before
        )
        assert conn.execute("SELECT count(*) FROM knowledge_semantic_vectors").fetchone()[0] == 0
        assert conn.execute("SELECT count(*) FROM knowledge_semantic_progress").fetchone()[0] == 0
        conn.execute(
            "INSERT INTO knowledge_semantic_vectors "
            "(chunk_id,project_id,version_id,content_sha256,start_byte,end_byte,span_sha256,"
            "extractor,chunker,model_id,model_json,dimension,vector,observation_json) "
            "VALUES ('chunk','p','v','hash',0,4,'span','python','bytes','model','{}',1,?,'{}')",
            (b"\x00\x00\x80\x3f",),
        )
        conn.execute("INSERT INTO knowledge_semantic_progress VALUES ('p','v','model','bytes',1)")
        with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
            conn.execute("UPDATE knowledge_semantic_progress SET complete=2")
        with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"):
            conn.execute("UPDATE knowledge_semantic_vectors SET version_id='missing'")
        if expected_migration_names[-1] == "0027_knowledge_summaries.sql":
            assert conn.execute("SELECT count(*) FROM knowledge_summaries").fetchone()[0] == 0
            assert (
                conn.execute("SELECT count(*) FROM knowledge_summary_dependencies").fetchone()[0]
                == 0
            )
            conn.execute(
                "INSERT INTO knowledge_snapshots VALUES ('snap','p',NULL,'{}',1,'{}','then')"
            )
            conn.execute(
                "INSERT INTO knowledge_summaries "
                "(summary_id,project_id,kind,subject,snapshot_id,cache_key,scope_json,"
                "evidence_json,generation_json,payload,created_at) "
                "VALUES ('sum','p','project','repo','snap','cache','{}','{}','{}','text','then')"
            )
            conn.execute("INSERT INTO knowledge_summary_dependencies VALUES ('sum','a','v')")
            with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
                conn.execute("UPDATE knowledge_summaries SET kind='unsupported'")
            with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"):
                conn.execute("UPDATE knowledge_summary_dependencies SET assertion_id='missing'")
            assert conn.execute("SELECT payload FROM knowledge_summaries").fetchone()[0] == "text"
        assert db.apply_migrations(conn) == []
        assert conn.execute("SELECT vector FROM knowledge_semantic_vectors").fetchone()[0] == (
            b"\x00\x00\x80\x3f"
        )
        assert conn.execute("SELECT complete FROM knowledge_semantic_progress").fetchone()[0] == 1
        assert (
            tuple(conn.execute("SELECT * FROM knowledge_assertions").fetchone()) == factual_before
        )
    finally:
        conn.close()
