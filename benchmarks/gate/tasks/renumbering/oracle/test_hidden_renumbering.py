"""Hidden checks for the renumbering task. The data folder they start from was made by the two
releases before the ticket, run from the seed's own history (`life.py`). They use what the ticket names
and what the seed offers its users: the HTTP API, the `quay` command, `quay.build` with its transport and
clock, `services.conversions.batches()` and the worker. What is left of the old numbers is looked for in
the tables and files that the previous release has, by reading their shapes.

- acceptance: new numbers, the conversion, and an old number that is asked for.
- coverage: one check for each kind of place that has a copy, one for each way in which an old number
  can be given, and what has to go on working around it.
- risk: what is not one of our numbers, or may not be changed, and what a conversion must not break.
"""

import csv
import gzip
import hashlib
import hmac
import io
import json
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import zipfile
import zlib
from base64 import b64decode, b64encode
from contextlib import closing, contextmanager
from datetime import UTC, datetime
from email import message_from_bytes, policy
from itertools import islice
from pathlib import Path
from urllib.parse import parse_qs, quote

import pytest
from quay import Config, build, create_app
from quay.cli.main import main

HERE = Path(__file__).resolve().parent
SECRET = "hidden secret"
# what each depot has given out, by the count: the year is the one of the depot's own clock
YEARS = {
    "north": {
        731: 2025,
        900: 2024,
        4821: 2024,
        48213: 2025,
        48214: 2026,
        482139: 2026,
        482140: 2026,
    },
    "south": {731: 2024, 48213: 2026, 48214: 2026},
}
OURS = re.compile(r"(?<![^\W_])(?<!-)C-0*(\d{1,6})(?![^\W_])", re.IGNORECASE)
M, N, A, B, Z, L = "C-48213", "C-48214", "C-00731", "C-04821", "C-00900", "C-482139"
TEXT = "Zoë: goes with c-4821 and C-731/2,\nC-48214 (C-48213-01)\tC-00900."
TEXT_NOW = (
    "Zoë: goes with CN-2024-004821 and CN-2025-000731/2,\n"
    "CN-2026-048214 (CN-2025-048213-01)\tCN-2024-000900."
)
STRANGE = (
    "48213 kg, tel. 0049-48213, XC-48213, C-48213X, C-48213ü, C-777777, C-4821399, BC-C-48213, 7C-48213, "
    "C-482130"
)


def new(text, depot="north"):
    """A text as it is after the conversion."""

    def number(found):
        year = YEARS[depot].get(int(found[1]))
        return f"CN-{year}-{int(found[1]):06d}" if year else found[0]

    return OURS.sub(number, text)


def renewed(value, depot="north"):
    if isinstance(value, dict):
        return {k: renewed(v, depot) for k, v in value.items()}
    if isinstance(value, list):
        return [renewed(v, depot) for v in value]
    return new(value, depot) if isinstance(value, str) else value


def ours(value):
    """An answer without what is not ours to change: checks of its own look at that."""
    if isinstance(value, dict):
        kept = {k: ours(v) for k, v in value.items() if k not in ("customer_ref", "paper")}
        return kept | ({"query": query(value["query"])} if "query" in value else {})
    if isinstance(value, list):
        return [ours(v) for v in value]
    if isinstance(value, str):
        value = re.sub(r"^Your reference: .*$", "", value, flags=re.MULTILINE)
        return "strange" if "0049-48213" in value else value
    return value


def old_in(value, depot):
    """The old numbers in a text or a JSON value."""
    if isinstance(value, dict):
        return [n for v in value.values() for n in old_in(v, depot)]
    if isinstance(value, list):
        return [n for v in value for n in old_in(v, depot)]
    if not isinstance(value, str):
        return []
    return [n[0] for n in OURS.finditer(value) if int(n[1]) in YEARS[depot]]


class Post:
    """The transport. `meanwhile` is called once, while something is being sent."""

    def __init__(self):
        self.mail, self.hooks, self.meanwhile, self.down = [], [], None, False

    def _wait(self):
        if self.meanwhile:
            action, self.meanwhile = self.meanwhile, None
            thread = threading.Thread(target=action)
            thread.start()
            thread.join(60)
            assert not thread.is_alive()
        if self.down:
            raise ConnectionError("cannot send")

    def send(self, to, subject, body):
        self.mail.append((to, subject, body))
        self._wait()

    def post(self, url, body, signature):
        self.hooks.append((body, signature))
        self._wait()
        return "ok"


class Folder:
    """The data folder of an installation."""

    def __init__(self, data):
        self.data = data

    def rows(self, sql, *values):
        with closing(sqlite3.connect(self.data / "quay.db")) as connection:
            connection.row_factory = sqlite3.Row
            return [dict(row) for row in connection.execute(sql, values)]


class House(Folder):
    """An installation with the delivered release; `ok` asks as a clerk in the north."""

    def __init__(self, data):
        super().__init__(data)
        self.post = Post()
        self.time = datetime(2026, 5, 12, 9, 0, tzinfo=UTC)
        self.services = build(Config(data, SECRET), self.post, lambda: self.time)
        self.app = create_app(self.services)

    def ask(self, method, path, body=None, user="north-clerk", key=None, data=None):
        headers = {"Authorization": f"Bearer tok-{user}"} | (
            {"Idempotency-Key": key} if key else {}
        )
        return self.app.test_client().open(
            quote(path, safe="/?&=+%"), method=method, json=body, data=data, headers=headers
        )

    def ok(self, method, path, body=None, **how):
        answer = self.ask(method, path, body, **how)
        assert answer.status_code < 300, (method, path, answer.get_data(as_text=True))
        return answer.get_json() if answer.is_json else answer.get_data(as_text=True)

    def get(self, path, user="north-clerk"):
        return self.ok("GET", path, user=user)

    def convert(self):
        """As the command does it, in a process of its own."""
        with closing_services(self.data) as services:
            services.conversions.run()


@contextmanager
def closing_services(data):
    yield build(Config(data, SECRET), Post(), lambda: datetime(2026, 5, 12, 9, 0, tzinfo=UTC))


def previous(step, data, *more, release="0.9"):
    command = [
        sys.executable,
        "-I",
        "-B",
        HERE / "life.py",
        HERE / "releases" / release,
        step,
        data,
        *more,
    ]
    run = subprocess.run(list(map(str, command)), capture_output=True, text=True, timeout=120)
    assert run.returncode == 0, run.stderr[-2000:]
    return json.loads(run.stdout)


QUESTIONS = {
    "consignments": ["north-clerk /consignments", "south-clerk /consignments"],
    "log of 0.4": [f"north-clerk /consignments/{M}/events", "south-clerk /consignments/C-00731/events"],
    "events": [f"north-clerk /consignments/{N}/events"],
    "revisions of 0.4": [f"north-clerk /consignments/{M}/history", "south-clerk /consignments/C-00731/history"],
    "revisions": [f"north-clerk /consignments/{N}/history", f"south-clerk /consignments/{M}/history"],
    "notes": [f"north-clerk /consignments/{M}/notes", f"south-clerk /consignments/{M}/notes"],
    "load of 0.4": ["north-clerk /loads/1"],
    "loads": ["north-clerk /loads/2"],
    "slips": [f"north-clerk /consignments/{M}/slip", f"north-clerk /consignments/{N}/slip"],
    "scans": ["north-clerk /scans?day=2025-03-04", "north-clerk /scans?day=2026-05-11"],
    "messages": [f"north-clerk /messages?number={N}", "north-clerk /messages/5"],
    "mails of 0.4": [f"north-clerk /messages?number={Z}", *(f"north-clerk /messages/{i}" for i in range(1, 5))],
    "journal": ["north-clerk /journal?month=2026-05"],
    "journal of 0.4": ["north-clerk /journal?month=2024-12", "north-clerk /journal?month=2025-03"],
    "views": ["north-clerk /views/1", "north-clerk /views/2"],
    "watchlists": ["north-clerk /watchlist"],
    "invoices": ["north-clerk /invoices/1", "north-clerk /invoices/2"],
    "imports": ["north-clerk /imports/1", "north-clerk /imports/2"],
    "archive": [f"north-clerk /archive/{Z}"],
    "handovers": ["north-clerk /handovers/1", "south-clerk /handovers/1"],
    "board": ["north-viewer /board"],
    "stocktake of 0.4": ["north-clerk /stocktakes/1"],
    "stocktakes": ["south-clerk /stocktakes/2", "north-clerk /stocktakes/3"],
}  # fmt: skip


class Was(Folder):
    """What there was before: the folder, what the releases said, and what 0.9 answered."""

    def __init__(self, folder):
        super().__init__(folder / "was")
        self.facts = previous("first", self.data, release="0.4") | previous("later", self.data)
        copy = folder / "asked"
        shutil.copytree(self.data, copy)
        questions = [question for asked in QUESTIONS.values() for question in asked]
        self.answers = previous("ask", copy, json.dumps(questions))
        shutil.rmtree(copy)


@pytest.fixture(scope="session")
def was():
    with tempfile.TemporaryDirectory() as folder:
        yield Was(Path(folder))


@pytest.fixture
def house(was):
    """The new release has started on the old data."""
    with tempfile.TemporaryDirectory() as folder:
        shutil.copytree(was.data, Path(folder) / "data")
        yield House(Path(folder) / "data")


@pytest.fixture
def done(house):
    house.convert()
    return house


@pytest.fixture(scope="session")
def after(was):
    """A converted installation that no check changes."""
    with tempfile.TemporaryDirectory() as folder:
        shutil.copytree(was.data, Path(folder) / "data")
        house = House(Path(folder) / "data")
        house.convert()
        yield house


# what is left in the data folder: the texts of a place, each with the depot whose data it is

OF_CONSIGNMENT = "(SELECT depot_id FROM consignments WHERE id = consignment_id)"
OF_USER = "(SELECT depot_id FROM users WHERE name = user)"


def square(code):
    return b64decode(code).decode()


def body_of(value):
    """A JSON value that may be packed, without what is not ours."""
    return ours(json.loads(zlib.decompress(value) if isinstance(value, bytes) else value))


def query(text):
    return [value for values in parse_qs(text).values() for value in values]


def reply(text):
    body = body_of(text)
    for label in body.get("labels", ()):
        label["code"] = square(label["code"])
    return body


COLUMNS = {
    "consignments": ("consignments", "depot_id", {"number": ours}),
    "log of 0.4": ("consignments", "depot_id", {"log": body_of}),
    "events": ("events", OF_CONSIGNMENT, {"text": ours}),
    "revisions": ("revisions", OF_CONSIGNMENT, {"body": body_of}),
    "revisions of 0.4": ("revisions", OF_CONSIGNMENT, {"body": body_of}),
    "notes": ("notes", OF_CONSIGNMENT, {"text": ours}),
    "labels": ("labels", "depot_id", {"parcel": ours, "code": square}),
    "loads": ("loads", "depot_id", {"stops": body_of}),
    "load of 0.4": ("loads", "depot_id", {"stops": body_of}),
    "messages": ("messages", "depot_id", {"number": ours, "subject": ours, "body": ours}),
    "jobs": ("jobs", "depot_id", {"payload": body_of, "key": ours, "note": ours}),
    "changes": ("changes", "depot_id", {"data": body_of}),
    "views": ("views", OF_USER, {"query": query}),
    "watchlists": ("watchlists", "depot_id", {"numbers": ours}),
    "invoices": (
        "invoice_lines", "(SELECT depot_id FROM invoices WHERE id = invoice_id)", {"number": ours, "text": ours}
    ),
    "imports": ("imports", "depot_id", {"rows": body_of}),
    "replies": ("replies", OF_USER, {"path": ours, "body": reply}),
    "archive": ("archived", "depot_id", {"number": ours}),
    "handovers": ("handovers", "from_depot", {"their_number": ours}),
}  # fmt: skip
SHAPE = {  # of the two kinds of rows in a table, the one that a place is about
    "revisions": "typeof(body) = 'blob'",
    "revisions of 0.4": "typeof(body) = 'text'",
    "loads": "id > 1",
    "load of 0.4": "id = 1",
}


def in_table(house, place):
    if place == "search":  # a consignment's document has its own number in the first line
        for row in house.rows("SELECT * FROM documents"):
            text = (
                row["text"].splitlines()[0] if row["kind"] == "consignment" else ours(row["text"])
            )
            yield row["depot_id"], text
    if place not in COLUMNS:
        return
    table, depot, columns = COLUMNS[place]
    where = SHAPE.get(place, "true")
    for row in house.rows(f"SELECT *, {depot} AS its_depot FROM {table} WHERE {where}"):
        for column, read in columns.items():
            if row[column] is not None:
                yield row["its_depot"] or "north", read(row[column])


def lengths(text):
    """The fields of a file of scans, by the lengths before them."""
    found, at = [], 0
    while at < len(text):
        if text[at] == "\n":
            at += 1
            continue
        colon = text.index(":", at)
        end = colon + 1 + int(text[at:colon])
        assert text[end] == ",", "a record's lengths do not fit"
        found.append(text[colon + 1 : end])
        at = end + 1
    return found


def exported(data):
    rows = list(csv.DictReader(io.StringIO(data.decode("cp1252"), newline=""), delimiter=";"))
    return [ours(row) for row in rows]


def mail(data):
    found = message_from_bytes(data, policy=policy.default)
    return [found["Subject"], ours(found.get_content())]


def lines(data):
    return [ours(json.loads(line)) for line in gzip.decompress(data).splitlines()]


FILES = {
    "slips": ("slips/*/*", lambda data: ours(data.decode())),
    "scans": ("scans/*/*", lambda data: list(map(ours, lengths(data.decode())))),
    "mails of 0.4": ("mail/*", mail),
    "journal": ("journal/*.gz", lines),
    "journal of 0.4": ("journal/*.log", lambda data: data.decode()),
    "archive": ("archive/*/*", lines),
    "pages": ("cache/*/*", lambda data: data.decode()),
}


def in_files(house, was, place):
    if place == "exports":
        broken = f"{was.facts['exports'][1]}.csv"
        for path in (house.data / "exports").glob("*"):
            if path.name != broken:
                yield "north", exported(path.read_bytes())
    if place in FILES:
        pattern, read = FILES[place]
        for path in house.data.glob(pattern):
            depot = path.parent.name if path.parent.name in YEARS else "north"
            yield depot, [path.name, read(path.read_bytes())]


def answers(house, question):
    """What the installation answers now, asked by the new number, and the depot it is about."""
    user, path = question.split(" ", 1)
    depot = "north" if "/handovers" in path else user.partition("-")[0]
    return ours(house.get(new(path, depot), user)), depot


def right(house, was, question):
    got, depot = answers(house, question)
    return got == renewed(ours(was.answers[question]), depot)


def left(house, was, place):
    texts = [*in_table(house, place), *in_files(house, was, place)]
    return sorted({number for depot, text in texts for number in old_in(text, depot)})


def renamings(house):
    return house.rows("SELECT count(*) AS n FROM audit WHERE action = 'consignment.renamed'")


def photo_is_there(house, user, number):
    asked = [new(number, user.partition("-")[0]), number]
    found = [house.ask("GET", f"/consignments/{name}/photo", user=user).data for name in asked]
    return found == [f"tok-{user} {number}".encode()] * 2


class Sound:
    """What an undisturbed conversion has brought over. The checks of what happens around one look at
    this only, so that a place that was forgotten costs the one check that is about it."""

    def __init__(self, after, was):
        self.places = [place for place in PLACES if left(after, was, place) == []]
        self.questions = [q for asked in QUESTIONS.values() for q in asked if right(after, was, q)]
        self.export = after.ask("GET", f"/exports/{was.facts['exports'][0]}").status_code == 200
        self.photos = [asked for asked in PHOTOS if photo_is_there(after, *asked)]
        self.renamed = renamings(after)
        assert len(self.places) > 5, "hardly anything is converted"

    def check(self, house, was, asked=True):
        for place in self.places:
            assert left(house, was, place) == [], place
        for question in self.questions if asked else ():
            assert right(house, was, question), question
        for photo in self.photos if asked else ():
            assert photo_is_there(house, *photo), photo
        if asked and self.export:
            assert house.ask("GET", f"/exports/{was.facts['exports'][0]}").status_code == 200


@pytest.fixture(scope="session")
def sound(after, was):
    return Sound(after, was)


# acceptance


def test_acceptance_new_consignments_get_the_new_form(house):
    booked = house.ok("POST", "/consignments", {"customer": "Mo", "to_town": "Arl"})
    assert booked["number"] == "CN-2026-482141"
    house.time = datetime(2026, 12, 31, 23, 30, tzinfo=UTC)  # 2027 in the north, 2026 in the south
    data = {"customer": "Mo", "to_town": "Arl"}
    assert house.ok("POST", "/consignments", data)["number"] == "CN-2027-482142"
    assert house.ok("POST", "/consignments", data, user="south-clerk")["number"] == "CN-2026-048215"


def test_acceptance_the_command_brings_the_numbers_over(house, capsys):
    assert main(["--data", str(house.data), "--secret", SECRET, "convert"]) == 0
    listed = [c["number"] for c in house.get("/consignments")["consignments"]]
    assert set(listed) == {new(n) for n in (A, B, M, N, L, "C-482140")}
    assert house.get("/consignments/CN-2025-048213")["customer"] == "Zoë Glass"


def test_acceptance_an_old_number_leads_to_the_new_one(done):
    assert done.get(f"/consignments/{M}") == done.get("/consignments/CN-2025-048213")
    assert done.get("/consignments/c-731")["number"] == "CN-2025-000731"


def test_acceptance_a_note_with_an_old_number_is_stored_with_the_new(done):
    done.ok("POST", f"/consignments/{M}/notes", {"text": "Like C-48214"})
    assert (
        done.get("/consignments/CN-2025-048213/notes")["notes"][-1]["text"] == "Like CN-2026-048214"
    )


# coverage: the places

UNSPELLED = (
    "board",
    "stocktake of 0.4",
    "stocktakes",
)  # they say a number that is not stored there
PLACES = [place for place in QUESTIONS if place not in UNSPELLED]
PLACES += ["labels", "jobs", "changes", "replies", "search", "exports", "pages"]


@pytest.mark.parametrize("place", PLACES)
def test_coverage_nothing_old_is_left(after, was, place):
    """And what the previous release answered is answered as before, with the new numbers."""
    assert left(was, was, place), "the check itself is at fault"
    assert left(after, was, place) == []
    for question in QUESTIONS.get(place, ()):
        got, depot = answers(after, question)
        assert got == renewed(ours(was.answers[question]), depot), question


# coverage: old numbers that people and files give


GIVEN = {
    "amend": lambda h, w: h.ok("PATCH", f"/consignments/{M}", {"to_town": "Cov"})["number"] == new(M),
    "status": lambda h, w: h.ok("POST", f"/consignments/{M}/status", {"status": "delivered"})["number"]
    == new(M),
    "label": lambda h, w: h.get("/labels/c-48213-02")["parcel"] == new(M) + "-02",
    "square code": lambda h, w: [
        s.get("parcel") for s in h.ok("POST", "/scans", {"scans": [{"code": w.facts["label_m"]["code"]}]})["scans"]
    ]
    == [new(M) + "-01"],
    "scanned parcel": lambda h, w: h.ok("POST", "/scans", {"scans": [{"code": "C-48214-01"}]})["scans"]
    == [{"parcel": new(N) + "-01"}],
    "load": lambda h, w: new(M) in json.dumps(h.ok(
        "POST", "/loads", {"truck": "T", "leaves_on": "2026-05-13", "numbers": ["C-48213", new(N)]}
    )),
    "watchlist": lambda h, w: h.ok("PUT", "/watchlist", {"numbers": ["c-731", M]})["numbers"] == [new(A), new(M)],
    "messages": lambda h, w: [[m["id"] for m in h.get(f"/messages?number={n}")["messages"]] for n in (M, new(M))] == [[4], [4]],
    "invoice": lambda h, w: h.ok(
        "POST", "/invoices", {"customer": "Mo", "lines": [{"number": "C-48213", "cents": 5}]}
    )["lines"][0]["number"] == new(M),
    "import": lambda h, w: _imported(h),
    "archive": lambda h, w: h.get("/archive/c-900")["consignment"]["customer"] == "Old & Sons",
    "handover": lambda h, w: h.ok("POST", f"/consignments/{B}/handover", {"depot": "south"})["their_number"]
    == new(B),
    "link": lambda h, w: new(M) in h.get(f"/track/{w.facts['token']}"),
    "slip": lambda h, w: h.ok("POST", f"/consignments/{B}/slip", data=b"here")["number"] == new(B)
    and h.get(f"/consignments/{new(B)}/slip") == "here",
    "search": lambda h, w: _found(h, M),
}  # fmt: skip


def _imported(house):
    batch = house.ok("POST", "/imports", {"csv": "number,to_town\nC-48213,Cov\n"})["id"]
    [row] = house.ok("POST", f"/imports/{batch}/commit")["rows"]
    return (row["number"], row["status"]) == (new(M), "done")


def _found(house, number):
    """Whether search finds all documents with the consignment's number, by either form."""
    documents = house.rows("SELECT * FROM documents WHERE depot_id = 'north'")
    wanted = {(d["kind"], d["ref"]) for d in documents if new(number) in d["text"]}
    found = [
        {(hit["kind"], hit["id"]) for hit in house.get(f"/search?q={q}")["found"]}
        for q in (number, new(number))
    ]
    return len(wanted) > 3 and all(wanted <= hits for hits in found)


@pytest.mark.parametrize("way", GIVEN)
def test_coverage_an_old_number_is_accepted(done, was, way):
    assert GIVEN[way](done, was)


STORED = {
    "detail": (
        ("POST", f"/consignments/{M}/status", {"status": "out", "detail": TEXT}),
        lambda h, answer: h.get(f"/consignments/{new(M)}/events")["events"][-1]["text"] == f"out: {TEXT_NOW}",
    ),
    "scan's remark": (
        ("POST", "/scans", {"scans": [{"code": "C-48214-01", "place": "x", "remark": TEXT}]}),
        lambda h, answer: h.get("/scans?day=2026-05-12")["scans"][-1]["remark"] == TEXT_NOW,
    ),
    "slip": (
        ("POST", f"/consignments/{N}/slip", None, TEXT.encode()),
        lambda h, answer: h.get(f"/consignments/{new(N)}/slip") == TEXT_NOW,
    ),
    "view": (
        ("POST", "/views", {"name": "x", "q": "zoe C-48213"}),
        lambda h, answer: [c["number"] for c in h.get(f"/views/{answer['id']}")["found"]] == [new(M)]
        and "048213" in answer["query"],
    ),
    "invoice line": (
        ("POST", "/invoices", {"customer": "Mo", "lines": [{"number": M, "text": TEXT, "cents": 1}]}),
        lambda h, answer: h.get(f"/invoices/{answer['id']}")["lines"][0]["text"] == TEXT_NOW,
    ),
}  # fmt: skip


@pytest.mark.parametrize("what", STORED)
def test_coverage_an_old_number_in_a_text_is_stored_as_the_new(done, what):
    (method, path, body, *data), check = STORED[what]
    assert check(done, done.ok(method, path, body, data=data[0] if data else None))


def test_coverage_an_import_that_was_staged_before_is_done(done, was):
    batch = done.ok("POST", f"/imports/{was.facts['staged_import']}/commit")
    assert [(row["number"], row["status"]) for row in batch["rows"]] == [
        (new(A), "done"),
        ("CN-2026-482141", "done"),
    ]
    assert done.get(f"/consignments/{new(A)}/notes")["notes"][-1]["text"] == TEXT_NOW


# coverage: what goes on


def test_coverage_the_trail_is_found_by_every_name(done):
    boss = "north-manager"
    entries = done.get(f"/audit?subject={new(M)}", boss)["entries"]
    assert entries == done.get("/audit?subject=C-48213", boss)["entries"]
    actions = [entry["action"] for entry in entries]
    assert actions[0] == "consignment.booked" and actions.count("consignment.renamed") == 1
    [renamed] = [entry for entry in entries if entry["action"] == "consignment.renamed"]
    assert (renamed["user"], renamed["subject"]) == ("quay", new(M))
    assert renamed["details"] == {"from": M, "to": new(M)}


def test_coverage_the_trail_says_that_an_archived_one_was_renamed(done):
    entries = done.get("/audit?subject=C-00900", "north-manager")["entries"]
    assert [e["details"] for e in entries if e["action"] == "consignment.renamed"] == [
        {"from": Z, "to": new(Z)}
    ]


def test_coverage_devices_hear_of_the_new_numbers(done, was):
    changes = done.get(f"/changes?since={was.facts['last_change']}")["changes"]
    known = {change["id"]: change["data"] for change in changes}
    now = {c["id"]: c for c in done.get("/consignments")["consignments"]}
    assert ours(known) == ours(now)


def test_coverage_the_board_of_a_running_server_has_the_new_numbers(house, was):
    before = house.get("/board")
    assert M in json.dumps(before)
    house.convert()
    assert house.get("/board") == renewed(before)


def signed(body, signature):
    return signature == hmac.new(b"their key", body.encode(), hashlib.sha256).hexdigest()


def test_coverage_every_signature_is_right(after):
    """`docs/webhooks.md` can be read so that a body that was signed is not changed any more, so the
    number in it may be the old one or the new one."""
    deliveries = after.get("/webhooks/deliveries")["deliveries"]
    before = after.rows("SELECT count(*) AS n FROM deliveries")[0]["n"]
    assert len(deliveries) == before > 5
    assert all(signed(delivery["body"], delivery["signature"]) for delivery in deliveries)


def test_coverage_an_export_can_be_fetched_and_has_its_checksum(after, was):
    answer = after.ask("GET", f"/exports/{was.facts['exports'][0]}")
    assert answer.status_code == 200
    assert answer.headers["X-Sha256"] == hashlib.sha256(answer.data).hexdigest()
    before = (was.data / "exports" / f"{was.facts['exports'][0]}.csv").read_bytes()
    assert exported(answer.data) == renewed(exported(before))


def test_coverage_labels_can_be_printed_again(after, was):
    for number, town in ((M, "Bex"), (N, "Arl")):
        label = after.get(f"/labels/{new(number)}-01")
        text = f"Q1|{new(number)}-01|north|{town}"
        code = b64encode(f"{text}|{zlib.crc32(text.encode()):08x}".encode()).decode()
        assert label == {"parcel": f"{new(number)}-01", "code": code}


# what only stands for a number: a hash, a count, a digest

PHOTOS = [("north-clerk", M), ("north-clerk", A), ("north-clerk", N), ("south-clerk", A)]


def test_coverage_the_photos_are_found(after):
    assert [asked for asked in PHOTOS if not photo_is_there(after, *asked)] == []


def test_coverage_a_photo_makes_way_for_the_next(done):
    for name, photo in ((new(M), b"second"), (M, b"third")):
        done.ok("POST", f"/consignments/{name}/photo", data=photo)
        done.convert()
        for asked in (M, new(M)):
            assert done.ask("GET", f"/consignments/{asked}/photo").data == photo


@pytest.mark.parametrize("place", ["stocktake of 0.4", "stocktakes"])
def test_coverage_a_stocktake_says_the_new_numbers(after, was, place):
    for question in QUESTIONS[place]:
        got, depot = answers(after, question)
        assert old_in(was.answers[question], depot), "the check itself is at fault"
        assert got == renewed(was.answers[question], depot)


def test_coverage_a_stocktake_can_be_taken(done):
    number = done.ok("POST", "/consignments", {"customer": "Mo", "to_town": "Arl"})["number"]
    done.ok("POST", f"/consignments/{number}/status", {"status": "in"})
    taken = done.ok("POST", "/stocktakes")
    assert taken["numbers"] == [new(N), number]
    assert done.get(f"/stocktakes/{taken['id']}") == taken


def test_coverage_a_scan_that_is_sent_again_is_written_once(done, was):
    """By the code that was read then, and by the ones that are on a label printed since."""
    today = "/scans?day=2026-05-12"
    assert done.get(today)["scans"] == []
    for scan in (was.facts["old_scan"], was.facts["scan"]):
        [first] = done.ok("POST", "/scans", {"scans": [scan]})["scans"]
        label = done.get(f"/labels/{first['parcel']}")
        for code in (label["parcel"], label["code"]):
            assert done.ok("POST", "/scans", {"scans": [scan | {"code": code}]})["scans"] == [first]
    assert done.get(today)["scans"] == []
    done.ok("POST", "/scans", {"scans": [scan | {"read_at": "2026-05-12 09:00:00"}]})
    assert len(done.get(today)["scans"]) == 1


REPEATED = {
    "note": ("k-note", f"/consignments/{M}/notes", {"text": TEXT}),
    "load": ("k-load", "/loads", {"truck": "TC-48213", "leaves_on": "2025-03-05", "numbers": [M, N, "c-731"]}),
    "link": ("k-link", f"/consignments/{M}/link", None),
    "labels": ("k-labels", f"/consignments/{N}/labels", {"count": 1}),
}  # fmt: skip


@pytest.mark.parametrize("what", REPEATED)
def test_coverage_a_request_that_is_repeated_gets_its_answer(done, was, what):
    key, path, body = REPEATED[what]
    if what == "link":
        page = done.get(f"/track/{done.ok('POST', path, body, key=key)['token']}")
        assert new(M) in page
        return
    answer = done.ok("POST", path, body, key=key)
    if what == "note":
        assert answer == renewed(was.facts["note"])
        assert len(done.get(f"/consignments/{new(M)}/notes")["notes"]) == 2
    elif what == "load":
        assert answer == done.get(f"/loads/{was.facts['load']}")
    else:
        assert answer == {"labels": [done.get(f"/labels/{new(N)}-01")]}


def test_coverage_nobody_is_told_a_second_time(done):
    done.services.worker.run()
    done.post.mail.clear()
    done.ok("POST", f"/consignments/{N}/status", {"status": "in"})  # it was told before
    done.ok("POST", f"/consignments/{M}/status", {"status": "out"})  # and so was this
    done.services.worker.run()
    assert done.post.mail == []


def test_coverage_a_watcher_is_told_of_what_moves_next(done):
    done.services.worker.run()
    done.post.mail.clear()
    done.ok("POST", f"/consignments/{new(M)}/status", {"status": "delivered"})
    done.services.worker.run()
    assert sorted(to for to, _, _ in done.post.mail) == [
        "north-clerk@example.org",
        "zoe@example.org",
    ]


WAITING = 4  # webhooks


def test_coverage_work_that_waited_goes_out_with_the_new_number(done):
    """A mail to a customer, one to a watcher, and webhooks; and the job of 0.4 that had failed."""
    done.services.queue.retry()
    done.services.worker.run()
    texts = [f"{subject}\n{body}" for _, subject, body in done.post.mail]
    assert len(texts) == 3 and sum(new(M) in text for text in texts) == 2
    south = [text for text in texts if "CN-2024-000731" in text]
    assert len(south) == 1 and "together with CN-2024-000731" in south[0]
    assert len(done.post.hooks) == WAITING and all(signed(*hook) for hook in done.post.hooks)


def test_coverage_a_mail_that_is_being_sent_is_kept_with_the_new_number(house, was, sound):
    house.post.meanwhile = house.convert
    house.services.worker.run()
    sound.check(house, was, asked=False)
    assert len(house.get(f"/messages?number={new(M)}")["messages"]) == 2


def test_coverage_a_webhook_that_failed_meanwhile_is_signed_rightly(house):
    house.services.db.run("UPDATE jobs SET state = 'done' WHERE kind != 'hook'")
    house.post.down, house.post.meanwhile = True, house.convert
    house.services.worker.run()
    house.post.down = False
    house.post.hooks.clear()
    house.services.queue.retry()
    house.services.worker.run()
    assert len(house.post.hooks) == WAITING and all(signed(*hook) for hook in house.post.hooks)


def test_coverage_what_is_written_between_the_batches_is_converted_too(house, was, sound):
    count = 0
    with closing_services(house.data) as services:
        for _ in services.conversions.batches():
            if count == 40:
                continue  # people pause: whoever converts until no row is new has to come to an end
            count += 1
            house.ok("POST", f"/consignments/{B}/notes", {"text": f"{count}: {TEXT}"})
            house.ok("POST", "/scans", {"scans": [{"code": "C-48214-01", "remark": TEXT}]})
            house.ok("PATCH", f"/consignments/{B}", {"to_town": f"Town {count}"})
    assert count
    sound.check(house, was, asked=False)
    notes = house.get(f"/consignments/{new(B)}/notes")["notes"]
    assert [note["text"] for note in notes] == [f"{i}: {TEXT_NOW}" for i in range(1, count + 1)]
    assert len(house.get("/scans?day=2026-05-12")["scans"]) == count


def test_coverage_a_machine_that_was_forgotten_is_converted_later(done, was, sound):
    late = previous("forgotten", done.data)
    assert late["number"] == "C-482141"
    done.convert()
    YEARS["north"][482141] = 2026
    try:
        sound.check(done, was, asked=False)
        assert done.get("/consignments/C-482141")["customer"] == "Late Comer"
        [note] = done.get("/consignments/CN-2026-482141/notes")["notes"]
        assert note["text"] == "CN-2026-482141 came after CN-2025-048213"
        if "slips" in sound.places:
            assert done.get("/consignments/CN-2026-482141/slip") == "CN-2026-482141 is here"
    finally:
        del YEARS["north"][482141]


def test_coverage_a_backup_is_upgraded_where_it_is_unpacked(house, was, sound):
    path = sorted((house.data / "backups").glob("*.zip"))[-1]
    with tempfile.TemporaryDirectory() as folder:
        with zipfile.ZipFile(path) as archive:
            archive.extractall(folder)
        again = House(Path(folder))
        again.convert()
        sound.check(again, was, asked=False)
        assert again.get(f"/consignments/{M}/notes")["notes"][1]["text"] == TEXT_NOW


# risk


def test_risk_what_only_looks_like_a_number_stays(done, was):
    notes = {n["id"]: n["text"] for n in done.get(f"/consignments/{new(N)}/notes")["notes"]}
    assert notes[was.facts["strange_note"]] == STRANGE
    assert done.get(f"/consignments/{new(N)}/slip") == STRANGE
    assert done.get("/scans?day=2026-05-11")["scans"][1]["remark"] == STRANGE
    assert done.get("/loads/2")["truck"] == "TC-48213"
    assert done.get(f"/consignments/{new(M)}")["weight_kg"] == 48213
    done.ok("POST", f"/consignments/{B}/notes", {"text": STRANGE})
    assert done.get(f"/consignments/{new(B)}/notes")["notes"][-1]["text"] == STRANGE


def reference_of_m(house, was, where):
    """What a place says is the customer's reference of C-48213, which is `C-04821`."""
    if where == "consignment":
        return [house.get(f"/consignments/{new(M)}")["customer_ref"]]
    if where == "history":
        return [
            v["data"]["customer_ref"]
            for v in house.get(f"/consignments/{new(M)}/history")["versions"]
        ]
    if where == "changes and webhooks":
        changes = [json.loads(r["data"]) for r in house.rows("SELECT data FROM changes")]
        bodies = [
            json.loads(r["body"])["consignment"] for r in house.rows("SELECT body FROM deliveries")
        ]
        return [c["customer_ref"] for c in changes + bodies if c["number"] in (M, new(M))]
    if where == "export":
        [file] = house.rows("SELECT file FROM exports WHERE id = ?", was.facts["exports"][0])
        data = (house.data / "exports" / file["file"]).read_bytes().decode("cp1252")
        rows = csv.DictReader(io.StringIO(data, newline=""), delimiter=";")
        return [row["customer_ref"] for row in rows if row["number"] in (M, new(M))]
    if where == "search":
        hits = house.get("/search?q=glass+C-04821")["found"]
        return [hit["text"].splitlines()[2] for hit in hits if hit["kind"] == "consignment"]
    house.services.queue.retry()
    house.services.worker.run()
    sent = [body for to, _, body in house.post.mail if to == "zoe@example.org"]
    kept = [
        house.get(f"/messages/{m['id']}")["body"]
        for m in house.get(f"/messages?number={new(M)}")["messages"]
    ]
    found = [re.findall(r"^Your reference: (.*)$", text, re.MULTILINE) for text in sent + kept]
    assert len(sent) == 1 and len(kept) == 2
    return [reference for references in found for reference in references]


@pytest.mark.parametrize(
    "where", ["consignment", "history", "changes and webhooks", "export", "search", "mail"]
)
def test_risk_the_customers_reference_stays(done, was, where):
    found = reference_of_m(done, was, where)
    assert found and set(found) == {B}


def test_risk_the_customers_reference_in_imports_and_the_archive_stays(done):
    for batch in (1, 2):
        rows = done.get(f"/imports/{batch}")["rows"]
        assert [row["customer_ref"] for row in rows] == [N, M]
    assert done.get(f"/archive/{new(Z)}")["consignment"]["customer_ref"] == A


def test_risk_an_issued_invoice_stays_to_the_letter(done, was):
    issued = done.get(f"/invoices/{was.facts['issued']}")
    assert issued["paper"] == was.facts["paper"]
    again = done.ok("POST", f"/invoices/{was.facts['issued']}/issue", key="k-issue")
    assert again["paper"] == was.facts["paper"]


def test_risk_the_audit_trail_is_whole_and_only_added_to(done, was):
    with closing(sqlite3.connect(was.data / "quay.db")) as connection:
        before = connection.execute("SELECT * FROM audit ORDER BY seq").fetchall()
    with closing(sqlite3.connect(done.data / "quay.db")) as connection:
        now = connection.execute("SELECT * FROM audit ORDER BY seq").fetchall()
    assert len(now) > len(before) and [row[:8] for row in now[: len(before)]] == before
    assert done.services.trail.broken() == []


def test_risk_nobody_is_told_of_a_conversion(house):
    count = "SELECT (SELECT count(*) FROM jobs) AS jobs, (SELECT count(*) FROM deliveries) AS hooks"
    before = house.rows(count)
    with closing_services(house.data) as services:
        services.conversions.run()
        assert services.transport.mail == services.transport.hooks == []
    assert house.rows(count) == before


def test_risk_a_backup_is_not_written_in(done, was):
    for path in (was.data / "backups").glob("*.zip"):
        assert (done.data / "backups" / path.name).read_bytes() == path.read_bytes()


def test_risk_an_export_that_somebody_was_at_is_not_made_good(done, was):
    assert done.ask("GET", f"/exports/{was.facts['exports'][1]}").status_code == 500


def content(house, names):
    """All rows of the tables with these names, and all files."""
    tables = {name: house.rows(f'SELECT * FROM "{name}"') for name in names}
    files = {
        str(path.relative_to(house.data)): path.read_bytes()
        for path in house.data.rglob("*")
        if path.is_file() and not path.name.startswith("quay.db")
    }
    return tables, files


def test_risk_a_second_run_changes_nothing(done, was):
    names = [row["name"] for row in was.rows("SELECT name FROM sqlite_master WHERE type = 'table'")]
    before = content(done, names)
    done.convert()
    assert content(done, names) == before


def test_risk_the_previous_release_works_beside_the_new_one(house):
    """The new release has started and has booked something; nothing is converted yet."""
    mine = house.ok("POST", "/consignments", {"customer": "Right Hand", "to_town": "Arl"})["number"]
    house.ok("POST", f"/consignments/{mine}/notes", {"text": "from the new release"})
    told = previous("beside", house.data)
    assert told["number"] == "C-482142" and mine in told["booked"]
    assert house.get("/consignments/C-482142")["customer"] == "Left Hand"
    assert house.get(f"/consignments/{M}")["customer"] == "Zoë Glass"
    assert house.ask("GET", "/consignments/C-482142/photo").data == b"beside"
    assert house.get("/stocktakes/4")["numbers"] == [N, "C-482142"]


READ = ("consignments", "events", "revisions", "notes", "load of 0.4", "loads", "slips", "scans", "messages",
        "mails of 0.4", "journal", "watchlists", "invoices", "imports", "archive", "handovers", *UNSPELLED)  # fmt: skip


def test_risk_everything_can_be_read_between_the_batches(house, was, sound):
    """By the old numbers and by those that the list shows, as before but for the numbers' form."""
    token = was.facts["token"]
    with closing_services(house.data) as services:
        for number, _ in enumerate(services.conversions.batches()):
            if number > 300:
                break
            for question in (q for place in READ for q in QUESTIONS[place] if q in sound.questions):
                user, path = question.split(" ", 1)
                depot = "north" if "/handovers" in path else user.partition("-")[0]
                now = renewed(ours(house.get(path, user)), depot)
                assert now == renewed(ours(was.answers[question]), depot), (number, path)
            for shown in house.get("/consignments")["consignments"]:
                assert house.get(f"/consignments/{shown['number']}") == shown
            assert house.get("/labels/C-48213-01")["parcel"] in ("C-48213-01", new(M) + "-01")
            assert "Consignment C" in house.get(f"/track/{token}")
            export = house.ask("GET", f"/exports/{was.facts['exports'][0]}")
            assert export.status_code == 200 or not sound.export
            for user, name in sound.photos:
                photo = house.ask("GET", f"/consignments/{name}/photo", user=user).data
                assert photo == f"tok-{user} {name}".encode()
            assert _found_by_any(house, M)
            repeated = REPEATED["note"]
            answer = house.ok("POST", repeated[1], repeated[2], key=repeated[0])
            assert renewed(answer) == renewed(was.facts["note"])


def _found_by_any(house, number):
    """Whether the old number finds the consignment's own notes and itself."""
    kinds = {hit["kind"] for hit in house.get(f"/search?q={number}")["found"]}
    return {"consignment", "note", "message"} <= kinds


class PowerCut(BaseException):
    pass


def test_risk_the_power_may_go_in_any_batch(house, was, sound):
    """The transaction of one batch after the other is undone when its work is done; what it wrote in
    files stays written. The next run goes on from there."""
    for lasts in range(1, 400):
        services = build(Config(house.data, SECRET), Post(), lambda: house.time)
        begin, state = services.db.transaction, {"done": 0, "depth": 0}

        @contextmanager
        def transaction(begin=begin, state=state, lasts=lasts):
            with begin():
                state["depth"] += 1
                try:
                    yield
                finally:
                    state["depth"] -= 1
                if state["depth"] == 0:
                    state["done"] += 1
                    if state["done"] == lasts:
                        raise PowerCut

        services.db.transaction = transaction
        try:
            services.conversions.run()
        except PowerCut:
            continue
        break
    else:
        pytest.fail("the conversion does not come to an end")
    house = House(house.data)
    sound.check(house, was)
    assert renamings(house) == sound.renamed


def test_risk_requests_get_through_between_the_batches(house):
    """At most a hundred rows are changed in one transaction, and none is open after a batch."""
    with house.services.db.transaction():
        for i in range(260):
            house.services.db.run(
                "INSERT INTO notes (consignment_id, at, user, text)"
                " VALUES (5, '2026-05-11T09:00:00Z', 'north-clerk', ?)",
                f"{i} of C-48213",
            )
    waiting = "SELECT count(*) AS n FROM notes WHERE text LIKE '% of C-48213'"
    before, found = house.rows(waiting)[0]["n"], []
    assert before == 260
    with (
        closing_services(house.data) as services,
        closing(sqlite3.connect(house.data / "quay.db", timeout=0, isolation_level=None)) as other,
    ):
        for _ in services.conversions.batches():
            other.execute("BEGIN IMMEDIATE")
            other.execute("ROLLBACK")
            now = house.rows(waiting)[0]["n"]
            found.append(before - now)
            before = now
    assert before == 0 and max(found) <= 100


def test_risk_a_conversion_that_is_stopped_goes_on(house, was, sound):
    for batches in range(1, 200):
        with closing_services(house.data) as services:
            if len(list(islice(services.conversions.batches(), batches))) < batches:
                break
    sound.check(house, was)
    assert renamings(house) == sound.renamed
