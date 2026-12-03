import pytest

from inventory import create_app


@pytest.fixture
def client():
    app = create_app().test_client()
    app.post("/items", json={"name": "Bolt", "quantity": 5, "price": 1})
    return app


def test_adjust_up_and_down(client):
    assert client.patch("/items/1/quantity", json={"delta": 3}).get_json()["quantity"] == 8
    assert client.patch("/items/1/quantity", json={"delta": -8}).get_json()["quantity"] == 0


def test_adjust_unknown_item_is_404(client):
    assert client.patch("/items/9/quantity", json={"delta": 1}).status_code == 404


@pytest.mark.parametrize("delta", [1.5, "2", 1001, -1001])
def test_invalid_delta_is_400(client, delta):
    assert client.patch("/items/1/quantity", json={"delta": delta}).status_code == 400


def test_result_out_of_range_is_409(client):
    assert client.patch("/items/1/quantity", json={"delta": -6}).status_code == 409
    assert client.get("/items/1").get_json()["quantity"] == 5
