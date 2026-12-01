"""Hidden acceptance tests for the benchmark task. The agents never see this file.

Run against the delivered repository with that repository first on sys.path (the benchmark runner
does this); each test states one rule of task/spec.md.
"""
import pytest

from inventory import create_app


@pytest.fixture
def client():
    return create_app().test_client()


def create(client, **overrides):
    body = {"name": "Widget", "quantity": 5, "price": "12.5"}
    body.update(overrides)
    return client.post("/items", json=body)


def test_create_and_read_back(client):
    created = create(client, name="  Widget  ")
    assert created.status_code == 201
    item = created.get_json()
    assert item == {"id": 1, "name": "Widget", "quantity": 5, "price": "12.50"}
    assert client.get("/items/1").get_json() == item
    assert client.get("/items").get_json() == [item]
    assert create(client).get_json()["id"] == 2


def test_store_is_fresh_per_app():
    first = create_app().test_client()
    create(first)
    assert create_app().test_client().get("/items").get_json() == []


@pytest.mark.parametrize("quantity", [True, False, 2.0, "3", 0, 1001, -1, 10**30, None])
def test_invalid_quantity_is_400(client, quantity):
    response = create(client, quantity=quantity)
    assert response.status_code == 400
    assert "error" in response.get_json()


@pytest.mark.parametrize("price", [True, "abc", "NaN", "Infinity", "1e400", 0, "0.001", 100000.01,
                                   "12.345", 10**400, None])
def test_invalid_price_is_400(client, price):
    response = create(client, price=price)
    assert response.status_code == 400
    assert "error" in response.get_json()


@pytest.mark.parametrize("price,shown", [(0.01, "0.01"), ("100000", "100000.00"), (7, "7.00")])
def test_valid_prices(client, price, shown):
    response = create(client, price=price)
    assert response.status_code == 201
    assert response.get_json()["price"] == shown


@pytest.mark.parametrize("name", ["", "   ", "x" * 101, 5, None])
def test_invalid_name_is_400(client, name):
    assert create(client, name=name).status_code == 400


def test_body_must_be_a_json_object_with_exact_fields(client):
    for response in (client.post("/items", data="not json", content_type="application/json"),
                     client.post("/items", data="name=a", content_type="application/x-www-form-urlencoded"),
                     client.post("/items", json=[1, 2]),
                     client.post("/items", json={"name": "a", "quantity": 1}),
                     create(client, extra=1)):
        assert response.status_code == 400
        assert "error" in (response.get_json(silent=True) or {})


def test_deeply_nested_body_is_400_not_500(client):
    create(client)
    nested = "[" * 100000 + "]" * 100000
    for response in (client.post("/items", data=nested, content_type="application/json"),
                     client.patch("/items/1/quantity", data=nested, content_type="application/json")):
        assert response.status_code == 400
        assert "error" in (response.get_json(silent=True) or {})


def test_unknown_item_is_404(client):
    assert client.get("/items/99").status_code == 404
    assert client.patch("/items/99/quantity", json={"delta": 1}).status_code == 404


def test_quantity_update_isolated_by_id(client):
    first = create(client, name="Widget", quantity=5).get_json()
    second = create(client, name="Widget", quantity=7).get_json()
    assert first["id"] != second["id"]
    expected = {**second, "quantity": 9}
    reply = client.patch(f"/items/{second['id']}/quantity", json={"delta": 2})
    assert reply.status_code == 200 and reply.get_json() == expected
    for item in (first, expected):
        saved = client.get(f"/items/{item['id']}")
        assert saved.status_code == 200 and saved.get_json() == item


def test_quantity_adjustment(client):
    create(client)
    response = client.patch("/items/1/quantity", json={"delta": -5})
    assert response.status_code == 200 and response.get_json()["quantity"] == 0
    assert client.patch("/items/1/quantity", json={"delta": 1000}).get_json()["quantity"] == 1000


@pytest.mark.parametrize("delta", [True, False, 1.0, "1", 1001, -1001, 10**30, None])
def test_invalid_delta_is_400_and_leaves_item(client, delta):
    create(client)
    response = client.patch("/items/1/quantity", json={"delta": delta})
    assert response.status_code == 400
    assert client.get("/items/1").get_json()["quantity"] == 5


@pytest.mark.parametrize("delta", [-6, 996])
def test_out_of_range_result_is_409_and_leaves_item(client, delta):
    create(client)
    response = client.patch("/items/1/quantity", json={"delta": delta})
    assert response.status_code == 409
    assert "error" in response.get_json()
    assert client.get("/items/1").get_json()["quantity"] == 5
