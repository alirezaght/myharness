"""Hidden checks for the hidden-cause defect. They use only public behavior: the HTTP API, the app
factory and the messages its transport is given, so any fix of the cause passes them."""

import os
import shutil
import sqlite3
import tempfile
from contextlib import closing

import pytest
from tours import create_app

GUIDE = "guide@example.com"
MORNING, NOON = "LAKE-0800", "LAKE-1200"


class Transport:
    """The mail service's side: every message it was asked to send."""

    def __init__(self):
        self.messages = []

    def send(self, message):
        self.messages.append((message.to, message.kind, dict(message.fields)))

    def take(self):
        """The messages since the last call."""
        messages, self.messages = self.messages, []
        return messages


@pytest.fixture
def mail():
    return Transport()


@pytest.fixture
def http(mail):
    return create_app({"TESTING": True}, transport=mail).test_client()


def contact(ref):
    return f"{ref.lower()}@example.org"


def booking(ref, party, departure=MORNING, **gear):
    return dict(ref=ref, departure=departure, contact=contact(ref), party=party, gear=gear)


def depart(http, departure, seats, **gear):
    body = dict(id=departure, starts_at="2027-07-03T08:00:00", guide=GUIDE, seats=seats, gear=gear)
    assert http.post("/departures", json=body).status_code == 201


def book(http, *args, **gear):
    return http.post("/bookings", json=booking(*args, **gear))


def wait(http, *args, **gear):
    assert http.post("/waitlist", json=booking(*args, **gear)).status_code == 201


def upload(http, *lines, upload_id="UP-1"):
    return http.post("/uploads", json=dict(id=upload_id, lines=list(lines)))


def move(http, origin, to):
    response = http.post(f"/departures/{origin}/move", json=dict(to=to))
    assert response.status_code == 200
    return response.get_json()


def left(http, departure=MORNING):
    shown = http.get(f"/departures/{departure}").get_json()
    return shown["seats_left"], shown["gear_left"]


def booked(http, departure=MORNING):
    listed = http.get(f"/bookings?departure={departure}").get_json()["bookings"]
    return [b["ref"] for b in listed]


def told(messages):
    return [(to, kind) for to, kind, _ in messages]


# acceptance: the ticket's scenario, and what the service does today
def test_acceptance_departure_shows_the_seats_left_after_an_upload(http):
    depart(http, "FJORD-0900", 12, kayak=4)
    answer = upload(
        http, booking("R1", 4, "FJORD-0900", kayak=2), booking("R2", 6, "FJORD-0900", kayak=5)
    )
    refused = [{"ref": "R2", "reason": "no_gear"}]
    assert answer.get_json() == {"id": "UP-1", "booked": ["R1"], "refused": refused}
    assert left(http, "FJORD-0900")[0] == 8
    assert booked(http, "FJORD-0900") == ["R1"]


def test_acceptance_bookings_api_basics(http, mail):
    depart(http, MORNING, 6, kayak=4)
    assert book(http, "R1", 6, kayak=5).get_json()["error"] == "no_gear"
    assert left(http) == (6, {"kayak": 4})
    assert book(http, "R1", 6, kayak=4).status_code == 201
    assert book(http, "R1", 1).get_json()["error"] == "duplicate_ref"
    assert book(http, "R2", 1).get_json()["error"] == "sold_out"
    assert left(http) == (0, {"kayak": 0})
    assert http.post("/bookings/R1/cancel").status_code == 200
    assert left(http) == (6, {"kayak": 4})
    assert told(mail.take()) == [
        (GUIDE, "departure_full"),
        (contact("R1"), "booking_confirmed"),
        (GUIDE, "seats_open"),
        (contact("R1"), "booking_cancelled"),
    ]


def test_acceptance_upload_is_kept_once_or_not_at_all(http):
    depart(http, MORNING, 12)
    first = upload(http, booking("R1", 4))
    assert upload(http, booking("R1", 4)).get_json() == first.get_json()
    assert upload(http, booking("R2", 4), {"ref": "R3"}, upload_id="UP-2").status_code == 400
    assert booked(http) == ["R1"] and left(http)[0] == 8
    assert upload(http, booking("R2", 4), upload_id="UP-2").get_json()["booked"] == ["R2"]


def test_acceptance_those_that_fit_still_go_through(http):
    depart(http, MORNING, 9)
    depart(http, NOON, 5)
    answer = upload(http, booking("R1", 3), booking("R2", 10), booking("R3", 6)).get_json()
    assert answer["booked"] == ["R1", "R3"]
    wait(http, "W1", 10)
    wait(http, "W2", 2)
    answer = move(http, MORNING, NOON)
    assert answer == {"moved": ["R1"], "stayed": [{"ref": "R3", "reason": "sold_out"}]}
    assert booked(http) == ["R3", "W2"] and booked(http, NOON) == ["R1"]
    waiting = http.get(f"/waitlist?departure={MORNING}").get_json()["waiting"]
    assert [entry["ref"] for entry in waiting] == ["W1"]


# cause: a refusal in the middle of other work, through each way the service does that
def test_cause_next_party_can_book_what_a_refused_upload_line_asked_for(http):
    depart(http, MORNING, 8, drybag=8, kayak=2)
    upload(http, booking("R1", 1), booking("R2", 7, drybag=7, kayak=3))
    assert left(http) == (7, {"drybag": 8, "kayak": 2})
    assert book(http, "R3", 7, drybag=8, kayak=2).status_code == 201


def test_cause_nobody_is_told_about_a_refused_upload_line(http, mail):
    depart(http, MORNING, 8, kayak=2)
    upload(http, booking("R1", 1), booking("R2", 7, kayak=3))
    messages = told(mail.take())
    assert (GUIDE, "departure_full") not in messages
    assert contact("R2") not in [to for to, _ in messages]


def test_cause_waiting_party_that_does_not_fit_takes_nothing(http):
    depart(http, MORNING, 8, kayak=4)
    book(http, "R1", 5, kayak=2)
    book(http, "R2", 3, kayak=2)
    wait(http, "W1", 5, kayak=3)
    assert http.post("/bookings/R1/cancel").status_code == 200
    assert left(http) == (5, {"kayak": 2})
    assert book(http, "R3", 5, kayak=2).status_code == 201


def test_cause_nobody_is_told_about_a_waiting_party_that_does_not_fit(http, mail):
    depart(http, MORNING, 8, kayak=4)
    book(http, "R1", 5, kayak=2)
    book(http, "R2", 3, kayak=2)
    wait(http, "W1", 5, kayak=3)
    mail.take()
    http.post("/bookings/R1/cancel")
    messages = told(mail.take())
    assert (GUIDE, "departure_full") not in messages
    assert contact("W1") not in [to for to, _ in messages]


def test_cause_booking_that_stays_keeps_its_seats_and_gear(http):
    depart(http, MORNING, 12, kayak=4)
    depart(http, NOON, 12, kayak=2)
    book(http, "R1", 8, kayak=4)
    stayed = [{"ref": "R1", "reason": "no_gear"}]
    assert move(http, MORNING, NOON) == {"moved": [], "stayed": stayed}
    assert left(http) == (4, {"kayak": 0})
    assert left(http, NOON) == (12, {"kayak": 2})
    assert book(http, "R2", 5).get_json()["error"] == "sold_out"


def test_cause_nobody_is_told_about_a_booking_that_stays(http, mail):
    depart(http, MORNING, 8, kayak=4)
    depart(http, NOON, 8, kayak=2)
    book(http, "R1", 8, kayak=4)
    mail.take()
    move(http, MORNING, NOON)
    assert mail.take() == []


# risk: what a careless undo loses, or sends too early
def test_risk_messages_of_the_other_upload_lines_are_sent_once(http, mail):
    depart(http, MORNING, 8, kayak=2)
    depart(http, NOON, 2)
    upload(http, booking("R1", 2, NOON), booking("R2", 7, kayak=3), booking("R3", 3))
    messages = told(mail.take())
    assert messages[:2] == [(GUIDE, "departure_full"), (contact("R1"), "booking_confirmed")]
    assert messages.count((contact("R3"), "booking_confirmed")) == 1
    assert upload(http, booking("R4", 1), upload_id="UP-2").get_json()["booked"] == ["R4"]
    assert told(mail.take()) == [(contact("R4"), "booking_confirmed")]


def test_risk_cancellation_is_told_when_a_waiting_party_does_not_fit(http, mail):
    depart(http, MORNING, 8)
    book(http, "R1", 3)
    book(http, "R2", 5)
    wait(http, "W1", 4)
    mail.take()
    http.post("/bookings/R1/cancel")
    assert (contact("R1"), "booking_cancelled") in told(mail.take())


def test_risk_nobody_is_told_about_a_rejected_upload(http, mail):
    depart(http, MORNING, 8, kayak=2)
    lines = booking("R1", 2), booking("R2", 6, kayak=3), booking("R3", 6), {"ref": "R4"}
    assert upload(http, *lines).status_code == 400
    assert mail.take() == []
    book(http, "R5", 1)
    assert told(mail.take()) == [(contact("R5"), "booking_confirmed")]


def test_risk_messages_go_out_once_their_work_is_stored():
    folder = tempfile.mkdtemp()
    database = os.path.join(folder, "tours.sqlite3")
    stored = {}

    class Reading:
        """Looks into the database, as another process does, when it is given a message."""

        def send(self, message):
            with closing(sqlite3.connect(database)) as other:
                rows = other.execute("SELECT ref FROM bookings ORDER BY ref").fetchall()
            stored[message.to] = [ref for (ref,) in rows]

    try:
        app = create_app({"TESTING": True, "DATABASE": database}, transport=Reading())
        http = app.test_client()
        depart(http, MORNING, 8, kayak=2)
        upload(http, booking("R1", 2), booking("R2", 5, kayak=3), booking("R3", 3))
        assert "R1" in stored[contact("R1")] and "R3" in stored[contact("R3")]
    finally:
        shutil.rmtree(folder, ignore_errors=True)
