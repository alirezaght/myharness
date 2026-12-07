"""The model-free slop check turns a captured diff into removal candidates: questions for the
reviewer, each cited at path:line. Every rule is shown on a realistic positive and a near miss."""

import subprocess
import textwrap

import pytest

from harness.core import slop
from harness.core.store import Store

ORDERS = textwrap.dedent("""\
    class Store:
        def __init__(self):
            self.items = {}

        def put(self, item):
            self.items[item.id] = item
            return item


    class Order:
        def __init__(self, order_id, lines):
            self.id = order_id
            self.lines = lines


    store = Store()
    HANDLERS = {}


    def handles(event):
        def add(handler):
            HANDLERS[event] = handler
            return handler

        return add


    def _round(value):
        return round(value, 2)


    def total(order):
        return _round(sum(price * qty for price, qty in order.lines))


    def checkout(order):
        if not order.lines:
            raise ValueError("empty order")
        store.put(order)
        return {"id": order.id, "total": total(order)}


    def place(order_id, lines):
        order = Order(order_id, lines)
        return checkout(order)


    def reorder(previous):
        return checkout(Order(previous.id + 1, previous.lines))


    def receipt(order):
        text = f"Order {order.id}: {total(order)}"
        if order.lines:
            text += " paid"
            text += "."
        return text
""")
CART = textwrap.dedent("""\
    export function cartCount(items: number[]): number {
      const count = items.length;
      return count;
    }
""")
TESTS = textwrap.dedent("""\
    from orders import place


    def test_place_totals_the_lines():
        assert place(1, [(2.0, 3)])["total"] == 6.0
""")


def git(repo, *argv):
    return subprocess.check_output(["git", *argv], cwd=repo, text=True).strip()


@pytest.fixture
def repo(tmp_path):
    r = tmp_path / "r"
    r.mkdir()
    git(r, "init", "-q", "-b", "main")
    git(r, "config", "user.name", "t")
    git(r, "config", "user.email", "t@t")
    (r / "orders.py").write_text(ORDERS)
    (r / "web").mkdir()
    (r / "web/cart.ts").write_text(CART)
    (r / "tests").mkdir()
    (r / "tests/test_orders.py").write_text(TESTS)
    git(r, "add", "-A")
    git(r, "commit", "-qm", "seed")
    return r


def change(r, files):
    base = git(r, "rev-parse", "HEAD")
    for path, text in files.items():
        (r / path).write_text(text)
    git(r, "add", "-A")
    git(r, "commit", "-qm", "change")
    return base, git(r, "rev-parse", "HEAD")


def found(repo, base, commit):
    return slop.candidates(Store(repo), repo, base, commit)


def by_symbol(cands):
    return {(c["kind"], c.get("symbol")) for c in cands}


def line_of(repo, path, text):
    rows = (repo / path).read_text().splitlines()
    return next(n for n, row in enumerate(rows, 1) if text in row)


def test_a_new_helper_with_one_caller_and_a_dead_one_are_candidates(repo):
    long_body = "".join(f"    step{i} = value + {i}\n" for i in range(16))
    orders = ORDERS.replace(
        "def total(order):\n    return _round(sum(price * qty for price, qty in order.lines))\n",
        "def _line_total(price, qty):\n"
        "    return price * qty\n\n\n"
        "def total(order):\n"
        "    return _round(sum(_line_total(price, qty) for price, qty in order.lines))\n\n\n"
        "def discount(order, rate):\n"
        "    return _round(total(order) * rate)\n\n\n"
        "def _label(order):\n"
        "    return f'#{order.id}'\n\n\n"
        f"def _audit(value):\n{long_body}    return value\n\n\n"
        # registered by its decorator, so it has no caller of its own and is not dead
        '@handles("refund")\n'
        "def on_refund(order):\n"
        "    order.lines = []\n"
        "    return order\n",
    )
    # `_label` has two callers and `_audit` is too long to inline: neither is an inline candidate
    orders = orders.replace('"id": order.id,', '"id": _label(order),').replace(
        'text = f"Order {order.id}: {total(order)}"',
        'text = f"Order {_label(order)}: {_audit(total(order))}"',
    )
    base, commit = change(repo, {"orders.py": orders})
    cands = found(repo, base, commit)
    single = [c for c in cands if c["kind"] == "single_use"]
    dead = [c for c in cands if c["kind"] == "dead_symbol"]
    assert [(c["symbol"], c["path"], c["line"]) for c in single] == [
        ("_line_total", "orders.py", line_of(repo, "orders.py", "def _line_total("))
    ]
    assert single[0]["text"] == "def _line_total(price, qty):"
    assert [(c["symbol"], c["line"]) for c in dead] == [
        ("discount", line_of(repo, "orders.py", "def discount("))
    ]
    # the evidence cites each line, and says how many it left out
    one = slop.evidence(cands, limit=1)
    assert one.count("orders.py:") == 1 and f"{len(cands) - 1} more" in one
    section = slop.reviewer_section(cands)
    assert section.startswith("## Removal candidates (Harness, from the diff)\n")
    assert "Each is a question for you, not a finding." in section
    assert f"orders.py:{dead[0]['line']}" in section and "def discount(order, rate):" in section


def test_a_function_that_only_forwards_to_an_existing_one_is_a_new_layer(repo):
    orders = ORDERS.replace(
        "    store.put(order)\n", "    save_item(order)\n    describe(order)\n    ship(order)\n"
    ).replace(
        "def place(",
        "def save_item(item):\n"
        "    return store.put(item)\n\n\n"
        "def describe(order):\n"
        "    text = receipt(order)\n"
        "    return text.upper()\n\n\n"
        "def ship(order):\n"
        "    return _pack(order)\n\n\n"
        "def _pack(order):\n"
        "    order.lines = sorted(order.lines)\n"
        "    return order\n\n\n"
        "class Receipt:\n"
        "    def __init__(self, order):\n"
        "        self.order = order\n\n\n"
        "def place(",
    )
    base, commit = change(repo, {"orders.py": orders})
    cands = found(repo, base, commit)
    layers = {(c["symbol"], c["line"]) for c in cands if c["kind"] == "new_layer"}
    assert layers == {
        ("save_item", line_of(repo, "orders.py", "def save_item(")),
        ("Receipt", line_of(repo, "orders.py", "class Receipt:")),
    }
    # a forwarder to code the change also adds is no new layer over existing code; a helper with
    # logic of its own, a dunder method and a forwarder already reported as a layer are not
    # inline or dead candidates
    assert by_symbol(cands) & {
        ("new_layer", "ship"),
        ("single_use", "ship"),
        ("single_use", "describe"),
        ("single_use", "save_item"),
        ("dead_symbol", "Receipt.__init__"),
    } == {("single_use", "ship"), ("single_use", "describe")}


def test_broad_catches_restating_comments_and_format_only_files(repo):
    seed = git(repo, "rev-parse", "HEAD")
    orders = ORDERS.replace(
        "    store.put(order)\n",
        "    try:\n"
        "        store.put(order)\n"
        "    except Exception:\n"
        "        pass\n"
        "    try:\n"
        "        order.id = int(order.id)\n"
        "    except:\n"
        "        order.id = 0\n"
        "    try:\n"
        "        order.lines[0]\n"
        "    except IndexError:\n"
        "        raise\n"
        "    count = 0\n"
        "    # increment the count\n"
        "    count += 1\n"
        "    # the store may hold a stale copy, so read it back before totalling\n"
        "    order = store.items[order.id]\n",
    )
    cart = CART.replace("  ", "    ") + "// totals are computed on the server\n"
    base, commit = change(repo, {"orders.py": orders, "web/cart.ts": cart})
    cands = found(repo, base, commit)
    at = {(c["kind"], c["path"], c["line"]) for c in cands}
    assert at == {
        ("broad_except", "orders.py", line_of(repo, "orders.py", "except Exception:")),
        ("broad_except", "orders.py", line_of(repo, "orders.py", "except:")),
        ("restating_comment", "orders.py", line_of(repo, "orders.py", "# increment the count")),
        ("format_only", "web/cart.ts", 2),
    }

    # a Python dedent that moves a statement out of its block is not formatting
    git(repo, "reset", "-q", "--hard", seed)
    dedent = ORDERS.replace('        text += "."\n', '    text += "."\n')
    base, commit = change(repo, {"orders.py": dedent})
    assert found(repo, base, commit) == []
    # while re-indenting the whole module is
    base, commit = change(repo, {"orders.py": dedent.replace("    ", "  ")})
    assert [(c["kind"], c["path"]) for c in found(repo, base, commit)] == [
        ("format_only", "orders.py")
    ]


def test_a_none_check_every_caller_already_rules_out(repo):
    check = ORDERS.replace(
        "def checkout(order):\n",
        "def checkout(order):\n    if order is None:\n        return None\n",
    )
    base, commit = change(repo, {"orders.py": check})
    cands = found(repo, base, commit)
    assert [(c["kind"], c["line"], c["text"], c["symbol"]) for c in cands] == [
        (
            "guaranteed_check",
            line_of(repo, "orders.py", "if order is None:"),
            "if order is None:",
            "checkout",
        )
    ]

    # one caller passing None or a value Harness cannot see, a call from module level, the
    # function passed on as a callback, or a check on a value the function assigned itself
    # leaves the check alone
    reassigned = ORDERS.replace(
        "def checkout(order):\n",
        "def checkout(order):\n"
        "    order = store.items.get(order.id)\n"
        "    if order is None:\n"
        "        return None\n",
    )
    for orders in (
        check + "\n\ndef retry(order_id):\n    return checkout(None)\n",
        check + "\n\ndef retry(order_id):\n    return checkout(store.items.get(order_id))\n",
        check + "\n\nRESULT = checkout(None)\n",
        check + "\n\ndef later(queue, order):\n    queue.submit(checkout, order)\n",
        reassigned,
        ORDERS.replace(
            "def checkout(order):\n",
            "def checkout(order):\n"
            "    for _ in range(2):\n"
            "        if order is None:\n"
            "            return None\n"
            "        order = store.items.get(order.id)\n",
        ),
    ):
        git(repo, "reset", "-q", "--hard", base)
        base2, commit2 = change(repo, {"orders.py": orders})
        assert "guaranteed_check" not in {c["kind"] for c in found(repo, base2, commit2)}


def test_a_none_check_with_a_caller_in_another_module(repo, monkeypatch):
    check = ORDERS.replace(
        "def checkout(order):\n",
        "def checkout(order):\n    if order is None:\n        return None\n",
    )
    # an import, a comment and an unrelated method of the same name are not uses of the function
    basket = "class Basket:\n    def checkout(self):\n        return self.lines\n"
    shop = textwrap.dedent("""\
        from orders import Order, checkout


        def buy(basket_id, lines):
            # checkout settles the order
            order = Order(basket_id, lines)
            return checkout(order)
    """)
    base, commit = change(repo, {"orders.py": check, "shop.py": shop, "basket.py": basket})
    checks = [c for c in found(repo, base, commit) if c["kind"] == "guaranteed_check"]
    assert [(c["path"], c["line"], c["symbol"]) for c in checks] == [
        ("orders.py", line_of(repo, "orders.py", "if order is None:"), "checkout")
    ]

    # a caller passing None through an aliased import or a module alias, in a function or at
    # module level, leaves the check alone
    for caller in (
        "from orders import checkout as co\n\n\ndef buy():\n    return co(None)\n",
        "from orders import checkout as co\n\nRESULT = co(None)\n",
        "import orders as o\n\n\ndef buy():\n    return o.checkout(None)\n",
        "import orders as o\n\nRESULT = o.checkout(None)\n",
    ):
        git(repo, "reset", "-q", "--hard", base)
        base2, commit2 = change(repo, {"orders.py": check, "shop.py": caller})
        assert "guaranteed_check" not in {c["kind"] for c in found(repo, base2, commit2)}
    git(repo, "reset", "-q", "--hard", commit)

    # when the search for other uses cannot finish, nothing is reported and nothing raises
    real = slop.git

    def slow(repo, *args, **kwargs):
        if args[0] == "grep":
            raise subprocess.TimeoutExpired(["git", *args], 120)
        return real(repo, *args, **kwargs)

    monkeypatch.setattr(slop, "git", slow)
    assert "guaranteed_check" not in {c["kind"] for c in found(repo, base, commit)}


def test_a_test_that_reaches_into_internals_is_a_candidate(repo):
    tests = TESTS.replace("from orders import place\n", "from orders import _round, place\n")
    tests = (
        "from unittest import mock\n\n"
        + tests
        + textwrap.dedent("""\


        def _lines():
            return [(1.0, 2)]


        def test_place_uses_the_given_lines():
            assert place(2, _lines())["total"] == 2.0


        def test_total_rounds_once():
            with mock.patch("orders._round", return_value=1) as rounded:
                assert place(3, [(1.0, 1)])["total"] == 1
            assert rounded.call_count == 1


        def test_round_keeps_cents():
            assert _round(1.234) == 1.23
    """)
    )
    base, commit = change(repo, {"tests/test_orders.py": tests})
    cands = found(repo, base, commit)
    path = "tests/test_orders.py"
    assert {(c["kind"], c["line"], c["symbol"]) for c in cands} == {
        ("internal_test", line_of(repo, path, "import _round, place"), "_round"),
        ("internal_test", line_of(repo, path, 'mock.patch("orders._round"'), "_round"),
        ("internal_test", line_of(repo, path, "assert _round(1.234)"), "_round"),
    }

    # a helper the test file defines itself is not an internal, even when the code under test
    # has a private name spelled the same
    git(repo, "reset", "-q", "--hard", base)
    own = TESTS + textwrap.dedent("""\


        def _round(value):
            return round(value, 2)


        def test_place_rounds_to_cents():
            assert place(4, [(1.005, 3)])["total"] == _round(3.015)
    """)
    base, commit = change(repo, {"tests/test_orders.py": own})
    assert found(repo, base, commit) == []


def test_a_docstring_on_a_new_private_helper_is_a_candidate(repo):
    orders = ORDERS.replace(
        "def place(",
        "def _tax(amount):\n"
        '    """Return the tax on the amount."""\n'
        "    return amount * 0.2\n\n\n"
        "def tax_report(order):\n"
        '    """A report finance files each quarter: one row per order."""\n'
        "    return [order.id, _tax(total(order))]\n\n\n"
        "def place(",
    )
    base, commit = change(repo, {"orders.py": orders})
    docs = [c for c in found(repo, base, commit) if c["kind"] == "private_docstring"]
    assert [(c["symbol"], c["line"], c["text"]) for c in docs] == [
        (
            "_tax",
            line_of(repo, "orders.py", "Return the tax"),
            '"""Return the tax on the amount."""',
        )
    ]


def test_broad_catches_in_each_language(repo):
    (repo / "src").mkdir()
    (repo / "lib").mkdir()
    java = textwrap.dedent("""\
        class Billing {
          void charge() {
            try { gateway.charge(); } catch (Exception e) { retry(); }
            try { gateway.refund(); } catch (IOException e) { retry(); }
          }
        }
    """)
    kotlin = textwrap.dedent("""\
        fun sync() {
            try { pull() } catch (e: Throwable) { log(e) }
            try { push() } catch (e: IOException) { log(e) }
        }
    """)
    script = textwrap.dedent("""\
        export async function load(api: Api): Promise<void> {
          await api.fetch().catch(() => {});
          await api.save().catch((e) => report(e));
          try {
            api.flush();
          } catch (e) {
          }
          try {
            api.close();
          } catch (e: unknown) {
            report(e);
          }
        }
    """)
    ruby = textwrap.dedent("""\
        def import_rows(rows)
          rows.each(&:save!)
        rescue => e
          nil
        end

        def import_one(row)
          row.save!
        rescue ActiveRecord::RecordInvalid => e
          report(e)
        end
    """)
    orders = ORDERS.replace(
        "class Store:",
        "from contextlib import suppress\n\n\nclass Store:",
    ).replace(
        "    store.put(order)\n",
        "    with suppress(Exception):\n"
        "        store.put(order)\n"
        "    with suppress(KeyError):\n"
        "        del store.items[order.id]\n",
    )
    files = {
        "src/Billing.java": java,
        "src/Sync.kt": kotlin,
        "web/load.ts": script,
        "lib/import.rb": ruby,
        "orders.py": orders,
    }
    base, commit = change(repo, files)
    broad = {
        (c["path"], c["line"]) for c in found(repo, base, commit) if c["kind"] == "broad_except"
    }
    assert broad == {
        ("src/Billing.java", 3),
        ("src/Sync.kt", 2),
        ("web/load.ts", 2),
        ("web/load.ts", 6),
        ("lib/import.rb", 3),
        ("orders.py", line_of(repo, "orders.py", "suppress(Exception)")),
    }


def test_a_moved_file_is_not_new_code(repo):
    seed = git(repo, "rev-parse", "HEAD")
    (repo / "pkg").mkdir()
    git(repo, "mv", "orders.py", "pkg/orders.py")
    git(repo, "commit", "-qm", "move")
    assert found(repo, seed, git(repo, "rev-parse", "HEAD")) == []
    # what a move adds is still reported, and the moved file is not a new one
    git(repo, "reset", "-q", "--hard", seed)
    (repo / "pkg").mkdir(exist_ok=True)
    git(repo, "mv", "orders.py", "pkg/orders.py")
    base, commit = change(repo, {"pkg/orders.py": ORDERS + "\n\ndef unused():\n    return 1\n"})
    assert [(c["kind"], c["path"], c["symbol"]) for c in found(repo, base, commit)] == [
        ("dead_symbol", "pkg/orders.py", "unused")
    ]


def test_deeply_nested_code_never_stops_the_check(repo):
    for terms in (1_000, 20_000):
        git(repo, "reset", "-q", "--hard", git(repo, "rev-list", "--max-parents=0", "HEAD"))
        deep = ORDERS.replace(
            "def checkout(order):\n",
            "WEIGHT = " + "+".join(["1"] * terms) + "\n\n\n"
            "def checkout(order):\n    if order is None:\n        return None\n",
        )
        base, commit = change(repo, {"orders.py": deep})
        kinds = {c["kind"] for c in found(repo, base, commit)}
        assert "format_only" not in kinds


def test_a_lean_fix_has_no_candidates(repo):
    lean = ORDERS.replace(
        'raise ValueError("empty order")', 'raise ValueError("an order needs at least one line")'
    )
    base, commit = change(repo, {"orders.py": lean})
    assert found(repo, base, commit) == []
    assert slop.reviewer_section([]) == ""


def test_typescript_diffs_are_checked_line_by_line(repo):
    seen = textwrap.dedent("""\
        let flag = false;

        export function markSeen(store: Storage): void {
          try {
            store.setItem("seen", "1");
          } catch (e) {}
          try {
            store.removeItem("draft");
          } catch (e) {
            report(e);
          }
          // set the flag
          flag = true;
          // the tab may close before the write lands, so keep a copy in memory
          cache.seen = true;
        }
    """)
    spec = 'import { markSeen } from "./seen";\n\ntest("marks", () => markSeen(localStorage));\n'
    base, commit = change(repo, {"web/seen.ts": seen, "web/seen.test.ts": spec})
    cands = found(repo, base, commit)
    assert {(c["kind"], c["line"]) for c in cands} == {
        ("new_file", 1),
        ("broad_except", 6),
        ("restating_comment", 12),
    }
    assert all(c["path"] == "web/seen.ts" for c in cands)
