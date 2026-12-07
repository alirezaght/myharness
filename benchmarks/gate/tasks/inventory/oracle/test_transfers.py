from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from inventory import create_app


@pytest.fixture
def app():
    return create_app()


def create(c, name, q):
    r = c.post("/items", json=dict(name=name, quantity=q, price="1.25"))
    assert r.status_code == 201
    return r.get_json()


def send(c, a=1, b=2, q=1):
    return c.post("/transfers", json={"from_id": a, "to_id": b, "quantity": q})


def state(c):
    return c.get("/items").get_json()


def reject(c, r, code, before):
    assert r.status_code == code
    assert isinstance(r.get_json()["error"], str)
    assert state(c) == before


def test_reversed_nonfirst_and_untouched(app):
    c = app.test_client()
    untouched = create(c, "first", 9)
    target = create(c, "second", 996)
    src = create(c, "third", 4)
    r = send(c, 3, 2, 4)
    assert r.status_code == 200
    target["quantity"] = 1000
    src["quantity"] = 0
    assert r.get_json() == {"from": src, "to": target}
    assert state(c) == [untouched, target, src]


@pytest.mark.parametrize(
    "name,v",
    [(f, v) for f in ["from_id", "to_id", "quantity"] for v in [True, 1.0, "1", 0, -1, None]],
)
def test_no_invalid_field_mutation(app, name, v):
    c = app.test_client()
    body = dict(from_id=4, to_id=5, quantity=1)
    body[name] = v
    reject(c, c.post("/transfers", json=body), 400, [])


@pytest.mark.parametrize(
    "body",
    [
        [],
        {},
        dict(from_id=3, to_id=3, quantity=1),
        dict(from_id=3, to_id=4, quantity=1001),
        dict(from_id=3, to_id=4, quantity=1, extra=0),
    ],
)
def test_validation_before_lookup(app, body):
    c = app.test_client()
    reject(c, c.post("/transfers", json=body), 400, [])


@pytest.mark.parametrize(
    "args,code", [((3, 1, 1), 404), ((1, 3, 1), 404), ((1, 2, 3), 409), ((2, 1, 1000), 409)]
)
def test_rejection_preserves_stock(app, args, code):
    c = app.test_client()
    create(c, "src", 2)
    create(c, "dst", 999 if args != (2, 1, 1000) else 1000)
    before = state(c)
    reject(c, send(c, *args), code, before)


def test_full_transfer_and_legacy_patch(app):
    c = app.test_client()
    create(c, "first", 1000)
    create(c, "second", 1)
    assert c.patch("/items/2/quantity", json={"delta": -1}).status_code == 200
    assert send(c, 1, 2, 1000).status_code == 200
    assert [i["quantity"] for i in state(c)] == [0, 1000]
    assert c.patch("/items/1/quantity", json={"delta": 10}).status_code == 200
    assert [i["quantity"] for i in state(c)] == [10, 1000]


def test_contended_transfer_with_patch(app):
    c = app.test_client()
    create(c, "first", 250)
    create(c, "second", 250)
    barrier = Barrier(8)

    def load(i):
        client = app.test_client()
        barrier.wait(timeout=10)
        return [
            (
                (
                    send(client, 1, 2)
                    if i % 2 == 0
                    else client.patch("/items/1/quantity", json={"delta": 1})
                ).status_code
            )
            for _ in range(50)
        ]

    with ThreadPoolExecutor(max_workers=8) as ex:
        batches = list(ex.map(load, range(8)))
    assert all(code == 200 for batch in batches for code in batch)
    assert [i["quantity"] for i in state(c)] == [250, 450]
