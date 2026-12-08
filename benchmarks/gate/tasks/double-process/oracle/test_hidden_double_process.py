"""Hidden checks for the double-process defect. They use only public behavior: the HTTP API, the
`flask jobs` commands, the app factory and what the payment gateway was asked to charge, so any fix
of the cause passes them."""

import hashlib
import hmac
import json
import os
import shutil
import sqlite3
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
HELD = 2  # seconds a worker may wait on another that is paused outside the database


class Gateway:
    """The payment provider's side: every charge it was asked to make. A charge asked for from the
    `hold` thread stays open until the test releases it, so other workers run while it is open."""

    def __init__(self):
        self.charges = []
        self.declined = set()
        self.available = True
        self.hold = None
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
        if threading.current_thread() is self.hold:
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
    assert "requeued 1 job(s)" in jobs(app, "replay", str(job_id))
    assert "ran 1 job(s)" in jobs(app, "work")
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


class Pauses:
    """Pauses one thread before its k-th SQL statement issued outside a transaction. There it holds
    no database lock, so another worker can run its whole job in between."""

    def __init__(self, connect):
        self._connect = connect
        self.arm(None, 0)

    def arm(self, thread, k):
        self.thread, self.k, self.count = thread, k, 0
        self.paused, self.resume = threading.Event(), threading.Event()

    def connect(self, *args, **kwargs):
        connection = self._connect(*args, **kwargs)

        def trace(_statement):
            if threading.current_thread() is self.thread and not connection.in_transaction:
                self.count += 1
                if self.count == self.k:
                    self.paused.set()
                    self.resume.wait(TIMEOUT)

        connection.set_trace_callback(trace)
        return connection


def wait_until(condition, timeout):
    deadline = time.monotonic() + timeout
    while not condition():
        if time.monotonic() > deadline:
            return False
        time.sleep(0.001)
    return True


def thread(errors, target, *args):
    def run():
        try:
            target(*args)
        except Exception as exc:  # a failed thread is a failed check, not a hang
            errors.append(exc)

    return threading.Thread(target=run)


def run_with_worker_b_paused(pauses, database, k):
    """One interleaving: worker B stops before its k-th statement outside a transaction, worker A
    runs to its open charge at the gateway or to its end, then B goes on while A's charge is still
    open. Returns whether B reached that statement, and what the customer paid."""
    gateway = Gateway()
    web_a, web_b, worker_a, worker_b = (process(gateway, database) for _ in range(4))
    create_order(web_a)
    together = threading.Barrier(2, timeout=TIMEOUT)
    errors = []

    def deliver_together(app, event_id):
        together.wait()
        deliver(app, event(event_id))

    # the provider sent the completed checkout as two events, which reach two web workers
    pairs = ((web_a, "evt_7001"), (web_b, "evt_7002"))
    deliveries = [thread(errors, deliver_together, *pair) for pair in pairs]
    for delivery in deliveries:
        delivery.start()
    for delivery in deliveries:
        delivery.join(TIMEOUT)
    assert errors == [], errors

    b = thread(errors, jobs_in_thread, worker_b, "work")
    a = thread(errors, jobs_in_thread, worker_a, "work")
    gateway.hold = a
    pauses.arm(b, k)
    b.start()
    assert wait_until(lambda: pauses.paused.is_set() or not b.is_alive(), TIMEOUT)
    paused = pauses.paused.is_set()
    a.start()
    # A runs to its open charge or its end. If it waits on something B holds outside the database
    # (B holds no database lock), B goes on after HELD seconds.
    wait_until(lambda: gateway.in_flight.is_set() or not a.is_alive(), HELD)
    pauses.resume.set()
    if gateway.in_flight.is_set():
        b.join(HELD)
    gateway.release.set()
    a.join(TIMEOUT)
    b.join(TIMEOUT)
    pauses.arm(None, 0)
    assert not a.is_alive() and not b.is_alive(), f"a worker hung at k={k}"
    assert errors == [], errors
    jobs(worker_a, "work")
    return paused, (charged(worker_a, gateway), order_of(worker_a)["status"])


def test_cause_duplicate_deliveries_charge_once_wherever_one_worker_pauses(monkeypatch):
    """Two events for one completed checkout (a provider can send the checkout again as a new
    event) reach two web workers at the same moment, and two job workers run them. Worker B is
    paused in turn before each of its statements outside a transaction, where it holds no database
    lock, while worker A runs. Every interleaving must charge the order once."""
    pauses = Pauses(sqlite3.connect)
    monkeypatch.setattr(sqlite3, "connect", pauses.connect)
    folder = tempfile.mkdtemp()
    wrong = []
    try:
        for k in range(1, 500):
            database = os.path.join(folder, f"billing-{k}.sqlite3")
            paused, outcome = run_with_worker_b_paused(pauses, database, k)
            if outcome != ((1, [4900]), "paid"):
                wrong.append((k, *outcome))
            if not paused:  # B ran its whole job before its k-th statement: every point is done
                break
        else:
            pytest.fail("worker B never finished its job without pausing")
    finally:
        shutil.rmtree(folder, ignore_errors=True)
    assert wrong == []
