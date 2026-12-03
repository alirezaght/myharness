import pytest

from inventory import create_app


@pytest.fixture
def client():
    return create_app().test_client()


def test_create_list_and_read(client):
    created = client.post("/items", json={"name": " Bolt ", "quantity": 3, "price": "1.5"})
    assert created.status_code == 201
    assert created.get_json() == {"id": 1, "name": "Bolt", "quantity": 3, "price": "1.50"}
    assert client.get("/items").get_json() == [created.get_json()]
    assert client.get("/items/1").get_json() == created.get_json()
    assert client.get("/items/2").status_code == 404


@pytest.mark.parametrize("body", [{"name": "Bolt", "quantity": True, "price": 1},
                                  {"name": "Bolt", "quantity": 0, "price": 1},
                                  {"name": "Bolt", "quantity": 1, "price": "1.234"},
                                  {"name": "", "quantity": 1, "price": 1},
                                  [1]])
def test_invalid_create_is_400(client, body):
    response = client.post("/items", json=body)
    assert response.status_code == 400
    assert "error" in response.get_json()
