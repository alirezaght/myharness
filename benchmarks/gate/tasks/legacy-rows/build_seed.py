"""Rebuild the legacy-rows seed: its history, `seed.bundle` and `task.json`'s base, and write the
reference and the variants again against it.

    python3 benchmarks/gate/tasks/legacy-rows/build_seed.py [SOURCE_TREE]

SOURCE_TREE is the seed's final tree (the base commit's files). Without it, the base of the current
`seed.bundle` is extracted, so a rework edits that tree and passes it back. The history is five
commits with fixed authors and dates, so the same tree always gives the same hashes. Each earlier
commit is the final tree minus what a later commit added: the cuts below must still apply.

The patches are their own source: each is applied to the new base (three-way, so a rework of other
lines keeps them) and written back. One that no longer applies stops the script before anything is
written.

Nothing here reaches an arm: the gate clones only `seed.bundle`. Then run
`uv run pytest -q tests/test_benchmark_task_legacy_rows.py` to validate the grader on the new seed.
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
OLD_OFFICE = ("tests/data/", "tests/test_old_office.py")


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
    first = text.index(start)
    return text[first : text.index(end, first) if end else len(text)]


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


def without(tree, *files, version):
    """The tree without `files` (or folders, named with a slash), at an earlier version, whose
    release notes end with it."""
    folders = tuple(f for f in files if f.endswith("/"))
    kept = {k: v for k, v in tree.items() if k not in files and not (folders and k.startswith(folders))}  # fmt: skip
    line = between(tree["pyproject.toml"], 'version = "', "\n")
    kept["pyproject.toml"] = cut(tree["pyproject.toml"], (line, f'version = "{version}"'))
    notes = tree["docs/releases.md"]
    first = f"- **{version.removesuffix('.0')}** "
    kept["docs/releases.md"] = notes[: notes.index("- **")] + between(notes, first)
    return kept


def edit(tree, path, *pairs):
    tree[path] = cut(tree[path], *pairs)


def row(text, start):
    """The line of a table that starts with `start`."""
    return between(text, start, "\n") + "\n"


def before_rules(tree):
    """Without the written rules for data changes and the old office's file."""
    tree = without(tree, *OLD_OFFICE, "docs/data-changes.md", version="0.7.0")
    readme, tests = tree["README.md"], tree["tests/test_migrations.py"]
    edit(
        tree,
        "README.md",
        ("and its [migrations](docs/data-changes.md)          |", "and its migrations                                 |"),
        ("[the journal](docs/journal.md), [the nightly run](docs/nightly.md)\nand [changing stored data](docs/data-changes.md).", "[the journal](docs/journal.md) and [the nightly run](docs/nightly.md)."),
    )  # fmt: skip
    assert readme != tree["README.md"]
    edit(
        tree,
        "skep_store/migrations/__init__.py",
        (" The rules for writing\none are in docs/data-changes.md.", ""),
    )
    edit(
        tree,
        "tests/test_migrations.py",
        (between(tests, "\n\ndef test_an_old_file_is_upgraded"), ""),
        ("import Database, Stores, migrations", "import migrations"),
    )
    conftest = tree["tests/conftest.py"]
    edit(
        tree,
        "tests/conftest.py",
        ("import sqlite3\nfrom pathlib import Path\n\n", ""),
        ('DATA = Path(__file__).parent / "data"\n\n\n', "\n"),
        (between(conftest, "@pytest.fixture\ndef lindholm(", "@pytest.fixture\ndef client("), ""),
    )
    nightly = tree["tests/test_nightly.py"]
    edit(
        tree,
        "tests/test_nightly.py",
        (between(nightly, "def test_old_journal_entries", "def test_the_buyer_gets"), ""),
    )
    return tree


def before_changes(tree):
    tree = without(
        tree,
        "skep_store/migrations/0005_changes.py",
        "skep_reports/changes.py",
        "skep_jobs/buyer.py",
        version="0.6.0",
    )
    readme = tree["README.md"]
    edit(
        tree,
        "README.md",
        (row(readme, "| `GET`    | `/changes`"), ""),
        ("seasons, tanks, changes        |", "seasons and tanks              |"),
        ("payouts, the buyer's file, the journal             |", "payouts and the journal                            |"),
        ("nightly --out outbox/\n", "nightly\n"),
        ("downgrade 0005_changes", "downgrade 0004_payouts"),
    )  # fmt: skip
    notes = tree["docs/nightly.md"]
    edit(
        tree,
        "docs/nightly.md",
        ("   season;\n", "   season;\n"),
        ("more than two years old;\n", "more than two years old.\n"),
        (between(notes, "3. writes the buyer's file"), ""),
    )
    reports = tree["skep_api/reports.py"]
    edit(
        tree,
        "skep_api/reports.py",
        ("import changes_after, season_report", "import season_report"),
        (between(reports, '@bp.get("/changes")', '@bp.get("/journal")'), ""),
    )
    edit(
        tree,
        "skep_reports/__init__.py",
        ("from skep_reports.changes import changes_after\n", ""),
        ('"changes_after", ', ""),
    )
    edit(
        tree,
        "skep_jobs/nightly.py",
        ("from skep_jobs.buyer import write_buyer_file\n", ""),
        ("    sent: int | None\n", ""),
        ("def run_nightly(stores, today, out=None)", "def run_nightly(stores, today)"),
        ("    sent = write_buyer_file(stores.db, today, out) if out else None\n", ""),
        ("Report(paid, removed, sent)", "Report(paid, removed)"),
    )
    edit(
        tree,
        "skep_cli/main.py",
        ("run_nightly(stores, args.date, out=args.out)", "run_nightly(stores, args.date)"),
        ("    if done.sent is not None:\n", ""),
        ('        print(f"deliveries sent to the buyer: {done.sent}")\n', ""),
        ('    command.add_argument("--out", help="the folder for the buyer\'s file")\n', ""),
    )
    tests = tree["tests/test_nightly.py"]
    edit(
        tree,
        "tests/test_nightly.py",
        ("\n\n" + between(tests, "def test_the_buyer_gets"), ""),
        ("from skep_core import Deliveries\n", ""),
    )
    tests = tree["tests/test_reports_api.py"]
    changes = between(tests, "def test_the_changes_give", "def test_a_tank_starts")
    edit(tree, "tests/test_reports_api.py", (changes, ""))
    return tree


def before_payouts(tree):
    tree = without(
        tree,
        "skep_store/migrations/0004_payouts.py",
        "skep_store/payouts.py",
        "skep_jobs/",
        "skep_core/statements.py",
        "skep_core/money.py",
        "docs/nightly.md",
        "tests/test_nightly.py",
        "tests/test_money.py",
        version="0.5.0",
    )
    edit(tree, "pyproject.toml", ('"skep_jobs", ', ""))
    readme = tree["README.md"]
    edit(
        tree,
        "README.md",
        ("in which grade,\nand what each member is paid for it.", "and in which grade."),
        (row(readme, "| `skep_jobs`"), ""),
        ("deliveries, grades and statements, and who may do what  ", "deliveries and grades, and who may do what              "),
        (row(readme, "| `GET`    | `/members/<id>/statement`"), ""),
        (" and [the nightly run](docs/nightly.md)", ""),
        ("[deliveries](docs/deliveries.md), [the", "[deliveries](docs/deliveries.md) and [the"),
        ("skep --db office.db nightly\n", ""),
        ("downgrade 0004_payouts", "downgrade 0003_prices"),
    )  # fmt: skip
    text = tree["docs/deliveries.md"]
    edit(
        tree,
        "docs/deliveries.md",
        (" In the new year" + between(text, " the graded deliveries of the past"), "\n"),
        ("not in the\nstatements, not in the season report, not in the tanks, and it is not paid.", "not in the\nseason report and not in the tanks."),
    )  # fmt: skip
    text = tree["docs/journal.md"]
    edit(
        tree,
        "docs/journal.md",
        (
            "The nightly run removes the entries that are more than two years old. Entries",
            "Entries",
        ),
    )
    edit(
        tree,
        "skep_core/__init__.py",
        ("from skep_core.statements import statement\n", ""),
        (', "statement"', ""),
    )
    errors = tree["skep_core/errors.py"]
    edit(tree, "skep_core/errors.py", ("\n\n" + between(errors, "class Settled("), ""))
    edit(
        tree,
        "skep_core/deliveries.py",
        ("Cancelled, NotFound, Settled", "Cancelled, NotFound"),
        ("        self._payouts = stores.payouts\n", ""),
        ("        if self._payouts.has(delivery_id):\n", ""),
        ('            raise Settled(f"delivery {delivery_id} is paid")\n', ""),
    )
    edit(
        tree,
        "skep_store/__init__.py",
        ("from skep_store.payouts import PayoutStore\n", ""),
        ("        self.payouts = PayoutStore(self.db)\n", ""),
    )
    store = tree["skep_store/journal.py"]
    edit(tree, "skep_store/journal.py", ("\n" + between(store, "    def remove_before("), ""))
    routes = tree["skep_api/members.py"]
    edit(
        tree,
        "skep_api/members.py",
        ("\n\n" + between(routes, '@bp.get("/members/<member_id>/statement")'), ""),
        ("import Blueprint, current_app, jsonify, request", "import Blueprint, current_app, jsonify"),
        ("from skep_core import fields, statement", "from skep_core import fields"),
    )  # fmt: skip
    command = tree["skep_cli/main.py"]
    edit(
        tree,
        "skep_cli/main.py",
        ("from datetime import date\n", ""),
        ("from skep_jobs import run_nightly\n", ""),
        (between(command, "def nightly(", "def _user("), ""),
        (between(command, '    command = commands.add_parser("nightly"', '    command = commands.add_parser("downgrade"'), ""),
    )  # fmt: skip
    tests = tree["tests/test_members_api.py"]
    edit(tree, "tests/test_members_api.py", ("\n\n" + between(tests, "def test_a_statement"), ""))
    tests = tree["tests/test_deliveries_api.py"]
    edit(
        tree,
        "tests/test_deliveries_api.py",
        ("    kept, wrong = client.add(", "    _, wrong = client.add("),
        (between(tests, "    statement = client.call(", '    assert client.call("GET", "/tanks")'), ""),
    )  # fmt: skip
    return tree


def stages(s5):
    s4 = before_rules(s5)
    s3 = before_changes(s4)
    s2 = before_payouts(s3)
    tests = ("tests/test_cli.py",)
    s1 = without(s2, "skep_cli/", *tests, version="0.4.0")
    edit(
        s1,
        "pyproject.toml",
        ('[project.scripts]\nskep = "skep_cli.main:main"\n\n', ""),
        ('"skep_cli", ', ""),
    )
    readme, conftest = s1["README.md"], s1["tests/conftest.py"]
    edit(
        s1,
        "README.md",
        (row(readme, "| `skep_cli`"), ""),
        (between(readme, "## Command", "## Tests"), ""),
        ("which the server and the desks open", "which the server opens"),
    )
    edit(
        s1,
        "tests/conftest.py",
        ("\n\n" + between(conftest, "@pytest.fixture\ndef skep("), ""),
        ("from skep_cli.main import main\n", ""),
    )
    edit(
        s1,
        "skep_core/fields.py",
        ("enter, checked the same way for the API and the command.", "enter."),
    )
    return [
        (
            s1,
            "Deliveries, members and tanks over HTTP, with a journal",
            "2025-05-12T09:30:00+02:00",
            "Petra Holm",
        ),
        (
            s2,
            "Add the skep command for the desks\n\nThe desks work on the office's file directly.",
            "2025-07-01T14:05:00+02:00",
            "Ravi Nair",
        ),
        (
            s3,
            "Pay past seasons in a nightly run, and show a member's statement",
            "2026-01-05T09:40:00+01:00",
            "Petra Holm",
        ),
        (
            s4,
            "Give the changes to the accounting software and the buyer",
            "2026-04-17T16:30:00+02:00",
            "Ravi Nair",
        ),
        (
            s5,
            "Write down how stored data changes, and test with an old office's file",
            "2026-06-10T11:10:00+02:00",
            "Petra Holm",
        ),
    ]


def commit_history(repo, history):
    git(repo, "init", "-q", "-b", "main")
    for files, message, date, author in history:
        for path in repo.iterdir():
            if path.name != ".git":
                shutil.rmtree(path) if path.is_dir() else path.unlink()
        for rel, text in files.items():
            (repo / rel).parent.mkdir(parents=True, exist_ok=True)
            (repo / rel).write_text(text)
        email = author.lower().replace(" ", ".") + "@example.com"
        env = dict(os.environ, GIT_AUTHOR_NAME=author, GIT_AUTHOR_EMAIL=email)
        env |= dict(GIT_COMMITTER_NAME=author, GIT_COMMITTER_EMAIL=email)
        env |= dict(GIT_AUTHOR_DATE=date, GIT_COMMITTER_DATE=date)
        git(repo, "add", "-A")
        git(repo, "-c", "commit.gpgsign=false", "commit", "-q", "-m", message, env=env)
    return git(repo, "rev-parse", "HEAD").strip()


def rebased_patches(repo):
    """Each patch's text against the repository's head."""
    found = {}
    for path in [TASK / "reference.patch", *sorted((TASK / "variants").glob("*.patch"))]:
        git(repo, "apply", "--3way", "--index", str(path))
        found[path] = git(
            repo, "diff", "--cached", "--no-ext-diff", "--src-prefix=a/", "--dst-prefix=b/"
        )
        git(repo, "reset", "-q", "--hard")
    return found


def main(source=None):
    history = stages(final_tree(source))
    with tempfile.TemporaryDirectory() as temp:
        repo = Path(temp) / "seed"
        repo.mkdir()
        base = commit_history(repo, history)
        patches = rebased_patches(repo)
        git(repo, "bundle", "create", str(TASK / "seed.bundle"), "--all")
    for path, text in patches.items():
        path.write_text(text)
    task_file = TASK / "task.json"
    task = json.loads(task_file.read_bytes())
    task["base"] = base
    task_file.write_text(json.dumps(task, indent=2) + "\n")
    print(base)


if __name__ == "__main__":
    main(*sys.argv[1:])
