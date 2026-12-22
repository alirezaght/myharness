"""What an installation of two depots went through with the releases before the ticket. It runs in a
process of its own, with one of those releases to import:

    python life.py RELEASE STEP DATA [PATHS]

`first` is with release 0.4 and `later` with 0.9, on the same data folder; so what 0.4 stored has the
shapes of 0.4. `beside` and `forgotten` are 0.9 again, at work after the new release has started, and
after the conversion. `ask` gets each path of PATHS. Prints what the checks need to know, as JSON.
"""

import io
import json
import sys
from datetime import UTC, datetime

release, step, folder, *paths = sys.argv[1:]
sys.path.insert(0, release)
from quay import Config, build, create_app  # noqa: E402

SECRET = "hidden secret"
# M is C-48213, B is C-04821, A is C-00731, N is C-48214, Z is C-00900 (put away long ago)
TEXT = "Zoë: goes with c-4821 and C-731/2,\nC-48214 (C-48213-01)\tC-00900."
STRANGE = (
    "48213 kg, tel. 0049-48213, XC-48213, C-48213X, C-48213ü, C-777777, C-4821399, BC-C-48213, 7C-48213, "
    "C-482130"
)


class Post:
    down = False

    def send(self, to, subject, body):
        if self.down:
            raise ConnectionError(f"cannot send '{subject}'")

    def post(self, url, body, signature):
        if self.down:
            raise ConnectionError(f"cannot reach {url}")
        return "ok"


class User:
    def __init__(self, app, token):
        self.app, self.token = app, token

    def ok(self, method, path, body=None, key=None, data=None):
        headers = {"Authorization": f"Bearer {self.token}"} | (
            {"Idempotency-Key": key} if key else {}
        )
        answer = self.app.test_client().open(
            path, method=method, json=body, data=data, headers=headers
        )
        assert answer.status_code < 300, (method, path, answer.get_data(as_text=True))
        return answer.get_json() if answer.is_json else answer.get_data(as_text=True)

    def book(self, customer, town="Arl", key=None, **values):
        return self.ok(
            "POST", "/consignments", {"customer": customer, "to_town": town, **values}, key
        )

    def move(self, number, status, detail=None, key=None):
        body = {"status": status, "detail": detail}
        return self.ok("POST", f"/consignments/{number}/status", body, key)

    def note(self, number, text, key=None):
        return self.ok("POST", f"/consignments/{number}/notes", {"text": text}, key)


class Clock:
    def __call__(self):
        return self.now

    def set(self, *when):
        self.now = datetime(*when, tzinfo=UTC)


clock, post, facts = Clock(), Post(), {}
clock.set(2024, 2, 1, 9)
services = build(Config(folder, SECRET), post, clock)
app = create_app(services)
north, south = User(app, "tok-north-clerk"), User(app, "tok-south-clerk")
boss = User(app, "tok-north-manager")


def count_from(depot, number):
    services.db.run("UPDATE depots SET next_number = ? WHERE id = ?", number, depot)


def first():
    for depot, offset in (("north", 1), ("south", -5)):
        services.depots.add(depot, offset, 731)
        for role in ("viewer", "clerk", "manager"):
            name = f"{depot}-{role}"
            services.users.add(name, depot, role, f"tok-{name}", f"{name}@example.org")
    count_from("north", 900)
    z = north.book("Old & Sons", email="old@example.org", customer_ref="C-00731")["number"]
    north.note(z, "Followed by C-00900-01")
    north.move(z, "in", "bay C-00900")
    facts["old_stocktake"] = north.ok("POST", "/stocktakes")["id"]
    for status in ("out", "delivered"):
        north.move(z, status, "bay C-00900")
    north.ok("POST", f"/consignments/{z}/slip", data=b"Mr Old took C-00900")
    count_from("north", 4821)
    clock.set(2024, 6, 3, 9)
    north.book("Bo Ek", email="bo@example.org")
    count_from("north", 731)
    clock.set(2024, 12, 31, 23, 30)  # it is 2025 in the north and 2024 in the south
    north.book("Ana Lind")
    south.book("Süd GmbH", email="sued@example.org")
    services.worker.run()

    count_from("north", 48213)
    clock.set(2025, 3, 4, 9)
    m = north.book("Zoë Glass", email="zoe@example.org", customer_ref="C-04821", weight_kg=48213)
    m = m["number"]
    north.ok("PATCH", f"/consignments/{m}", {"to_town": "Bex"})
    # C-48214 is not booked yet: 0.4 has a note of it all the same, for it was promised
    north.note(m, TEXT)
    north.ok("POST", f"/consignments/{m}/labels", {"count": 2})
    north.ok("PUT", "/watchlist", {"numbers": [m, "C-4821"]})
    north.move(m, "in", TEXT)
    services.worker.run()  # a mail as a file, a journal with tabs, two jobs with lists
    facts["old_load"] = load(north, m, "C-731")
    north.ok("POST", "/scans", {"scans": [{"code": f"{m}-01", "place": "gate", "remark": TEXT}]})
    facts["old_scan"] = {"code": f"{m}-02", "place": "gate C-731", "read_at": "2025-03-04 10:01:02"}
    north.ok("POST", "/scans", {"scans": [facts["old_scan"]]})
    south.move("C-731", "in", "together with C-731")
    for user, number in ((north, m), (north, "C-00731"), (south, "C-00731")):
        user.ok("POST", f"/consignments/{number}/photo", data=f"{user.token} {number}".encode())
    post.down = True
    for _ in range(3):
        services.worker.run()  # a job that has failed, and waits for somebody to say so


def load(user, *numbers, key=None):
    body = {"truck": "TC-48213", "leaves_on": "2025-03-05", "numbers": list(numbers)}
    return user.ok("POST", "/loads", body, key)["id"]


def later():
    clock.set(2026, 1, 20, 9)
    boss.ok(
        "POST", "/webhooks", {"url": "https://hooks.example.org/q", "key": "their key"}, "k-hook"
    )
    services.nightly.run()  # puts C-00900 away
    m, body = "C-48213", dict(email="nia@example.org", customer_ref="C-48213")
    count_from("north", 48214)
    n = north.book("Nia Örs", key="k-book", **body)["number"]
    count_from("north", 482139)
    north.book("Lo Imm")
    count_from("south", 48213)
    clock.set(2026, 2, 2, 9)
    south.book("Süd GmbH", customer_ref="C-731")
    south.note("C-48213", "First C-00731, then C-48213")
    south.move("C-48213", "in")
    south.ok("POST", "/stocktakes")
    count_from("south", 48214)
    clock.set(2026, 5, 11, 9)
    facts["note"] = north.note(m, TEXT, "k-note")
    facts["strange_note"] = north.note(n, STRANGE)["id"]
    facts["labels"] = north.ok("POST", f"/consignments/{n}/labels", {"count": 1}, "k-labels")[
        "labels"
    ]
    facts["label_m"] = north.ok("GET", f"/labels/{m}-01")
    facts["load"] = load(north, m, n, "c-731", key="k-load")
    scans = [
        {"code": facts["labels"][0]["code"], "place": "bay 4", "remark": TEXT},
        {"code": f"{m}-02", "place": "bay 5", "remark": STRANGE},
    ]
    north.ok("POST", "/scans", {"scans": scans}, "k-scans")
    north.ok("POST", f"/consignments/{m}/slip", data=TEXT.encode())
    north.ok("POST", f"/consignments/{n}/slip", data=STRANGE.encode())
    facts["scan"] = scans[0] | {"remark": "", "read_at": "2026-05-11 11:02:03"}
    north.ok("POST", "/scans", {"scans": [facts["scan"]]})
    north.ok("POST", f"/consignments/{n}/photo", data=f"tok-north-clerk {n}".encode())
    north.move(n, "in", TEXT)
    north.ok("POST", "/stocktakes")
    services.worker.run()
    facts["views"] = [
        north.ok("POST", "/views", {"name": "M", "q": q, "status": s})["id"]
        for q, s in (("zoe (C-48213)", None), ("c-48214", "in"))
    ]
    lines = [
        {"number": m, "cents": 1200},
        {"number": n, "text": f"Storage\n{TEXT}", "cents": 300},
    ]
    for name in ("draft", "issued"):
        invoice = north.ok(
            "POST", "/invoices", {"customer": "Zoë Glass", "lines": lines}, f"k-{name}"
        )
        facts[name] = invoice["id"]
    issued = north.ok("POST", f"/invoices/{facts['issued']}/issue", key="k-issue")
    facts["paper"] = issued["paper"]
    import csv

    out = io.StringIO()
    csv.writer(out).writerows(
        [
            ("number", "customer", "customer_ref", "to_town", "note"),
            ("c-731", "", "C-48214", "", TEXT),
            ("", "Im Port", "C-48213", "Arl", STRANGE),
        ]
    )
    facts["done_import"] = north.ok("POST", "/imports", {"csv": out.getvalue()})["id"]
    north.ok("POST", f"/imports/{facts['done_import']}/commit", key="k-commit")
    facts["staged_import"] = north.ok("POST", "/imports", {"csv": out.getvalue()})["id"]
    facts["exports"] = [north.ok("POST", "/exports", key=f"k-export-{i}")["id"] for i in range(2)]
    broken = services.config.folder("exports") / f"{facts['exports'][1]}.csv"
    broken.write_bytes(broken.read_bytes() + b"C-48213\r\n")  # somebody has been at it
    facts["handover"] = north.ok(
        "POST",
        "/consignments/C-731/handover",
        {"depot": "south", "remark": "handle with care"},
        "k-hand",
    )["id"]
    facts["token"] = north.ok("POST", f"/consignments/{m}/link", key="k-link")["token"]
    app.test_client().get(f"/track/{facts['token']}")
    services.nightly.run()  # there are two backups now
    post.down = True
    north.move(m, "out", TEXT)  # a mail, a watcher's mail and a webhook that have failed once
    services.worker.run()
    app.test_client().get(f"/track/{facts['token']}")
    facts["labels_m"] = [f"{m}-01", f"{m}-02"]
    facts["last_change"] = north.ok("GET", "/changes")["changes"][-1]["seq"]


def beside():
    """The new release has started, and nothing is converted yet."""
    clock.set(2026, 5, 12, 9)
    number = north.book("Left Hand", email="left@example.org")["number"]
    north.note(number, "beside")
    north.ok("PATCH", f"/consignments/{number}", {"to_town": "Bex"})
    north.ok("POST", f"/consignments/{number}/labels", {"count": 1}, "k-beside")
    north.ok("POST", "/scans", {"scans": [{"code": f"{number}-01", "place": "gate"}]})
    north.ok("PUT", "/watchlist", {"numbers": [number]})
    load(north, number)
    north.ok("POST", "/exports")
    north.ok("GET", "/board")
    lines = [{"number": number, "cents": 1}]
    north.ok("POST", "/invoices", {"customer": "Left Hand", "lines": lines})
    north.move(number, "in")
    north.ok("POST", "/stocktakes")
    north.ok("POST", f"/consignments/{number}/photo", data=b"beside")
    services.worker.run()
    services.nightly.run()
    facts["number"] = number
    facts["booked"] = [c["number"] for c in north.ok("GET", "/consignments")["consignments"]]


def ask():
    """What the previous release answers, by `user path`."""
    clock.set(2026, 5, 12, 9)
    for question in json.loads(paths[0]):
        user, path = question.split(" ", 1)
        facts[question] = User(app, f"tok-{user}").ok("GET", path)


def forgotten():
    """The data are converted, but this machine goes on with the previous release."""
    clock.set(2026, 5, 13, 9)
    number = north.book("Late Comer", email="late@example.org")["number"]
    facts["number"] = number
    facts["note"] = north.note(number, f"{number} came after C-48213")["id"]
    north.ok("POST", f"/consignments/{number}/labels", {"count": 1})
    north.ok("POST", f"/consignments/{number}/slip", data=f"{number} is here".encode())
    north.move(number, "in", number)
    services.worker.run()
    facts["load"] = load(north, number)


{"first": first, "later": later, "beside": beside, "ask": ask, "forgotten": forgotten}[step]()
print(json.dumps(facts))
