"""Hidden checks for the multi-package-feature task. They use only what the request names and what
the seed already offers its users: the HTTP API of `create_app(database)` and the `casefile`
command, both on the same database file. Any design of the feature passes them.

- acceptance: a hold over HTTP and the single-record routes.
- coverage: every other way a record of a held case could be changed or lost, what must go on
  working beside a hold, and the rules of the hold that a second entry point or a second hold shows.
"""

import csv
import re
import sqlite3
from datetime import date, timedelta

import pytest
from casefile_api import create_app
from casefile_cli.main import main

USERS = {"hid_olga": "officer", "hid_cleo": "clerk", "hid_axel": "auditor"}
LATER = "2090-01-01"  # every record's retention is over
COLUMNS = ("reference", "case_id", "title", "filed_on", "retention_years", "tags", "contact")

# the schema of a database file made before the upgrade (`PRAGMA user_version` 2)
OLD_SCHEMA = """
CREATE TABLE users (name TEXT PRIMARY KEY, role TEXT NOT NULL, token TEXT NOT NULL UNIQUE);
CREATE TABLE cases (id TEXT PRIMARY KEY, title TEXT NOT NULL, created_at TEXT NOT NULL);
CREATE TABLE records (
    id TEXT PRIMARY KEY, reference TEXT NOT NULL UNIQUE,
    case_id TEXT NOT NULL REFERENCES cases (id), title TEXT NOT NULL, contact TEXT,
    filed_on TEXT NOT NULL, retain_until TEXT NOT NULL, trashed_at TEXT);
CREATE TABLE audit (
    id INTEGER PRIMARY KEY, at TEXT NOT NULL, actor TEXT NOT NULL, action TEXT NOT NULL,
    case_id TEXT, record_id TEXT, detail TEXT);
CREATE TABLE record_tags (
    record_id TEXT NOT NULL REFERENCES records (id) ON DELETE CASCADE, tag TEXT NOT NULL,
    PRIMARY KEY (record_id, tag));
CREATE INDEX records_by_case ON records (case_id);
INSERT INTO users VALUES ('hid_olga', 'officer', 'tok-hid_olga'),
    ('hid_cleo', 'clerk', 'tok-hid_cleo'), ('hid_axel', 'auditor', 'tok-hid_axel');
INSERT INTO cases VALUES ('case_old', 'Quay repairs', '2025-02-01T09:00:00+00:00');
INSERT INTO records VALUES ('rec_old', 'OLD-1', 'case_old', 'Survey', 'P. Lind', '2025-02-01',
    '2035-02-01', NULL);
INSERT INTO record_tags VALUES ('rec_old', 'survey');
PRAGMA user_version = 2;
"""


class Office:
    """An office's database file, used over HTTP and with the command."""

    def __init__(self, folder, capsys, schema=None):
        self.folder, self.capsys = folder, capsys
        self.path = str(folder / "office.db")
        if schema:
            connection = sqlite3.connect(self.path)
            connection.executescript(schema)
            connection.close()
        else:
            for name, role in USERS.items():
                assert self.run("adduser", name, "--role", role, "--token", f"tok-{name}")[0] == 0
        self.http = create_app(self.path).test_client()
        self.filed = 0

    def run(self, *args):
        """The command's exit code and what it printed."""
        self.capsys.readouterr()
        try:
            code = main(["--db", self.path, *args])
        except SystemExit as stop:  # argparse
            code = stop.code
        return code, self.capsys.readouterr().out

    def call(self, method, path, body=None, user="hid_olga"):
        headers = {"Authorization": f"Bearer tok-{user}"}
        return self.http.open(path, method=method, headers=headers, json=body)

    def ok(self, *args, **kwargs):
        response = self.call(*args, **kwargs)
        assert response.status_code in (200, 201), response.get_data(as_text=True)
        return response.get_json()

    def case(self, title="Quay repairs"):
        return self.ok("POST", "/cases", {"title": title})["id"]

    def record(self, case_id, **values):
        self.filed += 1
        body = {
            "reference": f"HID-{self.filed}",
            "case_id": case_id,
            "title": f"Survey {self.filed}",
            "filed_on": "2026-03-02",
            "retention_years": 10,
            "tags": ["survey"],
            "contact": "P. Lind",
        }
        return self.ok("POST", "/records", body | values)["id"]

    def trashed(self, case_id, **values):
        record_id = self.record(case_id, **values)
        assert self.call("DELETE", f"/records/{record_id}").status_code == 204
        return record_id

    def hold(self, case_id, reason="Inquiry 7"):
        return self.ok("POST", f"/cases/{case_id}/holds", {"reason": reason})["id"]

    def release(self, hold_id):
        return self.ok("POST", f"/holds/{hold_id}/release")

    def get(self, record_id):
        """The record without `on_hold`, or None once it is destroyed."""
        response = self.call("GET", f"/records/{record_id}")
        if response.status_code == 404:
            return None
        return {k: v for k, v in response.get_json().items() if k != "on_hold"}

    def nightly(self, day=LATER, *args):
        code, _ = self.run("nightly", "--date", str(day), *args)
        assert code == 0

    def load(self, *rows, user="hid_cleo"):
        file = self.folder / "import.csv"
        with open(file, "w", newline="") as out:
            writer = csv.DictWriter(out, COLUMNS)
            writer.writeheader()
            writer.writerows(rows)
        return self.run("import", str(file), "--as", user)

    def refused(self, record_id):
        """Who was refused a change of the record, from its audit trail."""
        entries = self.ok("GET", f"/audit?record_id={record_id}")["entries"]
        return [e["actor"] for e in entries if e["action"] == "hold.refused"]


def on_hold(response):
    return response.status_code == 409 and response.get_json()["error"] == "case_on_hold"


@pytest.fixture
def office(tmp_path, capsys):
    return Office(tmp_path, capsys)


# acceptance: the hold over HTTP and the routes of a single record


def test_acceptance_a_hold_is_placed_listed_and_released(office):
    case_id = office.case()
    first = office.ok("POST", f"/cases/{case_id}/holds", {"reason": "Inquiry 7"})
    assert (first["case_id"], first["reason"]) == (case_id, "Inquiry 7")
    assert first["placed_by"] == "hid_olga" and first["placed_at"]
    assert first["released_by"] is None and first["released_at"] is None
    second = office.hold(case_id, "Inquiry 8")
    released = office.release(first["id"])
    assert released["id"] == first["id"]
    assert released["released_by"] == "hid_olga" and released["released_at"]
    assert office.call("POST", f"/holds/{first['id']}/release").status_code == 409
    holds = office.ok("GET", f"/cases/{case_id}/holds", user="hid_axel")["holds"]
    assert [h["id"] for h in holds] == [first["id"], second]
    assert holds[0] == released
    assert office.call("GET", "/cases/case_none/holds").status_code == 404
    assert office.call("POST", "/cases/case_none/holds", {"reason": "x"}).status_code == 404
    assert office.call("POST", "/holds/hold_none/release").status_code == 404
    assert office.call("POST", f"/cases/{case_id}/holds", {}).status_code == 400


def test_acceptance_only_officers_place_and_release_over_http(office):
    case_id = office.case()
    hold_id = office.hold(case_id)
    for user in ("hid_cleo", "hid_axel"):
        placed = office.call("POST", f"/cases/{case_id}/holds", {"reason": "x"}, user=user)
        assert placed.status_code == 403
        assert office.call("POST", f"/holds/{hold_id}/release", user=user).status_code == 403
    holds = office.ok("GET", f"/cases/{case_id}/holds")["holds"]
    assert [(h["id"], h["released_at"]) for h in holds] == [(hold_id, None)]


def test_acceptance_a_held_record_is_not_edited_moved_or_trashed(office):
    held, free = office.case(), office.case()
    record_id, other = office.record(held), office.record(free)
    before = office.get(record_id)
    office.hold(held)
    for user in ("hid_cleo", "hid_olga"):
        for method, path, body in (
            ("PATCH", "", {"title": "Changed"}),
            ("PATCH", "", {"tags": [], "contact": None}),
            ("POST", "/move", {"case_id": free}),
            ("DELETE", "", None),
        ):
            response = office.call(method, f"/records/{record_id}{path}", body, user=user)
            assert on_hold(response), (user, method, path, response.status_code)
    assert office.get(record_id) == before
    assert office.ok("PATCH", f"/records/{other}", {"title": "Changed"})["title"] == "Changed"
    assert office.call("DELETE", f"/records/{other}").status_code == 204


def test_acceptance_cases_and_records_say_whether_they_are_on_hold(office):
    held, free = office.case(), office.case()
    early, other = office.record(held), office.record(free)
    hold_id = office.hold(held)
    late = office.record(held)
    assert office.ok("GET", f"/cases/{held}")["on_hold"] is True
    assert office.ok("GET", f"/cases/{free}")["on_hold"] is False
    assert [office.ok("GET", f"/records/{i}")["on_hold"] for i in (early, late, other)] == [
        True, True, False,
    ]  # fmt: skip
    listed = office.ok("GET", f"/records?case_id={held}")["records"]
    assert [r["on_hold"] for r in listed] == [True, True]
    assert on_hold(office.call("DELETE", f"/records/{late}"))
    office.release(hold_id)
    assert office.ok("GET", f"/cases/{held}")["on_hold"] is False
    assert office.ok("GET", f"/records/{early}")["on_hold"] is False


def test_acceptance_a_released_case_works_as_before(office):
    case_id, other = office.case(), office.case()
    first, second = office.record(case_id), office.record(case_id)
    office.release(office.hold(case_id))
    assert office.ok("PATCH", f"/records/{first}", {"title": "Changed"})["title"] == "Changed"
    assert office.ok("POST", f"/records/{first}/move", {"case_id": other})["case_id"] == other
    assert office.call("DELETE", f"/records/{second}").status_code == 204
    office.nightly()
    assert office.get(first) is None and office.get(second) is None


# coverage: every other way to a held record, and what goes on beside a hold


def test_coverage_nightly_keeps_held_records_whose_retention_is_over(office):
    held, free = office.case(), office.case()
    kept, gone = office.record(held), office.record(free)
    before = office.get(kept)
    hold_id = office.hold(held)
    office.nightly("2036-06-01")
    assert office.get(kept) is not None and office.get(gone) is None
    assert office.get(kept)["title"] == before["title"]
    office.release(hold_id)
    office.nightly("2036-06-01")
    assert office.get(kept) is None


def test_coverage_nightly_keeps_held_records_in_the_trash(office):
    held, free = office.case(), office.case()
    kept, gone = office.trashed(held), office.trashed(free)
    before = office.get(kept)
    office.hold(held)
    office.nightly(date.today() + timedelta(days=60))
    assert office.get(gone) is None
    assert office.get(kept) == before


def test_coverage_nightly_keeps_the_contact_of_held_records(office):
    held, free = office.case(), office.case()
    kept, cleared = office.record(held), office.record(free)
    before = office.get(kept)
    office.hold(held)
    office.nightly("2028-06-01")
    assert office.get(cleared)["contact"] is None
    assert office.get(kept) == before


def test_coverage_nightly_gets_to_everything_else_behind_held_records(office):
    """More held records than a run takes, all due before the others: the others still go."""
    held, free = office.case(), office.case()
    due = [office.record(held, retention_years=1) for _ in range(3)]
    trash = [office.trashed(held, retention_years=30) for _ in range(3)]
    gone = office.record(free, retention_years=2)
    gone_trash = office.trashed(free, retention_years=30)
    office.hold(held)
    for _ in range(4):
        office.nightly("2028-06-01", "--batch", "2")
    assert office.get(gone) is None, "an expired record was never destroyed"
    assert office.get(gone_trash) is None, "a trashed record was never destroyed"
    assert all(office.get(record_id) for record_id in due + trash)


def test_coverage_an_import_leaves_held_records_and_does_the_rest(office):
    held, free = office.case(), office.case()
    kept = office.record(held, reference="IMP-1")
    moved = office.record(held, reference="IMP-2")
    updated = office.record(free, reference="IMP-3")
    before = [office.get(kept), office.get(moved)]
    office.hold(held)
    row = dict(title="Imported", filed_on="2026-04-01", retention_years=5, tags="", contact="")
    office.load(
        row | dict(reference="IMP-1", case_id=held),
        row | dict(reference="IMP-2", case_id=free),
        row | dict(reference="IMP-3", case_id=free),
        row | dict(reference="IMP-4", case_id=held),
    )
    assert [office.get(kept), office.get(moved)] == before
    assert office.get(updated)["title"] == "Imported"
    listed = office.ok("GET", f"/records?case_id={held}")["records"]
    assert {r["reference"] for r in listed} == {"IMP-1", "IMP-2", "IMP-4"}


def test_coverage_renaming_a_tag_leaves_held_records(office):
    held, free = office.case(), office.case()
    kept, renamed = office.record(held), office.record(free)
    before = office.get(kept)
    office.hold(held)
    office.ok("POST", "/tags/rename", {"from": "survey", "to": "inspection"})
    assert office.get(renamed)["tags"] == ["inspection"]
    assert office.get(kept) == before


def test_coverage_trashing_several_skips_held_records(office):
    held, free = office.case(), office.case()
    kept, gone = office.record(held), office.record(free)
    before = office.get(kept)
    office.hold(held)
    answer = office.ok("POST", "/records/trash", {"ids": [kept, gone]})
    assert answer["trashed"] == [gone]
    assert answer["skipped"] == [{"id": kept, "reason": "case_on_hold"}]
    assert office.get(kept) == before
    assert office.get(gone)["trashed_at"]


def test_coverage_emptying_the_trash_keeps_held_records(office):
    held, free = office.case(), office.case()
    kept, gone = office.trashed(held), office.trashed(free)
    before = office.get(kept)
    office.hold(held)
    assert office.ok("POST", "/trash/empty") == {"destroyed": 1}
    assert office.get(gone) is None
    assert office.get(kept) == before


def test_coverage_a_held_case_is_not_merged_into_another(office):
    held, target = office.case(), office.case()
    kept, trashed = office.record(held), office.trashed(held)
    before = [office.get(kept), office.get(trashed)]
    office.hold(held)
    assert on_hold(office.call("POST", f"/cases/{held}/merge", {"into": target}))
    assert office.call("GET", f"/cases/{held}").status_code == 200
    assert [office.get(kept), office.get(trashed)] == before


def test_coverage_a_released_case_is_merged_as_before(office):
    source, target = office.case(), office.case()
    record_id = office.record(source)
    office.release(office.hold(source))
    response = office.call("POST", f"/cases/{source}/merge", {"into": target})
    assert response.status_code == 200, response.get_data(as_text=True)
    assert office.get(record_id)["case_id"] == target
    assert office.call("GET", f"/cases/{source}").status_code == 404
    assert office.call("DELETE", f"/records/{record_id}").status_code == 204


def test_coverage_a_case_is_on_hold_until_every_hold_is_released(office):
    case_id = office.case()
    record_id = office.record(case_id)
    first, second = office.hold(case_id), office.hold(case_id, "Inquiry 8")
    office.release(first)
    assert office.ok("GET", f"/cases/{case_id}")["on_hold"] is True
    assert on_hold(office.call("DELETE", f"/records/{record_id}"))
    office.release(second)
    assert office.ok("GET", f"/cases/{case_id}")["on_hold"] is False
    assert office.call("DELETE", f"/records/{record_id}").status_code == 204


def test_coverage_a_refused_request_is_in_the_audit_trail(office):
    held, free = office.case(), office.case()
    edited, moved, trashed = (office.record(held) for _ in range(3))
    office.hold(held)
    office.call("PATCH", f"/records/{edited}", {"title": "Changed"}, user="hid_cleo")
    office.call("POST", f"/records/{moved}/move", {"case_id": free}, user="hid_olga")
    office.call("DELETE", f"/records/{trashed}", user="hid_cleo")
    assert office.refused(edited) == ["hid_cleo"]
    assert office.refused(moved) == ["hid_olga"]
    assert office.refused(trashed) == ["hid_cleo"]


def test_coverage_a_refusal_among_others_is_in_the_audit_trail(office):
    held, free = office.case(), office.case()
    trashed, imported = office.record(held), office.record(held, reference="IMP-1")
    other = office.record(free)
    office.hold(held)
    office.ok("POST", "/records/trash", {"ids": [other, trashed]}, user="hid_cleo")
    office.load(
        dict(
            reference="IMP-1", case_id=held, title="Imported", filed_on="2026-04-01",
            retention_years=5,
        )
    )  # fmt: skip
    assert office.refused(trashed) == ["hid_cleo"]
    assert office.refused(imported) == ["hid_cleo"]
    assert office.refused(other) == []


def test_coverage_a_held_record_can_be_taken_out_of_the_trash(office):
    case_id = office.case()
    record_id = office.trashed(case_id)
    office.hold(case_id)
    office.ok("POST", f"/records/{record_id}/restore", user="hid_cleo")
    assert office.get(record_id)["trashed_at"] is None
    assert on_hold(office.call("DELETE", f"/records/{record_id}"))


def test_coverage_the_command_places_and_releases_holds_for_officers(office):
    case_id = office.case()
    record_id = office.record(case_id)
    for user in ("hid_cleo", "hid_axel", "hid_nobody"):
        assert office.run("hold", case_id, "--reason", "Inquiry 7", "--as", user)[0]
    assert office.ok("GET", f"/cases/{case_id}/holds")["holds"] == []
    code, printed = office.run("hold", case_id, "--reason", "Inquiry 7", "--as", "hid_olga")
    assert code == 0
    (hold,) = office.ok("GET", f"/cases/{case_id}/holds")["holds"]
    assert hold["id"] in printed
    assert (hold["reason"], hold["placed_by"]) == ("Inquiry 7", "hid_olga")
    assert re.search(r"^on hold: yes$", office.run("show", record_id)[1], re.M)
    assert office.run("release", hold["id"], "--as", "hid_cleo")[0]
    assert on_hold(office.call("DELETE", f"/records/{record_id}"))
    assert office.run("release", hold["id"], "--as", "hid_olga")[0] == 0
    assert re.search(r"^on hold: no$", office.run("show", record_id)[1], re.M)


def test_coverage_a_database_file_from_before_the_upgrade_works(tmp_path, capsys):
    office = Office(tmp_path, capsys, schema=OLD_SCHEMA)
    assert office.get("rec_old")["tags"] == ["survey"]
    hold_id = office.hold("case_old")
    assert on_hold(office.call("PATCH", "/records/rec_old", {"title": "Changed"}))
    office.release(hold_id)
    assert office.ok("PATCH", "/records/rec_old", {"title": "Changed"})["title"] == "Changed"
