"""The governed context graph: what it selects, what it never reads, how it stays fresh, and what
earlier tasks teach later ones."""

import subprocess
import textwrap

import pytest

from harness.core import context
from harness.core.store import Store

SHOP = textwrap.dedent('''\
    from threading import Lock

    from flask import Flask, jsonify


    def _quantity(value, low, high):
        """Validate an integer quantity."""
        if type(value) is not int or not low <= value <= high:
            raise ValueError("quantity out of range")
        return value


    def create_app():
        app = Flask(__name__)
        stock = {}
        lock = Lock()

        @app.patch("/items/<int:item_id>/quantity")
        def adjust(item_id):
            delta = _quantity(1, -10, 10)
            with lock:
                stock[item_id] = stock.get(item_id, 0) + delta
            return jsonify(stock)

        @app.get("/items")
        def listing():
            with lock:
                return jsonify(stock)

        return app


    def unrelated_report():
        return "weekly totals"
''')

TESTS = textwrap.dedent("""\
    from shop import create_app, _quantity


    def test_adjust_route(client):
        assert client.patch(f"/items/{1}/quantity").status_code == 200


    def test_quantity_bounds():
        assert _quantity(3, 0, 5) == 3


    def test_listing():
        assert create_app()
""")


def git(repo, *argv):
    return subprocess.check_output(["git", *argv], cwd=repo, text=True).strip()


@pytest.fixture
def repo(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    r = tmp_path / "r"
    r.mkdir()
    git(r, "init", "-q", "-b", "main")
    git(r, "config", "user.name", "t")
    git(r, "config", "user.email", "t@t")
    (r / "shop.py").write_text(SHOP)
    (r / "tests").mkdir()
    (r / "tests/test_shop.py").write_text(TESTS)
    # never read: secrets and vendored code, even when they match the request
    (r / ".env").write_text("QUANTITY_TOKEN=abc\n")
    (r / "secrets_quantity.py").write_text("def quantity_secret():\n    return 'hunter2'\n")
    (r / "vendor").mkdir()
    (r / "vendor/quantity_lib.py").write_text("def quantity_vendor():\n    pass\n")
    for folder in ("secrets", "config/credentials", "third-party"):
        (r / folder).mkdir(parents=True)
        (r / folder / "quantity_store.py").write_text(
            "def quantity_hidden():\n    return 'prod-key'\n"
        )
    git(r, "add", "-A")
    git(r, "commit", "-qm", "seed")
    return r


def test_writer_packet_cites_the_related_code_and_its_tests_and_nothing_private(repo):
    store = Store(repo)
    head = git(repo, "rev-parse", "HEAD")
    text, stats = context.writer_packet(
        store, repo, head, "Reject a quantity adjustment above 10 for an item."
    )
    assert text.startswith(f"## Repository context from Harness (commit {head[:10]})")
    # the route handler and the validator it calls, cited at their lines
    assert "shop.py:18 `def adjust(item_id):`" in text  # cited from its decorator
    assert "shop.py:6 `def _quantity(value, low, high):` — Validate an integer quantity." in text
    # tests linked by a direct call and by requesting the handler's route
    assert "tests/test_shop.py:8 test_quantity_bounds" in text
    assert "tests/test_shop.py:4 test_adjust_route" in text
    assert "unrelated_report" not in text
    for private in (
        "hunter2",
        "quantity_secret",
        "QUANTITY_TOKEN",
        "quantity_vendor",
        "quantity_hidden",
        "prod-key",
    ):
        assert private not in text
    assert stats["symbols"] >= 2 and stats["tests"] >= 2


def test_reviewer_packet_shows_what_the_diff_relies_on_but_does_not_show(repo):
    store = Store(repo)
    base = git(repo, "rev-parse", "HEAD")
    (repo / "shop.py").write_text(
        SHOP.replace(
            "    return app\n",
            """    @app.post("/transfers")
    def transfer():
        amount = _quantity(2, 1, 1000)
        with lock:
            stock[1] = stock.get(1, 0) - amount
        return jsonify(stock)

    return app
""",
        )
    )
    git(repo, "commit", "-qam", "transfer")
    text, stats = context.reviewer_packet(store, repo, base, git(repo, "rev-parse", "HEAD"))
    # the lock and the store the new handler shares with the existing handlers
    assert "shop.py:16 `lock = Lock()` (in create_app; used by create_app.transfer" in text
    assert "also used by create_app.adjust (shop.py:18), create_app.listing (shop.py:25)" in text
    assert "shop.py:15 `stock = {}`" in text
    # the validator the diff calls, with its body, since the reviewer cannot open files
    assert "Definitions the changed code calls" in text and "raise ValueError" in text
    # an unchanged enclosing function is not reported as changed code
    assert "test_listing" not in text
    assert stats["relied"] == 1


def test_facts_are_cached_by_blob_and_a_changed_file_is_read_again(repo):
    store = Store(repo)
    first = context.Graph(store, repo, git(repo, "rev-parse", "HEAD"))
    assert first.parsed == 2  # shop.py and the test file; secrets and vendor are never read
    (repo / "shop.py").write_text(SHOP + "\n\ndef restock(item):\n    return item\n")
    git(repo, "commit", "-qam", "restock")
    second = context.Graph(store, repo, git(repo, "rev-parse", "HEAD"))
    assert second.parsed == 1
    assert "restock" in second.by_name


def test_packets_stay_within_their_budget(repo):
    store = Store(repo)
    many = "".join(f"def quantity_rule_{i}(item):\n    return item\n\n" for i in range(400))
    (repo / "rules.py").write_text(many)
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "rules")
    text, stats = context.writer_packet(
        store, repo, git(repo, "rev-parse", "HEAD"), "quantity rule item", budget=1500
    )
    assert 0 < len(text) <= 1500 and stats["chars"] == len(text)


def test_memory_from_one_task_reaches_the_next_and_is_labelled_when_stale(repo):
    store = Store(repo)
    base = git(repo, "rev-parse", "HEAD")
    first = store.create("Make adjust reject deltas above 10.")
    store.amend(first, "Deltas of exactly 10 are allowed.")
    (repo / "shop.py").write_text(SHOP.replace("-10, 10", "-10, 9"))
    git(repo, "commit", "-qam", "first")
    commit = git(repo, "rev-parse", "HEAD")
    result = dict(
        status="approved",
        commit=commit,
        files=["shop.py"],
        open_findings=["shop.py:20: the bound 9 rejects a delta of 10"],
    )
    raised = [
        ("mutants", "shop.py:8: the delivered tests still pass when the bound becomes 6.", None),
        ("reviewer", "shop.py:20: the bound 9 rejects a delta of 10", "requirement"),
    ]
    written = context.remember(store, repo, first, store.get(first)["spec"], result, raised)
    assert written == 4  # the change, one decision, two findings

    later = store.create("Change the quantity adjustment limit.")
    text, stats = context.writer_packet(store, repo, commit, store.get(later)["spec"], later)
    assert f"[decision, developer, agreed, task {first}] Deltas of exactly 10 are allowed." in text
    # a reviewer finding keeps its kind; a mutant has none
    assert f"[finding, reviewer, open, task {first}] requirement: shop.py:20: the bound 9" in text
    assert f"[finding, mutants, resolved, task {first}] shop.py:8:" in text
    assert "file changed since" not in text and stats["memory"] == 4
    # a task never gets its own memory back
    own, _ = context.writer_packet(store, repo, commit, "quantity adjustment", first)
    assert f"task {first}" not in own

    (repo / "shop.py").write_text(SHOP)
    git(repo, "commit", "-qam", "revert")
    text, _ = context.writer_packet(store, repo, git(repo, "rev-parse", "HEAD"), "quantity", later)
    assert f"task {first}, file changed since] Deltas of exactly 10" in text
    assert base


def test_a_repository_without_related_code_gets_no_packet(repo):
    store = Store(repo)
    text, stats = context.writer_packet(
        store, repo, git(repo, "rev-parse", "HEAD"), "Translate the README into German."
    )
    assert text == "" and stats["chars"] == 0


def test_correction_prioritizes_current_helper_and_template_within_budget(repo):
    store = Store(repo)
    base = git(repo, "rev-parse", "HEAD")
    (repo / "view.astro").write_text("<section>\n  <button>Apply</button>\n</section>\n")
    (repo / "helper.py").write_text("def apply_filter(value):\n    return value\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "first")
    first = git(repo, "rev-parse", "HEAD")
    (repo / "helper.py").write_text("def apply_filter(value):\n    return value.strip()\n")
    git(repo, "commit", "-qam", "correction")
    final = git(repo, "rev-parse", "HEAD")
    (repo / "view.astro").write_text("UNCOMMITTED")
    concerns = [
        "view.astro:2 and helper.py:2 must agree",
        "view.astro:2",
        "vendor/quantity_lib.py:1 and secrets_quantity.py:1 and ../outside.py:3",
    ]
    text, stats = context.reviewer_packet(
        store, repo, base, final, since=first, concerns=concerns, budget=1800
    )
    assert text.count("<button>Apply</button>") == 1 and "return value.strip()" in text
    assert "def apply_filter(value)" in text and "view.astro:1-3" in text
    assert not any(token in text for token in ("UNCOMMITTED", "hunter2", "quantity_vendor"))
    assert 0 < stats["recheck_chars"] <= 720 and len(text) == stats["chars"] <= 1800
    tiny, _ = context.reviewer_packet(
        store, repo, base, final, since=first, concerns=concerns, budget=80
    )
    assert len(tiny) <= 80


def test_missing_or_ambiguous_correction_references_do_not_guess_a_package(repo):
    store = Store(repo)
    for package in ("orders", "billing"):
        (repo / package).mkdir()
        (repo / package / "rules.py").write_text(f"def apply_rule():\n    return '{package}'\n")
    (repo / "unchanged.astro").write_text("<button>Recalculate</button>\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "helpers")
    head = git(repo, "rev-parse", "HEAD")
    text, stats = context.reviewer_packet(
        store,
        repo,
        head,
        head,
        since=head,
        budget=1200,
        concerns=[
            "Inspect `apply_rule` in absent.py:2, unchanged.astro:1 and secrets_quantity.py:1"
        ],
    )
    assert "unverified" in text and "Recalculate" in text
    assert "hunter2" not in text and "rules.py" not in text
    assert 0 < stats["recheck_chars"] <= 480 and len(text) <= 1200
