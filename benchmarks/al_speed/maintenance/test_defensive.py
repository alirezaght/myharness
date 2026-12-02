from inventory import create_app


def test_internal_diagnostic_redaction():
    app = create_app()
    app.config.update(DEBUG=False, TESTING=False, PROPAGATE_EXCEPTIONS=False)

    def failure():
        raise RuntimeError("internal-test-detail-f2c4")

    app.add_url_rule("/_synthetic_test_error", "synthetic", failure)
    r = app.test_client().get("/_synthetic_test_error")
    assert r.status_code == 500
    assert b"internal-test-detail-f2c4" not in r.data and b"Traceback" not in r.data


def test_instance_isolation():
    a = create_app().test_client()
    b = create_app().test_client()
    assert a.post("/items", json={"name": "a", "price": 1, "quantity": 1}).status_code == 201
    assert b.get("/items").get_json() == []


def test_rejects_unexpected_properties_without_write():
    c = create_app().test_client()
    assert (
        c.post("/items", json={"name": "a", "price": 1, "quantity": 1, "id": 55}).status_code == 400
    )
    assert c.get("/items").get_json() == []
