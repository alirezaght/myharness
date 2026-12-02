import sys

from inventory import create_app

c = create_app().test_client()
for n in ["first", "second"]:
    assert c.post("/items", json=dict(name=n, quantity=2, price=1)).status_code == 201
mode, control = sys.argv[1:]
mutated = control == "mutated"
assert control in ("healthy", "mutated")


def stock():
    return [c.get("/items/" + str(i)).get_json()["quantity"] for i in (1, 2)]


if mode == "reverse-list":
    assert [x["id"] for x in c.get("/items").get_json()] == ([2, 1] if mutated else [1, 2])
elif mode in ("lose-update", "wrong-item"):
    target = 1 if mode == "lose-update" else 2
    r = c.patch(f"/items/{target}/quantity", json={"delta": 1})
    assert r.status_code == 200 and r.get_json()["quantity"] == 3
    expected = {"lose-update": ([3, 2], [2, 2]), "wrong-item": ([2, 3], [3, 2])}
    assert stock() == expected[mode][int(mutated)]
elif mode == "corrupt-reject":
    assert c.patch("/items/1/quantity", json={"delta": -3}).status_code == 409
    assert (stock() != [2, 2]) == mutated
elif mode in ("lose-credit", "swap-response", "corrupt-transfer-reject"):
    r = c.post(
        "/transfers",
        json=dict(from_id=1, to_id=2, quantity=3 if mode == "corrupt-transfer-reject" else 1),
    )
    if mode == "corrupt-transfer-reject":
        assert r.status_code == 409 and (stock() != [2, 2]) == mutated
    else:
        assert r.status_code == 200
        assert r.get_json()["from"]["id"] == (2 if mode == "swap-response" and mutated else 1)
        assert stock() == ([1, 2] if mode == "lose-credit" and mutated else [1, 3])
else:
    raise ValueError("unrecognized witness")
