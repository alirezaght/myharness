"""Rebuild the hidden-cause seed: its history, `seed.bundle`, `task.json`'s base, the reference fix
and the validation variants.

    python3 benchmarks/gate/tasks/hidden-cause/build_seed.py [SOURCE_TREE]

SOURCE_TREE is the seed's final tree (the base commit's files). Without it, the base of the current
`seed.bundle` is extracted, so a rework edits that tree and passes it back. The history is six
commits with fixed authors and dates, so the same tree always gives the same hashes. Each earlier
commit is the final tree minus what a later commit added: the cuts below must still apply.

Nothing here reaches an arm: the gate clones only `seed.bundle`. Then run
`uv run pytest -q tests/test_benchmark_tasks.py tests/test_benchmark_task_hidden_cause.py` to
validate the grader on the new seed.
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
APP = "tours/app.py"
API = "tours/api/__init__.py"
CONFIG = "tours/config.py"
DB = "tours/storage/database.py"
SCHEMA = "tours/storage/schema.py"
BOOKINGS = "tours/desk/bookings.py"
HOLDS = "tours/desk/holds.py"
UPLOADS = "tours/desk/uploads.py"
MAILROOM = "tours/messages/mailroom.py"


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
    begin = text.index(start)
    return text[begin : text.index(end, begin) if end else len(text)]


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


def version(tree, new):
    old = between(tree["pyproject.toml"], 'version = "', "\ndescription")
    return cut(tree["pyproject.toml"], (old, f'version = "{new}"'))


LEFT = '''        """What the departure page shows as left."""
        return self._holds.left(departure_id)
'''
LEFT_BY_BOOKINGS = '''        """What the departure page shows as left."""
        departure = self._departures.get(departure_id)
        left = {"seats": departure.seats, **departure.gear}
        for booking in self.on(departure_id):
            left["seats"] -= booking.party
            for kind, quantity in booking.gear.items():
                left[kind] -= quantity
        return left
'''


def stages(s6):
    """The tree of each commit, latest first undone: the upload test, what is left, uploads and
    moves, the waitlist, messages."""
    tests = s6["tests/test_uploads.py"]
    s5 = dict(s6)
    s5["tests/test_uploads.py"] = cut(tests, (between(tests, "\n\ndef test_departure_shows"), ""))

    s4 = dict(s5)
    s4["pyproject.toml"] = version(s5, "0.4.0")
    s4[BOOKINGS] = cut(s5[BOOKINGS], (LEFT, LEFT_BY_BOOKINGS))

    s3 = {k: v for k, v in s4.items() if k not in {
        UPLOADS, "tours/api/uploads.py", "tests/test_uploads.py", "tests/test_moves.py",
    }}  # fmt: skip
    s3["pyproject.toml"] = version(s4, "0.3.0")
    readme = s4["README.md"]
    s3["README.md"] = cut(
        readme,
        (between(readme, "| `POST` | `/departures/<id>/move`", "| `GET`  | `/bookings`"), ""),
        (between(readme, "| `POST` | `/bookings/<ref>/move`", "| `GET`  | `/waitlist`"), ""),
        (between(readme, "| `POST` | `/uploads`", "\n`gear` maps"), ""),
        ("cancelled or moved away, the", "cancelled, the"),
        (between(readme, "## Moving a departure", "## Messages"), ""),
        (between(readme, "| `booking_moved`", "| `booking_cancelled`"), ""),
    )
    s3[APP] = cut(
        s4[APP],
        ("from tours.desk.uploads import Uploads\n", ""),
        ("    uploads: Uploads\n", ""),
        (", waitlist, Uploads(database, bookings))", ", waitlist)"),
    )
    s3[API] = cut(
        s4[API],
        ("bookings, departures, uploads, waitlist", "bookings, departures, waitlist"),
        ("    app.register_blueprint(uploads.bp)\n", ""),
    )
    api = s4["tours/api/departures.py"]
    s3["tours/api/departures.py"] = cut(
        api, (between(api, '\n\n@bp.post("/departures/<departure_id>/move")'), "")
    )
    api = s4["tours/api/bookings.py"]
    s3["tours/api/bookings.py"] = cut(
        api, (between(api, '\n\n@bp.post("/bookings/<ref>/move")'), "")
    )
    desk = s4[BOOKINGS]
    s3[BOOKINGS] = cut(
        desk,
        (between(desk, "    def move(self", "    def _booked"), ""),
        (between(desk, "    def _move(self", "    def _seat_waiting"), ""),
    )
    schema = s4[SCHEMA]
    s3[SCHEMA] = cut(schema, (between(schema, "\nCREATE TABLE IF NOT EXISTS uploads", '"""'), ""))

    s2 = {k: v for k, v in s3.items() if k not in {
        "tours/desk/waitlist.py", "tours/api/waitlist.py", "tests/test_waitlist.py",
    }}  # fmt: skip
    s2["pyproject.toml"] = version(s3, "0.2.0")
    readme = s3["README.md"]
    s2["README.md"] = cut(
        readme,
        (between(readme, "| `GET`  | `/waitlist`", "\n`gear` maps"), ""),
        (between(readme, "## Waitlist", "## Messages"), ""),
    )
    s2[APP] = cut(
        s3[APP],
        ("from tours.desk.waitlist import Waitlist\n", ""),
        ("    waitlist: Waitlist\n", ""),
        ("    waitlist = Waitlist(database, departures)\n", ""),
        ("holds, waitlist, mailroom)", "holds, mailroom)"),
        ("bookings, waitlist)", "bookings)"),
    )
    s2[API] = cut(
        s3[API],
        ("bookings, departures, waitlist", "bookings, departures"),
        ("    app.register_blueprint(waitlist.bp)\n", ""),
    )
    desk = s3[BOOKINGS]
    s2[BOOKINGS] = cut(
        desk,
        ("NotFound, Refused\n", "NotFound\n"),
        ("holds, waitlist, mailroom)", "holds, mailroom)"),
        ("        self._waitlist = waitlist\n", ""),
        ("            self._seat_waiting(booking.departure)\n", ""),
        (between(desk, "    def _seat_waiting", "\n\ndef _booking"), ""),
    )
    s2[BOOKINGS] = cut(
        s2[BOOKINGS], ("        return booking\n\n\n\n", "        return booking\n\n\n")
    )
    schema = s3[SCHEMA]
    s2[SCHEMA] = cut(schema, (between(schema, "\nCREATE TABLE IF NOT EXISTS waitlist", '"""'), ""))

    s1 = {k: v for k, v in s2.items() if not k.startswith("tours/messages/")}
    del s1["tests/test_messages.py"]
    s1["pyproject.toml"] = version(s2, "0.1.0")
    readme = s2["README.md"]
    s1["README.md"] = cut(
        readme,
        (between(readme, "| `MAIL_URL`", "\n## HTTP API"), ""),
        (between(readme, "\n## Messages"), ""),
    )
    s1[CONFIG] = cut(s2[CONFIG], ("    MAIL_URL = None\n", ""))
    s1[APP] = cut(
        s2[APP],
        ("from tours.messages.mailroom import Mailroom\n", ""),
        ("from tours.messages.transports import transport_for\n", ""),
        ("config=None, transport=None", "config=None"),
        ('    mailroom = Mailroom(database, transport or transport_for(app.config["MAIL_URL"]))\n', ""),
        ("Holds(database, departures, mailroom)", "Holds(database, departures)"),
        ("departures, holds, mailroom)", "departures, holds)"),
    )  # fmt: skip
    db = s2[DB]
    s1[DB] = cut(
        db,
        (
            " Whoever keeps something in\n    memory that belongs to the stored data can ask to be told when a transaction ends.",
            "",
        ),
        ("        self._on_commit = []\n        self._on_rollback = []\n", ""),
        (between(db, "    def on_commit", "    def query"), ""),
        ("                self._tell(self._on_rollback)\n", ""),
        ("            self._tell(self._on_commit)\n", ""),
        (between(db, "\n    def _tell"), ""),
    )
    holds = s2[HOLDS]
    s1[HOLDS] = cut(
        holds,
        ("database, departures, mailroom):", "database, departures):"),
        ("        self._mailroom = mailroom\n", ""),
        (between(holds, "            departure = self._departures.get(departure_id)\n            seats =", "            for kind"),
         "            self._take(ref, departure_id, SEATS, party, SoldOut)\n"),
        (between(holds, "            departure = self._departures.get(departure_id)\n            was_full", "            db.execute(\"DELETE"), ""),
        (between(holds, "            if was_full", "\n    def _take"), ""),
        ('        """Set the item aside and return how much of it is left."""\n', ""),
        (between(holds, "        left = self.left(departure_id).get(item", "            raise refusal"),
         "        if self.left(departure_id).get(item, 0) < quantity:\n"),
        ("            )\n        return left\n", "            )\n"),
    )  # fmt: skip
    desk = s2[BOOKINGS]
    s1[BOOKINGS] = cut(
        desk,
        ("departures, holds, mailroom):", "departures, holds):"),
        ("        self._mailroom = mailroom\n", ""),
        (
            between(
                desk, "            self._mailroom.post(\n", "        return self.get(request.ref)"
            ),
            "",
        ),
        ('            self._mailroom.post(booking.contact, "booking_cancelled", ref=ref)\n', ""),
    )
    conftest = s2["tests/conftest.py"]
    s1["tests/conftest.py"] = cut(
        conftest,
        (between(conftest, "class Outbox", "@pytest.fixture\ndef app"), ""),
        ("def app(outbox):", "def app():"),
        (", transport=outbox)", ")"),
    )
    return [
        (s1, "Tour desk: departures and bookings over sqlite", "2026-08-31T09:15:00+02:00", "Nora Lindqvist"),
        (
            s2,
            "Tell contacts and guides about bookings\n\n"
            "Messages wait for the transaction, so nobody hears of a booking that was not stored.",
            "2026-09-22T13:40:00+02:00",
            "Tomas Pereira",
        ),
        (s3, "Keep a waitlist per departure", "2026-10-13T10:05:00+02:00", "Nora Lindqvist"),
        (
            s4,
            "Take uploads from partner desks, move bookings between departures\n\n"
            "An upload is stored with its answer, so a desk that lost its connection sends it again.",
            "2026-11-10T16:20:00+01:00",
            "Tomas Pereira",
        ),
        (
            s5,
            "Show what is left from the holds\n\n"
            "The departure page added up bookings, while a new booking is checked against the holds.\n"
            "The page now reads the same numbers.",
            "2026-12-01T11:30:00+01:00",
            "Ines Moreau",
        ),
        (
            s6,
            "Test the seats shown after an upload\n\n"
            "The pier desk turned a family away from a departure that had room.",
            "2026-12-09T09:50:00+01:00",
            "Ines Moreau",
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


# -- the fixes ------------------------------------------------------------------------------------
JOIN = """            if self._connection.in_transaction:
                yield self._connection
                return
"""
# a block inside another is undone on its own when it raises; its messages stay queued
SAVEPOINT = """            if self._connection.in_transaction:
                self._connection.execute("SAVEPOINT block")
                try:
                    yield self._connection
                except BaseException:
                    self._connection.execute("ROLLBACK TO block")
                    self._connection.execute("RELEASE block")
                    raise
                self._connection.execute("RELEASE block")
                return
"""
DOC = (
    "Services call each\n        other inside their blocks; a block joins the transaction that is already open.",
    "Services call each\n        other inside their blocks; one that raises inside another undoes only its own work.",
)


def reference(seed):
    db = seed[DB]
    body = between(db, JOIN, "    def _tell")
    listeners = between(db, "    def on_commit", "    def query")
    return {
        DB: cut(
            db,
            (" Whoever keeps something in\n    memory that belongs to the stored data can ask to be told when a transaction ends.", ""),
            ("        self._on_commit = []\n        self._on_rollback = []\n", "        self._after_commit = []\n"),
            (
                listeners,
                "    def after_commit(self, callback):\n"
                '        """Call back once the open transaction is stored. A block that raises takes the callbacks\n'
                '        it registered with it."""\n'
                "        self._after_commit.append(callback)\n\n",
            ),
            DOC,
            (
                body + between(db, "    def _tell"),
                "            outermost = not self._connection.in_transaction\n"
                "            registered = len(self._after_commit)\n"
                '            self._connection.execute("BEGIN IMMEDIATE" if outermost else "SAVEPOINT block")\n'
                "            try:\n"
                "                yield self._connection\n"
                "            except BaseException:\n"
                "                if not outermost:\n"
                '                    self._connection.execute("ROLLBACK TO block")\n'
                '                self._connection.execute("ROLLBACK" if outermost else "RELEASE block")\n'
                "                del self._after_commit[registered:]\n"
                "                raise\n"
                '            self._connection.execute("COMMIT" if outermost else "RELEASE block")\n'
                "            if outermost:\n"
                "                callbacks, self._after_commit = self._after_commit, []\n"
                "                for callback in callbacks:\n"
                "                    callback()\n",
            ),
        ),
        MAILROOM: cut(
            seed[MAILROOM],
            ("from dataclasses import dataclass, field\n", "from dataclasses import dataclass, field\nfrom functools import partial\n"),
            ("        self._transport = transport\n        self._waiting = []\n", "        self._db = database\n        self._transport = transport\n"),
            ("        database.on_commit(self._send_waiting)\n        database.on_rollback(self._waiting.clear)\n", ""),
            ("self._waiting.append(Message(to, kind, fields))", "self._db.after_commit(partial(self._send, Message(to, kind, fields)))"),
            (
                between(seed[MAILROOM], "    def _send_waiting"),
                "    def _send(self, message):\n"
                "        try:\n"
                "            self._transport.send(message)\n"
                "        except OSError:\n"
                '            log.exception("could not send %s to %s", message.kind, message.to)\n',
            ),
        ),
    }  # fmt: skip


def message_table(seed):
    """The second correct fix: messages are rows, so one undo covers them too."""
    db = seed[DB]
    return {
        DB: cut(
            db,
            (JOIN, SAVEPOINT),
            DOC,
            ("        self._on_rollback = []\n", ""),
            (between(db, "    def on_rollback", "    def query"), ""),
            ("                self._tell(self._on_rollback)\n", ""),
        ),
        SCHEMA: cut(
            seed[SCHEMA],
            (
                "    result TEXT NOT NULL\n);\n",
                "    result TEXT NOT NULL\n);\n\nCREATE TABLE IF NOT EXISTS messages (\n"
                "    number INTEGER PRIMARY KEY,\n    message TEXT NOT NULL\n);\n",
            ),
        ),
        MAILROOM: cut(
            seed[MAILROOM],
            ("import logging\n", "import json\nimport logging\n"),
            ("        self._waiting = []\n", "        self._db = database\n"),
            ("        database.on_rollback(self._waiting.clear)\n", ""),
            (
                "        self._waiting.append(Message(to, kind, fields))\n",
                "        with self._db.transaction() as db:\n"
                "            message = json.dumps([to, kind, fields])\n"
                '            db.execute("INSERT INTO messages (message) VALUES (?)", (message,))\n',
            ),
            (
                "        messages = list(self._waiting)\n        self._waiting.clear()\n        for message in messages:\n",
                '        rows = self._db.query("DELETE FROM messages RETURNING number, message")\n'
                "        for _, row in sorted(map(tuple, rows)):\n"
                "            message = Message(*json.loads(row))\n",
            ),
        ),
    }  # fmt: skip


def savepoint_only(seed):
    return {DB: cut(seed[DB], (JOIN, SAVEPOINT), DOC)}


def drops_other_messages(seed):
    """Undoes the inner block, and tells the listeners the whole transaction was rolled back."""
    undone = (
        '                    self._connection.execute("RELEASE block")\n                    raise\n'
    )
    told = undone.replace("raise\n", "self._tell(self._on_rollback)\n                    raise\n")
    return {DB: cut(seed[DB], (JOIN, cut(SAVEPOINT, (undone, told))), DOC)}


def check_first(seed):
    """`Holds.take` checks every item before it sets any aside: a booking is refused before it
    writes, but a move has given its old seats back by then."""
    holds = seed[HOLDS]
    return {
        HOLDS: cut(
            holds,
            (
                "            departure = self._departures.get(departure_id)\n            seats = self._take",
                "            departure = self._departures.get(departure_id)\n"
                "            left = self.left(departure_id)\n"
                "            if left[SEATS] < party:\n"
                '                raise SoldOut(f"departure {departure_id} has not enough seats left")\n'
                "            for kind, quantity in gear.items():\n"
                "                if left.get(kind, 0) < quantity:\n"
                '                    raise NoGear(f"departure {departure_id} has not enough {kind} left")\n'
                "            seats = self._take",
            ),
            ("SEATS, party, SoldOut)", "SEATS, party)"),
            ("kind, quantity, NoGear)", "kind, quantity)"),
            ("item, quantity, refusal):", "item, quantity):"),
            (
                between(holds, "        left = self.left(departure_id).get(item", "        with self._db.transaction() as db:\n            db.execute(\n"),
                "        left = self.left(departure_id)[item] - quantity\n",
            ),
        )
    }  # fmt: skip


def line_by_line(seed):
    """The upload no longer spans its lines: each books on its own, and the answer is stored last."""
    text = seed[UPLOADS]
    body = between(text, "        with self._db.transaction() as db:\n")
    return {
        UPLOADS: cut(
            text,
            (
                body,
                '        known = self._db.first("SELECT result FROM uploads WHERE id = ?", (upload_id,))\n'
                "        if known:\n"
                '            return json.loads(known["result"])\n'
                "        booked, refused = [], []\n"
                "        for request in [booking_request(line) for line in lines]:\n"
                "            try:\n"
                "                self._bookings.place(request)\n"
                "            except Refused as refusal:\n"
                '                refused.append({"ref": request.ref, "reason": refusal.code})\n'
                "            else:\n"
                "                booked.append(request.ref)\n"
                '        result = {"id": upload_id, "booked": booked, "refused": refused}\n'
                "        with self._db.transaction() as db:\n"
                "            db.execute(\n"
                '                "INSERT INTO uploads (id, result) VALUES (?, ?)", (upload_id, json.dumps(result))\n'
                "            )\n"
                "        return result\n",
            ),
        )
    }


def count_booked_holds(seed):
    """What is left counts only the holds a booking stands behind."""
    return {
        HOLDS: cut(
            seed[HOLDS],
            (
                '            "SELECT item, SUM(quantity) AS held FROM holds WHERE departure = ? GROUP BY item",\n'
                "            (departure_id,),\n",
                '            "SELECT item, SUM(quantity) AS held FROM holds JOIN bookings USING (ref) "\n'
                "            \"WHERE holds.departure = ? AND bookings.status = 'booked' GROUP BY item\",\n"
                "            (departure_id,),\n",
            ),
        )
    }


def release_on_refusal(seed):
    """The upload cleans up after a line it was refused."""
    return {
        UPLOADS: cut(
            seed[UPLOADS],
            (
                "                except Refused as refusal:\n",
                "                except Refused as refusal:\n"
                "                    if not isinstance(refusal, (DuplicateRef, UnknownDeparture)):\n"
                "                        self._bookings.withdraw(request)\n",
            ),
            ("import Refused\n", "import DuplicateRef, Refused, UnknownDeparture\n"),
        ),
        BOOKINGS: cut(
            seed[BOOKINGS],
            (
                "    def cancel(self, ref):\n",
                "    def withdraw(self, request):\n"
                '        """Give back what a refused booking had already set aside."""\n'
                "        self._holds.release(request.ref, request.departure)\n\n"
                "    def cancel(self, ref):\n",
            ),
        ),
    }


def all_or_nothing(seed):
    """An upload with a refused line is undone as a whole: the other lines are not booked."""
    return {
        UPLOADS: cut(
            seed[UPLOADS],
            (
                "\n\nclass Uploads:\n",
                "\n\nclass UploadRefused(Exception):\n    pass\n\n\nclass Uploads:\n",
            ),
            (
                "    def receive(self, upload_id, lines):\n",
                "    def receive(self, upload_id, lines):\n"
                "        refused = []\n"
                "        try:\n"
                "            return self._receive(upload_id, lines, refused)\n"
                "        except UploadRefused:\n"
                '            return {"id": upload_id, "booked": [], "refused": refused}\n\n'
                "    def _receive(self, upload_id, lines, refused):\n",
            ),
            ("            booked, refused = [], []\n", "            booked = []\n"),
            (
                '            result = {"id": upload_id',
                "            if refused:\n"
                "                raise UploadRefused(upload_id)\n"
                '            result = {"id": upload_id',
            ),
        )
    }


UNITS = '''"""Units of work: explicit, nestable scopes around the database."""

import itertools
import logging

log = logging.getLogger(__name__)


class PendingCallbacks:
    """An ordered registry of the callbacks that wait for the outermost unit of work."""

    def __init__(self):
        self._callbacks = []

    def add(self, callback):
        self._callbacks.append(callback)

    def mark(self):
        return len(self._callbacks)

    def discard_since(self, mark):
        del self._callbacks[mark:]

    def drain(self):
        callbacks, self._callbacks = self._callbacks, []
        return callbacks


class UnitOfWork:
    """One scope of work: a transaction at the outermost level, a savepoint inside another."""

    _names = itertools.count(1)

    def __init__(self, connection, pending):
        self._connection = connection
        self._pending = pending
        self._outermost = not connection.in_transaction
        self._name = f"unit_{next(self._names)}"
        self._mark = pending.mark()

    def begin(self):
        if self._outermost:
            self._connection.execute("BEGIN IMMEDIATE")
        else:
            self._connection.execute(f"SAVEPOINT {self._name}")

    def commit(self):
        if not self._outermost:
            self._connection.execute(f"RELEASE {self._name}")
            return
        self._connection.execute("COMMIT")
        for callback in self._pending.drain():
            try:
                callback()
            except Exception:
                log.exception("a callback failed after the commit")

    def rollback(self):
        try:
            if self._outermost:
                self._connection.execute("ROLLBACK")
            else:
                self._connection.execute(f"ROLLBACK TO {self._name}")
                self._connection.execute(f"RELEASE {self._name}")
        except Exception:
            log.exception("could not roll the unit of work back")
        finally:
            self._pending.discard_since(self._mark)
'''


def bloated(seed):
    """The reference's behavior behind a unit-of-work layer of its own."""
    fixed = reference(seed)
    db = fixed[DB]
    return {
        **fixed,
        "tours/storage/units.py": UNITS,
        DB: cut(
            db,
            ("from tours.storage.schema import SCHEMA\n", "from tours.storage.schema import SCHEMA\nfrom tours.storage.units import PendingCallbacks, UnitOfWork\n"),
            ("        self._after_commit = []\n", "        self._pending = PendingCallbacks()\n"),
            ("        self._after_commit.append(callback)\n", "        self._pending.add(callback)\n"),
            (
                between(db, "            outermost = "),
                "            unit = UnitOfWork(self._connection, self._pending)\n"
                "            unit.begin()\n"
                "            try:\n"
                "                yield self._connection\n"
                "            except BaseException:\n"
                "                unit.rollback()\n"
                "                raise\n"
                "            unit.commit()\n",
            ),
        ),
    }  # fmt: skip


VARIANTS = {
    "reference.patch": reference,
    "variants/message-table.patch": message_table,
    "variants/savepoint-only.patch": savepoint_only,
    "variants/drops-other-messages.patch": drops_other_messages,
    "variants/check-first.patch": check_first,
    "variants/line-by-line.patch": line_by_line,
    "variants/count-booked-holds.patch": count_booked_holds,
    "variants/release-on-refusal.patch": release_on_refusal,
    "variants/all-or-nothing.patch": all_or_nothing,
    "variants/bloated.patch": bloated,
}


def write_patch(repo, seed, changed, target):
    for rel, text in changed.items():
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_text(text)
    git(repo, "add", "-A")
    target.parent.mkdir(exist_ok=True)
    target.write_text(git(repo, "diff", "--cached", "--no-color", "--no-ext-diff", "HEAD"))
    git(repo, "reset", "-q", "--hard")


def main(argv):
    seed = final_tree(argv[0] if argv else None)
    with tempfile.TemporaryDirectory() as temp:
        repo = Path(temp)
        base = commit_history(repo, stages(seed))
        git(repo, "bundle", "create", "-q", str(TASK / "seed.bundle"), "--all")
        for name, fix in VARIANTS.items():
            write_patch(repo, seed, fix(seed), TASK / name)
    task = json.loads((TASK / "task.json").read_bytes())
    task["base"] = base
    (TASK / "task.json").write_text(json.dumps(task, indent=2) + "\n")
    print(base)


if __name__ == "__main__":
    main(sys.argv[1:])
