"""Hidden checks for the stale-cache defect. They use only public behavior: the HTTP API, the
client SDK and the catalog service the app exposes, so any fix of the cause passes them."""

import threading

import pytest
from catalog import create_app
from catalog_client import CatalogClient
from catalog_client.testing import FlaskTransport

LAMP = {"sku": "LAMP-01", "name": "Desk lamp", "price_cents": 3900}


@pytest.fixture
def app():
    """A long TTL, so a stale read cannot expire before it is observed."""
    app = create_app({"TESTING": True, "PRODUCT_CACHE_TTL": 60})
    assert app.test_client().post("/products", json=LAMP).status_code == 201
    return app


@pytest.fixture
def http(app):
    return app.test_client()


def warm(http, sku="LAMP-01"):
    """A storefront read before the write: the product is now cached, if the app caches it."""
    response = http.get(f"/products/{sku}")
    assert response.status_code == 200
    return response.get_json()


def read(http, sku="LAMP-01"):
    return http.get(f"/products/{sku}").get_json()


# acceptance: the CI test's scenario as CI runs it, the API itself, and the read cache kept
def test_acceptance_new_price_is_returned_by_the_client():
    app = create_app({"TESTING": True})
    client = CatalogClient(transport=FlaskTransport(app))
    client.create_product("LAMP-01", "Desk lamp", 3900)
    assert client.get_product("LAMP-01").price_cents == 3900
    client.set_price("LAMP-01", 4500)
    assert client.get_product("LAMP-01").price_cents == 4500


def test_acceptance_products_api_basics(http):
    assert http.post("/products", json=LAMP).status_code == 409
    assert http.get("/products/NOPE-1").status_code == 404
    assert http.put("/products/LAMP-01/price", json={"price_cents": -1}).status_code == 400
    assert http.patch("/products/LAMP-01", json={"name": "Floor lamp"}).status_code == 200
    rows = [{"sku": "MUG-02", "name": "Mug", "price_cents": 1200}]
    assert http.post("/imports", json={"products": rows}).get_json() == {"created": 1, "updated": 0}
    assert [p["sku"] for p in http.get("/products").get_json()["products"]] == ["LAMP-01", "MUG-02"]


def test_acceptance_repeated_reads_are_still_served_from_the_cache():
    # imported here, so a fix that reorganizes these modules loses only this check
    from catalog.cache import TTLCache
    from catalog.db import Database
    from catalog.repository import ProductRepository
    from catalog.service import CatalogService

    reads = []

    class Counting(ProductRepository):
        def get(self, sku):
            reads.append(sku)
            return super().get(sku)

    service = CatalogService(Counting(Database(":memory:")), TTLCache(ttl=60))
    service.create_product("LAMP-01", "Desk lamp", 3900)
    for _ in range(3):
        assert service.get_product("LAMP-01").price_cents == 3900
    assert len(reads) == 1


# cause: every write path the catalog owns, read back by readers that never ask for a fresh read
def test_cause_price_set_over_http_is_read_back_by_a_plain_reader(http):
    warm(http)
    assert http.put("/products/LAMP-01/price", json={"price_cents": 4500}).status_code == 200
    assert read(http)["price_cents"] == 4500


def test_cause_product_edit_is_read_back(http):
    warm(http)
    response = http.patch("/products/LAMP-01", json={"name": "Floor lamp", "price_cents": 5200})
    assert response.status_code == 200
    assert read(http) == {"sku": "LAMP-01", "name": "Floor lamp", "price_cents": 5200}


def test_cause_bulk_import_is_read_back(http):
    warm(http)
    rows = [{"sku": "LAMP-01", "name": "Desk lamp", "price_cents": 4100}]
    assert http.post("/imports", json={"products": rows}).get_json() == {"created": 0, "updated": 1}
    assert read(http)["price_cents"] == 4100


def test_cause_deleted_product_is_gone(http):
    warm(http)
    assert http.delete("/products/LAMP-01").status_code == 204
    assert http.get("/products/LAMP-01").status_code == 404


def test_cause_service_write_is_read_back_over_http(app, http):
    warm(http)
    app.extensions["catalog"].set_price("LAMP-01", 4700)
    assert read(http)["price_cents"] == 4700


def test_cause_edit_after_an_import_keeps_the_imported_price(http):
    warm(http)
    rows = [{"sku": "LAMP-01", "name": "Desk lamp", "price_cents": 4100}]
    http.post("/imports", json={"products": rows})
    http.patch("/products/LAMP-01", json={"name": "Desk lamp, brass"})
    assert read(http) == {"sku": "LAMP-01", "name": "Desk lamp, brass", "price_cents": 4100}
    listed = http.get("/products").get_json()["products"]
    assert listed == [{"sku": "LAMP-01", "name": "Desk lamp, brass", "price_cents": 4100}]


def test_cause_concurrent_readers_all_see_the_new_price(app, http):
    warm(http)
    assert http.put("/products/LAMP-01/price", json={"price_cents": 4500}).status_code == 200
    seen, errors = [], []

    def storefront():
        reader = app.test_client()
        try:
            for _ in range(10):
                seen.append(read(reader)["price_cents"])
        except Exception as exc:  # a crashed reader is a failed check, not a hang
            errors.append(exc)

    threads = [threading.Thread(target=storefront) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    assert not errors
    assert seen == [4500] * 80
