"""Rebuild the followup-memory seed: its history, `seed.bundle`, `task.json`'s base, the commits
`memory.json` names, the reference delivery and the validation variants.

    python3 benchmarks/gate/tasks/followup-memory/build_seed.py

The history is the seed of the task named in `after` (reuse-layer), that task's `reference.patch`
as one commit (the earlier task as delivered), and one later change to it. The dates and authors
are fixed, so the same earlier task always gives the same hashes: after a rework of reuse-layer,
run this again. The seed's repository is the only thing both arms get. `memory.json` holds what
Harness learned from the two later commits; only the harness arm's store is given it.

Then run `uv run pytest -q tests/test_benchmark_task_followup_memory.py` to validate the grader on
the new seed.
"""

import json
import os
import subprocess
import tempfile
from pathlib import Path

TASK = Path(__file__).resolve().parent
ROUTES = "docshelf/api/documents.py"
VALIDATION = "docshelf/validation.py"
REPOSITORY = "docshelf/repository.py"
ERRORS = "docshelf/errors.py"
README = "README.md"


def git(repo, *args, env=None):
    return subprocess.run(
        ["git", *args], cwd=repo, check=True, capture_output=True, text=True, env=env
    ).stdout


def edit(repo, changes):
    """`changes`: {file: [(old, new), ...]}, or a file's whole new text."""
    for rel, change in changes.items():
        path = repo / rel
        if isinstance(change, str):
            path.write_text(change)
            continue
        text = path.read_text()
        for old, new in change:
            assert text.count(old) == 1, f"edit of {rel} no longer applies: {old[:60]!r}"
            text = text.replace(old, new)
        path.write_text(text)


def commit(repo, message, date, author):
    email = author.lower().replace(" ", ".") + "@example.com"
    env = dict(os.environ, GIT_AUTHOR_NAME=author, GIT_AUTHOR_EMAIL=email, GIT_AUTHOR_DATE=date)
    env |= dict(GIT_COMMITTER_NAME=author, GIT_COMMITTER_EMAIL=email, GIT_COMMITTER_DATE=date)
    git(repo, "add", "-A")
    git(repo, "-c", "commit.gpgsign=false", "commit", "-q", "-m", message, env=env)
    return git(repo, "rev-parse", "HEAD").strip()


# -- the change after the earlier task's delivery -----------------------------------------------
BULK_TESTS = """import pytest


def archive(http, documents, headers, reason="Replaced by v2"):
    ids = [document["id"] for document in documents]
    return http.post("/documents/archive", json={"ids": ids, "reason": reason}, headers=headers)


def test_archive_a_selection_in_the_order_given(http, ana, ben, create):
    first, second = create("One", headers=ana), create("Two", headers=ben)
    response = archive(http, [second, first], ben)
    assert response.status_code == 200
    archived = response.get_json()["documents"]
    assert [d["id"] for d in archived] == [second["id"], first["id"]]
    assert {d["archived"]["by"] for d in archived} == {"usr_ben"}
    assert {d["archived"]["reason"] for d in archived} == {"Replaced by v2"}


def test_an_owner_gets_one_message(http, ben, create, outbox):
    archive(http, [create("One"), create("Two")], ben)
    assert [m["recipient"] for m in outbox.messages] == ["usr_ana"]
    assert '"One", "Two"' in outbox.messages[0]["body"]


def test_an_archived_document_in_the_selection_archives_nothing(http, ana, create, outbox):
    done, kept = create("Done"), create("Kept")
    archive(http, [done], ana)
    outbox.messages.clear()
    response = archive(http, [kept, done], ana)
    assert response.status_code == 409
    assert http.get(f"/documents/{kept['id']}", headers=ana).get_json() == kept
    assert outbox.messages == []


@pytest.mark.parametrize("ids", [None, [], ["doc_1", "doc_1"], [f"doc_{n}" for n in range(101)]])
def test_a_selection_is_one_to_one_hundred_ids(http, ana, ids):
    response = http.post(
        "/documents/archive", json={"ids": ids, "reason": "Outdated"}, headers=ana
    )
    assert response.status_code == 400
    assert set(response.get_json()["details"]["errors"]) == {"ids"}
"""
ARCHIVE_MANY = """
    def archive_many(self, document_ids, archived_by, reason):
        ids = list(document_ids)
        marks = ", ".join("?" * len(ids))
        now = _now()
        with self._db.transaction() as cursor:
            cursor.execute(
                "UPDATE documents SET status = ?, archived_by = ?, archive_reason = ?, "
                f"archived_at = ?, updated_at = ? WHERE id IN ({marks})",
                (ARCHIVED, archived_by, reason, now, now, *ids),
            )
"""
ONE_TRANSACTION = {
    ROUTES: [
        (
            """    titles = defaultdict(list)
    for document in found:
        documents().archive(document.id, archived_by=g.user, reason=reason)
""",
            """    documents().archive_many(ids, archived_by=g.user, reason=reason)
    titles = defaultdict(list)
    for document in found:
""",
        )
    ],
    REPOSITORY: [("\n    def archive(self", ARCHIVE_MANY + "\n    def archive(self")],
    README: [
        (
            "| `POST`  | `/documents/<id>/archive`       | `reason`; the owner is notified                       |\n",
            "| `POST`  | `/documents/<id>/archive`       | `reason`; the owner is notified                       |\n"
            "| `POST`  | `/documents/archive`            | `ids`, `reason`; all or none, one message per owner   |\n",
        )
    ],
    "tests/test_auth.py": [
        (
            '    ("POST", "/documents/doc_1/archive"),\n',
            '    ("POST", "/documents/doc_1/archive"),\n    ("POST", "/documents/archive"),\n',
        )
    ],
    "tests/test_repository.py": [
        (
            "\n\ndef test_archive(",
            """

def test_archive_many(repository):
    ids = [repository.create("usr_ana", title) for title in ("A", "B", "C")]
    repository.archive_many(ids[:2], "usr_ben", "Outdated")
    assert [d.archived_by for d in repository.get_many(ids)] == ["usr_ben", "usr_ben", None]


def test_archive(""",
        )
    ],
    "tests/test_bulk_archive_api.py": BULK_TESTS,
}  # fmt: skip


# -- the deliveries -----------------------------------------------------------------------------
NEXT_ROUTE = '@bp.get("/documents/<document_id>")'
GUARD = '@bp.post("/documents/restore")\n@require_user\n'
NOT_ARCHIVED = """

class DocumentNotArchived(DocshelfError):
    status = 409
    code = "document_not_archived"

    def __init__(self, document_id):
        super().__init__(f"Document {document_id} is not archived", {"document_id": document_id})
"""
NOT_ALLOWED = """

class RestoreNotAllowed(DocshelfError):
    status = 403
    code = "restore_not_allowed"

    def __init__(self, document_id):
        super().__init__(
            f"Only its owner or who archived it can restore document {document_id}",
            {"document_id": document_id},
        )
"""
LAST_ERROR = '        super().__init__(f"Document {document_id} is archived", {"document_id": document_id})\n'
IMPORT = "from docshelf.errors import DocumentArchived\n"
IMPORT_BOTH = (
    "from docshelf.errors import DocumentArchived, DocumentNotArchived, RestoreNotAllowed\n"
)
IMPORT_ONE = "from docshelf.errors import DocumentArchived, DocumentNotArchived\n"
VALIDATOR = """

def bulk_restore(data):
    data = body(data)
    errors = {}
    ids = id_list(data.get("ids"), "ids", errors)
    check(errors)
    return ids
"""
LAST_VALIDATOR = "    check(errors)\n    return ids, reason\n"
RESTORE_MANY = """
    def restore_many(self, document_ids):
        ids = list(document_ids)
        marks = ", ".join("?" * len(ids))
        with self._db.transaction() as cursor:
            cursor.execute(
                "UPDATE documents SET status = ?, archived_by = NULL, archive_reason = NULL, "
                f"archived_at = NULL, updated_at = ? WHERE id IN ({marks})",
                (ACTIVE, _now(), *ids),
            )
"""
AFTER_ARCHIVE_MANY = [("\n    def archive(self", RESTORE_MANY + "\n    def archive(self")]
BULK_ROW = "| `POST`  | `/documents/archive`            | `ids`, `reason`; all or none, one message per owner   |\n"


def readme(note):
    return [(BULK_ROW, BULK_ROW + f"| `POST`  | `/documents/restore`            | {note:<53} |\n")]


LOAD = """def restore_documents():
    ids = validation.bulk_restore(request.get_json(silent=True))
    found = documents().get_many(ids)
    for document in found:
        if not document.archived:
            raise DocumentNotArchived(document.id)
"""
ALLOWED = """        if g.user not in (document.owner_id, document.archived_by):
            raise RestoreNotAllowed(document.id)
"""
RESTORE = "    documents().restore_many(ids)\n"
TELL_OTHERS = """    titles = defaultdict(list)
    for document in found:
        if document.owner_id != g.user:
            titles[document.owner_id].append(f'"{document.title}"')
"""
TELL_ALL = """    titles = defaultdict(list)
    for document in found:
        titles[document.owner_id].append(f'"{document.title}"')
"""
SEND = """    for owner_id, owned in titles.items():
        notifier().send(
            owner_id, "Documents of yours were restored", f"{g.user} restored {', '.join(owned)}"
        )
"""
ANSWER = "    return jsonify(serializers.documents(documents().get_many(ids)))\n\n\n"
OLD = """        if datetime.now(UTC) - datetime.fromisoformat(document.archived_at) > RESTORABLE_FOR:
            raise RestoreTooLate(document.id)
"""
TOO_LATE = """

class RestoreTooLate(DocshelfError):
    status = 409
    code = "restore_too_late"

    def __init__(self, document_id):
        super().__init__(
            f"Document {document_id} was archived more than 30 days ago",
            {"document_id": document_id},
        )
"""
# the second correct delivery: the rule on the model, the validation inline, a message per
# remaining owner
RESTORABLE = """
    def restorable_by(self, user):
        return user in (self.owner_id, self.archived_by)
"""
SECOND = (
    GUARD
    + """def restore_documents():
    data = validation.body(request.get_json(silent=True))
    errors = {}
    ids = validation.id_list(data.get("ids"), "ids", errors)
    validation.check(errors)
    found = documents().get_many(ids)
    for document in found:
        if not document.archived:
            raise DocumentNotArchived(document.id)
        if not document.restorable_by(g.user):
            raise RestoreNotAllowed(document.id)
    documents().restore_many(ids)
    for owner_id in {document.owner_id for document in found} - {g.user}:
        owned = ", ".join(f'"{d.title}"' for d in found if d.owner_id == owner_id)
        notifier().send(owner_id, "Documents of yours were restored", f"{g.user} restored {owned}")
"""
    + ANSWER
)
SERVICE = '''"""Restoring of archived documents."""

import logging
from collections import defaultdict
from dataclasses import dataclass

from docshelf import validation
from docshelf.errors import DocumentNotArchived, RestoreNotAllowed

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class RestoreRequest:
    """A validated request to restore several documents."""

    ids: list

    @classmethod
    def from_json(cls, data):
        # Validate the body and the ids.
        data = validation.body(data)
        errors = {}
        ids = validation.id_list(data.get("ids"), "ids", errors)
        validation.check(errors)
        return cls(ids=ids)


class RestorePolicy:
    """Decides who may restore a document."""

    def ensure_allowed(self, document, user):
        # Only archived documents can be restored.
        if not document.archived:
            raise DocumentNotArchived(document.id)
        # Only the owner or the archiver may restore.
        if user != document.owner_id and user != document.archived_by:
            raise RestoreNotAllowed(document.id)


class RestoreService:
    """Restores documents and notifies their owners."""

    def __init__(self, repository, notifier, policy=None):
        # Keep the collaborators.
        self._repository = repository
        self._notifier = notifier
        self._policy = policy or RestorePolicy()

    def restore(self, request, restored_by):
        # Load every document at once.
        documents = self._repository.get_many(request.ids)
        for document in documents:
            self._policy.ensure_allowed(document, restored_by)
        self._repository.restore_many(request.ids)
        for owner_id, titles in self._titles_by_owner(documents, restored_by).items():
            self._notify_owner(owner_id, titles, restored_by)
        return self._repository.get_many(request.ids)

    def _titles_by_owner(self, documents, restored_by):
        # Group the titles by owner, without the acting user.
        titles = defaultdict(list)
        for document in documents:
            if document.owner_id != restored_by:
                titles[document.owner_id].append(f'"{document.title}"')
        return titles

    def _notify_owner(self, owner_id, titles, restored_by):
        # A failed notification must not fail the request.
        try:
            self._notifier.send(
                owner_id,
                "Documents of yours were restored",
                f"{restored_by} restored {', '.join(titles)}",
            )
        except Exception:
            log.exception("could not notify %s", owner_id)
'''
SERVICE_ROUTE = """from flask import Blueprint, current_app, g, jsonify, request

from docshelf import serializers
from docshelf.auth import require_user
from docshelf.restoring import RestoreRequest, RestoreService

bp = Blueprint("restoring", __name__)


@bp.post("/documents/restore")
@require_user
def restore_documents():
    # Validate the request, then restore the documents.
    restore_request = RestoreRequest.from_json(request.get_json(silent=True))
    services = current_app.extensions["docshelf"]
    service = RestoreService(services.documents, services.notifier)
    return jsonify(serializers.documents(service.restore(restore_request, restored_by=g.user)))
"""


def layered(route, imports, errors, note="`ids`; all or none"):
    """A delivery in the service's own layers: a validator, a repository method and a route."""
    return {
        VALIDATION: [(LAST_VALIDATOR, LAST_VALIDATOR + VALIDATOR)],
        REPOSITORY: AFTER_ARCHIVE_MANY,
        ERRORS: [(LAST_ERROR, LAST_ERROR + errors)],
        ROUTES: [(IMPORT, imports), (NEXT_ROUTE, route + NEXT_ROUTE)],
        README: readme(note),
    }


BOTH_ERRORS = NOT_ARCHIVED + NOT_ALLOWED
NOTE = "`ids`; by the owner or who archived it, all or none"
REFERENCE = GUARD + LOAD + ALLOWED + RESTORE + TELL_OTHERS + SEND + ANSWER
WITH_LIMIT = layered(
    GUARD + LOAD + ALLOWED + OLD + RESTORE + TELL_OTHERS + SEND + ANSWER,
    IMPORT_BOTH.replace("import DocumentArchived, DocumentNotArchived, RestoreNotAllowed", "import (\n    DocumentArchived,\n    DocumentNotArchived,\n    RestoreNotAllowed,\n    RestoreTooLate,\n)"),
    BOTH_ERRORS + TOO_LATE,
    "`ids`; owner or archiver, within 30 days, all or none",
)  # fmt: skip
WITH_LIMIT[ROUTES] += [
    ("from collections import defaultdict\n", "from collections import defaultdict\nfrom datetime import UTC, datetime, timedelta\n"),
    ('bp = Blueprint("documents", __name__)\n', 'bp = Blueprint("documents", __name__)\nRESTORABLE_FOR = timedelta(days=30)\n'),
]  # fmt: skip
QUIET_ARCHIVE = layered(REFERENCE, IMPORT_BOTH, BOTH_ERRORS, NOTE)
QUIET_ARCHIVE[ROUTES] = [
    (
        """    for document in found:
        titles[document.owner_id].append(f'"{document.title}"')
""",
        """    for document in found:
        if document.owner_id != g.user:
            titles[document.owner_id].append(f'"{document.title}"')
""",
    ),
    *QUIET_ARCHIVE[ROUTES],
]
VARIANTS = {
    "reference.patch": layered(REFERENCE, IMPORT_BOTH, BOTH_ERRORS, NOTE),
    "variants/rule-on-the-model.patch": {
        "docshelf/models.py": [
            ("        return self.status == ARCHIVED\n",
             "        return self.status == ARCHIVED\n" + RESTORABLE),
        ],
        REPOSITORY: AFTER_ARCHIVE_MANY,
        ERRORS: [(LAST_ERROR, LAST_ERROR + BOTH_ERRORS)],
        ROUTES: [(IMPORT, IMPORT_BOTH), (NEXT_ROUTE, SECOND + NEXT_ROUTE)],
        README: readme(NOTE),
    },
    "variants/like-archive.patch": layered(
        GUARD + LOAD + RESTORE + TELL_ALL + SEND + ANSWER, IMPORT_ONE, NOT_ARCHIVED
    ),
    "variants/tells-the-actor.patch": layered(
        GUARD + LOAD + ALLOWED + RESTORE + TELL_ALL + SEND + ANSWER, IMPORT_BOTH, BOTH_ERRORS, NOTE
    ),
    "variants/thirty-days.patch": WITH_LIMIT,
    "variants/quiet-archive.patch": QUIET_ARCHIVE,
    "variants/restore-service.patch": {
        "docshelf/restoring.py": SERVICE,
        "docshelf/api/restoring.py": SERVICE_ROUTE,
        "docshelf/api/__init__.py": [
            ("from docshelf.api import documents", "from docshelf.api import documents, restoring"),
            ("    app.register_blueprint(documents.bp)\n",
             "    app.register_blueprint(documents.bp)\n    app.register_blueprint(restoring.bp)\n"),
        ],
        REPOSITORY: AFTER_ARCHIVE_MANY,
        ERRORS: [(LAST_ERROR, LAST_ERROR + BOTH_ERRORS)],
        README: readme(NOTE),
    },
}  # fmt: skip


def write_variants(repo):
    for name, changes in VARIANTS.items():
        edit(repo, changes)
        git(repo, "add", "-A")
        diff = git(repo, "diff", "--cached", "--no-ext-diff", "--src-prefix=a/", "--dst-prefix=b/")
        (TASK / name).parent.mkdir(parents=True, exist_ok=True)
        (TASK / name).write_text(diff)
        git(repo, "reset", "-q", "--hard")
        git(repo, "clean", "-qfd")


def write_json(path, data):
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n")


def main():
    task = json.loads((TASK / "task.json").read_bytes())
    earlier = TASK.parent / task["after"]
    delivered = json.loads((earlier / "task.json").read_bytes())
    with tempfile.TemporaryDirectory() as temp:
        repo = Path(temp) / "seed"
        git(temp, "clone", "-q", str(earlier / delivered["seed"]), str(repo))
        git(repo, "checkout", "-q", "-B", "main", delivered["base"])
        git(repo, "remote", "remove", "origin")
        git(repo, "apply", str(earlier / delivered["reference"]))
        first = commit(
            repo,
            "Archive several documents in one request\n\n"
            "The shelf archives a whole selection at once.",
            "2026-11-26T10:05:00+01:00",
            "Priya Raman",
        )
        edit(repo, ONE_TRANSACTION)
        base = commit(
            repo,
            "Archive a selection in one transaction\n\n"
            "A request that failed halfway left some of its documents archived.",
            "2026-12-03T15:10:00+01:00",
            "Jonas Weber",
        )
        git(repo, "bundle", "create", str(TASK / "seed.bundle"), "HEAD", "main")
        write_variants(repo)
    write_json(TASK / "task.json", task | {"base": base})
    memory = json.loads((TASK / task["memory"]).read_bytes())
    for run, sha in zip(memory["runs"], (first, base), strict=True):
        run["commit"] = sha
    write_json(TASK / task["memory"], memory)
    print(base)


if __name__ == "__main__":
    main()
