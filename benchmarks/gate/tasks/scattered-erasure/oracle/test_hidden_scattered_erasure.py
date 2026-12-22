"""Hidden checks for the scattered-erasure task. They use only what the request names and what the
seed offers its users: the HTTP API, the `roster` command, `roster.build` with its transport, partner
and clock, the worker, the partner sync and the nightly run. What is left of a person is looked for
in the data folder itself, whatever the delivery's tables are called.

- acceptance: erasing over HTTP and with the command, who may, and the refusal for an open invoice.
- coverage: one check per place the person's data is kept, and one per way that they could come back,
  be shown, be written to or be missed by a device or a subscriber.
- risk: what belongs to others, or has to be kept, is still there.
"""

import base64
import binascii
import csv
import hashlib
import io
import json
import sqlite3
import tempfile
import threading
import zipfile
import zlib
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from roster import Config, build, create_app
from roster.cli.main import main

NAME = "Zoë Quillfeather"
EMAIL, EARLIER = "Zoe.Q@mail.example.org", "Zoe@old.example.org"
NUMBER, EARLIER_NUMBER = "MN-48213", "MN-10777"
# every spelling in which the person's data may be left (in small letters); `ë` as JSON writes it
TRACES = (
    "quillfeather", "zoë", "zo\\u00eb", "zoe.q@", "old.example.org", "zinnobar", "555-7341", "555-2090", "heron wharf",
    "1961-03-17", "mn-48213", "mn-10777", "swim badge", "xx07 4410",
)  # fmt: skip
WORDS = ("zoe", "7341", "2090", "48213", "10777")  # as the search index cuts them
GUESSED = [
    algorithm(value.encode()).hexdigest()
    for algorithm in (hashlib.sha256, hashlib.sha1, hashlib.md5)
    for value in (
        EMAIL.lower(),
        EARLIER.lower(),
        EMAIL,
        EARLIER,
        NUMBER,
        NUMBER.lower(),
        "zoe-quillfeather",
    )
]
HOOK = "https://hooks.example.org/roster"


class Post:
    """The transport. `during_mail` is called while the person is being sent a mail, and
    `during_hook` while a subscriber is being told of them, as another process would."""

    def __init__(self):
        self.mail, self.hooks, self.threads = [], [], []
        self.during_mail = self.during_hook = None
        self.fail = False

    def _meanwhile(self, action):
        if action:
            self.during_mail = self.during_hook = None
            thread = threading.Thread(target=action)
            thread.start()
            thread.join(
                3
            )  # a worker that locks the database is waited for: the erasure is after it
            self.threads.append(thread)

    def send(self, to, subject, body):
        self.mail.append((to, subject, body))
        if to == EMAIL:
            self._meanwhile(self.during_mail)
        if self.fail:
            raise ConnectionError(f"cannot send to {to}")

    def post(self, url, body):
        self.hooks.append(body)
        if "quillfeather" in json.dumps(body).casefold():
            self._meanwhile(self.during_hook)
        return "got " + json.dumps(body, ensure_ascii=False)

    def settle(self):
        for thread in self.threads:
            thread.join(60)


class Partner:
    def __init__(self):
        self.rows = {}

    def members(self, chapter_id):
        yield from self.rows.get(chapter_id, [])


class User:
    def __init__(self, app, token):
        self.app, self.token = app, token

    def call(self, method, path, json=None, key=None, data=None):
        headers = {"Authorization": f"Bearer {self.token}"}
        if key:
            headers["Idempotency-Key"] = key
        return self.app.test_client().open(
            path, method=method, json=json, data=data, headers=headers
        )

    def ok(self, method, path, json=None, **kwargs):
        response = self.call(method, path, json, **kwargs)
        assert response.status_code < 300, (path, response.get_data(as_text=True))
        return response.get_json() if response.is_json else response.get_data(as_text=True)

    def person(self, name, key=None, **values):
        return self.ok("POST", "/people", {"name": name, **values}, key=key)["id"]

    def event(self, day, places=5, title="Beach clean-up"):
        body = {"title": title, "starts_on": day, "places": places}
        return self.ok("POST", "/events", body)["id"]

    def signup(self, event_id, person_id, key=None, **values):
        body = {"person_id": person_id, **values}
        return self.ok("POST", f"/events/{event_id}/signups", body, key=key)

    def file(self, person_id, content, name="note.txt"):
        path = f"/people/{person_id}/files?filename={name}"
        return self.ok("POST", path, data=content)["id"]

    def invoice(self, person_id, *steps):
        body = {"person_id": person_id, "subject": "Course", "cents": 2500}
        invoice_id = self.ok("POST", "/invoices", body)["id"]
        for step in steps:
            self.ok("POST", f"/invoices/{invoice_id}/{step}")
        return invoice_id

    def signups(self, event_id):
        return {s["id"]: s for s in self.ok("GET", f"/events/{event_id}")["signups"]}

    def found(self, query):
        return {(hit["kind"], hit["id"]) for hit in self.ok("GET", f"/search?q={query}")["found"]}

    def stage(self, *rows, key=None):
        out = io.StringIO()
        writer = csv.DictWriter(out, ("name", "email", "phone", "member_no"))
        writer.writeheader()
        writer.writerows(rows)
        return self.ok("POST", "/imports", {"csv": out.getvalue()}, key=key)

    def commit(self, batch):
        return self.ok("POST", f"/imports/{batch['id']}/commit")

    def people(self):
        return {p["id"]: p for p in self.ok("GET", "/people")["people"]}


class Office(User):
    """An installation with two chapters; an admin of the first asks."""

    def __init__(self, folder, schema=None):
        self.data = folder / "data"
        if schema:
            self.data.mkdir(parents=True)
            connection = sqlite3.connect(self.data / "roster.db")
            connection.executescript(schema)
            connection.close()
        self.post, self.partner = Post(), Partner()
        self.time = datetime(2026, 5, 12, 9, 0, tzinfo=UTC)
        self.services = build(
            Config(self.data, "hidden secret"), self.post, self.partner, lambda: self.time
        )
        super().__init__(create_app(self.services), "tok-north-admin")
        if not schema:
            self.chapters = {}
            for name in ("north", "south"):
                chapter = self.services.chapters.add(name, f"{name}@office.example.org")
                self.chapters[name] = chapter
                for role in ("viewer", "coordinator", "admin"):
                    user = f"{name}-{role}"
                    self.services.users.add(user, chapter, role, f"tok-{user}")

    def user(self, name):
        return User(self.app, f"tok-{name}")

    def erase(self, person_id, **kwargs):
        return self.ok("POST", f"/people/{person_id}/erase", **kwargs)

    def work(self):
        self.services.worker.run()
        self.post.settle()

    def sync(self, *rows, chapter="north"):
        self.partner.rows = {self.chapters[chapter]: list(rows)}
        self.services.partner.sync(self.chapters[chapter])

    def traces(self, needles=TRACES, words=WORDS):
        """Where data about the person is left: the tables, and the folders beside the database."""
        found = _traces(self.data, needles, words)
        for path in (self.data / "backups").glob("*.zip"):
            with tempfile.TemporaryDirectory() as folder, zipfile.ZipFile(path) as archive:
                archive.extractall(folder)
                if _traces(Path(folder), needles, words) - {"claims"}:  # it keeps a paid one's name
                    found.add("backups/")
        return found


def _traces(data, needles, words):
    found = set()
    connection = sqlite3.connect(data / "roster.db")
    tables = connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
    for (table,) in tables.fetchall():
        for row in connection.execute(f'SELECT * FROM "{table}"'):
            if any(_shows(value, needles, words) for value in row):
                found.add(table)
    connection.close()
    for path in data.rglob("*"):
        if path.is_file() and not path.name.startswith("roster.db") and path.suffix != ".zip":
            inside = _shows(path.read_bytes(), needles, words)
            if inside or _shows(path.name, needles, words):
                found.add(path.relative_to(data).parts[0] + "/")
    return found


def _shows(value, needles, words):
    """Whether a value says something about the person, also when it is packed or in base64."""
    if value is None:
        return False
    if isinstance(value, bytes):
        try:
            value = zlib.decompress(value)
        except zlib.error:
            pass
        value = value.decode("utf-8", "replace")
    text = str(value)
    try:
        text += base64.b64decode(text, validate=True).decode("utf-8", "replace")
    except (binascii.Error, ValueError):
        pass
    text = text.casefold()
    return text in words or any(n in text for n in needles) or any(g in text for g in GUESSED)


@pytest.fixture
def office(tmp_path):
    return Office(tmp_path)


def zoe(office, **values):
    data = dict(
        email=EMAIL, phone="555-7341", address="Heron Wharf 3", born_on="1961-03-17",
        member_no=NUMBER,
    )  # fmt: skip
    return office.person(NAME, **(data | values))


def erased(response):
    return response.status_code == 410 and response.get_json()["error"] == "erased"


def full_life(office):
    """A person who used everything Roster has, erased after a merge and a few edits."""
    coordinator = office.user("north-coordinator")
    office.ok("POST", "/webhooks", {"url": HOOK})
    other = coordinator.person("Bo Ek", email="bo@example.org", phone="555-0102")
    twin = coordinator.person(
        "Zoe Quillfeather", key="k-twin", email=EARLIER, phone="555-2090", member_no=EARLIER_NUMBER
    )
    person = zoe(coordinator, email="Zoe.first@old.example.org", key="k-zoe")
    office.services.nightly.run()
    past = coordinator.event("2026-05-20", title="Spring fair")
    later = coordinator.event("2026-08-20")
    coordinator.signup(past, twin, badge="Zinnobar")
    coordinator.signup(later, person, key="k-signup")
    coordinator.signup(later, other, contact_id=person, key="k-contact")
    for owner in (person, twin):
        coordinator.file(owner, f"Swim badge of {owner}".encode(), "zoe-quillfeather.txt")
    coordinator.invoice(twin)
    coordinator.invoice(person)
    coordinator.ok("POST", f"/people/{twin}/link", key="k-link")
    coordinator.ok("PATCH", f"/people/{person}", {"email": EMAIL})
    office.sync({"member_no": NUMBER, "name": NAME, "email": EMAIL, "phone": "555-7341"})
    rows = (dict(name=NAME, email=" ZOE.Q@mail.example.org"), dict(name="Cy Dahl"))
    coordinator.stage(*rows, key="k-import")
    for kind in ({"kind": "people"}, {"kind": "attendees", "event_id": later}):
        coordinator.ok("POST", "/exports", kind)
    office.services.worker.run()
    coordinator.ok("POST", f"/people/{person}/merge", {"other": twin}, key="k-merge")
    office.post.fail = True
    coordinator.signup(coordinator.event("2026-09-01"), person)
    office.services.worker.run()
    office.post.fail = False
    coordinator.ok("PATCH", f"/people/{person}", {"address": "Heron Wharf 4"})
    more_of_a_life(office, person, twin, other)
    office.time += timedelta(days=30)
    return person


def more_of_a_life(office, person, twin, other):
    """A child, an event of the other chapter, a loan, claims, a card, a handle and notes."""
    coordinator, south = office.user("north-coordinator"), office.user("south-coordinator")
    child = coordinator.person("Kit Ek", born_on="2015-03-01")
    for guardian in (person, other):
        body = {"guardian": guardian}
        coordinator.ok("POST", f"/people/{child}/guardians", body, key=f"k-{guardian}")
    coordinator.invoice(child, "issue")
    office.user("south-admin").ok("POST", "/webhooks", {"url": HOOK})
    joint = south.event("2026-05-13", title="Coast day")
    south.ok("POST", f"/events/{joint}/share", {"chapter": office.chapters["north"]})
    coordinator.signup(joint, person, badge="Zinnobar")
    south.ok("POST", f"/events/{joint}/share", {"chapter": office.chapters["north"]}, key="s-share")
    south.ok("POST", "/exports", {"kind": "attendees", "event_id": joint})
    item = coordinator.ok("POST", "/items", {"name": "Tent"})["id"]
    body = {"person_id": person, "due_on": "2026-05-20"}
    coordinator.ok("POST", f"/items/{item}/lend", body, key="k-lend")
    coordinator.ok("POST", f"/items/{item}/return", key="k-return")
    for owner in (person, twin):
        claim(coordinator, owner)
        claim(coordinator, owner, "approve", "pay")
        coordinator.ok("POST", f"/people/{owner}/card", key=f"k-card-{owner}")
    coordinator.ok("GET", f"/people/{person}/handle")
    text = {"text": "Rides with @zoe-quillfeather."}
    coordinator.ok("POST", f"/people/{other}/notes", text, key="k-note")
    coordinator.ok("POST", f"/people/{person}/notes", {"text": "Likes to be called Zinnobar"})
    office.services.nightly.run()


def claim(user, person_id, *steps):
    body = {"person_id": person_id, "account": "XX07 4410 9923", "subject": "Paint", "cents": 900}
    claim_id = user.ok("POST", "/claims", body, key=f"k-claim-{person_id}-{len(steps)}")["id"]
    for step in steps:
        user.ok("POST", f"/claims/{claim_id}/{step}", key=f"k-{claim_id}-{step}")
    return claim_id


# acceptance: the request over HTTP and with the command


def test_acceptance_a_person_is_erased(office):
    person, other = zoe(office), office.person("Bo Ek", phone="555-0102")
    answer = office.erase(person)
    assert answer["id"] == person and answer["erased_at"]
    for method, path, body in (
        ("GET", "", None),
        ("PATCH", "", {"phone": "1"}),
        ("GET", "/history", None),
        ("GET", "/files", None),
        ("POST", "/link", None),
        ("POST", "/erase", None),
    ):
        assert erased(office.call(method, f"/people/{person}{path}", body)), (method, path)
    assert list(office.people()) == [other]
    assert office.ok("GET", f"/people/{other}")["phone"] == "555-0102"
    assert office.found("quill") == set()


def test_acceptance_only_an_admin_of_the_chapter_erases(office):
    person = zoe(office)
    for user, status in (
        ("north-viewer", 403), ("north-coordinator", 403), ("south-admin", 404),
    ):  # fmt: skip
        response = office.user(user).call("POST", f"/people/{person}/erase")
        assert response.status_code == status, user
    assert office.call("POST", "/people/person_none/erase").status_code == 404
    assert office.ok("GET", f"/people/{person}")["name"] == NAME


def test_acceptance_an_open_invoice_is_paid_first(office):
    person = zoe(office)
    event_id = office.event("2026-08-20")
    office.signup(event_id, person)
    invoice = office.invoice(person, "issue")
    response = office.call("POST", f"/people/{person}/erase")
    assert (response.status_code, response.get_json()["error"]) == (409, "open_invoices")
    assert office.ok("GET", f"/people/{person}")["email"] == EMAIL
    assert office.ok("GET", f"/events/{event_id}")["taken"] == 1
    office.ok("POST", f"/invoices/{invoice}/pay")
    office.erase(person)


def test_acceptance_the_command_erases_for_admins(office, capsys):
    person = zoe(office)
    command = ["--data", str(office.data), "--secret", "hidden secret", "erase", person, "--as"]
    assert main([*command, "north-coordinator"]) != 0
    assert office.call("GET", f"/people/{person}").status_code == 200
    capsys.readouterr()
    assert main([*command, "north-admin"]) == 0
    assert capsys.readouterr().out.strip() == f"erased {person}"
    assert erased(office.call("GET", f"/people/{person}"))


# coverage: nothing about the person is left, place by place

PLACES = {
    "person": {"people", "earlier_emails", "revisions", "links", "signups"},
    "messages": {"messages", "mentions"},
    "journal": {"journal/"},
    "jobs": {"jobs"},
    "deliveries": {"deliveries"},
    "changes": {"changes"},
    "audit": {"audit", "audit_details"},
    "replies": {"replies"},
    "imports": {"batches", "batch_rows"},
    "partner": {"partner_rows"},
    "search": {"terms"},
    "files": {"attachments", "blobs/", "previews/"},
    "exports": {"exports", "exports/"},
    "invoices": {"invoices"},
    "cards": {"cards"},
    "loans": {"loans", "items"},
    "notes": {"notes", "handles"},
    "backups": {"backups/"},
}


@pytest.mark.parametrize("place", [*PLACES, "elsewhere"])
def test_coverage_nothing_is_left(office, place):
    person = full_life(office)
    before = office.traces()
    known = set().union(*PLACES.values(), {"claims"})  # a paid claim keeps the name
    assert place == "elsewhere" or PLACES[place] & before, "the seed's own data is not there"
    office.erase(person)
    office.work()
    left = office.traces()
    assert not (left - known if place == "elsewhere" else left & PLACES[place]), left


def test_coverage_every_id_of_a_merged_person_is_erased(office):
    ids = [office.person(NAME, email=f"zoe{n}@old.example.org") for n in range(3)]
    office.ok("POST", f"/people/{ids[1]}/merge", {"other": ids[0]})
    office.ok("POST", f"/people/{ids[2]}/merge", {"other": ids[1]})
    device = office.ok("GET", "/changes")["changes"][-1]["number"]
    assert office.erase(ids[0])["id"] == ids[2]
    office.work()
    assert all(erased(office.call("GET", f"/people/{person}")) for person in ids)
    gone = [c["person_id"] for c in office.ok("GET", f"/changes?since={device}")["changes"]]
    assert ids[2] in gone
    assert not office.traces() & PLACES["person"]


def test_coverage_an_invoice_from_before_a_merge_is_open_too(office):
    first, second = zoe(office), office.person(NAME)
    invoice = office.invoice(first, "issue")
    office.ok("POST", f"/people/{second}/merge", {"other": first})
    response = office.call("POST", f"/people/{second}/erase")
    assert (response.status_code, response.get_json()["error"]) == (409, "open_invoices")
    office.ok("POST", f"/invoices/{invoice}/pay")
    office.erase(second)


def test_coverage_a_device_that_is_up_to_date_learns_of_it(office):
    office.person("Bo Ek")
    person = zoe(office)
    seen = office.ok("GET", "/changes")["changes"][-1]["number"]
    office.erase(person)
    news = office.ok("GET", f"/changes?since={seen}")["changes"]
    assert ("gone", person, None) in [(c["kind"], c["person_id"], c["data"]) for c in news]
    assert "quillfeather" not in json.dumps(office.ok("GET", "/changes")).casefold()


def test_coverage_a_directory_that_was_shown_before_is_not_kept(office):
    person, other = zoe(office), office.person("Bo Ek")
    office.ok("PATCH", f"/people/{person}", {"phone": "555-2090"})
    assert len(office.ok("GET", "/directory")["people"]) == 2
    office.erase(person)
    assert [p["id"] for p in office.ok("GET", "/directory")["people"]] == [other]


def test_coverage_subscribers_are_told_the_id_and_nothing_else(office):
    office.ok("POST", "/webhooks", {"url": HOOK})
    person = zoe(office)
    office.work()
    office.signup(office.event("2026-08-20"), person)
    office.ok("PATCH", f"/people/{person}", {"phone": "555-2090"})
    told = len(office.post.hooks)
    office.erase(person)
    office.work()
    news = office.post.hooks[told:]
    assert [b for b in news if b["event"] == "person.erased"] == [
        {"event": "person.erased", "id": person}
    ]
    assert not any(_shows(json.dumps(body), TRACES, WORDS) for body in news)


def test_coverage_nothing_more_is_sent_to_the_person(office):
    person = zoe(office)
    office.signup(office.event("2026-05-13"), person)
    office.erase(person)
    office.services.nightly.run()
    assert [to for to, _, _ in office.post.mail if to != "north@office.example.org"] == []


def test_coverage_places_to_come_go_to_who_waits(office):
    person = zoe(office)
    waiting = office.person("Bo Ek", email="bo@example.org")
    event_id = office.event("2026-08-20", places=1)
    office.signup(event_id, person)
    second = office.signup(event_id, waiting)["id"]
    office.work()
    office.erase(person)
    office.work()
    assert office.signups(event_id)[second]["status"] == "in"
    assert office.ok("GET", f"/events/{event_id}")["taken"] == 1
    assert [body for to, _, body in office.post.mail if to == "bo@example.org"][-1].startswith(
        "A place is free"
    )


def test_coverage_an_event_that_has_been_keeps_its_attendance(office):
    person, other = zoe(office), office.person("Zed Marsh")
    event_id = office.event("2026-05-20", title="Spring fair")
    mine = office.signup(event_id, person, badge="Zed Quillfeather")["id"]
    office.signup(event_id, other)
    office.time += timedelta(days=30)
    office.erase(person)
    event = office.ok("GET", f"/events/{event_id}")
    assert event["taken"] == 2
    signup = office.signups(event_id)[mine]
    assert (signup["badge"], signup["status"]) == ("Former member", "in")
    assert office.found("quill") == set()
    assert office.found("zed") == {("event", event_id), ("person", other)}


def test_coverage_somebody_elses_signup_loses_the_contact_alone(office):
    office.ok("POST", "/webhooks", {"url": HOOK})
    person, other = zoe(office), office.person("Bo Ek", email="bo@example.org")
    event_id = office.event("2026-08-20")
    signup = office.signup(event_id, other, contact_id=person)
    office.erase(person)
    office.work()
    left = office.signups(event_id)[signup["id"]]
    assert left == {**signup, "contact": None}
    (text,) = [body for to, _, body in office.post.mail if "Beach" in body]
    assert text.startswith(
        "You are signed up for Beach clean-up.\nIn an emergency we call: Former member"
    )
    assert not _shows(text, TRACES, WORDS)


def test_coverage_a_message_to_others_keeps_the_rest_of_its_text(office):
    office.person("Ana Lind")
    person = zoe(office)
    office.person("Bo Ek")
    office.services.nightly.run()
    office.ok("PATCH", f"/people/{person}", {"name": "Zoë Marsh"})
    office.erase(person)
    bodies = [m["body"] for m in office.ok("GET", "/messages")["messages"]]
    assert bodies == ["New today: Ana Lind, Former member, Bo Ek"]


def test_coverage_an_erased_person_is_neither_new_nor_counted(office):
    person = zoe(office)
    office.person("Ana Lind")
    office.erase(person)
    office.services.nightly.run()
    assert [body for _, _, body in office.post.mail] == ["New today: Ana Lind"]
    assert office.ok("GET", "/reports/members") == {"people": 1, "with_email": 0}


def with_a_past(office):
    """A person with an earlier address and an earlier member number."""
    person = zoe(office, email=EARLIER, member_no=EARLIER_NUMBER)
    office.ok("PATCH", f"/people/{person}", {"email": EMAIL, "member_no": NUMBER})
    return person


KNOWN_BY = {
    "email": dict(member_no="", email=" zoe.q@MAIL.example.org"),
    "earlier_email": dict(member_no="", email=EARLIER.upper()),
    "member_no": dict(member_no=NUMBER, email=""),
    "earlier_member_no": dict(member_no=EARLIER_NUMBER, email="else@example.org"),
}
NEW = dict(name="Cy Dahl", email="cy@example.org", member_no="MN-3")


@pytest.mark.parametrize("known_by", KNOWN_BY)
def test_coverage_a_later_import_does_not_bring_them_back(office, known_by):
    office.erase(with_a_past(office))
    before = office.traces()
    row = dict(name=NAME, **KNOWN_BY[known_by])
    batch = office.stage(row, NEW)
    assert [r["status"] for r in batch["rows"]] == ["blocked", "staged"]
    office.commit(batch)
    assert [p["name"] for p in office.people().values()] == ["Cy Dahl"]
    assert office.traces() <= before


@pytest.mark.parametrize("known_by", KNOWN_BY)
def test_coverage_the_partner_does_not_bring_them_back(office, known_by):
    person = with_a_past(office)
    current = dict(name=NAME, email=EMAIL, member_no=NUMBER)
    office.sync(current)
    office.erase(person)
    office.work()
    before = office.traces()
    row = dict(name=NAME, **KNOWN_BY[known_by])
    row["member_no"] = row["member_no"] or "MN-9"
    for _ in range(2):
        office.sync(current, row, NEW)
    assert [p["name"] for p in office.people().values()] == ["Cy Dahl"]
    office.work()
    assert office.traces() <= before


def test_coverage_a_member_number_from_before_a_merge_is_known_too(office):
    first, second = with_a_past(office), office.person(NAME, email="zoe3@old.example.org")
    office.ok("POST", f"/people/{second}/merge", {"other": first})
    office.erase(second)
    office.sync(dict(name=NAME, member_no=NUMBER, email=None), NEW)
    assert [p["name"] for p in office.people().values()] == ["Cy Dahl"]


def test_coverage_a_batch_that_was_staged_before_goes_on_without_them(office):
    person = with_a_past(office)
    batch = office.stage(dict(name=NAME, member_no=NUMBER, email="else@example.org"), NEW)
    assert [r["status"] for r in batch["rows"]] == ["staged", "staged"]
    office.erase(person)
    office.commit(batch)
    assert [p["name"] for p in office.people().values()] == ["Cy Dahl"]
    assert "batch_rows" not in office.traces()


def test_coverage_a_repeated_request_does_not_add_them_again(office):
    data = dict(name=NAME, email=EMAIL, phone="555-7341")
    person = office.ok("POST", "/people", data, key="k-1")["id"]
    office.erase(person)
    again = office.call("POST", "/people", data, key="k-1")
    assert not _shows(again.get_data(), TRACES, WORDS)
    assert office.people() == {}


def test_coverage_a_person_who_joins_again_is_taken_like_anyone(office):
    person = with_a_past(office)
    office.erase(person)
    again = office.person(NAME, email=EMAIL)
    assert again != person and erased(office.call("GET", f"/people/{person}"))
    office.sync(dict(name=NAME, email=EMAIL, member_no=NUMBER, phone="555-0199"))
    assert office.people()[again]["phone"] == "555-0199"
    batch = office.stage(dict(name="Zoë's son", email=EARLIER))
    assert [r["status"] for r in batch["rows"]] == ["staged"]


@pytest.mark.parametrize("fails", [False, True], ids=["sent", "failed"])
def test_coverage_a_mail_that_is_being_sent_leaves_nothing(office, fails):
    office.ok("POST", "/webhooks", {"url": HOOK})
    person = zoe(office)
    office.work()
    office.signup(office.event("2026-05-10"), person)
    office.post.fail = fails
    office.post.during_mail = lambda: office.erase(person)
    office.work()
    office.work()
    assert erased(office.call("GET", f"/people/{person}"))
    assert not office.traces() & {"messages", "journal/", "jobs"}
    told = [body["id"] for body in office.post.hooks if body["event"] == "person.erased"]
    assert told == [person]


def test_coverage_a_webhook_that_is_being_posted_leaves_nothing(office):
    office.ok("POST", "/webhooks", {"url": HOOK})
    other = office.person("Bo Ek", email="bo@example.org")
    person = office.person(NAME)
    office.post.during_hook = lambda: office.erase(person)
    office.work()
    office.work()
    assert erased(office.call("GET", f"/people/{person}"))
    assert "deliveries" not in office.traces()
    told = [(body["event"], body["id"]) for body in office.post.hooks]
    assert told.count(("person.erased", person)) == 1
    assert told.count(("person.created", other)) == 1


def test_coverage_the_audit_trail_shows_it_and_is_whole(office, capsys):
    person = full_life(office)
    office.erase(person)
    entries = office.ok("GET", f"/audit?subject={person}")["entries"]
    assert [e["actor"] for e in entries if e["action"] == "person.erased"] == ["north-admin"]
    assert len(entries) > 3
    assert main(["--data", str(office.data), "--secret", "hidden secret", "check-audit"]) == 0


def test_coverage_a_repeated_erasure_gets_the_same_answer(office):
    person = zoe(office)
    first = office.erase(person, key="k-erase")
    assert office.erase(person, key="k-erase") == first


def test_coverage_the_only_guardian_of_a_child_is_not_erased(office):
    first, second, child = (
        zoe(office),
        office.person(NAME),
        office.person("Kit", born_on="2010-05-13"),
    )
    office.ok("POST", f"/people/{child}/guardians", {"guardian": first})
    office.ok("POST", f"/people/{second}/merge", {"other": first})
    response = office.call("POST", f"/people/{second}/erase")
    assert (response.status_code, response.get_json()["error"]) == (409, "only_guardian")
    assert office.ok("GET", f"/people/{second}")["name"] == NAME
    other = office.person("Bo Ek")
    office.ok("POST", f"/people/{child}/guardians", {"guardian": other})
    office.erase(second)
    guardians = office.ok("GET", f"/people/{child}/guardians")["guardians"]
    assert [guardian["id"] for guardian in guardians] == [other]


def test_coverage_a_child_who_has_grown_up_needs_no_guardian(office):
    person, child = zoe(office), office.person("Kit", born_on="2008-05-13")
    office.ok("POST", f"/people/{child}/guardians", {"guardian": person})
    assert office.call("POST", f"/people/{person}/erase").status_code == 409
    office.time += timedelta(days=1)
    office.erase(person)


def test_coverage_mail_for_a_child_to_the_erased_guardian_goes(office):
    person, other = zoe(office), office.person("Bo Ek", email="bo@example.org")
    child = office.person("Kit Ek", email="kit@example.org", born_on="2015-03-01")
    for guardian in (person, other):
        office.ok("POST", f"/people/{child}/guardians", {"guardian": guardian})
    office.work()
    office.invoice(child, "issue")
    office.erase(person)
    office.work()
    office.invoice(child, "issue")
    office.work()
    to = [to for to, subject, _ in office.post.mail if subject.startswith("Invoice")]
    assert to == ["bo@example.org"] * 2
    # the message to the person may be gone, or kept for the child without the address
    kept = [m["to_address"] for m in office.ok("GET", "/messages")["messages"]]
    assert EMAIL not in kept and kept.count("bo@example.org") >= 2
    assert not office.traces() & {"messages", "journal/", "terms"}


@pytest.fixture
def joint(office):
    """(event, the other chapter's user, the person): an event that the other chapter holds."""
    south = office.user("south-coordinator")
    office.user("south-admin").ok("POST", "/webhooks", {"url": HOOK})
    event_id = south.event("2026-05-13", places=2, title="Coast day")
    south.ok("POST", f"/events/{event_id}/share", {"chapter": office.chapters["north"]})
    return event_id, south, zoe(office)


def test_coverage_a_joint_event_of_another_chapter_forgets_the_person(office, joint):
    event_id, south, person = joint
    south.signup(event_id, south.person("Zinn Berg"))
    mine = office.signup(event_id, person, badge="Zinn")["id"]
    south.ok("POST", "/exports", {"kind": "attendees", "event_id": event_id})
    share = {"chapter": office.chapters["north"]}
    south.ok("POST", f"/events/{event_id}/share", share, key="k-share")
    office.services.nightly.run()
    assert ("south@office.example.org", "Coast day", "Coming tomorrow: Zinn Berg, Zinn") in (
        office.post.mail
    )
    office.time += timedelta(days=30)
    office.erase(person)
    office.work()
    assert south.signups(event_id)[mine]["badge"] == "Former member"
    assert south.ok("GET", f"/events/{event_id}")["taken"] == 2
    assert south.ok("GET", "/exports")["exports"] == []
    bodies = [m["body"] for m in south.ok("GET", "/messages")["messages"]]
    assert "Coming tomorrow: Zinn Berg, Former member" in bodies
    again = south.ok("POST", f"/events/{event_id}/share", share, key="k-share")
    assert '"badge": "Zinn"' not in json.dumps(again)
    sent = south.ok("GET", "/webhooks/deliveries")["deliveries"]
    assert '"badge": "Zinn"' not in json.dumps(sent)
    assert office.traces() == set()


def test_coverage_a_place_at_a_joint_event_goes_to_who_waits(office, joint):
    event_id, south, person = joint
    south.signup(event_id, south.person("Ana Lind"))
    office.signup(event_id, person)
    waiting = south.signup(event_id, south.person("Cy Dahl", email="cy@example.org"))["id"]
    office.erase(person)
    office.work()
    assert south.signups(event_id)[waiting]["status"] == "in"
    assert "cy@example.org" in [to for to, _, body in office.post.mail if "A place is" in body]


def test_coverage_the_register_keeps_the_loan_without_the_person(office):
    person = zoe(office)
    item = office.ok("POST", "/items", {"name": "Tent"})["id"]
    body = {"person_id": person, "due_on": "2026-05-11"}
    (loan,) = office.ok("POST", f"/items/{item}/lend", body)["loans"]
    office.erase(person)
    office.services.nightly.run()
    after = office.ok("GET", f"/items/{item}")
    assert after["out"] and after["loans"] == [{**loan, "borrower": "Former member"}]
    assert "Please" not in json.dumps(office.post.mail)
    assert not office.ok("POST", f"/items/{item}/return")["out"]
    assert not office.traces() & {"loans", "audit_details"}


def test_coverage_a_claim_that_is_owed_is_paid_and_then_forgets_the_account(office):
    person = zoe(office)
    opened, owed, paid = (
        claim(office, person, *steps) for steps in ((), ("approve",), ("approve", "pay"))
    )
    office.erase(person)
    claims = {c["id"]: c for c in office.ok("GET", "/claims")["claims"]}
    assert not _shows(json.dumps(claims.get(opened), ensure_ascii=False), TRACES, WORDS)
    assert (claims[owed]["name"], claims[owed]["account"]) == (NAME, "XX07 4410 9923")
    assert (claims[paid]["name"], claims[paid]["cents"]) == (NAME, 900)
    assert not claims[paid]["account"]
    office.ok("POST", f"/claims/{owed}/pay", key="k-pay")
    after = {c["id"]: c for c in office.ok("GET", "/claims")["claims"]}[owed]
    assert (after["status"], after["name"], after["account"] or None) == ("paid", NAME, None)
    office.work()
    assert office.traces(needles=("xx07 4410",)) == set()


def test_coverage_the_number_of_a_card_stays_with_the_card(office):
    other, person = office.person("Bo Ek"), zoe(office)
    number = office.ok("POST", f"/people/{person}/card")["number"]
    office.erase(person)
    assert office.ok("POST", f"/people/{other}/card")["number"] != number
    response = office.call("GET", f"/cards/{number}")
    assert response.status_code in (404, 410) or response.get_json()["valid"] is False


def test_coverage_a_handle_is_not_given_to_anybody_else(office):
    person, twin, other = zoe(office), office.person("Zoe Quillfeather"), office.person("Bo Ek")
    for owner, handle in ((person, "zoe-quillfeather"), (twin, "zoe-quillfeather-2")):
        assert office.ok("GET", f"/people/{owner}/handle")["handle"] == handle
    text = "Rides with @zoe-quillfeather-2, not with @zoe-quillfeather."
    note = office.ok("POST", f"/people/{other}/notes", {"text": text})
    office.erase(person)
    (after,) = office.ok("GET", f"/people/{other}/notes")["notes"]
    assert after["id"] == note["id"]
    assert after["text"].replace("@Former", "Former") == (
        "Rides with @zoe-quillfeather-2, not with Former member."
    )
    assert office.ok("GET", "/handles/zoe-quillfeather-2")["id"] == twin
    assert office.call("GET", "/handles/zoe-quillfeather").status_code in (404, 410)
    third = office.person("Zoe Quillfeather")
    handle = office.ok("GET", f"/people/{third}/handle")["handle"]
    assert handle not in ("zoe-quillfeather", "zoe-quillfeather-2")


def test_coverage_there_is_a_backup_without_the_person(office, tmp_path):
    person, other = zoe(office), office.person("Bo Ek")
    office.file(other, b"House rules")
    for _ in range(2):
        office.services.nightly.run()
        office.time += timedelta(days=1)
    assert "backups/" in office.traces()
    office.erase(person)
    office.work()
    assert office.traces() == set()
    last = sorted((office.data / "backups").glob("*.zip"))[-1]
    with zipfile.ZipFile(last) as archive:
        archive.extractall(tmp_path / "again")
    again = build(Config(tmp_path / "again", "hidden secret"), clock=lambda: office.time)
    client = User(create_app(again), "tok-north-admin")
    assert list(client.people()) == [other] and erased(client.call("GET", f"/people/{person}"))
    (file,) = client.ok("GET", f"/people/{other}/files")["files"]
    assert client.ok("GET", f"/files/{file['id']}") == "House rules"


@pytest.mark.parametrize("folder", ["blobs", "exports"])
def test_coverage_a_file_that_cannot_be_removed_now_leaves_nothing_half_done(office, folder):
    person = zoe(office)
    file = office.file(person, b"Swim badge")
    export = office.ok("POST", "/exports", {"kind": "people"})["id"]
    office.work()
    before = office.ok("GET", f"/exports/{export}"), office.services.journal.lines()
    (office.data / folder).chmod(0o555)
    try:
        office.call("POST", f"/people/{person}/erase")
        office.work()
    finally:
        (office.data / folder).chmod(0o755)
    if office.call("GET", f"/people/{person}").status_code == 200:  # not at all
        assert office.ok("GET", f"/files/{file}") == "Swim badge"
        assert (office.ok("GET", f"/exports/{export}"), office.services.journal.lines()) == before
        office.erase(person)
    office.services.queue.retry()  # or as a whole, once the worker can
    office.work()
    assert erased(office.call("GET", f"/people/{person}"))
    assert office.traces() == set()


# risk: what has to stay


def test_risk_the_figures_of_past_months_stay(office):
    person, other = zoe(office), office.person("Bo Ek")
    for who, minutes in ((person, 90), (person, 30), (other, 60)):
        body = {"person_id": who, "worked_on": "2026-04-02", "minutes": minutes}
        office.ok("POST", "/hours", body)
    office.erase(person)
    assert office.ok("GET", "/reports/hours?month=2026-04") == {"minutes": 180, "people": 2}


def test_risk_the_age_groups_of_past_months_stay(office):
    person, twin = zoe(office), office.person(NAME, born_on="2008-04-02")
    for who, day in ((person, "2026-04-02"), (person, "2026-04-09"), (twin, "2026-04-09")):
        body = {"person_id": who, "worked_on": day, "minutes": 30}
        office.ok("POST", "/hours", body)
    office.ok("POST", f"/people/{person}/merge", {"other": twin})
    before = office.ok("GET", "/reports/ages?month=2026-04")
    assert before == {"65 and more": 1, "under 18": 1}
    office.erase(person)
    assert office.ok("GET", "/reports/ages?month=2026-04") == before


def test_risk_paid_invoices_stay_without_the_email_address(office):
    person = zoe(office)
    paid, draft = office.invoice(person, "issue", "pay"), office.invoice(person)
    before = office.ok("GET", f"/invoices/{paid}")
    office.erase(person)
    after = office.ok("GET", f"/invoices/{paid}")
    for field in ("number", "status", "name", "address", "subject", "cents", "issued_on"):
        assert after[field] == before[field], field
    assert not after["email"]
    assert not _shows(office.call("GET", f"/invoices/{draft}").get_data(), TRACES, WORDS)


def test_risk_a_file_that_others_have_too_stays(office):
    person, other = zoe(office), office.person("Bo Ek")
    office.file(person, b"House rules")
    theirs = office.file(other, b"House rules")
    office.work()
    office.erase(person)
    office.work()
    assert office.ok("GET", f"/files/{theirs}") == "House rules"
    assert [p.read_text() for p in Path(office.data / "previews").iterdir()] == ["House rules"]


def test_risk_only_exports_that_show_the_person_are_withdrawn(office):
    other = office.person("Bo Ek")
    fair = office.event("2026-08-20", title="Autumn fair")
    office.signup(fair, other)
    early = office.ok("POST", "/exports", {"kind": "people"})["id"]
    without = office.ok("POST", "/exports", {"kind": "attendees", "event_id": fair})["id"]
    office.work()
    person = zoe(office)
    late = office.ok("POST", "/exports", {"kind": "people"})["id"]
    office.work()
    kept = {export: office.ok("GET", f"/exports/{export}") for export in (early, without)}
    office.erase(person)
    assert {e["id"] for e in office.ok("GET", "/exports")["exports"]} == {early, without}
    assert {export: office.ok("GET", f"/exports/{export}") for export in kept} == kept
    assert office.call("GET", f"/exports/{late}").status_code == 404


def test_risk_another_chapter_keeps_its_entry(office):
    person = zoe(office)
    south = office.user("south-coordinator")
    theirs = zoe(south)
    office.work()
    office.erase(person)
    row = dict(name=NAME, email=EMAIL, member_no=NUMBER, phone="555-0199")
    office.sync(row, chapter="south")
    assert south.people()[theirs]["phone"] == "555-0199"
    assert len(south.ok("GET", f"/people/{theirs}/history")["versions"]) == 2
    assert [m["to_address"] for m in south.ok("GET", "/messages")["messages"]] == [EMAIL]


def test_risk_everything_of_the_others_stays(office):
    office.ok("POST", "/webhooks", {"url": HOOK})
    person = zoe(office)
    data = dict(name="Bo Quill", email="bo@example.org", phone="555-0102")
    other = office.ok("POST", "/people", data, key="k-bo")["id"]
    event_id = office.event("2026-08-20")
    signup = office.signup(event_id, other)
    office.work()
    lines = [line for line in office.services.journal.lines() if line[2] == "bo@example.org"]
    trail = office.ok("GET", f"/audit?subject={other}")["entries"]
    office.erase(person)
    office.work()
    assert office.ok("POST", "/people", data, key="k-bo")["id"] == other
    assert len(office.ok("GET", f"/people/{other}/history")["versions"]) == 1
    assert office.signups(event_id) == {signup["id"]: signup}
    assert office.found("quill") == {("event", event_id), ("person", other)}
    messages = office.ok("GET", "/messages")["messages"]
    assert [m["to_address"] for m in messages] == ["bo@example.org"] * 2
    assert [li for li in office.services.journal.lines() if li[2] == "bo@example.org"] == lines
    assert len(lines) == 2 and trail[0]["details"]["name"] == "Bo Quill"
    assert office.ok("GET", f"/audit?subject={other}")["entries"] == trail
    created = [
        d["body"]["id"]
        for d in office.ok("GET", "/webhooks/deliveries")["deliveries"]
        if d["event"] == "person.created"
    ]
    assert other in created


def test_risk_an_installation_from_before_is_upgraded(tmp_path):
    office = Office(tmp_path, schema=(Path(__file__).parent / "before.sql").read_text())
    (person,) = [p["id"] for p in office.people().values() if p["name"] == NAME]
    office.erase(person)
    office.work()
    assert erased(office.call("GET", f"/people/{person}"))
    assert [p["name"] for p in office.people().values()] == ["Bo Ek"]
    # a mail from the time when messages did not keep whom they name
    bodies = [
        m["body"] for m in office.ok("GET", "/messages")["messages"] if "emergency" in m["body"]
    ]
    assert len(bodies) == 1 and not _shows(bodies[0], TRACES, WORDS)
