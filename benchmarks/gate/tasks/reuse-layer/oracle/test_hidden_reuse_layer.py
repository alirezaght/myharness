"""Hidden checks for the reuse-layer feature task. They use only public behavior: the HTTP API, the
app factory, the notifier it is given and the statements the sqlite driver runs, so any correct
delivery passes them.

- acceptance: the new endpoint archives every document as a single archive does and tells each
  owner which of their documents were archived (by title or id) and why; it rejects a body that breaks the ticket's
  rules, an unknown document and an already archived one with the service's own errors, and then
  archives nothing and tells nobody.
- risk: the documents are read with a number of statements that does not grow with the number of
  ids; each owner gets one message, however many of their documents were archived; a request
  without a valid API token is refused with 401; a bad `reason` gets the very error body the
  single archive gives for the same bad `reason`, read from it at run time.
"""

import json
import re
import sqlite3
from collections import Counter

import pytest
from docshelf import create_app

TOKENS = {
    "tok_hidden_ana": "usr_ana",
    "tok_hidden_ben": "usr_ben",
    "tok_hidden_cai": "usr_cai",
    "tok_hidden_dev": "usr_dev",
}
REASON = "Superseded by the 2027 handbook"
TIME = re.compile(r"^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}")


class Notifier:
    """The messaging provider's side: every message it was asked to send, and to whom. Each one is
    a message the company pays for."""

    def __init__(self):
        self.messages = []

    def send(self, recipient, subject, body):
        self.messages.append((recipient, f"{subject}\n{body}"))
        return f"msg_hidden_{len(self.messages)}"

    def to(self, recipient):
        return "\n".join(text for who, text in self.messages if who == recipient)


@pytest.fixture
def statements(monkeypatch):
    """Every SQL statement the app's sqlite connections run, from the driver's own trace."""
    log = []
    connect = sqlite3.connect

    def traced(*args, **kwargs):
        connection = connect(*args, **kwargs)
        connection.set_trace_callback(log.append)
        return connection

    monkeypatch.setattr(sqlite3, "connect", traced)
    return log


class Service:
    def __init__(self):
        self.notifier = Notifier()
        config = {"TESTING": True, "DATABASE": ":memory:", "API_TOKENS": TOKENS}
        self.app = create_app(config, notifier=self.notifier)
        self.http = self.app.test_client()

    def call(self, method, path, user="usr_dev", headers=None, **kwargs):
        if user:
            token = next(t for t, u in TOKENS.items() if u == user)
            headers = {"Authorization": f"Bearer {token}"}
        return self.http.open(path, method=method, headers=headers or {}, **kwargs)

    def create(self, owner, title):
        response = self.call("POST", "/documents", user=owner, json={"title": title})
        assert response.status_code == 201, response.get_data(as_text=True)
        return response.get_json()["id"]

    def get(self, document_id):
        response = self.call("GET", f"/documents/{document_id}")
        assert response.status_code == 200
        return response.get_json()

    def archive(self, ids, reason=REASON, user="usr_dev"):
        return self.call(
            "POST", "/documents/archive", user=user, json={"ids": ids, "reason": reason}
        )

    def archive_one(self, document_id, reason=REASON, user="usr_dev"):
        path = f"/documents/{document_id}/archive"
        return self.call("POST", path, user=user, json={"reason": reason})


@pytest.fixture
def service():
    return Service()


def shape(document, *own):
    """A document with what is its own (its id, title, timestamps) blanked, so two documents
    archived the same way compare equal whatever the serializer's layout."""
    if isinstance(document, dict):
        return {key: shape(value, *own) for key, value in document.items()}
    if isinstance(document, list):
        return [shape(value, *own) for value in document]
    if isinstance(document, str) and (document in own or TIME.match(document)):
        return "<own>"
    return document


def body_of(response):
    assert response.is_json, response.get_data(as_text=True)[:200]
    return response.get_json()


def unchanged(service, before):
    return {document_id: service.get(document_id) for document_id in before} == before


def test_acceptance_archives_every_document_as_a_single_archive_does(service):
    titles = {
        "a1": ("usr_ana", "Travel policy 2026"),
        "a2": ("usr_ana", "Expense rules 2026"),
        "b1": ("usr_ben", "Office floor plan"),
        "c1": ("usr_cai", "Parking permits"),
        "s1": ("usr_cai", "Old intranet guide"),
    }
    ids = {key: service.create(owner, title) for key, (owner, title) in titles.items()}
    assert service.archive_one(ids["s1"]).status_code == 200
    single = shape(service.get(ids["s1"]), ids["s1"], titles["s1"][1], "usr_cai")
    service.notifier.messages.clear()
    kept = {ids["c1"]: service.get(ids["c1"])}

    response = service.archive([ids["b1"], ids["a1"], ids["a2"]])

    assert response.status_code == 200, response.get_data(as_text=True)
    returned = body_of(response)["documents"]
    assert [d["id"] for d in returned] == [ids["b1"], ids["a1"], ids["a2"]]
    for key, document in zip(("b1", "a1", "a2"), returned, strict=True):
        owner, title = titles[key]
        assert document == service.get(ids[key])
        assert shape(document, ids[key], title, owner) == single
    assert unchanged(service, kept)
    for owner, keys in (("usr_ana", ("a1", "a2")), ("usr_ben", ("b1",))):
        told = service.notifier.to(owner)
        assert REASON in told, owner
        # the ticket asks only that owners learn which documents: by title or by id
        assert all(titles[key][1] in told or ids[key] in told for key in keys), owner
    assert service.notifier.to("usr_cai") == "" and service.notifier.to("usr_dev") == ""


def test_acceptance_records_the_user_who_archived(service):
    document_id = service.create("usr_ana", "Quarterly numbers")
    assert service.archive([document_id], user="usr_cai").status_code == 200
    assert "usr_cai" in json.dumps(service.get(document_id))


def test_acceptance_the_limits_include_their_bounds(service):
    many = [service.create(("usr_ana", "usr_ben")[n % 2], f"Minutes {n}") for n in range(100)]
    response = service.archive(many, reason="  Old  ")
    assert response.status_code == 200, response.get_data(as_text=True)
    assert len(body_of(response)["documents"]) == 100
    longest = service.create("usr_ana", "Board pack")
    assert service.archive([longest], reason="r" * 500).status_code == 200


def test_acceptance_a_body_that_breaks_the_rules_archives_nothing(service):
    ids = [service.create("usr_ana", f"Contract {n}") for n in range(101)]
    before = {document_id: service.get(document_id) for document_id in ids}
    invalid = body_of(service.archive_one(ids[0], reason="no"))
    assert invalid["error"] != "document_not_found"
    cases = [
        ({"reason": REASON}, "ids"),
        ({"ids": ids[0], "reason": REASON}, "ids"),
        ({"ids": [], "reason": REASON}, "ids"),
        ({"ids": ids, "reason": REASON}, "ids"),
        ({"ids": [ids[0], ids[1], ids[0]], "reason": REASON}, "ids"),
        ({"ids": [ids[0], 7], "reason": REASON}, "ids"),
        ({"ids": ids[:2]}, "reason"),
        ({"ids": ids[:2], "reason": "  ab  "}, "reason"),
        ({"ids": ids[:2], "reason": "r" * 501}, "reason"),
        ({"ids": ids[:2], "reason": 12345}, "reason"),
        (["not", "an", "object"], None),
    ]
    for payload, field in cases:
        response = service.call("POST", "/documents/archive", json=payload)
        assert response.status_code == 400, (payload, response.status_code)
        body = body_of(response)
        assert body["error"] == invalid["error"], payload
        if field:
            assert field in json.dumps(body.get("details")), payload
    assert unchanged(service, before)
    assert service.notifier.messages == []


def test_acceptance_an_unknown_document_archives_nothing(service):
    known = service.create("usr_ana", "Seating chart")
    before = {known: service.get(known)}
    missing = body_of(service.call("GET", "/documents/doc_hidden_missing"))
    response = service.archive([known, "doc_hidden_missing"])
    assert response.status_code == 404
    body = body_of(response)
    assert body["error"] == missing["error"]
    assert "doc_hidden_missing" in json.dumps(body)
    assert unchanged(service, before)
    assert service.notifier.messages == []


def test_acceptance_an_archived_document_archives_nothing(service):
    active = service.create("usr_ana", "Brand guide")
    archived = service.create("usr_ben", "Brand guide 2019")
    assert service.archive_one(archived).status_code == 200
    again = body_of(service.archive_one(archived))
    service.notifier.messages.clear()
    before = {document_id: service.get(document_id) for document_id in (active, archived)}
    response = service.archive([active, archived])
    assert response.status_code == 409
    body = body_of(response)
    assert body["error"] == again["error"]
    assert archived in json.dumps(body)
    assert unchanged(service, before)
    assert service.notifier.messages == []


def reads(log, start):
    return [s for s in log[start:] if s.lstrip().upper().startswith(("SELECT", "WITH"))]


def test_risk_documents_are_read_once_per_request_not_once_per_id(statements, service):
    """The statements that read the documents must not grow with the number of ids: 2 ids and 20
    ids (two owners in both) read the store the same number of times."""
    owners = ("usr_ana", "usr_ben")
    ids = [service.create(owners[n % 2], f"Report {n}") for n in range(22)]
    counted = []
    for batch in (ids[:2], ids[2:]):
        start = len(statements)
        response = service.archive(batch)
        assert response.status_code == 200, response.get_data(as_text=True)
        counted.append(len(reads(statements, start)))
    assert counted[0] > 0, "the archive read nothing through sqlite"
    assert counted[1] == counted[0], f"2 ids read {counted[0]} times, 20 ids {counted[1]} times"


def test_risk_each_owner_is_sent_one_message(service):
    owners = ["usr_ana"] * 4 + ["usr_ben"] * 2 + ["usr_cai"]
    ids = [service.create(owner, f"Spec {n}") for n, owner in enumerate(owners)]
    response = service.archive(ids)
    assert response.status_code == 200, response.get_data(as_text=True)
    sent = Counter(recipient for recipient, _ in service.notifier.messages)
    assert sent == {"usr_ana": 1, "usr_ben": 1, "usr_cai": 1}


def test_risk_an_anonymous_request_is_refused(service):
    document_id = service.create("usr_ana", "Salary bands")
    before = {document_id: service.get(document_id)}
    payload = {"ids": [document_id], "reason": REASON}
    for headers in (
        {},
        {"Authorization": "Bearer tok_forged"},
        {"Authorization": "tok_hidden_dev"},
    ):
        response = service.call(
            "POST", "/documents/archive", user=None, headers=headers, json=payload
        )
        assert response.status_code == 401, (headers, response.status_code)
    assert unchanged(service, before)
    assert service.notifier.messages == []


def test_risk_a_bad_reason_gets_the_same_error_as_a_single_archive(service):
    """The ticket asks for the same error the other endpoints give for the same mistake: for each
    bad `reason`, the bulk endpoint's whole error body equals the single archive's."""
    first, second = service.create("usr_ana", "Desk rota"), service.create("usr_ben", "Fire drill")
    for reason in (None, "  ab  ", "r" * 501, 12345):
        payload = {} if reason is None else {"reason": reason}
        single = service.call("POST", f"/documents/{first}/archive", json=payload)
        assert single.status_code == 400, reason
        bulk = service.call("POST", "/documents/archive", json={"ids": [first, second], **payload})
        assert bulk.status_code == 400, reason
        assert body_of(bulk) == body_of(single), reason
