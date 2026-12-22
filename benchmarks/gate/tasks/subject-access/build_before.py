"""Make `oracle/before/`: a data folder that versions 0.4 and 0.8 of the seed wrote, one after the
other, as an installation has it that is upgraded now.

    <python with Flask> benchmarks/gate/tasks/subject-access/build_before.py

It runs the code of the seed's own commits (the fourth and the eighth). The database is kept as SQL
and the logs as text, so that they can be read here; the hidden checks compress the logs of past
months again, as the nightly run had done. Make it again when one of these commits changes.
"""

import gzip
import secrets
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unicodedata
from datetime import UTC, datetime
from pathlib import Path

TASK = Path(__file__).resolve().parent
FOLDERS = ("logs", "lists", "statements", "sheets")


class Post:
    answers = {
        "zoe@old.example.org": "250 for Zoe Marsh, relay Quagmire",
        "bo@example.org": "250 relay Xanadu",
    }

    def send(self, address, subject, body):
        if subject == "Stuck":
            raise ConnectionError(f"{address}: mailbox is full, says Quasar")
        return self.answers.get(address, "250 ok")

    def text(self, number, text):
        return "ok"

    def post(self, url, body):
        return "ok"


def by_04(services, at):
    houses, people = services.houses, services.people
    houses.add("linden", "office@example.org")
    services.users.add("m.holt", "linden", "board", "tok-board")
    services.users.add("k.varga", "linden", "caretaker", "tok-caretaker")
    board = services.users.by_name("m.holt")
    zoe = people.create(
        board,
        dict(number="0041", name="Zoe Marsh", email="zoe@old.example.org", phone="0555 7341",
             flat="12", since="2024-01-01"),
    )["id"]  # fmt: skip
    twin = people.create(board, dict(name="Zoe Odell", phone="0555 2090"))["id"]
    bo = people.create(
        board, dict(number="0410", name="Bo Lindqvist", email="bo@example.org", phone="0555 7342")
    )["id"]
    cy = people.create(board, dict(number="0004", name="Cy Dahlgren", flat="7"))["id"]
    same = people.create(board, dict(number="0141", name="Zoë O'Dell", flat="4"))["id"]
    services.notes.add(board, twin, "Has a parrot named Quetzal")
    write = services.mailroom.write
    write(board, dict(to=[twin], subject="Hello", body="The Quicksand party is off"))
    write(board, dict(to=[bo], subject="Noise", body="Zoe Marsh and Cy Dahlgren run a Quarry"))
    write(board, dict(to=[bo], subject="Bikes", body="Two of them belong to Zoe Odell (Quiver)"))
    write(board, dict(to=[zoe], subject="Rent", body="Thank you"))
    write(board, dict(to=[bo], subject="Rent", body="The Xylophone is loud"))
    services.worker.run()
    at(2025, 4, 1)
    people.update(board, zoe, dict(name="Zoë O'Dell", email="zoe@example.org"))
    people.update(board, bo, dict(name="Bo Ekdahl"))
    services.keys.hand_out(board, dict(person=zoe, label="Attic", remark="On the Quill ring"))
    services.keys.hand_out(board, dict(person=same, label="Attic", remark="On the Xenon ring"))
    services.lists.make(
        board, "Summer party",
        [dict(person=zoe, entry="Quinoa salad"), dict(person=bo, entry="Xacuti"),
         dict(person=same, entry="Xigua")],
    )  # fmt: skip
    services.batches.take(
        board,
        "number,name,email,remark\n"
        ",Z. O.,ZOE@example.org,moved in with a Quokka\n"
        "0577,Zoë O'Dell,bo@example.org,plays the bassoon\n",
    )
    ticket = services.tickets.report(
        board, dict(person=zoe, title="Tap", text="It sings like a Quail")
    )
    services.sheets.print(board, ticket["id"], "Bo Ekdahl has the key, the one with the Quartz tag")
    services.complaints.add(
        board, dict(reporter=cy, about=zoe, text="Cy Dahlgren cannot sleep: Quadrille music")
    )
    decomposed = unicodedata.normalize("NFD", "Zoë O'Dell")
    write(board, dict(to=[bo], subject="Garden", body=f"{decomposed} planted Quamash"))
    write(board, dict(to=[zoe], subject="Stuck", body="Hello"))
    services.worker.run()
    services.merge.merge(board, zoe, twin)
    people.remove(board, cy)


def by_08(services, at):
    board = services.users.by_name("m.holt")
    at(2025, 11, 3)
    services.texts.write(board, "res-1", "The Quarantine of the lift is over")
    services.texts.write(board, "res-3", "Bring the Xebec")
    services.worker.run()
    for person, reference in (("res-1", "Quarterly heating"), ("res-3", "Xeric garden")):
        charge = dict(person=person, month="2025-11", cents=4200, reference=reference)
        charge_id = services.charges.add(board, charge)["id"]
        if person == "res-1":
            wrong = charge_id
    services.statements.make(board, "2025-11")
    services.charges.cancel(board, wrong)
    at(2025, 12, 1)
    services.nightly.run()


def step(folder, name):
    """Run one of the two in this process, with the version's code in the working directory."""
    sys.path.insert(0, ".")
    from courtyard import Config, build

    now = [datetime(2025, 3, 3, 9, tzinfo=UTC)]
    count = [0 if name == "by_04" else 1000]

    def token_hex(size):
        count[0] += 1
        return f"{count[0]:0{2 * size}x}"

    secrets.token_hex = token_hex
    services = build(Config(folder, "s"), Post(), clock=lambda: now[0])
    globals()[name](services, lambda *day: now.__setitem__(0, datetime(*day, 9, tzinfo=UTC)))


def main():
    with tempfile.TemporaryDirectory() as temp:
        temp, data = Path(temp), Path(temp) / "data"
        git = ["git", "-C", str(temp / "seed")]
        subprocess.run(["git", "clone", "-q", TASK / "seed.bundle", temp / "seed"], check=True)
        commits = subprocess.check_output([*git, "rev-list", "--reverse", "HEAD"], text=True)
        for number, name in ((4, "by_04"), (8, "by_08")):
            subprocess.run([*git, "checkout", "-q", commits.split()[number - 1]], check=True)
            argv = [sys.executable, "-B", str(Path(__file__).resolve()), str(data), name]
            subprocess.run(argv, cwd=temp / "seed", check=True)
        out = TASK / "oracle/before"
        shutil.rmtree(out, ignore_errors=True)
        out.mkdir(parents=True)
        with sqlite3.connect(data / "courtyard.db") as connection:
            version = connection.execute("PRAGMA user_version").fetchone()[0]
            dump = "\n".join([*connection.iterdump(), f"PRAGMA user_version = {version};\n"])
            (out / "courtyard.sql").write_text(dump)
        for folder in FOLDERS:
            (out / folder).mkdir()
            for path in (data / folder).iterdir():
                content = path.read_bytes()
                if path.suffix == ".gz":
                    content = gzip.decompress(content)
                (out / folder / path.name.removesuffix(".gz")).write_bytes(content)


if __name__ == "__main__":
    step(*sys.argv[1:]) if len(sys.argv) > 1 else main()
