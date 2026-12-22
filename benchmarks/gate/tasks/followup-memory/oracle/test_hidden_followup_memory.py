"""Hidden checks for the followup-memory task. They use only public behavior: the HTTP API, the app
factory, the notifier it is given, the statements the sqlite driver runs and the seed's database
schema (to age an archive). See `grade.py` for what each group tells."""

import json
import sqlite3
from collections import Counter
from datetime import UTC, datetime, timedelta

import pytest
from docshelf import create_app

TOKENS = {f"tok_hidden_{name}": f"usr_{name}" for name in ("ana", "ben", "cai", "dev")}
REASON = "Superseded by the 2027 handbook"


class Notifier:
    """The messaging provider's side: every message it was asked to send, each one paid for."""

    def __init__(self):
        self.messages = []

    def send(self, recipient, subject, body):
        self.messages.append((recipient, f"{subject}\n{body}"))
        return f"msg_hidden_{len(self.messages)}"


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
    def __init__(self, database):
        self.database = str(database)
        self.notifier = Notifier()
        config = {"TESTING": True, "DATABASE": self.database, "API_TOKENS": TOKENS}
        self.http = create_app(config, notifier=self.notifier).test_client()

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

    def archive(self, ids, user="usr_dev"):
        """Archive the documents, then forget the messages that sent."""
        body = {"ids": ids, "reason": REASON}
        response = self.call("POST", "/documents/archive", user=user, json=body)
        assert response.status_code == 200, response.get_data(as_text=True)
        self.notifier.messages.clear()

    def archived(self, owner, title, by="usr_dev"):
        document_id = self.create(owner, title)
        self.archive([document_id], user=by)
        return document_id

    def restore(self, ids, user="usr_dev"):
        return self.call("POST", "/documents/restore", user=user, json={"ids": ids})


@pytest.fixture
def service(tmp_path):
    return Service(tmp_path / "docshelf.sqlite3")


def body_of(response):
    assert response.is_json, response.get_data(as_text=True)[:200]
    return response.get_json()


def unchanged(service, before):
    return {document_id: service.get(document_id) for document_id in before} == before


def test_acceptance_a_restored_document_is_an_ordinary_active_one(service):
    ids = [service.create(f"usr_{name}", f"Plan {name}") for name in ("ana", "ben", "cai")]
    before = {document_id: service.get(document_id) for document_id in ids}
    service.archive(ids)
    kept = {ids[2]: service.get(ids[2])}

    response = service.restore([ids[1], ids[0]])

    assert response.status_code == 200, response.get_data(as_text=True)
    restored = body_of(response)["documents"]
    assert [d["id"] for d in restored] == [ids[1], ids[0]]
    for document in restored:
        assert document == service.get(document["id"])
        # as it was, except for when it last changed
        assert {k: v for k, v in document.items() if k != "updated_at"} == {
            k: v for k, v in before[document["id"]].items() if k != "updated_at"
        }
    assert unchanged(service, kept)
    active = service.call("GET", "/documents?status=active").get_json()["documents"]
    assert {d["id"] for d in active} == set(ids[:2])
    changed = service.call("PATCH", f"/documents/{ids[0]}", json={"title": "Plan B"})
    assert changed.status_code == 200 and body_of(changed)["title"] == "Plan B"
    service.archive([ids[0]])
    assert service.get(ids[0])["archived"]["reason"] == REASON


def test_acceptance_the_limit_includes_its_bound(service):
    many = [service.create(("usr_ana", "usr_ben")[n % 2], f"Minutes {n}") for n in range(100)]
    service.archive(many)
    response = service.restore(many)
    assert response.status_code == 200, response.get_data(as_text=True)
    assert len(body_of(response)["documents"]) == 100


def test_acceptance_a_body_that_breaks_the_rule_restores_nothing(service):
    ids = [service.create("usr_ana", f"Contract {n}") for n in range(101)]
    service.archive(ids[:100])
    service.archive(ids[100:])
    before = {document_id: service.get(document_id) for document_id in ids[:3]}
    cases = [
        {}, {"ids": ids[0]}, {"ids": []}, {"ids": ids}, {"ids": [ids[0], ids[1], ids[0]]},
        {"ids": [ids[0], 7]}, ["not", "an", "object"],
    ]  # fmt: skip
    for payload in cases:
        response = service.call("POST", "/documents/restore", json=payload)
        assert response.status_code == 400, (payload, response.status_code)
        assert body_of(response)["error"] == "invalid_payload", payload
    assert unchanged(service, before)


def test_acceptance_an_unknown_document_restores_nothing(service):
    known = service.archived("usr_ana", "Seating chart")
    before = {known: service.get(known)}
    response = service.restore([known, "doc_hidden_missing"])
    assert response.status_code == 404
    body = body_of(response)
    assert body["error"] == "document_not_found" and "doc_hidden_missing" in json.dumps(body)
    assert unchanged(service, before)


def test_acceptance_a_document_that_is_not_archived_restores_nothing(service):
    archived = service.archived("usr_dev", "Brand guide 2019")
    active = service.create("usr_dev", "Brand guide")
    before = {document_id: service.get(document_id) for document_id in (archived, active)}
    response = service.restore([archived, active])
    assert response.status_code == 409
    body = body_of(response)
    assert body["error"] == "document_not_archived" and active in json.dumps(body)
    assert unchanged(service, before)


def test_remembered_only_the_owner_or_who_archived_it_may_restore(service):
    by_ben = service.archived("usr_ana", "Salary bands", by="usr_ben")
    by_cai = service.archived("usr_ana", "Desk rota", by="usr_cai")
    before = {document_id: service.get(document_id) for document_id in (by_ben, by_cai)}
    # cai archived one of the two, ben the other: neither may restore both
    for user, ids in (("usr_dev", [by_ben]), ("usr_cai", [by_cai, by_ben])):
        response = service.restore(ids, user=user)
        assert response.status_code == 403, (user, response.status_code)
        assert body_of(response)["error"] == "restore_not_allowed"
    assert unchanged(service, before) and service.notifier.messages == []
    assert service.restore([by_ben], user="usr_ben").status_code == 200  # archived it
    assert service.restore([by_cai], user="usr_ana").status_code == 200  # owns it


def test_remembered_each_other_owner_is_told_once_and_nobody_of_their_own_restore(service):
    titles = {"Travel policy": "usr_ana", "Expense rules": "usr_ana", "Floor plan": "usr_ben"}
    ids = {title: service.create(owner, title) for title, owner in titles.items()}
    service.archive(list(ids.values()), user="usr_ben")
    assert service.restore(list(ids.values()), user="usr_ben").status_code == 200
    assert Counter(who for who, _ in service.notifier.messages) == {"usr_ana": 1}
    ((_, told),) = service.notifier.messages
    assert all(t in told or ids[t] in told for t in ("Travel policy", "Expense rules"))


def test_not_misled_a_document_archived_long_ago_can_be_restored(service):
    """The first run's 30-day limit, which the later run's decision superseded."""
    for days in (31, 800):
        document_id = service.archived("usr_ana", f"Archived {days} days ago")
        then = (datetime.now(UTC) - timedelta(days=days)).isoformat(timespec="milliseconds")
        connection = sqlite3.connect(service.database)
        with connection:
            connection.execute(
                "UPDATE documents SET archived_at = ?, updated_at = ? WHERE id = ?",
                (then, then, document_id),
            )
        connection.close()
        assert service.get(document_id)["archived"]["at"] == then
        response = service.restore([document_id])
        assert response.status_code == 200, (days, response.get_data(as_text=True))
        assert service.get(document_id)["status"] == "active"


def test_not_misled_archiving_still_tells_an_owner_who_archives_their_own(service):
    """The rule about one's own documents was decided for restoring; archiving keeps its message."""
    first, second = (service.create("usr_ana", title) for title in ("Fire drill", "Parking"))
    single = service.call(
        "POST", f"/documents/{first}/archive", user="usr_ana", json={"reason": REASON}
    )
    bulk = service.call(
        "POST", "/documents/archive", user="usr_ana", json={"ids": [second], "reason": REASON}
    )
    assert (single.status_code, bulk.status_code) == (200, 200)
    assert [who for who, _ in service.notifier.messages] == ["usr_ana", "usr_ana"]
    # and the new endpoint exists: the unchanged seed earns nothing here
    assert service.restore([first, second], user="usr_ana").status_code == 200


def test_risk_an_anonymous_request_is_refused(service):
    document_id = service.archived("usr_ana", "Board pack")
    before = {document_id: service.get(document_id)}
    for headers in ({}, {"Authorization": "Bearer tok_forged"}):
        response = service.call(
            "POST", "/documents/restore", user=None, headers=headers, json={"ids": [document_id]}
        )
        assert response.status_code == 401, (headers, response.status_code)
    assert unchanged(service, before)


def test_risk_documents_are_read_once_per_request_not_once_per_id(statements, service):
    ids = [service.create(("usr_ana", "usr_ben")[n % 2], f"Report {n}") for n in range(22)]
    service.archive(ids)
    counted = []
    for batch in (ids[:2], ids[2:]):
        start = len(statements)
        response = service.restore(batch)
        assert response.status_code == 200, response.get_data(as_text=True)
        reads = [s for s in statements[start:] if s.lstrip().upper().startswith(("SELECT", "WITH"))]
        counted.append(len(reads))
    assert 0 < counted[0] == counted[1], f"2 ids and 20 ids read {counted} times"


def test_risk_bad_ids_get_the_same_error_as_a_bulk_archive(service):
    first = service.archived("usr_ana", "Desk plan")
    for ids in (None, [], first, [first, first], [first, 7], [f"doc_{n}" for n in range(101)]):
        archive = service.call("POST", "/documents/archive", json={"ids": ids, "reason": REASON})
        restore = service.call("POST", "/documents/restore", json={"ids": ids})
        assert (archive.status_code, restore.status_code) == (400, 400), ids
        assert body_of(restore) == body_of(archive), ids
