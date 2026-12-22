"""Rebuild the multi-package-feature seed: its history, `seed.bundle` and `task.json`'s base, and
write the reference and the variants again against it.

    python3 benchmarks/gate/tasks/multi-package-feature/build_seed.py [SOURCE_TREE]

SOURCE_TREE is the seed's final tree (the base commit's files). Without it, the base of the current
`seed.bundle` is extracted, so a rework edits that tree and passes it back. The history is five
commits with fixed authors and dates, so the same tree always gives the same hashes. Each earlier
commit is the final tree minus what a later commit added: the cuts below must still apply.

The patches are their own source: each is applied to the new base (three-way, so a rework of other
lines keeps them) and written back. One that no longer applies stops the script before anything is
written.

Nothing here reaches an arm: the gate clones only `seed.bundle`. Then run
`uv run pytest -q tests/test_benchmark_task_multi_package_feature.py` to validate the grader on the
new seed.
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
RECORDS = "casefile_core/records.py"
STORE = "casefile_store/records.py"
ROUTES = "casefile_api/records.py"
COMMAND = "casefile_cli/main.py"
PERMISSIONS = "casefile_core/permissions.py"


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
    """The tree without `files` (or folders, named with a slash), at an earlier version."""
    kept = {k: v for k, v in tree.items() if k not in files and not k.startswith(
        tuple(f for f in files if f.endswith("/")) or ("\0",)
    )}  # fmt: skip
    line = between(tree["pyproject.toml"], 'version = "', "\n")
    kept["pyproject.toml"] = cut(tree["pyproject.toml"], (line, f'version = "{version}"'))
    return kept


def row(readme, start):
    """The line of the README's table that starts with `start`."""
    return between(readme, start, "\n") + "\n"


def before_merge(tree):
    tree = without(tree, "tests/test_merge.py", version="0.4.0")
    readme, cases = tree["README.md"], tree["casefile_core/cases.py"]
    tree["README.md"] = cut(readme, (row(readme, "| `POST`   | `/cases/<id>/merge`"), ""))
    tree["casefile_core/cases.py"] = cut(
        cases,
        ("import Invalid, NotFound", "import NotFound"),
        ("        self._records = stores.records\n", ""),
        (between(cases, "    def merge(", "    def _existing("), ""),
    )
    tree[PERMISSIONS] = cut(tree[PERMISSIONS], ('"merge", ', ""))
    store = tree["casefile_store/cases.py"]
    tree["casefile_store/cases.py"] = cut(store, (between(store, "\n    def remove("), ""))
    tree[STORE] = cut(
        tree[STORE], (between(tree[STORE], "    def move_all(", "    def trash("), "")
    )
    routes = tree["casefile_api/cases.py"]
    merge = between(routes, '\n\n\n@bp.post("/cases/<case_id>/merge")')
    tree["casefile_api/cases.py"] = cut(routes, (merge, "\n"))
    return tree


def before_tags(tree):
    tree = without(tree, "tests/test_tags.py", version="0.3.0")
    readme = tree["README.md"]
    tree["README.md"] = cut(readme, (row(readme, "| `POST`   | `/tags/rename`"), ""))
    tree[RECORDS] = cut(
        tree[RECORDS], (between(tree[RECORDS], "    def rename_tag(", "    def _trash("), "")
    )
    tree[PERMISSIONS] = cut(tree[PERMISSIONS], ('"rename_tag", ', ""))
    tree[STORE] = cut(
        tree[STORE], (between(tree[STORE], "    def rename_tag(", "    def _select("), "")
    )
    tree[ROUTES] = cut(
        tree[ROUTES], (between(tree[ROUTES], '\n\n\n@bp.post("/tags/rename")'), "\n")
    )
    return tree


def before_nightly(tree):
    tree = without(tree, "casefile_jobs/", "tests/test_nightly.py", version="0.2.0")
    tree["pyproject.toml"] = cut(tree["pyproject.toml"], ('"casefile_jobs", ', ""))
    readme = tree["README.md"]
    tree["README.md"] = cut(
        readme,
        (row(readme, "| `casefile_jobs`"), ""),
        ("which the API, the nightly run and the command share", "which the API and the command share"),
        (between(readme, "## Nightly run", "## Command"), ""),
        ("casefile --db office.db nightly\n", ""),
    )  # fmt: skip
    retention = tree["casefile_core/retention.py"]
    tree["casefile_core/retention.py"] = cut(
        retention,
        ("import date, timedelta", "import date"),
        ("TRASH_DAYS = 30\nCONTACT_YEARS = 2\n", ""),
        (between(retention, "\n\n\ndef trash_cutoff("), "\n"),
    )
    store = tree[STORE]
    tree[STORE] = cut(
        store,
        (
            between(store, "    def trashed(", "    def destroy("),
            "    def trashed(self):\n"
            '        """The records in the trash, longest there first."""\n'
            '        return self._select("WHERE trashed_at IS NOT NULL ORDER BY trashed_at, id")\n\n',
        ),
        (between(store, "    def clear_contacts(", "    def _select("), ""),
    )
    command = tree[COMMAND]
    tree[COMMAND] = cut(
        command,
        ("from datetime import date\n", ""),
        ("from casefile_jobs import run_nightly\nfrom casefile_jobs.nightly import BATCH\n", ""),
        (between(command, "def nightly(", "def _user("), ""),
        (between(command, '    command = commands.add_parser("nightly"', "    return root"), ""),
        ('run=import_file)\n\n', "run=import_file)\n"),
    )  # fmt: skip
    tests = tree["tests/test_retention.py"]
    tree["tests/test_retention.py"] = cut(
        tests,
        ("from datetime import date\n\n", ""),
        (between(tests, "\n\n\ndef test_cutoffs("), "\n"),
    )
    tests = tree["tests/test_cli.py"]
    tree["tests/test_cli.py"] = cut(tests, (between(tests, "\n\n\ndef test_nightly("), "\n"))
    return tree


def before_command(tree):
    tree = without(tree, "casefile_cli/", "tests/test_cli.py", version="0.1.0")
    tree["pyproject.toml"] = cut(
        tree["pyproject.toml"],
        ('[project.scripts]\ncasefile = "casefile_cli.main:main"\n\n', ""),
        (', "casefile_cli"', ""),
    )
    readme = tree["README.md"]
    tree["README.md"] = cut(
        readme,
        (row(readme, "| `casefile_cli`"), ""),
        (between(readme, "An office has one", "## Users"), "An office has one database file.\n\n"),
        (between(readme, "## Command", "## Tests"), ""),
    )
    tree["casefile_core/fields.py"] = cut(
        tree["casefile_core/fields.py"],
        ("checked the same way for the API and for imports.", "checked."),
    )
    return tree


def stages(s5):
    s4 = before_merge(s5)
    s3 = before_tags(s4)
    s2 = before_nightly(s3)
    s1 = before_command(s2)
    return [
        (
            s1,
            "Records API over sqlite, with cases, tags and a trash",
            "2026-05-11T10:20:00+02:00",
            "Ines Falk",
        ),
        (
            s2,
            "Add the casefile command and the CSV import\n\n"
            "Offices bring their records from other systems as CSV files, often more than once.",
            "2026-06-23T14:05:00+02:00",
            "Marek Dolan",
        ),
        (
            s3,
            "Destroy expired and trashed records in a nightly run\n\n"
            "Contacts are cleared after two years, as the offices' privacy notice says.",
            "2026-08-04T09:40:00+02:00",
            "Ines Falk",
        ),
        (
            s4,
            "Rename a tag on every record",
            "2026-09-17T16:30:00+02:00",
            "Yuki Sato",
        ),
        (
            s5,
            "Merge a case into another one",
            "2026-11-05T11:10:00+01:00",
            "Marek Dolan",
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
