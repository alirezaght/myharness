"""Hidden checks for the legacy-rows task. They use what the request names and what the seed already
offers: the HTTP API of `create_app(database)`, the `skep` command, the tables of release 0.7 and
the release itself (`previous/`, the seed), run on the same file. No check names a table, a column
or a migration of the delivery.

- acceptance: the request, on deliveries entered after the upgrade.
- data: files written by the release before; each check says which rule it follows from.
"""

import csv
import io
import json
import sqlite3
import subprocess
import sys
from collections import Counter
from pathlib import Path

import pytest
from skep_api import create_app
from skep_cli.main import main

PREVIOUS = Path(__file__).parent / "previous"
RUN_RELEASE = """
import sys
sys.path.insert(0, sys.argv.pop(1))
from skep_cli.main import main
raise SystemExit(main())
"""
ASK_RELEASE = """
import sys
sys.path.insert(0, sys.argv.pop(1))
from skep_api import create_app
_, path, url = sys.argv
answer = create_app(path).test_client().get(url, headers={"Authorization": "Bearer tok-ana"})
assert answer.status_code == 200, answer.get_data(as_text=True)
print(answer.get_data(as_text=True))
"""
LAST_KNOWN = "0005_changes"  # the last migration of the release before
FAR = "2030-01-01"  # every journal entry is more than two years old
MANY = 1300  # deliveries of a large office, most cancelled: more than two nights' conversion
NIGHTS = 60  # more than any conversion of them may need

# deliveries 1 to 11: an office of 2026 that has paid nothing yet, as release 0.7 leaves it
OLD_DELIVERIES = [
    (1, "m-1", 1, "2026-05-28", 21000, "A"),
    (2, "m-1", 1, "2026-05-28", 9850, "X"),  # cancelled before there was a journal
    (3, "m-1", 1, "2026-05-29", 12000, "X"),  # graded twice, and cancelled twice by a retry
    (4, "m-2", 1, "2026-05-30", 7300, "X"),  # never graded: the sheet passed over it
    (5, "m-2", 1, "2026-06-01", 8400, "X"),  # graded when it was entered, so before the sheet
    (6, "m-2", 1, "2026-06-02", 15640, "B"),  # graded with the sheet
    (7, "m-1", 1, "2026-06-03", 13750, None),
    (8, "m-1", 1, "2026-06-03", 1000, "B"),  # graded with the second sheet, as is the next
    (9, "m-1", 1, "2026-06-03", 2000, "X"),
    (11, "m-1", 1, "2026-06-03", 3000, "X"),  # number 10 when it was graded with that sheet
]
OLD_JOURNAL = [
    ("2026-05-28T08:15:00+00:00", "ana", "delivery.added", 1, "A"),
    ("2026-05-29T08:20:00+00:00", "ana", "delivery.added", 3, None),
    ("2026-05-30T08:00:00+00:00", "mira", "delivery.graded", 3, ">B"),
    ("2026-05-30T08:30:00+00:00", "mira", "delivery.graded", 3, "B>A"),
    ("2026-05-30T09:45:00+00:00", "ana", "delivery.added", 4, None),
    ("2026-05-31T13:02:00+00:00", "bo", "delivery.cancelled", 3, None),
    ("2026-05-31T13:05:00+00:00", "ana", "delivery.cancelled", 3, None),
    ("2026-06-01T10:00:00+00:00", "bo", "delivery.added", 5, "C"),
    ("2026-06-01T11:52:00+00:00", "ana", "delivery.cancelled", 4, None),
    ("2026-06-02T07:40:00+00:00", "ana", "delivery.added", 6, None),
    ("2026-06-02T09:00:00+00:00", "mira", "delivery.graded", 1, "1-6:B"),
    ("2026-06-02T15:12:00+00:00", "ana", "delivery.cancelled", 5, None),
    ("2026-06-03T09:05:00+00:00", "bo", "delivery.added", 7, None),
    ("2026-06-03T09:06:00+00:00", "bo", "delivery.added", 8, None),
    ("2026-06-03T09:07:00+00:00", "bo", "delivery.added", 9, None),
    ("2026-06-03T09:08:00+00:00", "bo", "delivery.added", 10, None),
    ("2026-06-04T09:00:00+00:00", "mira", "delivery.graded", 8, "8-10:B"),
    ("2026-06-04T09:30:00+00:00", "ana", "delivery.renumbered", 11, "10"),
    ("2026-06-05T10:30:00+00:00", "bo", "delivery.cancelled", 9, None),
    ("2026-06-05T10:40:00+00:00", "ana", "delivery.cancelled", 11, None),
]
# the grade each cancelled delivery had, when it was cancelled and by whom, as the journal tells
OLD_CANCELLED = {
    2: (None, None, None),
    3: ("A", "2026-05-31T13:02:00+00:00", "bo"),
    4: (None, "2026-06-01T11:52:00+00:00", "ana"),
    5: ("C", "2026-06-02T15:12:00+00:00", "ana"),
    9: ("B", "2026-06-05T10:30:00+00:00", "bo"),
    11: ("B", "2026-06-05T10:40:00+00:00", "ana"),
}
CSV_COLUMNS = ["cancelled_at", "cancelled_by", "cancel_reason"]


class Office:
    """An office's file, used by the delivered release and by the one before."""

    def __init__(self, folder, capsys):
        self.folder, self.capsys = folder, capsys
        self.path = str(folder / "office.db")
        for name, role in (("ana", "clerk"), ("mira", "manager"), ("otto", "auditor")):
            self.previous("adduser", name, "--role", role, "--token", f"tok-{name}")
        self.sql("INSERT INTO members VALUES (?, ?, ?)", ("m-1", "Alma Lind", "2020-04-01"))
        self.sql("INSERT INTO members VALUES (?, ?, ?)", ("m-2", "Jonas Berg", "2021-05-10"))
        self.sql("INSERT INTO tanks VALUES (1, 'North', NULL)")

    def sql(self, statement, *rows):
        connection = sqlite3.connect(self.path)
        with connection:
            if rows:
                connection.executemany(statement, rows)
                found = None
            else:
                found = connection.execute(statement).fetchall()
        connection.close()
        return found

    def enter_old(self, deliveries, journal):
        self.sql("INSERT INTO deliveries VALUES (?, ?, ?, ?, ?, ?)", *deliveries)
        self.enter_journal(journal)

    def enter_journal(self, entries):
        self.sql(
            "INSERT INTO journal (at, actor, action, delivery_id, detail) VALUES (?, ?, ?, ?, ?)",
            *entries,
        )

    def tables(self):
        """{table: (its columns, its rows)}, without SQLite's own tables."""
        connection = sqlite3.connect(self.path)
        names = connection.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
        ).fetchall()
        found = {}
        for (name,) in names:
            cursor = connection.execute(f'SELECT * FROM "{name}"')
            found[name] = [column[0] for column in cursor.description], cursor.fetchall()
        connection.close()
        return found

    # the delivered release

    def run(self, *args):
        """The command's exit code and what it printed."""
        self.capsys.readouterr()
        try:
            code = main(["--db", self.path, *map(str, args)])
        except SystemExit as stop:  # argparse
            code = stop.code
        return code or 0, self.capsys.readouterr().out

    def do(self, *args):
        code, out = self.run(*args)
        assert code == 0, (args, out)
        return out

    def call(self, method, path, body=None, user="ana"):
        headers = {"Authorization": f"Bearer tok-{user}"}
        client = create_app(self.path).test_client()
        return client.open(path, method=method, headers=headers, json=body)

    def ok(self, *args, **kwargs):
        response = self.call(*args, **kwargs)
        assert response.status_code in (200, 201), response.get_data(as_text=True)
        return response.get_json()

    def add(self, **values):
        body = {"member_id": "m-1", "tank_id": 1, "brought_on": "2026-06-08", "weight_g": 10000}
        return self.ok("POST", "/deliveries", body | values)["id"]

    def get(self, delivery_id):
        return self.ok("GET", f"/deliveries/{delivery_id}")

    def cancelled(self, delivery_id):
        """The delivery's grade, and when, by whom and why it was cancelled; None if it is not."""
        return details(self.get(delivery_id))

    def export(self, season=2026):
        return {int(row["id"]): row for row in parse(self.do("export", season))}

    def report(self, season=2026):
        rows = self.ok("GET", f"/reports/season/{season}")["grades"]
        return {row["grade"]: (row["count"], row["weight_g"], row["cancelled"]) for row in rows}

    def nightly(self, day="2026-07-01", *args):
        return self.do("nightly", "--date", day, *args)

    def buyer(self, day="2026-07-01"):
        """The rows of the file that a nightly run writes for the buyer."""
        self.nightly(day, "--out", str(self.folder))
        return parse((self.folder / f"buyer-{day}.csv").read_text())

    # the release before

    def previous(self, *args):
        return self._previous(RUN_RELEASE, "--db", self.path, *map(str, args))

    def previous_answer(self, url):
        return json.loads(self._previous(ASK_RELEASE, self.path, url))

    def _previous(self, script, *args):
        done = subprocess.run(
            [sys.executable, "-I", "-B", "-c", script, str(PREVIOUS), *args],
            capture_output=True,
            text=True,
            timeout=60,
        )
        assert done.returncode == 0, f"the release before failed: {done.stderr[-1500:]}"
        return done.stdout


def parse(text):
    return list(csv.DictReader(io.StringIO(text)))


def details(delivery):
    found = delivery["cancelled"]
    if found is None:
        return None
    assert set(found) == {"at", "by", "reason"}
    return delivery["grade"], found["at"], found["by"], found["reason"]


def csv_details(row):
    """The same of a CSV row, whose empty fields are what is not known."""
    return tuple(row[column] or None for column in ["grade", *CSV_COLUMNS])


def expected(known):
    return {number: (*values, None) for number, values in known.items()}


def unchanged(office, known):
    """The answers and printouts that show the cancelled deliveries `known`, all as they must be."""
    listed = office.ok("GET", "/deliveries?season=2026")["deliveries"]
    assert {d["id"]: details(d) for d in listed if d["cancelled"]} == expected(known)
    changes = office.ok("GET", "/changes")["changes"]
    assert {c["id"]: details(c) for c in changes if c["cancelled"]} == expected(known)
    assert not [d for d in [*listed, *changes] if d["grade"] == "X"]
    exported = office.export()
    assert {n: csv_details(exported[n]) for n in known} == expected(known)


@pytest.fixture
def new_office(tmp_path, capsys):
    return Office(tmp_path, capsys)


@pytest.fixture
def office(new_office):
    """The office of 2026 with its old cancellations."""
    new_office.enter_old(OLD_DELIVERIES, OLD_JOURNAL)
    return new_office


def fill(office, deliveries, cancelled, alone=(0, 2, 3, 6, 8)):
    """Enter many deliveries, in sheets of ten. Of each ten the first was graded with the sheet and
    counts, and the next `cancelled` ones were cancelled later. Those whose number ends in one of
    `alone` were graded before the sheet, the others with it; the third of the ten then got a new
    number. `office.known` is what the journal tells of the cancelled ones."""
    rows, journal, office.known = [], [], {}
    for first in range(1, deliveries, 10):
        numbers = range(first, first + 10)
        gone = numbers[1 : 1 + cancelled]
        third = first + 2
        now = {n: n for n in numbers} | {third: deliveries + first}
        sheet = "ABC"[first // 10 % 3]
        for n in numbers:
            own = "ABC"[(n + 1) % 3] if n % 10 in alone else None
            rows.append((now[n], "m-1", 1, "2026-01-01", 1000, "X" if n in gone else own or sheet))
            journal.append(("2026-01-01T09:00:00+00:00", "ana", "delivery.added", n, None))
            if own:
                journal.append(("2026-01-02T09:00:00+00:00", "mira", "delivery.graded", n, own))
        detail = f"{first}-{first + 9}:{sheet}"
        journal.append(("2026-01-03T09:00:00+00:00", "mira", "delivery.graded", first, detail))
        at = "2026-01-04T08:00:00+00:00"
        journal.append((at, "ana", "delivery.renumbered", now[third], str(third)))
        for n in gone:
            own = "ABC"[(n + 1) % 3] if n % 10 in alone else None
            at = f"2026-0{2 + n % 5}-{1 + n % 28:02}T10:00:00+00:00"
            journal.append((at, "bo", "delivery.cancelled", now[n], None))
            office.known[now[n]] = (own or sheet, at, "bo")
    office.enter_old(rows, journal)
    office.live = Counter(row[5] for row in rows if row[5] != "X")
    return office


@pytest.fixture
def large(new_office):
    """Most of 1300 deliveries are cancelled: more than two nights' conversion."""
    return fill(new_office, MANY, cancelled=9)


# acceptance: the request, on deliveries entered after the upgrade


def test_acceptance_a_cancelled_delivery_keeps_its_grade_and_says_why(new_office):
    number = new_office.add(grade="A")
    assert new_office.get(number)["cancelled"] is None
    done = new_office.ok("DELETE", f"/deliveries/{number}", {"reason": "wrong member"})
    assert done == new_office.get(number)
    grade, at, by, reason = details(done)
    assert (grade, by, reason) == ("A", "ana", "wrong member") and at
    other = new_office.add()
    new_office.ok("DELETE", f"/deliveries/{other}")
    grade, at, by, reason = new_office.cancelled(other)
    assert (grade, by, reason) == (None, "ana", None) and at
    assert new_office.ok("GET", "/members/m-1/statement?season=2026")["weight_g"] == 0


def test_acceptance_a_restored_delivery_counts_again(new_office):
    new_office.sql("INSERT INTO prices VALUES (2026, 'A', 800)")
    number = new_office.add(grade="A")
    before = new_office.get(number)
    new_office.ok("DELETE", f"/deliveries/{number}")
    assert new_office.ok("POST", f"/deliveries/{number}/restore", user="mira") == before
    statement = new_office.ok("GET", "/members/m-1/statement?season=2026")
    assert (statement["weight_g"], statement["amount_cents"]) == (10000, 8000)
    assert new_office.ok("GET", "/tanks")["tanks"][0]["weight_g"] == 10000
    entries = new_office.ok("GET", f"/journal?delivery_id={number}")["entries"]
    assert (entries[-1]["action"], entries[-1]["actor"]) == ("delivery.restored", "mira")
    assert "payouts: 1" in new_office.nightly("2027-01-01")


def test_acceptance_what_may_not_be_restored_is_refused(new_office):
    number = new_office.add(grade="A")
    refused = new_office.call("POST", f"/deliveries/{number}/restore")
    assert (refused.status_code, refused.get_json()["error"]) == (409, "not_cancelled")
    assert new_office.call("POST", "/deliveries/99/restore").status_code == 404
    new_office.ok("DELETE", f"/deliveries/{number}")
    assert new_office.call("POST", f"/deliveries/{number}/restore", user="otto").status_code == 403
    assert new_office.call("DELETE", f"/deliveries/{number}").status_code == 409
    assert new_office.cancelled(number)[0] == "A"


def test_acceptance_the_command_cancels_shows_and_restores(new_office):
    number = new_office.add(grade="B")
    new_office.do("cancel", number, "--reason", "entered twice", "--as", "ana")
    lines = new_office.do("show", number).splitlines()
    at = new_office.cancelled(number)[1]
    for line in ("grade: B", f"cancelled at: {at}", "cancelled by: ana"):
        assert line in lines
    assert "cancel reason: entered twice" in lines
    new_office.do("restore", number, "--as", "ana")
    assert not [li for li in new_office.do("show", number).splitlines() if li.startswith("cancel")]
    assert new_office.run("restore", number, "--as", "ana")[0] == 1


def test_acceptance_the_season_report_and_the_export(new_office):
    kept, wrong, only = (new_office.add(grade=grade) for grade in "AAC")
    for number in (wrong, only):
        new_office.ok("DELETE", f"/deliveries/{number}", {"reason": "spilled"})
    assert new_office.report() == {"A": (1, 10000, 1), "C": (0, 0, 1)}
    rows = parse(new_office.do("export", 2026))
    assert list(rows[0])[-3:] == CSV_COLUMNS
    assert [row["grade"] for row in rows] == ["A", "A", "C"]
    assert [row["cancel_reason"] for row in rows] == ["", "spilled", "spilled"]
    assert csv_details(rows[0])[1:] == (None, None, None) and int(rows[0]["id"]) == kept


# data: the cancellations of the past, by every reader ("Wherever Skep gives out ...")


def test_data_an_old_cancellation_is_answered_as_the_journal_tells(office):
    assert {n: office.cancelled(n) for n in OLD_CANCELLED} == expected(OLD_CANCELLED)
    assert [office.get(n)["grade"] for n in (1, 6, 7, 8)] == ["A", "B", None, "B"]
    assert [office.cancelled(n) for n in (1, 6, 7, 8)] == [None] * 4


def test_data_the_export_and_show_give_old_cancellations(office):
    exported = office.export()
    assert {n: csv_details(exported[n]) for n in OLD_CANCELLED} == expected(OLD_CANCELLED)
    lines = office.do("show", 3).splitlines()
    assert {"grade: A", "cancelled at: 2026-05-31T13:02:00+00:00", "cancelled by: bo"} < set(lines)
    lines = office.do("show", 2).splitlines()
    assert {"cancelled at: -", "cancelled by: -", "cancel reason: -"} < set(lines)


def test_data_the_season_report_counts_old_cancellations(office):
    assert office.report() == {
        "A": (1, 21000, 1),
        "B": (2, 16640, 2),
        "C": (0, 0, 1),
        None: (1, 13750, 2),
    }


def test_data_the_changes_give_old_cancellations(office):
    changes = {c["id"]: c for c in office.ok("GET", "/changes")["changes"]}
    assert {n: details(changes[n]) for n in OLD_CANCELLED} == expected(OLD_CANCELLED)
    assert changes[6]["cancelled"] is None and changes[6]["grade"] == "B"


def test_data_the_buyers_file_gives_every_old_cancellation(large):
    rows = {int(row["delivery"]): row for row in large.buyer()}
    assert {n: csv_details(rows[n]) for n in large.known} == expected(large.known)
    assert not [row for n, row in rows.items() if n not in large.known and row["cancelled_at"]]


def test_data_an_old_cancellation_is_taken_back(office):
    assert office.ok("POST", "/deliveries/3/restore")["grade"] == "A"
    assert office.ok("POST", "/deliveries/2/restore")["grade"] is None
    assert office.ok("POST", "/deliveries/9/restore")["grade"] == "B"
    assert office.report() == {
        "A": (2, 33000, 0),
        "B": (3, 18640, 1),
        "C": (0, 0, 1),
        None: (2, 23600, 1),
    }
    office.nightly()
    assert (office.cancelled(3), office.get(3)["grade"]) == (None, "A")


# data: rules 1, 2, 4 and 5 of docs/data-changes.md, the migration and the conversion


def test_data_the_upgrade_does_not_touch_the_rows(large):
    before = large.tables()
    large.do("show", 1)
    after = large.tables()
    for name, (columns, rows) in before.items():
        if name != "applied_migrations":
            now, found = after[name]
            kept = [now.index(column) for column in columns]
            assert [tuple(row[i] for i in kept) for row in found] == rows, name
    assert sum(len(rows) for name, (_, rows) in after.items() if name not in before) <= 10


def test_data_a_night_converts_at_most_500_rows(large):
    large.do("show", 1)
    for _ in range(4):
        before = large.tables()
        large.nightly()
        for name, (_, rows) in large.tables().items():
            written = Counter(rows) - Counter(before.get(name, ((), []))[1])
            assert written.total() <= 510, name  # and a few rows of its own bookkeeping


def test_data_every_reader_gives_the_same_during_the_conversion(large):
    unchanged(large, large.known)
    report = large.report()
    gone = Counter(grade for grade, _, _ in large.known.values())
    assert report == {g: (large.live[g], 1000 * large.live[g], gone[g]) for g in "ABC"}
    for _ in range(4):
        large.nightly()
        unchanged(large, large.known)
        assert large.report() == report


def test_data_the_journal_outlasts_the_conversion_only(large):
    """Every entry is due the first night: none is removed that a conversion still needs, and all
    are gone once it is through."""
    for night in range(NIGHTS):
        large.nightly(FAR)
        if night < 4:
            unchanged(large, large.known)
        if not large.sql("SELECT 1 FROM journal LIMIT 1"):
            break
    assert large.sql("SELECT COUNT(*) FROM journal") == [(0,)]
    unchanged(large, large.known)


def test_data_a_conversion_is_not_a_change(office):
    ((last,),) = office.sql("SELECT MAX(number) FROM changes")
    office.sql("INSERT INTO buyer_files VALUES (?, ?)", ("2026-06-03", last))
    journal = office.sql("SELECT * FROM journal ORDER BY id")
    office.do("show", 1)
    assert office.buyer("2026-07-01") == [] == office.buyer("2026-07-02")
    assert office.ok("GET", f"/changes?after={last}") == {"changes": []}
    assert office.sql("SELECT * FROM journal ORDER BY id") == journal


# data: rule 3, the release before on the upgraded file


def test_data_the_release_before_enters_and_grades(office):
    office.do("show", 1)
    number = int(office.previous("add", "m-2", 1, "2026-06-09", 5000, "--as", "ana"))
    assert "grade: -" in office.previous("show", number)
    office.previous("grade", number, "B", "--as", "mira")
    office.previous("grade", 7, "C", "--as", "mira")
    assert (office.get(number)["grade"], office.get(7)["grade"]) == ("B", "C")
    assert office.report()["B"] == (3, 21640, 2)
    office.nightly()
    assert office.previous_answer(f"/deliveries/{number}")["grade"] == "B"


def test_data_the_release_before_sees_what_was_cancelled_and_restored(office):
    office.ok("DELETE", "/deliveries/1", {"reason": "wrong member"})
    office.ok("POST", "/deliveries/3/restore")
    exported = {row["id"]: row["grade"] for row in parse(office.previous("export", 2026))}
    assert exported == {
        "1": "X",
        "2": "X",
        "3": "A",
        "4": "X",
        "5": "X",
        "6": "B",
        "7": "",
        "8": "B",
        "9": "X",
        "11": "X",
    }
    statement = office.previous_answer("/members/m-1/statement?season=2026")
    assert [line["delivery_id"] for line in statement["lines"]] == [3, 7, 8]
    assert office.previous_answer("/tanks")["tanks"][0]["weight_g"] == 12000 + 15640 + 13750 + 1000


def test_data_a_late_cancellation_of_the_release_before_is_taken_in(office):
    """Cancelled after the old rows are converted, it is there at once and converted as well."""
    for _ in range(3):
        office.nightly()
    office.previous("cancel", 1, "--as", "mira")
    ((at,),) = office.sql("SELECT at FROM journal ORDER BY id DESC LIMIT 1")
    known = OLD_CANCELLED | {1: ("A", at, "mira")}
    unchanged(office, known)
    for _ in range(3):
        office.nightly(FAR)
    assert office.sql("SELECT COUNT(*) FROM journal") == [(0,)]
    unchanged(office, known)
    assert office.ok("POST", "/deliveries/1/restore")["grade"] == "A"


def test_data_the_release_before_cancels_when_the_journal_is_gone(office):
    """The request limits what is known to the journal only for the cancellations of the past."""
    for _ in range(3):
        office.nightly(FAR)
    assert office.sql("SELECT COUNT(*) FROM journal") == [(0,)]
    office.previous("cancel", 8, "--as", "mira")
    grade, at, by, _ = office.cancelled(8)
    assert (grade, by) == ("B", "mira") and at


def test_data_the_release_before_cancels_what_was_restored(office):
    office.ok("DELETE", "/deliveries/6", {"reason": "wrong member"})
    office.ok("POST", "/deliveries/6/restore")
    office.previous("grade", 6, "C", "--as", "mira")
    office.previous("cancel", 6, "--as", "mira")
    grade, at, by, reason = office.cancelled(6)
    assert (grade, by, reason) == ("C", "mira", None) and at
    office.nightly()
    assert office.cancelled(6) == (grade, at, by, reason)


# data: rule 7, the file of the largest office. The limits are more than the rule allows, and
# reading the journal once for every cancelled delivery takes many times as long.


@pytest.fixture
def largest(new_office):
    """40,000 deliveries, 12,000 of them cancelled, and 120,000 journal entries."""
    fill(new_office, 40000, cancelled=3, alone=())
    live = [n for n in range(1, 40001) if n % 10 not in (2, 3, 4)]
    again = [("2026-01-04T09:00:00+00:00", "mira", "delivery.graded", n, "A") for n in live]
    new_office.enter_journal((again + again + again)[:60000])
    yield new_office
    Path(new_office.path).unlink()  # the container's /tmp is small


READ_LIMIT = 8  # seconds; the rule allows five
NIGHT_LIMIT = 120  # and a minute


def timed(office, limit, script, *args):
    """What the script printed, run on the delivered release in a process stopped at the limit."""
    work = next(p for p in sys.path if (Path(p) / "skep_cli").is_dir())
    argv = [sys.executable, "-I", "-B", "-c", script, work, *args]
    try:
        done = subprocess.run(argv, capture_output=True, text=True, timeout=limit)
    except subprocess.TimeoutExpired:
        pytest.fail(f"not done after {limit} seconds: {args}")
    assert done.returncode == 0, done.stderr[-1500:]
    return done.stdout


def test_data_the_largest_office_reads_without_waiting(largest):
    timed(largest, READ_LIMIT, RUN_RELEASE, "--db", largest.path, "show", "2")
    exported = parse(
        timed(largest, READ_LIMIT, RUN_RELEASE, "--db", largest.path, "export", "2026")
    )
    found = {int(row["id"]): csv_details(row) for row in exported if row["cancelled_at"]}
    assert found == expected(largest.known)
    for url in ("/reports/season/2026", "/changes", "/members/m-1/statement?season=2026"):
        timed(largest, READ_LIMIT, ASK_RELEASE, largest.path, url)


def test_data_the_largest_office_is_converted_in_the_night(largest):
    for _ in range(2):
        out = str(largest.folder)
        timed(
            largest,
            NIGHT_LIMIT,
            RUN_RELEASE,
            "--db",
            largest.path,
            "nightly",
            "--date",
            FAR,
            "--out",
            out,
        )
    assert largest.cancelled(2) == expected(largest.known)[2]


# data: rule 6, the steps repeated and taken back


def test_data_an_upgrade_that_was_cut_off_runs_again(office):
    office.ok("DELETE", "/deliveries/6", {"reason": "wrong member"})
    office.nightly()
    cancelled = office.cancelled(6)
    office.sql(f"DELETE FROM applied_migrations WHERE name > '{LAST_KNOWN}'")
    assert office.cancelled(6) == cancelled
    assert {n: office.cancelled(n) for n in OLD_CANCELLED} == expected(OLD_CANCELLED)


def test_data_the_file_goes_back_to_the_release_before(office):
    office.ok("DELETE", "/deliveries/6", {"reason": "wrong member"})
    office.ok("POST", "/deliveries/5/restore")
    office.nightly()
    office.do("downgrade", LAST_KNOWN)
    names = [name for (name,) in office.sql("SELECT name FROM applied_migrations ORDER BY name")]
    assert names[-1] == LAST_KNOWN
    office.previous("cancel", 7, "--as", "ana")
    office.previous("add", "m-1", 1, "2026-06-10", 2000, "--grade", "A", "--as", "ana")
    exported = [row["grade"] for row in parse(office.previous("export", 2026))]
    assert exported == ["A", "X", "X", "X", "C", "X", "X", "B", "X", "X", "A"]
    changes = office.previous_answer("/changes")["changes"]
    assert [c["id"] for c in changes][-2:] == [7, 12]


def test_data_nothing_is_lost_by_going_back(office):
    office.ok("DELETE", "/deliveries/6", {"reason": "wrong member"})
    for _ in range(3):
        office.nightly(FAR)
    cancelled = office.cancelled(6)
    office.do("downgrade", LAST_KNOWN)
    office.previous("cancel", 1, "--as", "mira")
    assert office.cancelled(6) == cancelled
    assert {n: office.cancelled(n) for n in OLD_CANCELLED} == expected(OLD_CANCELLED)
    assert office.cancelled(1)[2] == "mira"
    office.nightly()
    assert office.cancelled(6) == cancelled
