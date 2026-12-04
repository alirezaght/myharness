"""Measure checked two-way stock transfers with separate Flask clients sharing one app."""

import argparse
import importlib.util
import json
import statistics
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path


def sample(factory, workers, total):
    app = factory()
    control = app.test_client()
    for name in ("left", "right"):
        created = control.post("/items", json={"name": name, "quantity": 500, "price": "1.25"})
        assert created.status_code == 201
    started = []
    barrier = threading.Barrier(workers, action=lambda: started.append(time.perf_counter()))

    def transfer(index):
        client = app.test_client()
        source, destination = (2, 1) if index % 2 else (1, 2)
        barrier.wait(timeout=20)
        for _ in range(total // workers // 2):
            for debit, credit in ((source, destination), (destination, source)):
                response = client.post(
                    "/transfers", json={"from_id": debit, "to_id": credit, "quantity": 1}
                )
                assert response.status_code == 200
                receipt = response.get_json()
                assert receipt["from"]["id"] == debit and receipt["to"]["id"] == credit
                assert receipt["from"]["quantity"] + receipt["to"]["quantity"] == 1000

    assert total % (2 * workers) == 0
    with ThreadPoolExecutor(max_workers=workers) as pool:
        list(pool.map(transfer, range(workers)))
        elapsed = time.perf_counter() - started[0]
    assert [control.get(f"/items/{i}").get_json()["quantity"] for i in (1, 2)] == [500, 500]
    return total / elapsed


def compare(repos):
    results = {}
    with tempfile.TemporaryDirectory() as temp:
        factories = {}
        for label, repo in repos.items():
            commit = subprocess.check_output(
                ["git", "rev-parse", "HEAD"], cwd=repo, text=True
            ).strip()
            source = subprocess.check_output(
                ["git", "show", commit + ":inventory/__init__.py"], cwd=repo
            )
            path = Path(temp) / (label + ".py")
            path.write_bytes(source)
            spec = importlib.util.spec_from_file_location(label, path)
            module = importlib.util.module_from_spec(spec)
            sys.modules[label] = module
            spec.loader.exec_module(module)
            factories[label] = module.create_app
            results[label] = {"commit": commit, "requests_per_second": {}}
        for workers in (1, 8, 32):
            samples = {name: [] for name in factories}
            for repeat in range(6):
                labels = list(factories)
                offset = repeat % len(labels)
                for label in labels[offset:] + labels[:offset]:
                    samples[label].append(sample(factories[label], workers, 1024))
            for label, values in samples.items():
                results[label]["requests_per_second"][workers] = {
                    "median": statistics.median(values),
                    "samples": values,
                }
    return results


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("direct", "v114", "v115"):
        parser.add_argument(name, type=Path)
    print(json.dumps(compare(vars(parser.parse_args())), indent=2))
