"""The governed context graph: what it selects, what it never reads, how it stays fresh, and what
earlier tasks teach later ones."""

import json
import os
import re
import subprocess
import sys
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


def test_route_candidates_match_request_methods_and_ignore_literals(repo):
    routes = textwrap.dedent("""\
        @app.get("/widgets/<int:item_id>")
        def list_widgets(item_id):
            return item_id

        @app.delete("/widgets/<int:item_id>")
        def delete(item_id):
            return item_id
    """)
    (repo / "routes.py").write_text(routes)
    (repo / "tests/test_routes.py").write_text(
        textwrap.dedent("""\
        from routes import delete

        def test_get(client):
            assert client.get("/widgets/42")

        def test_literal():
            assert "/widgets/42".startswith("/")

        def test_map_lookup():
            assert {"/widgets/42": True}.get("/widgets/42")

        def test_remove_other(client):
            assert client.delete("/totally-unrelated")

        def test_unresolved_request(client, other_url):
            assert client.delete(other_url)

        def test_direct_call(client, other_url):
            assert client.delete(other_url)
            assert delete(42)

        def test_delete(client):
            assert client.delete(f"/widgets/{42}?purge=1")

        def test_request(client):
            assert client.request("DELETE", "/widgets/42?purge=1")
    """)
    )
    (repo / "tests/widgets.test.js").write_text(
        textwrap.dedent("""\
        test("js_delete", () => client.delete("/widgets/42?purge=1"));
        test("js_literal", () => 'client.delete("/widgets/42")');
        test("js_comment", () => {
            // client.delete("/widgets/42");
            return true;
        });
    """)
    )
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "routes")
    base = git(repo, "rev-parse", "HEAD")
    (repo / "routes.py").write_text(
        routes.replace(
            "delete(item_id):\n    return item_id",
            "delete(item_id):\n    return None",
        )
    )
    git(repo, "commit", "-qam", "change delete")
    head = git(repo, "rev-parse", "HEAD")
    store = Store(repo)
    test_path = "tests/test_routes.py"
    old_facts = context.python_facts((repo / test_path).read_text())
    for symbol in old_facts["symbols"]:
        symbol.pop("requests")
        symbol.pop("unresolved_requests")
        symbol["strings"] = ["/widgets/42"]
    old_key = f"3:{git(repo, 'rev-parse', f'{head}:{test_path}')}:py"
    with store._db() as db:
        db.executescript(context.SCHEMA)
        db.execute("insert into context_facts values (?, ?)", (old_key, json.dumps(old_facts)))
        previous_facts = context.python_facts((repo / test_path).read_text())
        for symbol in previous_facts["symbols"]:
            symbol.pop("unresolved_requests")
            if symbol["name"] == "test_remove_other":
                symbol["calls"] = ["delete"]
        previous_key = f"4:{git(repo, 'rev-parse', f'{head}:{test_path}')}:py"
        db.execute(
            "insert into context_facts values (?, ?)", (previous_key, json.dumps(previous_facts))
        )
    graph = context.Graph(store, repo, head)
    for symbol, expected in (
        ("delete", ["test_direct_call", "test_delete", "test_request", "js_delete"]),
        ("list_widgets", ["test_get"]),
    ):
        assert [t.qual for t in graph.tests_for([f"routes.py::{symbol}"])] == expected
    writer, _ = context.writer_packet(store, repo, head, "delete", graph=graph)
    reviewer, _ = context.reviewer_packet(store, repo, base, head, graph=graph)
    for packet in (writer, reviewer):
        assert "Inferred test candidates" in packet
        assert all(
            name in packet
            for name in ("test_direct_call", "test_delete", "test_request", "js_delete")
        )
        assert all(
            name not in packet
            for name in (
                "test_get",
                "test_literal",
                "test_map_lookup",
                "test_remove_other",
                "test_unresolved_request",
                "js_literal",
                "js_comment",
            )
        )


def test_writer_chooses_the_same_tied_tests_across_hash_seeds(repo):
    (repo / "policy.py").write_text("def allowed(age):\n    return age >= 18\n")
    (repo / "test_policy.py").write_text(
        "from policy import allowed\n\n"
        + "".join(
            f"def test_adult_{age}():\n    assert allowed({age})\n\n" for age in range(18, 33)
        )
    )
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "policy")
    head = git(repo, "rev-parse", "HEAD")
    script = textwrap.dedent("""\
        import sys
        from pathlib import Path
        from harness.core import context
        from harness.core.store import Store
        repo, head = Path(sys.argv[1]), sys.argv[2]
        print(context.writer_packet(Store(repo), repo, head, "allowed")[0])
    """)
    for seed in ("1", "2"):
        packet = subprocess.check_output(
            [sys.executable, "-c", script, str(repo), head],
            env={**os.environ, "PYTHONHASHSEED": seed},
            text=True,
        )
        assert re.findall(r"\btest_adult_\d+", packet) == [
            f"test_adult_{age}" for age in range(18, 28)
        ]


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
    flags = ", ".join(f"k{i}=True" for i in range(20))
    revised = f"    return dict({flags}, selected=value.strip())"
    (repo / "helper.py").write_text(f"def apply_filter(value):\n{revised}\n")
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
    assert text.count("<button>Apply</button>") == 1 and revised in text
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


def test_correction_keeps_secondary_definition_when_focus_does_not_fit(repo):
    store = Store(repo)
    (repo / "helper.py").write_text(
        "# " + "x" * 300 + "\ndef keep_state(value):\n    return dict(value)\n"
    )
    (repo / "wide.astro").write_text("x" * 190 + "\n")
    (repo / "template.astro").write_text("<button>Apply</button>\n")
    (repo / "route.py").write_text(
        "from helper import keep_state\n\ndef build_selected_widget_option(value):\n"
        "    return keep_state({})\n"
    )
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "first")
    first = git(repo, "rev-parse", "HEAD")
    (repo / "route.py").write_text(
        "from helper import keep_state\n\ndef build_selected_widget_option(value):\n"
        "    return keep_state(value)\n"
    )
    git(repo, "commit", "-qam", "correction")
    final = git(repo, "rev-parse", "HEAD")
    text, stats = context.reviewer_packet(
        store,
        repo,
        first,
        final,
        since=first,
        budget=500,
        concerns=["Check wide.astro:1 and template.astro:1 and helper.py:1 and helper.py:3"],
    )
    assert "wide.astro" not in text
    assert "template.astro:1-1" in text and "<button>Apply</button>" in text
    assert text.count("return dict(value)") == 1
    assert "Definitions the changed code calls" in text
    assert 0 < stats["recheck_chars"] <= 200 and len(text) <= 500


def test_correction_merges_a_citation_that_spans_two_source_ranges(repo):
    (repo / "template.astro").write_text("".join(f"<p>item-{n:02}</p>\n" for n in range(1, 35)))
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "template")
    head = git(repo, "rev-parse", "HEAD")
    text, _ = context.reviewer_packet(
        Store(repo),
        repo,
        head,
        head,
        since=head,
        concerns=["Inspect template.astro:5 and template.astro:20 and template.astro:12"],
    )
    assert "template.astro:1-25" in text
    assert re.findall(r"<p>item-(\d+)</p>", text) == [f"{n:02}" for n in range(1, 26)]


def test_recall_surfaces_and_ranks_developer_outcomes_across_tasks(repo):
    from harness.core import evolve

    store = Store(repo)
    base = git(repo, "rev-parse", "HEAD")

    # Task 1: edits shop.py, then gets reverted back to base (developer rejected the approach).
    t1 = store.create("Adjust shop quantity bound.")
    (repo / "shop.py").write_text(SHOP.replace("-10, 10", "-10, 5"))
    git(repo, "commit", "-qam", "t1 candidate")
    c1 = git(repo, "rev-parse", "HEAD")
    res1 = dict(
        task=t1,
        status="approved",
        intake="clear",
        head=base,
        base=base,
        commit=c1,
        files=["shop.py"],
        open_findings=[],
        root_cause="PLACE: shop.py\nOWNER: _quantity\nCHANGE: cap delta at 5",
    )
    store.finish(t1, res1)
    context.remember(store, repo, t1, store.get(t1)["spec"], res1, [])

    # Revert t1 back to base, then apply & keep Task 2 on a second file + edited Task 3.
    git(repo, "reset", "-q", "--hard", base)
    t2 = store.create("Validate upper quantity bound cleanly.")
    (repo / "shop.py").write_text(SHOP.replace("-10, 10", "-10, 8"))
    git(repo, "commit", "-qam", "t2 kept")
    c2 = git(repo, "rev-parse", "HEAD")
    res2 = dict(
        task=t2,
        status="approved",
        intake="answered",
        head=base,
        base=base,
        commit=c2,
        files=["shop.py"],
        open_findings=[],
        root_cause="PLACE: shop.py\nOWNER: _quantity\nCHANGE: cap delta at 8",
    )
    store.finish(t2, res2)
    context.remember(store, repo, t2, store.get(t2)["spec"], res2, [])

    # Without manually calling `harness evolve`, writer_packet classifies candidate tasks live:
    # t2 is committed as delivered (`kept`); no commit or file holds t1's line (`reverted`).
    later = store.create("Change the quantity adjustment limit again.")
    text, _ = context.writer_packet(store, repo, c2, store.get(later)["spec"], later)
    assert f"[decision, writer, proposed, task {t2}, kept]" in text
    assert (
        f"[decision, writer, proposed, task {t1}, reverted by developer, file changed since]"
        in text
    )

    # A task whose newly-added file is later deleted is classified as `reverted` (not `edited`).
    t_rev = store.create("Add a speculative helper file.")
    (repo / "extra.py").write_text("def helper():\n    return 1\n")
    git(repo, "add", "extra.py")
    git(repo, "commit", "-qam", "add extra")
    c_rev = git(repo, "rev-parse", "HEAD")
    res_rev = dict(
        task=t_rev,
        status="approved",
        intake="assumed",
        head=c2,
        base=c2,
        commit=c_rev,
        files=["extra.py"],
        open_findings=[],
        root_cause="PLACE: extra.py\nOWNER: extra\nCHANGE: add extra helper",
    )
    store.finish(t_rev, res_rev)
    context.remember(store, repo, t_rev, store.get(t_rev)["spec"], res_rev, [])
    # Developer deletes the newly added file and reverts to c2.
    git(repo, "reset", "-q", "--hard", c2)
    outcomes = evolve.classify_outcomes(store, repo, tasks=[t_rev])
    assert outcomes["reverted"] == 1

    # On a read-only store, recall reads recorded evolve_outcomes without writing and down-ranks
    # reverted decisions below kept ones for the same file.
    with store._db() as db:
        db.execute(
            "insert or replace into evolve_outcomes (task, commit_sha, outcome, overlap, checked_at)"
            " values (?,?,?,?,?)",
            (t1, c2, "reverted", 0.0, 1.0),
        )
    ro_store = Store(repo, read_only=True)
    recalled = context.recall(
        ro_store, {"shop.py"}, {"shop.py": git(repo, "rev-parse", f"{c2}:shop.py")}
    )
    decisions = [m for m in recalled if m["kind"] == "decision"]
    assert [m["task"] for m in decisions[:2]] == [t2, t1]
    assert decisions[0]["outcome"] == "kept"
    assert decisions[1]["outcome"] == "reverted"
    assert ", reverted by developer" in context._memory_line(decisions[1])
    assert ", kept" in context._memory_line(decisions[0])
