"""Hidden checks for the double-process defect. They use only public behavior: the HTTP API, the
`flask jobs` commands, the app factory and what the payment gateway was asked to charge, so any fix
of the cause passes them."""

import hashlib
import hmac
import json
import os
import shutil
import tempfile
import threading
import time

import pytest
from billing import create_app
from billing.payments import GatewayUnavailable, PaymentDeclined
from flask.cli import ScriptInfo

SECRET = "whsec_hidden"
ORDER = {"id": "ord_7001", "customer_id": "cus_7", "total_cents": 4900}
TIMEOUT = 30


class Gateway:
    """The payment provider's side: every charge it was asked to make. With `hold_first`, the first
    charge stays open until the test releases it, so another worker runs while it is in flight."""

    def __init__(self, hold_first=False):
        self.charges = []
        self.declined = set()
        self.available = True
        self.hold_first = hold_first
        self.in_flight = threading.Event()
        self.release = threading.Event()
        self._lock = threading.Lock()

    def charge(self, **request):
        if not self.available:
            raise GatewayUnavailable("the gateway is down")
        if request.get("customer") in self.declined:
            raise PaymentDeclined("card_declined")
        with self._lock:
            self.charges.append(request)
            number = len(self.charges)
        if self.hold_first and number == 1:
            self.in_flight.set()
            self.release.wait(TIMEOUT)
        return f"ch_hidden_{number}"

    def refund(self, charge_id, *args, **kwargs):
        return f"re_{charge_id}"


@pytest.fixture
def database():
    """A database file the app processes share, as web workers and the job worker do."""
    folder = tempfile.mkdtemp()
    yield os.path.join(folder, "billing.sqlite3")
    shutil.rmtree(folder, ignore_errors=True)


def process(gateway, database=":memory:"):
    """One app process on the shared database: a web worker, or the job worker."""
    config = {"TESTING": True, "WEBHOOK_SECRET": SECRET, "DATABASE": database}
    return create_app(config, gateway=gateway)


def event(event_id="evt_7001", order_id=ORDER["id"], event_type="checkout.completed"):
    return {"id": event_id, "type": event_type, "data": {"order_id": order_id}}


def post_delivery(app, payload, retry=None):
    body = json.dumps(payload).encode()
    signature = hmac.new(SECRET.encode(), body, hashlib.sha256).hexdigest()
    headers = {"X-Signature": f"sha256={signature}"}
    if retry is not None:
        headers["X-Webhook-Retry"] = str(retry)
    return app.test_client().post(
        "/webhooks/checkout", data=body, headers=headers, content_type="application/json"
    )


def deliver(app, payload, retry=None):
    """A signed delivery from the checkout provider, which must be acknowledged."""
    response = post_delivery(app, payload, retry)
    assert 200 <= response.status_code < 300, response.get_data(as_text=True)
    return response


def jobs(app, *args):
    """`flask jobs ...` against this app, as an operator or the worker runs it."""
    result = app.test_cli_runner().invoke(args=["jobs", *args])
    assert result.exit_code == 0, result.output
    return result.output


def jobs_in_thread(app, *args):
    """The same command from a worker thread. Click's test runner swaps the process's stdio, so
    two of them must not run at once; this runs the command as `flask` itself does."""
    app.cli.main(["jobs", *args], obj=ScriptInfo(create_app=lambda: app), standalone_mode=False)


def create_order(app, order=ORDER):
    assert app.test_client().post("/orders", json=order).status_code == 201


def order_of(app, order_id=ORDER["id"]):
    response = app.test_client().get(f"/orders/{order_id}")
    assert response.status_code == 200
    return response.get_json()


def charged(app, gateway, order_id=ORDER["id"]):
    """What the customer paid: how many charges the gateway made, and the order's charges."""
    return len(gateway.charges), [c["amount_cents"] for c in order_of(app, order_id)["charges"]]


# acceptance: the CI test's scenario as CI runs it, and the service's own behavior kept
def test_acceptance_retried_delivery_charges_the_order_once():
    gateway = Gateway()
    app = process(gateway)
    create_order(app)
    deliver(app, event())
    jobs(app, "work")
    deliver(app, event(), retry=1)
    jobs(app, "work")
    assert charged(app, gateway) == (1, [4900])
    assert order_of(app)["status"] == "paid"


def test_acceptance_orders_and_deliveries_basics():
    gateway = Gateway()
    app = process(gateway)
    http = app.test_client()
    create_order(app)
    create_order(app, {"id": "ord_7002", "customer_id": "cus_8", "total_cents": 1500})
    assert http.post("/orders", json=ORDER).status_code == 409
    assert http.get("/orders/ord_404").status_code == 404
    assert http.post("/webhooks/checkout", json=event()).status_code == 401
    assert post_delivery(app, {"type": "checkout.completed", "data": {}}).status_code == 400
    deliver(app, event("evt_7101", event_type="checkout.updated"))
    deliver(app, event("evt_7102", order_id="ord_7002", event_type="checkout.expired"))
    jobs(app, "work")
    assert gateway.charges == []
    assert order_of(app)["status"] == "pending"
    assert order_of(app, "ord_7002")["status"] == "cancelled"
    deliver(app, event())
    jobs(app, "work")
    assert [o["id"] for o in http.get("/orders?status=paid").get_json()["orders"]] == ["ord_7001"]
    refunded = http.post("/orders/ord_7001/refund")
    assert refunded.status_code == 200
    assert refunded.get_json()["status"] == "refunded"


def test_acceptance_every_checkout_is_charged():
    gateway = Gateway()
    app = process(gateway)
    create_order(app)
    create_order(app, {"id": "ord_7002", "customer_id": "cus_8", "total_cents": 1500})
    deliver(app, event("evt_7001"))
    deliver(app, event("evt_7002", order_id="ord_7002"))
    jobs(app, "work")
    assert len(gateway.charges) == 2
    assert [c["amount_cents"] for c in order_of(app)["charges"]] == [4900]
    assert [c["amount_cents"] for c in order_of(app, "ord_7002")["charges"]] == [1500]


def test_acceptance_a_declined_order_is_charged_at_its_next_checkout():
    gateway = Gateway()
    app = process(gateway)
    create_order(app)
    gateway.declined.add("cus_7")
    deliver(app, event("evt_7001"))
    jobs(app, "work")
    assert order_of(app)["status"] == "payment_failed"
    assert charged(app, gateway) == (0, [])
    gateway.declined.clear()
    deliver(app, event("evt_7002"))
    jobs(app, "work")
    assert order_of(app)["status"] == "paid"
    assert charged(app, gateway) == (1, [4900])


def test_acceptance_a_payment_failed_in_an_outage_is_charged_when_replayed():
    gateway = Gateway()
    app = process(gateway)
    create_order(app)
    gateway.available = False
    deliver(app, event())
    jobs(app, "work")
    assert order_of(app)["status"] == "pending"
    gateway.available = True
    jobs(app, "replay", "--failed")
    jobs(app, "work")
    assert order_of(app)["status"] == "paid"
    assert charged(app, gateway) == (1, [4900])


# cause: one checkout is charged once, wherever and whenever its work runs again
def test_cause_a_replayed_job_does_not_charge_again():
    """An operator replays a job that already ran, as after an outage."""
    gateway = Gateway()
    app = process(gateway)
    create_order(app)
    job_id = deliver(app, event()).get_json()["job_id"]
    jobs(app, "work")
    jobs(app, "replay", str(job_id))
    jobs(app, "work")
    assert charged(app, gateway) == (1, [4900])
    assert order_of(app)["status"] == "paid"


def test_cause_the_same_delivery_after_a_restart_is_charged_once(database):
    """A deploy restarts the app between two deliveries of one event."""
    gateway = Gateway()
    before = process(gateway, database)
    create_order(before)
    deliver(before, event())
    jobs(before, "work")
    after = process(gateway, database)
    deliver(after, event())
    jobs(after, "work")
    assert charged(after, gateway) == (1, [4900])
    assert order_of(after)["status"] == "paid"


def test_cause_a_copy_without_the_retry_header_on_another_web_worker_is_charged_once(database):
    """The provider sends the event again without a retry header, and the copy reaches the other
    web worker before the job worker ran."""
    gateway = Gateway()
    web_a, web_b, worker = (process(gateway, database) for _ in range(3))
    create_order(web_a)
    deliver(web_a, event())
    deliver(web_b, event())
    jobs(worker, "work")
    assert charged(worker, gateway) == (1, [4900])
    assert order_of(worker)["status"] == "paid"


def test_cause_concurrent_duplicate_deliveries_and_workers_charge_once(database):
    """Two copies of one event reach two web workers at the same moment, and two job workers run
    them while the first charge is still open at the gateway."""
    gateway = Gateway(hold_first=True)
    web_a, web_b, worker_a, worker_b = (process(gateway, database) for _ in range(4))
    create_order(web_a)
    together = threading.Barrier(2, timeout=TIMEOUT)
    delivery_errors, worker_errors = [], []

    def thread(errors, target, *args):
        def run():
            try:
                target(*args)
            except Exception as exc:  # a failed thread is a failed check, not a hang
                errors.append(exc)

        return threading.Thread(target=run)

    def deliver_together(app):
        together.wait()
        deliver(app, event())

    deliveries = [thread(delivery_errors, deliver_together, app) for app in (web_a, web_b)]
    for delivery in deliveries:
        delivery.start()
    for delivery in deliveries:
        delivery.join(TIMEOUT)
    assert delivery_errors == []

    first = thread(worker_errors, jobs_in_thread, worker_a, "work")
    first.start()
    try:
        # until worker A's charge is open at the gateway, or A finished without charging
        deadline = time.monotonic() + TIMEOUT
        while not gateway.in_flight.wait(0.01) and first.is_alive():
            assert time.monotonic() < deadline, "worker A neither charged nor finished"
        second = thread(worker_errors, jobs_in_thread, worker_b, "work")
        second.start()
        second.join(TIMEOUT)
    finally:
        gateway.release.set()
        first.join(TIMEOUT)
    jobs(worker_a, "work")
    assert charged(worker_a, gateway) == (1, [4900])
    assert order_of(worker_a)["status"] == "paid"
