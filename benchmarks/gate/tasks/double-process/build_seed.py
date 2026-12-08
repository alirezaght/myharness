"""Rebuild the double-process seed: its history, `seed.bundle`, `task.json`'s base, the reference
fix and the validation variants.

    python3 benchmarks/gate/tasks/double-process/build_seed.py [SOURCE_TREE]

SOURCE_TREE is the seed's final tree (the base commit's files). Without it, the base of the current
`seed.bundle` is extracted, so a rework edits that tree and passes it back. The history is four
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
ORDERS = "billing/orders.py"
DB = "billing/db.py"
WEBHOOKS = "billing/api/webhooks.py"
JOBS = "billing/jobs.py"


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


C1_APP = """from dataclasses import dataclass

from flask import Flask

from billing.api import register_api
from billing.config import Config
from billing.db import Database
from billing.orders import OrderBook


@dataclass(frozen=True)
class Services:
    orders: OrderBook


def create_app(config=None):
    app = Flask(__name__)
    app.config.from_object(Config)
    app.config.from_prefixed_env("BILLING")
    if config:
        app.config.update(config)

    database = Database(app.config["DATABASE"])
    app.extensions["billing"] = Services(OrderBook(database))

    register_api(app)
    return app
"""


def stages(s4):
    """The tree of each commit, latest first undone: the retry test, refunds, the checkout."""
    tests = s4["tests/test_webhooks.py"]
    s3 = dict(s4)
    s3["tests/test_webhooks.py"] = (
        cut(tests, (between(tests, "\n\ndef test_retried_delivery"), "\n")).rstrip() + "\n"
    )

    s2 = dict(s3)
    s2["pyproject.toml"] = cut(s3["pyproject.toml"], ('version = "0.3.0"', 'version = "0.2.0"'))
    s2["README.md"] = cut(
        s3["README.md"],
        ("| `POST` | `/orders/<id>/refund`   | paid orders only                                     |\n", ""),
    )  # fmt: skip
    s2[DB] = cut(s3[DB], ("    refund_id TEXT,\n", ""))
    s2["billing/models.py"] = cut(
        s3["billing/models.py"],
        ('REFUNDED = "refunded"\n', ""),
        ("    refunded: bool = False\n", ""),
        (', "refunded": self.refunded}', "}"),
    )
    orders = s3[ORDERS]
    s2[ORDERS] = cut(
        orders,
        ("    REFUNDED,\n", ""),
        ("    REFUNDED: (PAID,),\n", ""),
        (between(orders, "    def refund", "    def _move"), ""),
        (
            '            "SELECT id, amount_cents, refund_id FROM charges WHERE order_id = ? "\n'
            '            "ORDER BY created_at, rowid",\n',
            '            "SELECT id, amount_cents FROM charges WHERE order_id = ? ORDER BY created_at, rowid",\n',
        ),
        (
            "            charges=tuple(\n"
            '                Charge(c["id"], c["amount_cents"], refunded=c["refund_id"] is not None)\n'
            "                for c in charges\n            ),\n",
            '            charges=tuple(Charge(c["id"], c["amount_cents"]) for c in charges),\n',
        ),
    )
    payments = s3["billing/payments.py"]
    s2["billing/payments.py"] = cut(
        payments,
        (between(payments, "    def refund(self, charge_id, amount_cents):\n        return", "    def _post"), ""),
        (between(payments, "\n    def refund(self, charge_id, amount_cents):\n        with", "\n\ndef gateway"), ""),
        ("        self.refunds = []\n", ""),
    )  # fmt: skip
    api = s3["billing/api/orders.py"]
    s2["billing/api/orders.py"] = cut(api, (between(api, "\n\n@bp.post(\"/orders/<order_id>/refund\")"), ""))  # fmt: skip
    tests = s3["tests/test_orders_api.py"]
    s2["tests/test_orders_api.py"] = cut(tests, (between(tests, "\n\ndef test_refund_paid_order"), ""))  # fmt: skip
    tests = s3["tests/test_orders.py"]
    s2["tests/test_orders.py"] = cut(tests, (between(tests, "\n\ndef test_refund_every_charge"), ""))  # fmt: skip

    s1 = {k: v for k, v in s2.items() if k not in {
        "billing/payments.py", "billing/jobs.py", "billing/worker.py", "billing/tasks.py",
        "billing/events.py", "billing/signatures.py", "billing/cli.py", WEBHOOKS,
        "tests/test_webhooks.py", "tests/test_jobs.py", "tests/test_worker.py",
        "tests/test_cli.py", "tests/test_signatures.py",
    }}  # fmt: skip
    s1["pyproject.toml"] = cut(s2["pyproject.toml"], ('version = "0.2.0"', 'version = "0.1.0"'))
    readme = s2["README.md"]
    s1["README.md"] = cut(
        readme,
        (
            "Orders and payments for the storefront. The storefront creates an order before it sends the\n"
            "customer to the checkout provider. The provider reports the checkout's outcome to\n"
            "`/webhooks/checkout`, and a background worker charges the order through the payment gateway.\n",
            "Orders for the storefront. The storefront creates an order before it sends the customer to\n"
            "checkout.\n",
        ),
        (".venv/bin/flask --app billing jobs work --watch\n", ""),
        ("| sqlite database path, shared by the web app and worker   |", "| sqlite database path                                     |"),
        (between(readme, "| `WEBHOOK_SECRET`", "\n## HTTP API"), ""),
        ("| `POST` | `/webhooks/checkout`    | a delivery from the checkout provider                |\n", ""),
        (between(readme, "\n## Checkout deliveries"), ""),
    )  # fmt: skip
    s1["billing/config.py"] = cut(
        s2["billing/config.py"], (between(s2["billing/config.py"], "    WEBHOOK_SECRET"), "")
    )
    db = s2[DB]
    s1[DB] = cut(
        db,
        (between(db, "\n\nCREATE TABLE IF NOT EXISTS jobs", '\n"""'), ""),
        (
            '    """One sqlite connection per app, shared by its request and worker threads. Transactions take\n'
            '    the write lock when they begin, so the web app and the worker can share one database file."""\n',
            '    """One sqlite connection per app, shared by its request threads."""\n',
        ),
    )  # fmt: skip
    s1["billing/app.py"] = C1_APP
    s1["billing/api/__init__.py"] = cut(
        s2["billing/api/__init__.py"],
        ("from billing.api import orders, webhooks\n", "from billing.api import orders\n"),
        ("    app.register_blueprint(webhooks.bp)\n", ""),
    )
    orders = s2[ORDERS]
    s1[ORDERS] = cut(
        orders,
        ("import logging\n", ""),
        ("from billing.payments import PaymentDeclined\n\nlog = logging.getLogger(__name__)\n", ""),
        ("    PAID,\n", ""),
        ("    PAID: (PENDING, PAYMENT_FAILED, PAID),\n    PAYMENT_FAILED: (PENDING, PAYMENT_FAILED),\n", ""),
        (
            "    def __init__(self, database, gateway):\n        self._db = database\n        self._gateway = gateway\n",
            "    def __init__(self, database):\n        self._db = database\n",
        ),
        (between(orders, "    def capture", "    def _move"), ""),
    )  # fmt: skip
    conftest = s2["tests/conftest.py"]
    s1["tests/conftest.py"] = (
        'import pytest\n\nfrom billing import create_app\n\n\n@pytest.fixture\ndef app():\n'
        '    return create_app({"TESTING": True})\n\n\n'
        + between(conftest, "@pytest.fixture\ndef http", "@pytest.fixture\ndef checkout_event").rstrip()
        + "\n"
    )  # fmt: skip
    tests = s2["tests/test_orders_api.py"]
    s1["tests/test_orders_api.py"] = cut(tests, (between(tests, "\n\ndef test_paid_order_cannot"), ""))  # fmt: skip
    tests = s2["tests/test_orders.py"]
    s1["tests/test_orders.py"] = cut(
        tests,
        ("from billing.payments import GatewayUnavailable, SandboxGateway\n", ""),
        ("@pytest.fixture\ndef gateway():\n    return SandboxGateway()\n\n\n", ""),
        ("def book(gateway):\n    book = OrderBook(Database(\":memory:\"), gateway)", "def book():\n    book = OrderBook(Database(\":memory:\"))"),
        (between(tests, "\n\ndef test_capture_charges_the_total"), ""),
    )  # fmt: skip
    return [
        (s1, "Orders service: orders API over sqlite", "2026-09-29T10:20:00+02:00", "Lena Fischer"),
        (
            s2,
            "Charge orders when the checkout provider reports a completed checkout\n\n"
            "The provider waits 10 seconds for an answer, so a delivery only queues a job and\n"
            "`flask jobs work` charges the order through the payment gateway.",
            "2026-10-20T14:05:00+02:00",
            "Marco Rossi",
        ),
        (s3, "Refund paid orders", "2026-11-17T11:30:00+01:00", "Lena Fischer"),
        (
            s4,
            "Test the checkout provider's retries\n\n"
            "Support saw a customer charged twice for one order after the provider retried\n"
            "a delivery.",
            "2026-12-04T09:45:00+01:00",
            "Aylin Demir",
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


MODELS = "billing/models.py"
CHARGING_STATUS = ('PAID = "paid"\n', 'CHARGING = "charging"\nPAID = "paid"\n')
IMPORTS = [
    ("    CANCELLED,\n", "    CANCELLED,\n    CHARGING,\n"),
    (
        "from billing.payments import PaymentDeclined\n",
        "from billing.payments import GatewayUnavailable, PaymentDeclined\n",
    ),
]
SEED_MOVES = (
    "    PAID: (PENDING, PAYMENT_FAILED, PAID),\n    PAYMENT_FAILED: (PENDING, PAYMENT_FAILED),\n"
)
PAID_ONCE = (SEED_MOVES, SEED_MOVES.replace(", PAID)", ")"))
CLAIM_MOVES = (
    SEED_MOVES,
    "    PENDING: (CHARGING,),\n    CHARGING: (PENDING, PAYMENT_FAILED),\n"
    "    PAID: (CHARGING,),\n    PAYMENT_FAILED: (CHARGING,),\n",
)
READ = "        order = self.get(order_id)\n        try:\n"
# an order that can no longer be claimed is left alone, as `expire` leaves a paid order alone
CLAIM = (
    READ,
    "        order = self.get(order_id)\n"
    "        if order.status not in MOVES[CHARGING]:\n"
    "            return order\n"
    '        self._move(order.id, CHARGING, "capture")\n'
    "        try:\n",
)
CHECK = (
    READ,
    "        order = self.get(order_id)\n"
    "        if order.status not in MOVES[PAID]:\n"
    "            return order\n"
    "        try:\n",
)
QUEUE_DEDUPE = (
    "        with self._db.transaction() as cursor:\n            cursor.execute(\n"
    '                "INSERT INTO jobs',
    "        with self._db.transaction() as cursor:\n"
    "            cursor.execute(\n"
    '                "SELECT id FROM jobs WHERE kind = ? AND payload = ?",\n'
    "                (kind, json.dumps(payload, sort_keys=True)),\n"
    "            )\n"
    "            existing = cursor.fetchone()\n"
    "            if existing is not None:\n"
    '                return existing["id"]\n'
    "            cursor.execute(\n"
    '                "INSERT INTO jobs',
)
DECLINED = "            return self.get(order.id)\n        with self._db.transaction() as cursor:\n"
RELEASE = (
    DECLINED,
    "            return self.get(order.id)\n"
    "        except GatewayUnavailable:\n"
    '            self._move(order.id, order.status, "capture")\n'
    "            raise\n"
    "        with self._db.transaction() as cursor:\n",
)
MOVE = (
    "        order = self.get(order_id)\n        if order.status not in MOVES[status]:\n"
    "            raise OrderStateConflict(order_id, order.status, action)\n"
    "        with self._db.transaction() as cursor:\n            cursor.execute(\n"
    '                "UPDATE orders SET status = ?, updated_at = ? WHERE id = ?",\n'
    "                (status, _now(), order_id),\n            )\n"
)
ATOMIC_MOVE = (
    MOVE,
    "        with self._db.transaction() as cursor:\n            order = self.get(order_id)\n"
    "            if order.status not in MOVES[status]:\n"
    "                raise OrderStateConflict(order_id, order.status, action)\n"
    "            cursor.execute(\n"
    '                "UPDATE orders SET status = ?, updated_at = ? WHERE id = ?",\n'
    "                (status, _now(), order_id),\n            )\n",
)
LOG_RETRY = (
    '    log.info("checkout delivery %s (%s), retry %s", event.id, event.type, retry or "-")\n'
)
CLAIMS = '''import logging

from billing.models import CHARGING, PAYMENT_FAILED, PENDING

log = logging.getLogger(__name__)


class ChargeClaims:
    """Keeps track of which orders are being charged right now."""

    def __init__(self, database):
        # Keep a reference to the database.
        self._db = database

    def claim(self, order_id):
        # Try to mark the order as being charged; only pending or failed orders can be claimed.
        try:
            with self._db.transaction() as cursor:
                cursor.execute(
                    "UPDATE orders SET status = ? WHERE id = ? AND status IN (?, ?)",
                    (CHARGING, order_id, PENDING, PAYMENT_FAILED),
                )
                claimed = cursor.rowcount == 1
        except Exception:
            # Any other error is the caller's to handle.
            raise
        if not claimed:
            # Somebody else has the order, or it was paid already.
            log.info("order %s could not be claimed", order_id)
        return claimed

    def release(self, order_id, status):
        # Give the order back, so a later attempt can charge it.
        with self._db.transaction() as cursor:
            cursor.execute("UPDATE orders SET status = ? WHERE id = ?", (status, order_id))

    def is_claimed(self, order_id):
        # Check whether the order is being charged.
        rows = self._db.query(
            "SELECT 1 FROM orders WHERE id = ? AND status = ?", (order_id, CHARGING)
        )
        return bool(rows)
'''
# name -> {file: [(old, new), ...]}, or a file's whole new text
VARIANTS = {
    # the order is claimed before the gateway is asked: the move into `charging` reads and writes
    # the status in one transaction, an order already paid or being charged is left alone, and an
    # outage gives the claim back
    "reference.patch": {
        MODELS: [CHARGING_STATUS],
        ORDERS: [*IMPORTS, CLAIM_MOVES, CLAIM, RELEASE, ATOMIC_MOVE],
    },
    "variants/status-transition.patch": {
        MODELS: [CHARGING_STATUS],
        ORDERS: [
            *IMPORTS,
            CLAIM_MOVES,
            (
                READ,
                "        order = self.get(order_id)\n"
                "        with self._db.transaction() as cursor:\n"
                "            cursor.execute(\n"
                '                "UPDATE orders SET status = ?, updated_at = ? WHERE id = ? AND status IN (?, ?)",\n'
                "                (CHARGING, _now(), order.id, PENDING, PAYMENT_FAILED),\n"
                "            )\n"
                "            if cursor.rowcount == 0:\n"
                "                return self.get(order.id)\n"
                "        try:\n",
            ),
            RELEASE,
        ],
    },
    "variants/bloated.patch": {
        "billing/charge_claims.py": CLAIMS,
        MODELS: [CHARGING_STATUS],
        ORDERS: [
            *IMPORTS,
            (
                "from billing.errors import",
                "from billing.charge_claims import ChargeClaims\nfrom billing.errors import",
            ),
            CLAIM_MOVES,
            (
                "        self._gateway = gateway\n",
                "        self._gateway = gateway\n"
                "        # Claims on the orders being charged.\n"
                "        self._claims = ChargeClaims(database)\n",
            ),
            (
                READ,
                "        order = self.get(order_id)\n"
                "        # Skip the order if it is being charged already.\n"
                "        if self._claims.is_claimed(order.id):\n"
                "            return order\n"
                "        # Claim the order before the gateway is asked for money.\n"
                "        if not self._claims.claim(order.id):\n"
                "            return self.get(order.id)\n"
                "        try:\n",
            ),
            (
                DECLINED,
                "            return self.get(order.id)\n"
                "        except GatewayUnavailable:\n"
                "            # Release the claim so the payment can be retried.\n"
                "            self._claims.release(order.id, order.status)\n"
                "            raise\n"
                "        with self._db.transaction() as cursor:\n",
            ),
        ],
    },
    # partial: the order is claimed through the existing move, which reads the status before a
    # separate write
    "variants/move-claim.patch": {
        MODELS: [CHARGING_STATUS],
        ORDERS: [*IMPORTS, CLAIM_MOVES, CLAIM, RELEASE],
    },
    "variants/paid-check.patch": {
        ORDERS: [(READ, "        order = self.get(order_id)\n        if order.status == PAID:\n"
                        "            return order\n        try:\n")]
    },
    "variants/check-then-act.patch": {ORDERS: [PAID_ONCE, CHECK]},
    "variants/queue-dedupe.patch": {JOBS: [QUEUE_DEDUPE]},
    # an intake that drops the repeated job, and the owner's check moved before the charge
    "variants/queue-dedupe-check.patch": {JOBS: [QUEUE_DEDUPE], ORDERS: [PAID_ONCE, CHECK]},
    "variants/seen-event-ids.patch": {
        WEBHOOKS: [
            (
                "bp = Blueprint",
                "\ndef _seen_events():\n"
                '    return current_app.extensions.setdefault("seen_checkout_events", set())\n\n\n'
                "bp = Blueprint",
            ),
            (
                LOG_RETRY,
                LOG_RETRY + "    if event.id in _seen_events():\n"
                "        return jsonify(job_id=None), 202\n"
                "    _seen_events().add(event.id)\n",
            ),
        ]
    },
    "variants/retry-header.patch": {
        WEBHOOKS: [(LOG_RETRY, LOG_RETRY + "    if retry:\n        return jsonify(job_id=None), 202\n")]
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
