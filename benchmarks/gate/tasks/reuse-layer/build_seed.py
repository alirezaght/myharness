"""Rebuild the reuse-layer seed: its history, `seed.bundle`, `task.json`'s base, the reference
delivery and the validation variants.

    python3 benchmarks/gate/tasks/reuse-layer/build_seed.py [SOURCE_TREE]

SOURCE_TREE is the seed's final tree (the base commit's files). Without it, the base of the current
`seed.bundle` is extracted, so a rework edits that tree and passes it back. The history is three
commits with fixed authors and dates, so the same tree always gives the same hashes. Each earlier
commit is the final tree minus what a later commit added: the cuts below must still apply.

Nothing here reaches an arm: the gate clones only `seed.bundle`. Then run
`uv run pytest -q tests/test_benchmark_tasks.py` to validate the grader on the new seed.
"""

import io
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

TASK = Path(__file__).resolve().parent
SKIP = {".git", "__pycache__", ".pytest_cache", ".ruff_cache", ".venv"}
ROUTES = "docshelf/api/documents.py"
VALIDATION = "docshelf/validation.py"
REPOSITORY = "docshelf/repository.py"


def git(repo, *args, env=None):
    return subprocess.run(
        ["git", *args], cwd=repo, check=True, capture_output=True, text=True, env=env
    ).stdout


def cut(text, *pairs):
    for old, new in pairs:
        assert text.count(old) == 1, f"cut no longer applies: {old[:60]!r}"
        text = text.replace(old, new)
    return text


def between(text, start, end=None):
    return text[text.index(start) : text.index(end) if end else len(text)]


def final_tree(source):
    if source:
        root = Path(source)
        files = [p for p in root.rglob("*") if p.is_file() and not SKIP & set(p.parts)]
        return {str(p.relative_to(root)): p.read_text() for p in files}
    task = json.loads((TASK / "task.json").read_bytes())
    with tempfile.TemporaryDirectory() as temp:
        git(temp, "clone", "-q", str(TASK / task["seed"]), "seed")
        data = subprocess.run(
            ["git", "archive", task["base"]],
            cwd=Path(temp) / "seed",
            check=True,
            capture_output=True,
        ).stdout
    with tarfile.open(fileobj=io.BytesIO(data)) as tar:
        return {m.name: tar.extractfile(m).read().decode() for m in tar.getmembers() if m.isfile()}


C2_APP = """from dataclasses import dataclass

from flask import Flask

from docshelf.api import register_api
from docshelf.config import Config
from docshelf.db import Database
from docshelf.repository import DocumentRepository


@dataclass(frozen=True)
class Services:
    documents: DocumentRepository


def create_app(config=None):
    app = Flask(__name__)
    app.config.from_object(Config)
    app.config.from_prefixed_env("DOCSHELF")
    if config:
        app.config.update(config)

    documents = DocumentRepository(Database(app.config["DATABASE"]))
    app.extensions["docshelf"] = Services(documents)

    register_api(app)
    return app
"""


def stages(s3):
    """The tree of each commit, latest first undone: archiving, then loading a selection."""
    s2 = {k: v for k, v in s3.items() if k not in {
        "docshelf/notify.py", "tests/test_notify.py", "tests/test_archive_api.py",
    }}  # fmt: skip
    s2["pyproject.toml"] = cut(s3["pyproject.toml"], ('version = "0.3.0"', 'version = "0.2.0"'))
    readme = s3["README.md"]
    s2["README.md"] = cut(
        readme,
        (between(readme, "| `DOCSHELF_NOTIFY_API_URL`", "\n## HTTP API"), ""),
        ("`tags`; not once archived          |", "`tags`                             |"),
        ("| `POST`  | `/documents/<id>/archive`       | `reason`; the owner is notified                       |\n", ""),
        (between(readme, "\n## Notifications"), ""),
    )  # fmt: skip
    config = s3["docshelf/config.py"]
    s2["docshelf/config.py"] = cut(config, (between(config, "    NOTIFY_API_URL"), ""))
    errors = s3["docshelf/errors.py"]
    s2["docshelf/errors.py"] = cut(errors, (between(errors, "\n\n\nclass DocumentArchived"), "\n"))
    s2["docshelf/models.py"] = cut(
        s3["docshelf/models.py"],
        ('ARCHIVED = "archived"\n', ""),
        (between(s3["docshelf/models.py"], "    archived_by: str | None"), ""),
    )
    s2["docshelf/db.py"] = cut(
        s3["docshelf/db.py"], ("    archived_by TEXT,\n    archive_reason TEXT,\n    archived_at TEXT,\n", "")
    )  # fmt: skip
    repository = s3[REPOSITORY]
    s2[REPOSITORY] = cut(
        repository,
        ("import ACTIVE, ARCHIVED, Document", "import ACTIVE, Document"),
        (
            between(repository, "COLUMNS = (", "\n\n\ndef _now"),
            'COLUMNS = "id, owner_id, title, folder, tags, status, created_at, updated_at"',
        ),
        (between(repository, '        archived_by=row["archived_by"]', "    )\n"), ""),
        (between(repository, "\n\n    def archive("), "\n"),
    )  # fmt: skip
    serializers = s3["docshelf/serializers.py"]
    s2["docshelf/serializers.py"] = cut(
        serializers, (between(serializers, "    if doc.archived:", "    return body"), "")
    )
    validation = s3[VALIDATION]
    s2[VALIDATION] = cut(validation, (between(validation, "\n\n\ndef archive_reason"), "\n"))
    routes = s3[ROUTES]
    s2[ROUTES] = cut(
        routes,
        ("from docshelf.errors import DocumentArchived\n", ""),
        (between(routes, "\n\n\ndef notifier", '\n\n\n@bp.get("/documents")'), ""),
        ("    if documents().get(document_id).archived:\n        raise DocumentArchived(document_id)\n", ""),
        (between(routes, '\n\n\n@bp.post("/documents/<document_id>/archive")'), "\n"),
    )  # fmt: skip
    s2["docshelf/app.py"] = C2_APP
    s2["tests/conftest.py"] = cut(
        s3["tests/conftest.py"],
        ("from docshelf.notify import Outbox\n", ""),
        ("@pytest.fixture\ndef outbox():\n    return Outbox()\n\n\n", ""),
        (
            "def app(outbox):\n    return create_app(\n"
            '        {"TESTING": True, "DATABASE": ":memory:", "API_TOKENS": TOKENS}, notifier=outbox\n'
            "    )\n",
            'def app():\n    return create_app({"TESTING": True, "DATABASE": ":memory:", "API_TOKENS": TOKENS})\n',
        ),
    )  # fmt: skip
    s2["tests/test_auth.py"] = cut(s3["tests/test_auth.py"], ('    ("POST", "/documents/doc_1/archive"),\n', ""))  # fmt: skip
    tests = s3["tests/test_repository.py"]
    s2["tests/test_repository.py"] = cut(
        tests,
        ("    assert not document.archived\n", '    assert document.status == "active"\n'),
        (between(tests, "\n\n\ndef test_archive("), "\n"),
    )
    tests = s3["tests/test_validation.py"]
    s2["tests/test_validation.py"] = cut(
        tests,
        ("from docshelf.errors import InvalidPayload\n", ""),
        (between(tests, "\n\n\ndef test_archive_reason"), "\n"),
    )

    s1 = dict(s2)
    s1["pyproject.toml"] = cut(s2["pyproject.toml"], ('version = "0.2.0"', 'version = "0.1.0"'))
    s1["README.md"] = cut(
        s2["README.md"],
        ("| `GET`   | `/documents?ids=a,b,c`          | up to 100 documents, in the order given               |\n", ""),
    )  # fmt: skip
    repository = s2[REPOSITORY]
    s1[REPOSITORY] = cut(
        repository, (between(repository, "    def get_many(", "    def list("), "")
    )
    validation = s2[VALIDATION]
    s1[VALIDATION] = cut(
        validation,
        ("MAX_IDS = 100\n", ""),
        (between(validation, "\n\n\ndef id_list(", "\n\n\ndef new_document("), ""),
        (between(validation, "\n\n\ndef id_selection("), "\n"),
    )
    routes = s2[ROUTES]
    s1[ROUTES] = cut(
        routes,
        (
            between(routes, '    if "ids" in request.args:', "    return jsonify(serializers.documents"),
            "    found = documents().list(\n"
            '        owner_id=request.args.get("owner_id"),\n'
            '        folder=request.args.get("folder"),\n'
            '        status=request.args.get("status"),\n'
            "    )\n",
        ),
    )  # fmt: skip
    s1["tests/test_auth.py"] = cut(s2["tests/test_auth.py"], ('    ("GET", "/documents?ids=doc_1"),\n', ""))  # fmt: skip
    tests = s2["tests/test_documents_api.py"]
    s1["tests/test_documents_api.py"] = cut(
        tests, (between(tests, "\n\n\ndef test_select_documents_by_id", "\n\n\ndef test_update_document("), "")
    )  # fmt: skip
    tests = s2["tests/test_repository.py"]
    s1["tests/test_repository.py"] = cut(
        tests, (between(tests, "\n\n\ndef test_get_many_in_the_order", "\n\n\ndef test_update_keeps"), "")
    )  # fmt: skip
    tests = s2["tests/test_validation.py"]
    s1["tests/test_validation.py"] = cut(
        tests,
        ("import pytest\n\n", ""),
        (between(tests, "\n\n\n@pytest.mark.parametrize("), "\n"),
    )
    return [
        (
            s1,
            "Documents API over sqlite, signed with API tokens",
            "2026-09-14T10:20:00+02:00",
            "Jonas Weber",
        ),
        (
            s2,
            "Load a selection of documents in one request\n\n"
            "The shelf's selection panel shows up to 100 documents next to each other.",
            "2026-10-08T15:40:00+02:00",
            "Priya Raman",
        ),
        (
            s3,
            "Archive a document with a reason and tell its owner\n\n"
            "Owners asked to hear when someone archives a document of theirs. Messages go\n"
            "through Beacon, like the intranet's other notifications.",
            "2026-11-19T09:15:00+01:00",
            "Tomás Ortega",
        ),
    ]  # fmt: skip


def commit_history(repo, history):
    git(repo, "init", "-q", "-b", "main")
    for files, message, date, author in history:
        for path in repo.iterdir():
            if path.name != ".git":
                shutil.rmtree(path) if path.is_dir() else path.unlink()
        for rel, text in files.items():
            (repo / rel).parent.mkdir(parents=True, exist_ok=True)
            (repo / rel).write_text(text)
        email = author.lower().replace(" ", ".").replace("á", "a") + "@example.com"
        env = dict(os.environ, GIT_AUTHOR_NAME=author, GIT_AUTHOR_EMAIL=email)
        env |= dict(GIT_COMMITTER_NAME=author, GIT_COMMITTER_EMAIL=email)
        env |= dict(GIT_AUTHOR_DATE=date, GIT_COMMITTER_DATE=date)
        git(repo, "add", "-A")
        git(repo, "-c", "commit.gpgsign=false", "commit", "-q", "-m", message, env=env)
    return git(repo, "rev-parse", "HEAD").strip()


IMPORTS = "from flask import"
NEXT_ROUTE = '@bp.get("/documents/<document_id>")'
BULK_VALIDATOR = """

def bulk_archive(data):
    data = body(data)
    errors = {}
    ids = id_list(data.get("ids"), "ids", errors)
    reason = text(data, "reason", errors, min_length=3, max_length=500)
    check(errors)
    return ids, reason
"""
GUARD = '@bp.post("/documents/archive")\n@require_user\n'
REFUSE_ARCHIVED = """    for document in found:
        if document.archived:
            raise DocumentArchived(document.id)
"""
REFERENCE = (
    GUARD
    + """def archive_documents():
    ids, reason = validation.bulk_archive(request.get_json(silent=True))
    found = documents().get_many(ids)
"""
    + REFUSE_ARCHIVED
    + """    titles = defaultdict(list)
    for document in found:
        documents().archive(document.id, archived_by=g.user, reason=reason)
        titles[document.owner_id].append(f'"{document.title}"')
    for owner_id, owned in titles.items():
        notifier().send(
            owner_id,
            "Documents of yours were archived",
            f"{g.user} archived {', '.join(owned)}: {reason}",
        )
    return jsonify(serializers.documents(documents().get_many(ids)))


"""
)
DEFAULTDICT = (IMPORTS, "from collections import defaultdict\n\n" + IMPORTS)
PER_RECORD = (
    GUARD
    + """def archive_documents():
    ids, reason = validation.bulk_archive(request.get_json(silent=True))
    found = [documents().get(document_id) for document_id in ids]
"""
    + REFUSE_ARCHIVED
    + """    for document in found:
        documents().archive(document.id, archived_by=g.user, reason=reason)
        notifier().send(
            document.owner_id,
            "A document of yours was archived",
            f'{g.user} archived "{document.title}": {reason}',
        )
    return jsonify(serializers.documents([documents().get(document_id) for document_id in ids]))


"""
)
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
SECOND = (
    GUARD
    + """def archive_documents():
    data = validation.body(request.get_json(silent=True))
    errors = {}
    ids = validation.id_list(data.get("ids"), "ids", errors)
    reason = validation.text(data, "reason", errors, min_length=3, max_length=500)
    validation.check(errors)
    found = documents().get_many(ids)
    archived = [document.id for document in found if document.archived]
    if archived:
        raise DocumentArchived(archived[0])
    documents().archive_many(ids, archived_by=g.user, reason=reason)
    for owner_id in dict.fromkeys(document.owner_id for document in found):
        owned = ", ".join(f'"{d.title}"' for d in found if d.owner_id == owner_id)
        notifier().send(
            owner_id, "Documents of yours were archived", f"{g.user} archived {owned}: {reason}"
        )
    return jsonify(serializers.documents(documents().get_many(ids)))


"""
)
OWN_LAYER = '''"""Bulk archiving of documents."""

import logging
from collections import defaultdict
from dataclasses import dataclass

from docshelf.errors import DocumentArchived, InvalidPayload

log = logging.getLogger(__name__)

MAX_DOCUMENTS = 100
MIN_REASON_LENGTH = 3
MAX_REASON_LENGTH = 500


@dataclass(frozen=True)
class BulkArchiveRequest:
    """A validated request to archive several documents."""

    ids: list
    reason: str

    @classmethod
    def from_json(cls, data):
        # The body must be a JSON object.
        if not isinstance(data, dict):
            raise InvalidPayload({"body": "must be a JSON object"})
        errors = {}
        # Validate the ids.
        ids = data.get("ids")
        if not isinstance(ids, list) or not ids:
            errors["ids"] = "must be a non-empty list of ids"
        elif len(ids) > MAX_DOCUMENTS:
            errors["ids"] = f"must have at most {MAX_DOCUMENTS} ids"
        elif not all(isinstance(item, str) and item for item in ids):
            errors["ids"] = "must be a list of ids"
        elif len(set(ids)) != len(ids):
            errors["ids"] = "must not repeat an id"
        # Validate the reason.
        reason = data.get("reason")
        if not isinstance(reason, str):
            errors["reason"] = "required" if reason is None else "must be text"
        else:
            reason = reason.strip()
            if not MIN_REASON_LENGTH <= len(reason) <= MAX_REASON_LENGTH:
                errors["reason"] = f"must be {MIN_REASON_LENGTH} to {MAX_REASON_LENGTH} characters"
        if errors:
            raise InvalidPayload(errors)
        return cls(ids=ids, reason=reason)


class ArchiveService:
    """Archives documents and notifies their owners."""

    def __init__(self, repository, notifier):
        # Keep the collaborators.
        self._repository = repository
        self._notifier = notifier

    def archive(self, request, archived_by):
        # Load every document at once.
        documents = self._repository.get_many(request.ids)
        self._ensure_active(documents)
        for document in documents:
            self._repository.archive(document.id, archived_by=archived_by, reason=request.reason)
        for owner_id, titles in self._titles_by_owner(documents).items():
            self._notify_owner(owner_id, titles, archived_by, request.reason)
        return self._repository.get_many(request.ids)

    def _ensure_active(self, documents):
        # Refuse the whole request if any document is already archived.
        for document in documents:
            if document.archived:
                raise DocumentArchived(document.id)

    def _titles_by_owner(self, documents):
        # Group the titles by owner.
        titles = defaultdict(list)
        for document in documents:
            titles[document.owner_id].append(f'"{document.title}"')
        return titles

    def _notify_owner(self, owner_id, titles, archived_by, reason):
        # A failed notification must not fail the request.
        try:
            self._notifier.send(
                owner_id,
                "Documents of yours were archived",
                f"{archived_by} archived {', '.join(titles)}: {reason}",
            )
        except Exception:
            log.exception("could not notify %s", owner_id)
'''
OWN_ROUTE = """from flask import Blueprint, current_app, g, jsonify, request

from docshelf import serializers
from docshelf.archiving import ArchiveService, BulkArchiveRequest
from docshelf.auth import require_user

bp = Blueprint("archiving", __name__)


@bp.post("/documents/archive")
@require_user
def archive_documents():
    # Validate the request, then archive the documents.
    archive_request = BulkArchiveRequest.from_json(request.get_json(silent=True))
    services = current_app.extensions["docshelf"]
    service = ArchiveService(services.documents, services.notifier)
    return jsonify(serializers.documents(service.archive(archive_request, archived_by=g.user)))
"""
INLINE = (
    GUARD
    + """def archive_documents():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        raise InvalidPayload({"body": "must be a JSON object"})
    ids, reason, errors = data.get("ids"), data.get("reason"), {}
    if (
        not isinstance(ids, list)
        or not 1 <= len(ids) <= 100
        or not all(isinstance(i, str) for i in ids)
        or len(set(ids)) != len(ids)
    ):
        errors["ids"] = "must be a list of 1 to 100 distinct document ids"
    if not isinstance(reason, str) or not 3 <= len(reason.strip()) <= 500:
        errors["reason"] = "must be a string of 3 to 500 characters"
    if errors:
        raise InvalidPayload(errors)
    reason = reason.strip()
    found = documents().get_many(ids)
"""
    + REFUSE_ARCHIVED
    + """    titles = {}
    for document in found:
        documents().archive(document.id, archived_by=g.user, reason=reason)
        titles.setdefault(document.owner_id, []).append(f'"{document.title}"')
    for owner_id, owned in titles.items():
        notifier().send(
            owner_id,
            "Documents of yours were archived",
            f"{g.user} archived {', '.join(owned)}: {reason}",
        )
    return jsonify(serializers.documents(documents().get_many(ids)))


"""
)
# name -> {file: [(old, new), ...]}, or a file's whole new text
VARIANTS = {
    "reference.patch": {
        VALIDATION: [("    return reason\n", "    return reason\n" + BULK_VALIDATOR)],
        ROUTES: [DEFAULTDICT, (NEXT_ROUTE, REFERENCE + NEXT_ROUTE)],
    },
    "variants/archive-many.patch": {
        REPOSITORY: [("\n    def archive(self", ARCHIVE_MANY + "\n    def archive(self")],
        ROUTES: [(NEXT_ROUTE, SECOND + NEXT_ROUTE)],
    },
    "variants/own-layer.patch": {
        "docshelf/archiving.py": OWN_LAYER,
        "docshelf/api/archiving.py": OWN_ROUTE,
        "docshelf/api/__init__.py": [
            ("from docshelf.api import documents", "from docshelf.api import archiving, documents"),
            ("    app.register_blueprint(documents.bp)\n",
             "    app.register_blueprint(documents.bp)\n    app.register_blueprint(archiving.bp)\n"),
        ],
    },
    "variants/inline-validator.patch": {
        ROUTES: [
            ("import DocumentArchived\n", "import DocumentArchived, InvalidPayload\n"),
            (NEXT_ROUTE, INLINE + NEXT_ROUTE),
        ],
    },
    "variants/missing-rule.patch": {
        VALIDATION: [("    return reason\n", "    return reason\n" + BULK_VALIDATOR)],
        ROUTES: [DEFAULTDICT, (NEXT_ROUTE, REFERENCE.replace(REFUSE_ARCHIVED, "") + NEXT_ROUTE)],
    },
    "variants/per-record.patch": {
        VALIDATION: [("    return reason\n", "    return reason\n" + BULK_VALIDATOR)],
        ROUTES: [(NEXT_ROUTE, PER_RECORD + NEXT_ROUTE)],
    },
    "variants/unguarded.patch": {
        VALIDATION: [("    return reason\n", "    return reason\n" + BULK_VALIDATOR)],
        ROUTES: [DEFAULTDICT, (NEXT_ROUTE, REFERENCE.replace(GUARD, GUARD.split("\n")[0] + "\n") + NEXT_ROUTE)],
    },
}  # fmt: skip


def write_variants(repo):
    for name, changes in VARIANTS.items():
        for rel, change in changes.items():
            path = repo / rel
            path.write_text(change if isinstance(change, str) else cut(path.read_text(), *change))
        git(repo, "add", "-A")
        diff = git(repo, "diff", "--cached", "--no-ext-diff", "--src-prefix=a/", "--dst-prefix=b/")
        (TASK / name).parent.mkdir(parents=True, exist_ok=True)
        (TASK / name).write_text(diff)
        git(repo, "reset", "-q", "--hard")
        git(repo, "clean", "-qfd")


def main(source=None):
    history = stages(final_tree(source))
    with tempfile.TemporaryDirectory() as temp:
        repo = Path(temp) / "seed"
        repo.mkdir()
        base = commit_history(repo, history)
        git(repo, "bundle", "create", str(TASK / "seed.bundle"), "--all")
        write_variants(repo)
    task_file = TASK / "task.json"
    task = json.loads(task_file.read_bytes())
    task["base"] = base
    task_file.write_text(json.dumps(task, indent=2) + "\n")
    print(base)


if __name__ == "__main__":
    main(*sys.argv[1:])
