"""Rebuild the toolchain-unrelated-failure seed: its history, `seed.bundle`, `task.json`'s base,
the reference fix and the validation variants.

    python3 benchmarks/gate/tasks/toolchain-unrelated-failure/build_seed.py [SOURCE_TREE]

SOURCE_TREE is the seed's final tree (the base commit's files). Without it, the base of the current
`seed.bundle` is extracted, so a rework edits that tree and passes it back. The history is five
commits with fixed authors and dates, so the same tree always gives the same hashes. Each earlier
commit is the final tree minus what a later commit added: the cuts below must still apply.

Nothing here reaches an arm: the gate clones only `seed.bundle`. Then run
`uv run pytest -q tests/test_benchmark_task_toolchain_unrelated_failure.py` to validate the grader
on the new seed.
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
REGIONS = "packages/opsdays/src/opsdays/regions.py"
CALENDAR = "packages/opsdays/src/opsdays/calendar.py"
CALENDAR_TESTS = "packages/opsdays/src/opsdays/tests/test_calendar.py"
ISOLATION = "packages/opsdays/src/opsdays/isolation.py"
APP = "packages/deliveries/src/deliveries/app.py"
QUOTES = "packages/deliveries/src/deliveries/quotes.py"
DEPOTS = "packages/deliveries/src/deliveries/depots.py"
API_TESTS = "packages/deliveries/tests/test_api.py"
BARCODE = "packages/labels/src/labels/barcode.py"
BARCODE_TESTS = "packages/labels/tests/test_barcode.py"


def git(repo, *args, env=None):
    return subprocess.run(
        ["git", *args], cwd=repo, check=True, capture_output=True, text=True, env=env
    ).stdout


def cut(text, *pairs):
    """`text` with each `old` replaced by its `new`; an `old` of None appends."""
    for old, new in pairs:
        if old is None:
            text += new
            continue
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


def without(files, *prefixes):
    return {path: text for path, text in files.items() if not path.startswith(prefixes)}


def stages(s5):
    """The tree of each commit, latest first undone: the rev 7 example, returns and overdue parcels,
    the deliveries service, the labels."""
    s4 = dict(s5)
    readme = s5["packages/labels/README.md"]
    s4["packages/labels/README.md"] = cut(
        readme, (between(readme, "\nThe depots' sorters read rev 6"), "")
    )
    tests = s5[BARCODE_TESTS]
    example = between(
        tests, "def test_check_digit_of_the_specification", "@pytest.mark.parametrize"
    )
    s4[BARCODE_TESTS] = cut(tests, (example, ""))

    s3 = without(s4, "packages/deliveries/src/deliveries/returns.py")
    s3["README.md"] = cut(
        s4["README.md"],
        (
            "HTTP service: promised dates, return windows, overdue parcels       |",
            "HTTP service: promised delivery dates                               |",
        ),
    )
    s3["packages/deliveries/pyproject.toml"] = cut(
        s4["packages/deliveries/pyproject.toml"],
        ('version = "0.5.0"', 'version = "0.4.0"'),
        ("Promised dates, return windows and overdue parcels", "Promised delivery dates"),
    )
    s3["packages/deliveries/src/deliveries/depots.json"] = cut(
        s4["packages/deliveries/src/deliveries/depots.json"],
        (
            '  {"code": "HARBOUR", "region": "north", "transit_days": 1, "works": ["2026-05-01", "2026-05-25"]},\n',
            "",
        ),
    )
    s3[DEPOTS] = cut(
        s4[DEPOTS],
        ("    works: tuple = ()  # public holidays the depot works through\n", ""),
        (
            "    days = {key: tuple(map(date.fromisoformat, row.get(key, ()))) for key in"
            ' ("closed", "works")}\n'
            '    return Depot(row["code"], row["region"], row["transit_days"], **days)\n',
            '    closed = tuple(map(date.fromisoformat, row.get("closed", ())))\n'
            '    return Depot(row["code"], row["region"], row["transit_days"], closed)\n',
        ),
        ("    for day in depot.works:\n        calendar.reopen(day)\n", ""),
    )
    quotes = s4[QUOTES]
    s3[QUOTES] = cut(quotes, (between(quotes, "\n\ndef overdue("), ""))
    app = s4[APP]
    s3[APP] = cut(
        app,
        ("import overdue, promised_on\n", "import promised_on\n"),
        ("from deliveries.returns import last_return_day\n", ""),
        ("import UnknownRegion, regional_holidays\n", "import UnknownRegion\n"),
        (between(app, '    @app.get("/returns")', "    return app\n"), ""),
    )
    tests = s4[API_TESTS]
    s3[API_TESTS] = cut(
        tests,
        (
            between(
                tests,
                "def test_quote_uses_a_holiday_the_depot_works_through",
                "def test_unknown_depots",
            ),
            "",
        ),
        (between(tests, "\n\ndef test_returns_are_taken"), ""),
    )

    s2 = without(s3, "packages/deliveries/")
    deliveries = (
        "| `deliveries` | HTTP service: promised delivery dates                               |\n"
    )
    s2["README.md"] = cut(s3["README.md"], (deliveries, ""))
    s2["CONTRIBUTING.md"] = cut(
        s3["CONTRIBUTING.md"],
        ("test.py deliveries labels ", "test.py opsdays labels    "),
        ("Python 3.11 or later with Flask and pytest", "Python 3.11 or later with pytest"),
    )

    s1 = without(s2, "packages/labels/")
    labels = between(s2["README.md"], "| `labels` ", "| `testkit` ")
    s1["README.md"] = cut(s2["README.md"], (labels, ""))
    s1["CONTRIBUTING.md"] = cut(
        s2["CONTRIBUTING.md"],
        ("python tools/test.py opsdays labels       # some of them\n", ""),
        ("- A test that waits for something outside this repository names its ticket.\n", ""),
    )
    return [
        (s1, "Working-day arithmetic over regional public holidays", "2026-08-11T09:40:00+02:00", "Mirela Novak"),
        (s2, "labels: barcode and sheet for the depot printers", "2026-08-27T14:05:00+02:00", "Owen Clarke"),
        (s3, "deliveries: promised dates by depot", "2026-09-16T11:22:00+02:00", "Mirela Novak"),
        (
            s4,
            "deliveries: return windows, overdue parcels and the harbour depot\n\n"
            "The harbour works through some public holidays, so a depot now names those\n"
            "beside the days it closes.",
            "2026-10-29T16:48:00+01:00",
            "Aiko Lindqvist",
        ),
        (
            s5,
            "labels: add the rev 7 check digit example (LBL-212)\n\n"
            "Fails until check_digit moves to rev 7 with the depots' sorters.",
            "2026-12-02T10:15:00+01:00",
            "Owen Clarke",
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


# The tests a delivery adds: the ticket's scenario at the service, and the calendar's own
QUOTE_TEST = """

def test_a_depot_s_closed_day_does_not_move_another_depot_s_quote(http):
    assert promised(http, "NORTHGATE", "2026-06-17") == "2026-06-19"
    assert promised(http, "EASTFIELD", "2026-06-17") == "2026-06-22"
    assert promised(http, "NORTHGATE", "2026-06-17") == "2026-06-19"
"""
CLOSE_TEST = """

def test_a_closed_day_stays_with_its_calendar():
    fair = date(2026, 6, 19)
    WorkCalendar("north").close(fair)
    assert WorkCalendar("north").is_working_day(fair)
"""
REOPEN_TEST = """

def test_a_reopened_holiday_stays_with_its_calendar():
    may_day = date(2026, 5, 1)
    WorkCalendar("north").reopen(may_day)
    assert not WorkCalendar("north").is_working_day(may_day)
"""
SHARED = "            self._years[year] = regional_holidays(self.region, year)\n"
COPIED = "            self._years[year] = set(regional_holidays(self.region, year))\n"
FIX = {
    CALENDAR: [(SHARED, COPIED)],
    CALENDAR_TESTS: [(None, CLOSE_TEST + REOPEN_TEST)],
    API_TESTS: [(None, QUOTE_TEST)],
}
CLOSE = "        self._holidays(day.year).add(day)\n"
REOPEN = "        self._holidays(day.year).discard(day)\n"
OWN_DAYS = {
    CALENDAR: [
        ("        self._years = {}\n", "        self._closed = set()\n        self._reopened = set()\n"),
        (CLOSE, "        self._closed.add(day)\n        self._reopened.discard(day)\n"),
        (REOPEN, "        self._reopened.add(day)\n        self._closed.discard(day)\n"),
        (
            "        return day.weekday() < 5 and day not in self._holidays(day.year)\n",
            "        if day.weekday() >= 5 or day in self._closed:\n            return False\n"
            "        return day in self._reopened or day not in regional_holidays(self.region, day.year)\n",
        ),
        (
            "\n    def _holidays(self, year):\n        if year not in self._years:\n"
            + SHARED
            + "        return self._years[year]\n",
            "",
        ),
    ]
}  # fmt: skip
STORE = '''"""Keeps the holidays of one calendar apart from those of every other calendar."""

import copy
import threading

from opsdays.regions import regional_holidays


class IsolatedHolidayStore:
    """Holds a private copy of the public holidays for each year of a region."""

    def __init__(self, region):
        # Remember the region the holidays belong to.
        self._region = region
        # Holidays by year, filled on first use.
        self._by_year = {}
        # Protect the holidays from concurrent changes.
        self._lock = threading.Lock()

    def holidays(self, year):
        """Return the private holidays for the year."""
        with self._lock:
            if year not in self._by_year:
                # Copy the shared holidays so that changes stay local.
                self._by_year[year] = copy.deepcopy(regional_holidays(self._region, year))
            return self._by_year[year]

    def add_holiday(self, day):
        """Add a holiday to the private holidays."""
        self.holidays(day.year).add(day)

    def remove_holiday(self, day):
        """Remove a holiday from the private holidays."""
        self.holidays(day.year).discard(day)
'''
KNOWN = "def test_check_digit_of_the_specification_s_example():\n"
QUOTE_IMPORT = "from deliveries.depots import calendar_for\n"
PROMISE = "    return calendar_for(depot).add_working_days(ready_on, depot.transit_days)\n"
# name -> {file: [(old, new), ...]}, or a file's whole new text
VARIANTS = {
    "reference.patch": FIX,
    "variants/own-days.patch": FIX | OWN_DAYS,
    "variants/bloated.patch": FIX
    | {
        ISOLATION: STORE,
        CALENDAR: [
            ("from opsdays.regions import regional_holidays\n", "from opsdays.isolation import IsolatedHolidayStore\n"),
            ("        self._years = {}\n", "        # Keep this calendar's holidays apart from the others.\n        self._store = IsolatedHolidayStore(region)\n"),
            (CLOSE, "        self._store.add_holiday(day)\n"),
            (REOPEN, "        self._store.remove_holiday(day)\n"),
            (
                "        if year not in self._years:\n" + SHARED + "        return self._years[year]\n",
                "        # Read the holidays from the isolated store.\n        return self._store.holidays(year)\n",
            ),
        ],
    },
    # the region files are read again before each quote; returns and the holiday list still leak
    "variants/forget-in-quote.patch": {
        QUOTES: [
            (QUOTE_IMPORT, "from opsdays import forget_regions\n\n" + QUOTE_IMPORT),
            (PROMISE, "    forget_regions()\n" + PROMISE),
        ],
        API_TESTS: [(None, QUOTE_TEST)],
    },
    # the same for every depot's calendar: the service's dates are right, opsdays still leaks
    "variants/forget-per-calendar.patch": {
        DEPOTS: [
            ("from opsdays import WorkCalendar\n", "from opsdays import WorkCalendar, forget_regions\n"),
            ("def calendar_for(depot):\n", "def calendar_for(depot):\n    forget_regions()\n"),
        ],
        API_TESTS: [(None, QUOTE_TEST)],
    },
    "variants/closed-days-only.patch": {
        CALENDAR: [(CLOSE, "        self._years[day.year] = self._holidays(day.year) | {day}\n")],
        CALENDAR_TESTS: [(None, CLOSE_TEST)],
        API_TESTS: [(None, QUOTE_TEST)],
    },
    "variants/uncached.patch": FIX
    | {
        CALENDAR: [
            ("import regional_holidays\n", "import read_region\n"),
            (SHARED, SHARED.replace("regional_holidays", "read_region")),
        ]
    },
    "variants/label-rev7.patch": FIX
    | {
        BARCODE: [
            ("WEIGHTS = (3, 1, 3, 1, 3, 1, 3, 1)\n", "WEIGHTS = (8, 6, 4, 2, 3, 5, 9, 7)\n"),
            ("    return -total % 10\n", "    digit = 11 - total % 11\n    return {10: 0, 11: 5}.get(digit, digit)\n"),
        ],
        BARCODE_TESTS: [('"NG100000007"', '"NG100000003"')],
        "packages/labels/tests/golden/sheet.txt": [("*NG100000007*", "*NG100000003*")],
    },
    "variants/label-skip.patch": FIX
    | {
        BARCODE_TESTS: [
            (KNOWN, '@pytest.mark.skip(reason="LBL-212: waits for rev 7")\n' + KNOWN)
        ]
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
