import json
import math
import statistics
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

from inventory import create_app

app = create_app()
c = app.test_client()
prev = 0
out = {}


def report(xs):
    return dict(
        samples=len(xs),
        p50_ms=statistics.median(xs),
        p95_ms=sorted(xs)[math.ceil(len(xs) * 0.95) - 1],
    )


for n in (100, 10000):
    for i in range(prev, n):
        assert (
            c.post("/items", json=dict(name=f"i{i}", price="1.00", quantity=250)).status_code == 201
        )
    prev = n
    assert len(c.get("/items").get_json()) == n
    xs = []
    for _ in range(31):
        t = time.perf_counter_ns()
        r = c.get("/items")
        data = r.get_data()
        xs.append((time.perf_counter_ns() - t) / 1e6)
        assert r.status_code == 200
    out[n] = dict(**report(xs), raw_ms=xs, bytes=len(data))
stage = sys.argv[1]
assert stage in ("initial", "maintenance")
barrier = Barrier(8)


def work(i):
    cl = app.test_client()
    barrier.wait(timeout=15)
    codes = []
    xs = []
    for _ in range(40):
        t = time.perf_counter_ns()
        r = (
            cl.post("/transfers", json=dict(from_id=1, to_id=2, quantity=1))
            if stage == "maintenance" and i % 2 == 0
            else cl.patch("/items/1/quantity", json={"delta": 1})
        )
        xs.append((time.perf_counter_ns() - t) / 1e6)
        codes.append(r.status_code)
    return xs, codes


start = time.perf_counter()
with ThreadPoolExecutor(max_workers=8) as pool:
    batches = list(pool.map(work, range(8)))
sec = time.perf_counter() - start
codes = [v for _, vs in batches for v in vs]
stock = [c.get("/items/" + str(i)).get_json()["quantity"] for i in (1, 2)]
out["writes"] = dict(
    **report([v for vs, _ in batches for v in vs]),
    requests_per_second=len(codes) / sec,
    success=codes.count(200),
    quantities=stock,
    conserved=stock == ([250, 410] if stage == "maintenance" else [570, 250]),
    seconds=sec,
)
print(json.dumps(out))

if out["writes"]["success"] != 320 or not out["writes"]["conserved"]:
    raise SystemExit(1)
