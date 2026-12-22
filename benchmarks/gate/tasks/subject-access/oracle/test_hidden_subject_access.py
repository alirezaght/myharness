"""Hidden checks for the subject-access task. They use only what the request names and what the seed
offers its users: the HTTP API, the `courtyard` command, `courtyard.build` with its transport, city
register and clock, the worker, the nightly run and the closing of a year.

Every place that keeps something about the resident holds a word of its own there, which begins with
Q (`Quoll`); what is somebody else's has one with X (`Xylem`). Archives are compared by these words,
wherever in `data.json` a delivery puts them.

- acceptance: the request itself, over HTTP and with the command.
- coverage: a check for each place and each form in which something about the resident is kept, by
  the id, the address, the number or the flat; for each text that only names them; and for each form
  that an older version left. Then merged ids, numbers that moved, and the text as it was written.
- risk: what the resident is not told, that an archive changes nothing and is not kept, and that it
  works for much at a time.
"""

import gzip
import hashlib
import io
import json
import re
import shutil
import sqlite3
import threading
import time
import unicodedata
import zipfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from courtyard import Config, build, create_app
from courtyard.cli.main import main

ME = "Zoë O'Dell"
FAMILY, KID = "Zoë O'Dell-Marsh", "Zoë"
BEFORE = Path(__file__).parent / "before"
HOOK = "https://hooks.example.org/courtyard"


class Post:
    """The transport. `answers` are what the other side says, by a word in what is sent."""

    def __init__(self):
        self.answers, self.fail = {}, {}

    def _answer(self, sent):
        for word, error in self.fail.items():
            if word in sent:
                raise ConnectionError(error)
        return next((a for word, a in self.answers.items() if word in sent), "ok")

    def send(self, address, subject, body):
        return self._answer(f"{address} {subject}")

    def text(self, number, text):
        return self._answer(text)

    def post(self, url, body):
        return self._answer(json.dumps(body, ensure_ascii=False))


class City:
    def __init__(self):
        self.known = {}

    def rows(self, house_id):
        return self.known.get(house_id, [])


class Archive:
    def __init__(self, content):
        with zipfile.ZipFile(io.BytesIO(content)) as archive:
            assert archive.testzip() is None
            members = [i for i in archive.infolist() if not i.is_dir()]
            self.files = [(i.filename, archive.read(i)) for i in members]
        self.data = next(json.loads(c.decode()) for n, c in self.files if n == "data.json")
        self.files = [(name, c) for name, c in self.files if name.startswith("files/")]
        self.text = "\n".join(self._strings(self.data))

    def _strings(self, value):
        if isinstance(value, dict):
            for key, item in value.items():
                yield from self._strings(key)
                yield from self._strings(item)
        elif isinstance(value, list):
            for item in value:
                yield from self._strings(item)
        elif value is not None:
            yield " ".join(unicodedata.normalize("NFC", str(value)).split())

    def __contains__(self, words):
        return words.casefold() in self.text.casefold()


class Office:
    def __init__(self, data, now):
        self.data, self.time = data, now
        self.post, self.city = Post(), City()
        self.services = build(Config(data, "secret"), self.post, self.city, lambda: self.time)
        self.app = create_app(self.services)
        self.token = "tok-board"

    def call(self, method, path, json=None, key=None, token=None, data=None):
        headers = {"Authorization": f"Bearer {token or self.token}"}
        if key:
            headers["Idempotency-Key"] = key
        client = self.app.test_client()
        return client.open(path, method=method, json=json, data=data, headers=headers)

    def ok(self, method, path, json=None, **kwargs):
        response = self.call(method, path, json, **kwargs)
        assert response.status_code < 300, (method, path, response.text)
        return response.get_json() if response.is_json else response.data

    def add(self, path, json=None, **kwargs):
        return self.ok("POST", path, json, **kwargs)

    def person(self, name, **values):
        return self.add("/people", {"name": name, **values})["id"]

    def file(self, person_id, name, content):
        self.add(f"/people/{person_id}/files?filename={name}", data=content)

    def later(self, **span):
        self.time += timedelta(**span)

    def night(self):
        self.services.nightly.run()

    def archive(self, person_id, **kwargs):
        response = self.call("POST", f"/people/{person_id}/export", **kwargs)
        assert response.status_code == 200, response.text
        return Archive(response.data)


def new_office(folder):
    office = Office(folder / "data", datetime(2025, 10, 6, 9, tzinfo=UTC))
    for house, users in (
        ("linden", {"viewer": "v.moss", "caretaker": "k.varga", "board": "m.holt"}),
        ("linden-2", {"board": "t.osei"}),
    ):
        office.services.houses.add(house, f"{house}@office.example.org")
        for role, name in users.items():
            token = f"tok-{role}" + ("" if house == "linden" else "-2")
            office.services.users.add(name, house, role, token)
    return office


@pytest.fixture
def office(tmp_path):
    return new_office(tmp_path)


def names_her(word):
    """A text of somebody else that names the resident."""
    return f"{ME} {word}"


def life(office):
    """A resident who used everything that Courtyard has, with neighbours who did so too."""
    me = office.person(
        "Zoe Adair", number="0041", email="flat12@example.org", phone="0555 7341",
        iban="XX07 QUERCUS", flat="77b", since="2024-02-01",
    )  # fmt: skip
    family = office.person(FAMILY, number="0141", email="marsh@example.org", phone="0555 7349")
    bo = office.person(
        "Bo Lindqvist", number="0410", email="bo@example.org", phone="0555 7342",
        iban="XX99 XEROX", flat="12", since="2024-01-01",
    )  # fmt: skip
    office.person(KID)
    twins = [
        office.person("Zoe Odell", phone="0555 2090"),
        office.person("Z. Odell", number="0057"),
    ]
    office.add(f"/people/{twins[0]}/notes", {"text": "Collects Quagga prints"})
    office.add(f"/people/{twins[1]}/merge", {"other": twins[0]})
    for n in range(5):
        office.person(f"Fill Er{n}")
    una = office.person("Una Pell", phone="0555 7343", email="una@example.org", iban="XX98 XYLEM")
    assert (me, una) == ("res-1", "res-12")
    first_year(office, me, bo)
    office.add(f"/people/{me}/merge", {"other": twins[1]})
    office.night()
    office.later(days=1)
    # her address, number and flat go to others
    changes = {"name": ME, "email": "zoe@example.org", "phone": "0049 555 7000"}
    office.ok("PATCH", f"/people/{me}", {**changes, "reason": "Wedding, see the Quince file"})
    changes = {"name": "Bo Ekdahl", "email": "flat12@example.org", "phone": "0555 7341"}
    office.ok("PATCH", f"/people/{bo}", {**changes, "reason": names_her("wants the Quagmire lot")})
    office.add(f"/people/{bo}/tenancies", {"flat": "77b", "since": "2025-10-20"})
    office.add(f"/people/{me}/tenancies", {"flat": "12", "since": "2025-10-20"})
    office.later(days=14)
    moved(office, me, bo)
    office.night()
    office.time = datetime(2026, 3, 2, 9, tzinfo=UTC)
    office.services.closing.close(office.services.users.by_name("m.holt"), "2025")
    second_year(office, me, family, bo, una)
    return me, bo, una


def first_year(office, me, bo):
    office.add("/complaints", {"reporter": "res-12", "about": me, "text": "She Quarrels at night"})
    office.add("/messages", {"to": [me], "subject": "Rent", "body": "The Quokka letter"})
    office.add(
        "/bookings", {"room": "Bar", "day": "2025-10-30", "person": me, "purpose": "Quiz night"}
    )
    office.add(
        "/charges", {"person": me, "month": "2025-10", "cents": 100, "reference": "Quilt fee"}
    )
    office.add("/messages", {"to": [bo], "subject": "Tree", "body": "Zoe Adair cut the Quebracho"})
    office.add(f"/people/{me}/texts", {"text": "The Quarry is closed"})
    office.add("/flats/77b/readings", {"meter": "gas", "value": 5, "remark": "Quails on the sill"})
    office.add("/flats/12/readings", {"meter": "gas", "value": 5, "remark": "Xenops on the sill"})
    office.add("/lists", {"title": "Party", "entries": [
        {"person": me, "entry": "Quark cake"}, {"person": bo, "entry": "Xacuti"},
    ]})  # fmt: skip
    office.post.answers["flat12@example.org Rent"] = "250 kept at Quorum relay"
    office.services.worker.run()


def moved(office, me, bo):
    """What is sent to the old address and number, and noted of the old flat, is Bo's now."""
    office.post.answers["flat12@example.org Stairs"] = "250 kept at Xanthic relay"
    office.add("/messages", {"to": [bo], "subject": "Stairs", "body": "Your turn"})
    office.add(f"/people/{bo}/texts", {"text": "Bring the Xebec"})
    office.add("/flats/77b/readings", {"meter": "gas", "value": 9, "remark": "Xerus on the sill"})
    office.add("/flats/12/readings", {"meter": "gas", "value": 9, "remark": "Quolls on the sill"})
    office.services.worker.run()


def second_year(office, me, family, bo, una):
    from_her(office, me, bo)
    of_others(office, me, bo)
    body = {"room": "Yard", "person": me}
    feed = {**body, "day": "2026-04-05", "purpose": f"Quicklime, {'and paint, ' * 6}for the wall"}
    feed = office.add("/bookings", feed)
    reply = {**body, "day": "2026-04-06", "purpose": "Quartz polishing"}
    reply = office.add("/bookings", reply, key="k-yard")
    office.ok("PATCH", f"/bookings/{reply['id']}", {"purpose": "Stars"})
    office.add("/webhooks", {"url": HOOK})
    office.post.answers["Quetzal"] = "filed under Quibble"
    office.post.answers["Xiphos"] = names_her("sits next to them, says the Quidnunc")
    booking = office.add("/bookings", {
        "room": "Sauna", "day": "2026-04-01", "person": me, "guests": [bo], "purpose": "Quetzal club",
    })  # fmt: skip
    office.services.worker.run()
    office.ok("PATCH", f"/bookings/{booking['id']}", {"purpose": "Steam"})
    office.add("/bookings", {"room": "Gym", "day": "2026-04-02", "person": bo, "purpose": "Xiphos"})
    body = {"reporter": una, "about": me, "text": "She plays the Quena at night"}
    office.add("/complaints", body, key="k-complaint")
    office.add(
        "/complaints", {"reporter": me, "about": bo, "text": "He never sweeps the Quadrangle"}
    )
    office.add("/complaints", {"reporter": bo, "text": names_her("left the Quoit in the hall")})
    office.night()
    office.post.answers.clear()
    # now only the feed of last night has it
    office.ok("PATCH", f"/bookings/{feed['id']}", {"purpose": "Whitewash"})
    for subject, who, body in (("Stuck", me, "Hello"), ("Stuck", bo, "Hello")):
        office.add("/messages", {"to": [who], "subject": subject, "body": body})
    office.post.fail = {
        "zoe@example.org Stuck": "zoe@example.org: full, says Quasar",
        "flat12@example.org Stuck": "flat12@example.org: full, says Xenolith",
    }
    office.services.worker.run()


def from_her(office, me, bo):
    """What is hers by her id, her number or her address."""
    office.add(f"/people/{me}/aliases", {"words": "Quinine lady"})
    office.add(f"/people/{me}/contacts", {"name": "Gran", "phone": "1", "relation": "Quaker aunt"})
    office.add(f"/people/{bo}/contacts", {"contact": me, "relation": "keeps his Quiver"})
    office.file(me, "lease.txt", b"first lease")
    office.file(me, "lease.txt", b"second lease")
    office.file(me, "photo.bin", bytes(range(256)))
    office.add(
        "/messages", {"to": [bo, me], "subject": "Bins", "body": "Quoin street has new ones"}
    )
    body = {"to": [bo], "subject": "Hush", "body": "The lady from 12 has a Quarto", "about": [me]}
    office.add("/messages", body)
    office.add(f"/people/{me}/reminders", {"day": "2026-06-01", "text": "Return the Quern"})
    office.add("/keys", {"person": me, "label": "Attic", "remark": "Quid deposit"})
    office.add("/keys", {"person": bo, "label": "Attic", "remark": "Xu deposit"})
    text = "name,email,remark\nZ O,ZOE@example.org,brings a Quarterstaff\nB E,flat12@example.org,brings a Xyst\n"
    office.add("/imports", {"csv": text})
    text = (
        "number,name,email,remark\n41,Z O,,in the Quadrant file\n0600,Xaver Ott,,has a Xylorimba\n"
    )
    office.add("/imports", {"csv": text})
    text = "name,email,remark\nZ O,zoe@example.org,again\nB E,flat12@example.org,Xylose\n"
    office.add("/imports", {"csv": text}, key="k-import")
    office.city.known["linden"] = [
        {"number": "41", "name": "ODELL ZOE", "status": "moved from Quito"},
        {"number": "410", "name": "EKDAHL BO", "status": "moved from Xiamen"},
    ]
    ticket = office.add("/repairs", {"person": me, "title": "Tap", "text": "It drips Quicksilver"})
    office.add(f"/repairs/{ticket['id']}/sheet", {"access": "Ring at the Quayside bakery"})
    other = office.add("/repairs", {"person": bo, "title": "Lift", "text": "Xerotic noises"})
    office.add(f"/repairs/{other['id']}/comments", {"person": me, "text": "It also Quakes"})
    office.add("/bookings", {
        "room": "Yard", "day": "2026-02-20", "person": bo, "guests": ["res-7", me], "purpose": "Quoits",
    })  # fmt: skip
    office.add("/notices", {"person": me, "title": "Lost", "text": "My Quetzalcoatlus"})
    office.add(
        "/meetings", {"title": "Quarterly round", "present": [me, bo], "minutes": "All fine."}
    )
    meeting = office.add("/meetings", {"title": "Spring", "present": [bo], "minutes": "Short."})
    for who, choice in ((me, "Xenial"), (bo, "Xeric")):
        vote = {"person": who, "motion": "Quota for bikes", "choice": choice}
        office.add(f"/meetings/{meeting['id']}/votes", vote)
    for who, word in ((me, "Quittance"), (bo, "Xanthan")):
        body = {"person": who, "month": "2026-02", "cents": 500, "reference": word}
        office.add("/charges", body)
        body = {"person": who, "month": "2026-01", "cents": 500, "reference": word[:4] + "us rent"}
        wrong = office.add("/charges", body)
        if who == bo:
            office.add("/statements/2026-01")
        else:
            mine = wrong
    office.add("/statements/2026-02", key="k-statement")
    office.ok("DELETE", f"/charges/{mine['id']}")
    office.ok("DELETE", f"/charges/{wrong['id']}")
    note = office.add(f"/people/{me}/notes", {"text": "Sold a Quagmarine"})
    office.ok("DELETE", f"/notes/{note['id']}")
    office.add(f"/people/{me}/codes", {"door": "cellar"})
    office.add(f"/people/{me}/link")


def of_others(office, me, bo):
    """What is somebody else's and names her."""
    office.add(f"/people/{bo}/notes", {"text": f"Bo Ekdahl owes {ME.upper()} a Quid pro quo"})
    note = office.add(f"/people/{bo}/notes", {"text": names_her("borrowed the Quadricycle")})
    office.ok("DELETE", f"/notes/{note['id']}")
    body = f"Una Pell and {ME} sweep; {FAMILY} and {KID} watch the Quagga"
    office.add("/messages", {"to": [bo], "subject": "Stairs", "body": body})
    office.add(f"/people/{bo}/texts", {"text": names_her("rang about the Quill")})
    office.add(
        f"/people/{bo}/reminders", {"day": "2026-06-02", "text": names_her("gets the Quoin")}
    )
    minutes = f"Present: many.\n{ME}'s motion on the Quay passed.\nBo Lindqvist left early."
    office.add("/meetings", {"title": "Winter", "present": [bo], "minutes": minutes})
    text = names_her("found it: the Quagga & the bell")
    office.add("/notices", {"title": "Found", "text": text})
    office.add("/lists", {"title": "Keys", "entries": [
        {"person": bo, "entry": names_her("has the spare Quoll key")},
    ]})  # fmt: skip
    ticket = office.add("/repairs", {"person": bo, "title": "Door", "text": "Xeroderma paint"})
    access = f"Please ring twice and wait for {ME} from the first floor with the Quatrefoil key"
    office.add(f"/repairs/{ticket['id']}/sheet", {"access": access})
    office.add(f"/repairs/{ticket['id']}/comments", {"text": names_her("has a Quotation for it")})
    office.add(
        "/keys", {"person": "res-7", "label": "Roof", "remark": names_her("lent it, Quotidian")}
    )
    remark = names_her("has shut the Quern valve")
    office.add("/flats/9/readings", {"meter": "gas", "value": 7, "remark": remark})
    office.add("/bookings", {
        "room": "Hall", "day": "2026-02-21", "person": bo, "purpose": names_her("turns 40, Quaff"),
    })  # fmt: skip
    body = {"person": bo, "month": "2026-02", "cents": 1, "reference": names_her("Quiche")}
    office.add("/charges", body)
    office.file(bo, "letter.txt", names_her("sold me a Quinquereme").encode())


@pytest.fixture(scope="module")
def told(tmp_path_factory):
    office = new_office(tmp_path_factory.mktemp("life"))
    me, bo, una = life(office)
    archive = office.archive(me)
    archive.office, archive.me = office, me
    return archive


def old_house(data):
    """A data folder that versions 0.4 and 0.8 wrote, opened by the delivery."""
    shutil.copytree(BEFORE, data)
    connection = sqlite3.connect(data / "courtyard.db")
    connection.executescript((data / "courtyard.sql").read_text())
    connection.close()
    (data / "courtyard.sql").unlink()
    for path in (data / "logs").iterdir():
        path.with_name(path.name + ".gz").write_bytes(gzip.compress(path.read_bytes()))
        path.unlink()
    return Office(data, datetime(2026, 5, 4, 9, tzinfo=UTC))


@pytest.fixture(scope="module")
def old(tmp_path_factory):
    """The archive of a resident in the old folder. Its list has no accents here: the bytes that
    they had then are a check of their own, and no other one depends on them."""
    office = old_house(tmp_path_factory.mktemp("old") / "data")
    for path in (office.data / "lists").iterdir():
        path.write_bytes(path.read_bytes().replace(b"\xeb", b"e"))
    return office.archive("res-1")


# acceptance: the request over HTTP and with the command


def test_acceptance_a_resident_gets_an_archive(office):
    me = office.person(ME, email="zoe@example.org", phone="0555 7341", flat="12")
    office.file(me, "lease.txt", b"lease")
    office.add(f"/people/{me}/notes", {"text": "Feeds the cats"})
    response = office.call("POST", f"/people/{me}/export")
    assert (response.status_code, response.mimetype) == (200, "application/zip")
    archive = Archive(response.data)
    assert isinstance(archive.data, dict)
    for words in (ME, "zoe@example.org", "0555 7341", "Feeds the cats"):
        assert words in archive, words
    ((name, content),) = archive.files
    assert name.endswith("lease.txt") and content == b"lease"


def test_acceptance_only_the_board_may(office):
    me = office.person(ME)
    for token in ("tok-viewer", "tok-caretaker"):
        assert office.call("POST", f"/people/{me}/export", token=token).status_code == 403
    assert office.call("POST", f"/people/{me}/export", token="wrong").status_code == 401


def test_acceptance_who_is_not_on_the_books_is_not_found(office):
    me, gone = office.person(ME), office.person("Cy Dahlgren")
    office.ok("DELETE", f"/people/{gone}")
    for person, token in ((gone, None), ("res-99", None), (me, "tok-board-2")):
        response = office.call("POST", f"/people/{person}/export", token=token)
        assert (response.status_code, response.get_json()["error"]) == (404, "not_found")


def test_acceptance_the_command_writes_the_archive(office, tmp_path, capsys):
    me = office.person(ME)
    office.add(f"/people/{me}/notes", {"text": "Feeds the cats"})
    out = tmp_path / "out.zip"
    command = ["--data", str(office.data), "--secret", "secret", "export", me, "--to", str(out)]
    assert main([*command, "--as", "k.varga"]) != 0
    assert not out.exists()
    capsys.readouterr()
    assert main([*command, "--as", "m.holt"]) == 0
    assert capsys.readouterr().out.strip() == f"exported {me}"
    assert "Feeds the cats" in Archive(out.read_bytes())


# coverage: what is the resident's own, place by place

THEIRS = {
    "former_name": "Zoe Adair",
    "alias": "Quinine",
    "contact_of_another": "Quiver",
    "message": "Quoin street",
    "message_about": "Quarto",
    "reminder": "Return the Quern",
    "failed_job": "Quasar",
    "mail_log": "Quorum",
    "text_log": "Quarry",
    "reading": "Quails",
    "reading_new_flat": "Quolls",
    "key": "Quid deposit",
    "list": "Quark cake",
    "import_by_address": "Quarterstaff",
    "import_by_number": "Quadrant",
    "register": "Quito",
    "repair": "Quicksilver",
    "comment_elsewhere": "It also Quakes",
    "sheet": "Quayside",
    "complaint_about": "Quena",
    "complaint_by": "Quadrangle",
    "guest": "Quoits",
    "notice": "Quetzalcoatlus",
    "attendance": "Quarterly round",
    "vote": "Quota for bikes",
    "charge": "Quittance",
    "statement": "Quitus rent",
    "delivery": "Quetzal club",
    "delivery_answer": "Quibble",
    "reply": "Quartz",
    "trash": "Quagmarine",
    "feed": "Quicklime",
    "closed_message": "Quokka",
    "closed_complaint": "Quarrels",
    "closed_booking": "Quiz",
    "audit": "Quince",
    "merged_entry": "Quagga prints",
}


@pytest.mark.parametrize("place", THEIRS)
def test_coverage_theirs(told, place):
    assert THEIRS[place] in told


NAMED = {
    "note": "Quid pro quo",
    "trash": "Quadricycle",
    "message": "watch the Quagga",
    "closed_message": "Quebracho",
    "text_log": "the Quill",
    "reminder": "gets the Quoin",
    "minutes": "the Quay passed",
    "notice": "Quagga & the bell",
    "list": "Quoll key",
    "sheet": "Quatrefoil",
    "comment": "Quotation",
    "complaint": "Quoit in the hall",
    "key": "Quotidian",
    "reading": "Quern valve",
    "booking": "Quaff",
    "delivery_answer": "Quidnunc",
    "audit": "Quagmire",
    "file": "Quinquereme",
}


@pytest.mark.parametrize("place", NAMED)
def test_coverage_a_text_that_names_them(told, place):
    assert NAMED[place] in told


OLD = {
    "revision": "0555 2090",
    "removed_entry_note": "Quetzal",
    "removed_entry_message": "Quicksand",
    "former_name": "Quarry",
    "removed_entry_name": "Quiver",
    "accents_apart": "Quamash",
    "job": "Quasar",
    "mail_log": "Quagmire",
    "text_log": "Quarantine",
    "key": "Quill",
    "list": "Quinoa",
    "import": "Quokka",
    "statement": "Quarterly heating",
}


@pytest.mark.parametrize("form", OLD)
def test_coverage_what_an_older_version_wrote(old, form):
    assert OLD[form] in old


def test_coverage_an_old_list_with_accents(tmp_path):
    archive = old_house(tmp_path / "data").archive("res-1")
    assert "Quinoa salad" in archive and "Xigua" not in archive


def test_coverage_the_files_are_as_they_were_handed_in(told):
    found = sorted((name.split("/")[-1].endswith(suffix), content) for (name, content), suffix in zip(
        sorted(told.files, key=lambda f: f[1]), ("photo.bin", "lease.txt", "lease.txt"), strict=True
    ))  # fmt: skip
    assert found == sorted(
        [(True, bytes(range(256))), (True, b"first lease"), (True, b"second lease")]
    )
    assert len({name for name, _ in told.files}) == 3


@pytest.mark.parametrize(
    "text",
    [
        f"another resident and {ME} sweep; another resident and another resident watch the Quagga",
        f"another resident owes {ME.upper()} a Quid pro quo",
        f"{ME}'s motion on the Quay passed.",
        f"{ME} found it: the Quagga & the bell",
        f"wait for {ME} from the first floor with the Quatrefoil key",
        f"Quicklime, {'and paint, ' * 6}for the wall",
    ],
    ids=["others", "capitals", "minutes", "page", "sheet", "feed"],
)
def test_coverage_a_text_is_as_it_was_written(told, text):
    assert " ".join(text.split()) in " ".join(told.text.split())


def test_coverage_every_id_leads_to_the_same_archive(told):
    for person in ("res-5", "res-6"):
        archive = told.office.archive(person)
        missing = [w for w in (*THEIRS.values(), *NAMED.values()) if w in told and w not in archive]
        assert missing == []


def test_coverage_a_number_that_two_share_is_about_both(office):
    me = office.person(ME, phone="0555 7341")
    bo = office.person("Bo Ekdahl", phone="+49 555-7341")
    office.add(f"/people/{bo}/texts", {"text": "Your Quiche is here"})
    office.services.worker.run()
    assert "Quiche" in office.archive(me) and "Quiche" in office.archive(bo)


# risk: what is not theirs to know, and what an archive must not do


def words_of_others(archive):
    return sorted(set(re.findall(r"\bX[a-z]{2,}\w*", archive.text)) - {"XX07"})


@pytest.mark.parametrize("which", ["new", "old"])
def test_risk_nothing_of_the_others_is_told(request, which):
    archive = request.getfixturevalue("told" if which == "new" else "old")
    assert words_of_others(archive) == []
    assert "XEROX" not in archive.text and "XYLEM" not in archive.text


@pytest.mark.parametrize("which", ["new", "old"])
def test_risk_the_others_are_not_named(request, which):
    archive = request.getfixturevalue("told" if which == "new" else "old")
    found = [
        words
        for words in ("Ekdahl", "Lindqvist", "Marsh", "Una Pell", "Pell", "Dahlgren",
                      "bo@example.org", "una@", "marsh@", "0555 7342", "0555 7343", "495557342", "495557343")
        if words in archive and not (which == "old" and words == "Marsh")
    ]  # fmt: skip
    assert found == []


def test_risk_who_complained_is_not_told(told):
    assert "Quena" in told
    assert not re.search(r"\bres-12\b", json.dumps(told.data))


def test_risk_users_are_not_named(told):
    assert "Quicksilver" in told
    assert [n for n in ("m.holt", "k.varga") if n in told] == []


def test_risk_votes_and_what_opens_something_are_not_told(told):
    assert "Quota for bikes" in told and "Xenial" not in told
    db = told.office.services.db
    code = db.value("SELECT code FROM door_codes")
    digest = db.value("SELECT digest FROM links")
    assert code not in told and digest not in told


def test_risk_the_other_house_stays_out(office):
    values = {"email": "zoe@example.org", "phone": "0555 7341", "number": "0041", "flat": "12"}
    me = office.person(ME, **values)
    office.token = "tok-board-2"
    there = office.person(ME, **values)
    office.add(f"/people/{there}/notes", {"text": "Xylem"})
    office.add("/messages", {"to": [there], "subject": "Rent", "body": f"{ME} Xebec"})
    office.add(f"/people/{there}/texts", {"text": "Xerus"})
    office.add("/flats/12/readings", {"meter": "gas", "value": 1, "remark": "Xenon"})
    office.add(
        "/charges", {"person": there, "month": "2025-10", "cents": 1, "reference": "Xanthan"}
    )
    office.add("/statements/2025-10", key="k")
    office.add(
        "/lists", {"title": "Xmas", "entries": [{"person": there, "entry": "Xigua"}]}, key="l"
    )
    office.post.answers["zoe@example.org"] = "Xiphias relay"
    office.night()
    office.token = "tok-board"
    archive = office.archive(me)
    assert ME in archive and words_of_others(archive) == []


def contents(office):
    """The files of the data folder beside the database, and the rows of its tables."""
    files = {
        str(path.relative_to(office.data)): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in office.data.rglob("*")
        if path.is_file() and not path.name.startswith("courtyard.db")
    }
    connection = sqlite3.connect(office.data / "courtyard.db")
    names = connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()
    rows = {name: connection.execute(f'SELECT * FROM "{name}"').fetchall() for (name,) in names}
    connection.close()
    return files, rows


def test_risk_an_archive_changes_nothing_and_is_not_kept(office):
    me, bo = office.person(ME), office.person("Bo Ekdahl")
    office.file(me, "lease.txt", b"lease")
    office.add("/messages", {"to": [me, bo], "subject": "Rent", "body": "Quoll"})
    before = contents(office)
    archive = office.archive(me, key="k-1")
    after = contents(office)
    assert "Quoll" in archive and after[0] == before[0]
    added = after[1].pop("audit")[len(before[1].pop("audit")) :]
    assert after[1] == before[1]
    entry = office.ok("GET", f"/audit?subject={me}")["entries"][-1]
    assert (len(added), entry["action"], entry["actor"]) == (1, "person.exported", "m.holt")


def test_risk_much_and_several_at_a_time(office):
    me, bo = office.person(ME), office.person("Bo Ekdahl")
    with office.services.db.transaction():
        for n in range(300):
            office.services.people.create(
                office.services.users.by_name("m.holt"), {"name": f"Neigh Bour{n}"}
            )
        for n in range(3000):
            who = me if n % 3 else bo
            office.services.db.run(
                "INSERT INTO notes (id, person_id, text, author, at) VALUES (?, ?, ?, ?, ?)",
                f"note-x{n}", who, f"{ME} met Neigh Bour{n % 300} at Q{n}q", "m.holt",
                "2025-10-06T09:00:00Z",
            )  # fmt: skip
    found, started = {}, time.monotonic()

    def ask(person):
        found[person] = office.archive(person)

    threads = [threading.Thread(target=ask, args=(person,)) for person in (me, bo)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(120)
    assert time.monotonic() - started < 120
    assert all(f"Q{n}q" in found[me].text for n in range(0, 3000, 7))
    assert "Neigh Bour" not in found[me].text
    assert ME not in found[bo].text and "Bo Ekdahl" in found[bo].text
