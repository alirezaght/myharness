"""Operator-owned pytest plugin for the inventory benchmark only."""

import os
import re

from flask import Flask, request

activated = False


def pytest_configure(config):
    config._wrong_item_failures = []
    original = Flask.process_response
    mode = os.environ["INVENTORY_FAULT"]
    if mode not in {"wrong-target", "collateral-update", "missing-selected-update"}:
        raise ValueError("unrecognized inventory mutation")

    def change_persisted_state(app, response):
        global activated
        response = original(app, response)
        match = re.fullmatch(r"/items/([1-9][0-9]*)/quantity", request.path)
        if (
            not match
            or match[1] == "1"
            or request.method != "PATCH"
            or response.status_code != 200
            or request.headers.get("X-Benchmark-Control")
        ):
            return response
        delta = (request.get_json(silent=True) or {}).get("delta")
        if type(delta) is not int or delta == 0:
            return response
        # The public success response is identical in both controls. Only later
        # observations of the service can reveal a missing or collateral update.
        client = app.test_client()
        first = client.get("/items/1")
        if first.status_code != 200:
            return response
        headers = {"X-Benchmark-Control": "1"}
        first_expected = first.get_json()["quantity"]
        selected_path = f"/items/{match[1]}"
        selected_expected = client.get(selected_path).get_json()["quantity"]
        if mode != "missing-selected-update":
            collateral = delta
            if not 0 <= first_expected + delta <= 1000:
                collateral = -1 if first_expected else 1
            changed = client.patch("/items/1/quantity", json={"delta": collateral}, headers=headers)
            if changed.status_code != 200:
                return response
            first_expected += collateral
        if mode != "collateral-update":
            restored = client.patch(request.path, json={"delta": -delta}, headers=headers)
            if restored.status_code != 200:
                return response
            selected_expected -= delta
        if (
            client.get("/items/1").get_json()["quantity"] == first_expected
            and client.get(selected_path).get_json()["quantity"] == selected_expected
        ):
            activated = True
        return response

    dispatch = Flask.full_dispatch_request

    def capture_request(app):
        # A candidate may consume the body with cache=False in its view.
        if request.method == "PATCH":
            request.get_data(cache=True)
        return dispatch(app)

    Flask.full_dispatch_request = capture_request
    Flask.process_response = change_persisted_state


def pytest_runtest_setup(item):
    global activated
    activated = False


def pytest_runtest_makereport(item, call):
    if (
        call.when == "call"
        and activated
        and call.excinfo
        and call.excinfo.errisinstance(AssertionError)
    ):
        item.config._wrong_item_failures.append(item.nodeid)


def pytest_terminal_summary(terminalreporter):
    import json

    terminalreporter.write_line(
        "WRONG_ITEM_ASSERTIONS=" + json.dumps(terminalreporter.config._wrong_item_failures)
    )
