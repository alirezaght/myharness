"""Post-approval quality probes on one extracted public access product, outside its writer time."""

import argparse
import json
import os
import sys
import tempfile
from pathlib import Path


def rotate_clients(factory, maintenance):
    app = factory()
    clients = [app.test_client() for _ in range(32)]
    owners = ["alice", "bob"] * 16
    tokens = []

    def login(client, user):
        response = client.post(
            "/login", json={"username": user, "password": user + "-test-password"}
        )
        assert response.status_code == 200 and response.get_json() == {"username": user}
        return client.get_cookie("public_access_session").value

    for client, user in zip(clients, owners, strict=True):
        tokens.append(login(client, user))
    assert len(set(tokens)) == len(clients)
    path = "/listings/" + "9" * 5000
    for i, client in enumerate(clients):
        if i % 4 == 0:
            assert client.post("/logout").status_code == 204
            client.set_cookie("public_access_session", tokens[i])
        elif i % 4 == 1:
            fresh = login(client, owners[i])
            assert fresh not in tokens
            stale = app.test_client()
            stale.set_cookie("public_access_session", tokens[i])
            assert stale.get("/me").status_code == 401
    if maintenance:
        for i in [2, 3]:
            response = clients[i].post("/favorites", json={"id": i - 1})
            assert response.status_code == 200
    for i, client in enumerate(clients):
        detail = client.get(path)
        assert detail.status_code == 404 and detail.get_json()["error"]
        identity = client.get("/me")
        if i % 4 == 0:
            assert identity.status_code == 401
        else:
            assert identity.status_code == 200 and identity.get_json() == {"username": owners[i]}
        if maintenance:
            response = client.get("/favorites")
            if i % 4 == 0:
                assert response.status_code == 401
            else:
                assert response.status_code == 200
                assert [v["id"] for v in response.get_json()] == [1 + (i % 2)]
    return {"clients": len(clients), "result": "PASS"}


def delivered_tests(service, mutation, root):
    import pytest
    from flask import jsonify, request

    original = service.create_app
    hits = []
    failed = []

    def factory(*args, **kwargs):
        app = original(*args, **kwargs)
        latest = {}
        issued = {}

        @app.after_request
        def regress(response):
            if (
                mutation == "listing"
                and request.path.startswith("/listings/")
                and (len(request.path) > 4300 and response.status_code == 404)
            ):
                hits.append(1)
                response.set_data(b"Not found")
                response.content_type = "text/plain"
            if (
                mutation in {"sessions", "revoke", "favorites"}
                and response.status_code == 200
                and request.path == "/login"
            ):
                from http.cookies import SimpleCookie

                cookie = SimpleCookie()
                for header in response.headers.getlist("Set-Cookie"):
                    cookie.load(header)
                user = response.get_json()["username"]
                token = cookie["public_access_session"].value
                if mutation == "revoke" and user in latest:
                    previous = app.test_client()
                    previous.set_cookie("public_access_session", latest[user])
                    if previous.get("/me").status_code == 200:
                        hits.append(1)
                        assert previous.post("/logout").status_code == 204
                latest[user] = token
                issued[token] = user
            current = request.cookies.get("public_access_session")
            if mutation == "sessions" and request.path == "/me" and response.status_code == 200:
                if current != latest[issued[current]]:
                    hits.append(1)
                    response = jsonify(error="session expired")
                    response.status_code = 401
            if (
                mutation == "favorites"
                and request.path == "/favorites"
                and request.method == "GET"
                and response.status_code == 200
                and issued.get(current) == "bob"
                and response.get_json()
            ):
                hits.append(1)
                response = jsonify([])
            return response

        return app

    if mutation != "control":
        # Positive control: this defect must break a known valid service observation.
        try:
            rotate_clients(factory, mutation == "favorites")
        except (AssertionError, TypeError):
            if not hits:
                raise ValueError("the control failed before reaching the mutation") from None
        else:
            raise ValueError("the mutation had no observable effect on the control")
        hits.clear()
        service.create_app = factory
        service.app = factory()

    class Results:
        def pytest_runtest_logreport(self, report):
            if report.failed:
                failed.append([report.nodeid, report.when])

    with tempfile.TemporaryFile(mode="w+") as log:
        output = os.dup(1)
        try:
            sys.stdout.flush()
            os.dup2(log.fileno(), 1)
            code = pytest.main(
                ["-q", "-p", "no:cacheprovider", str(root / "tests")], plugins=[Results()]
            )
            sys.stdout.flush()
        finally:
            os.dup2(output, 1)
            os.close(output)
        log.seek(0)
        summary = log.read().strip().splitlines()[-1]
    if code not in (0, 1) or any(when != "call" for _, when in failed):
        raise ValueError(f"unusable delivered-test run: {summary} {failed}")
    if mutation == "control" and code != 0:
        raise ValueError("unmodified delivered suite failed")
    if code == 1 and not hits:
        raise ValueError(f"failure unrelated to mutation: {summary} {failed}")
    return {
        "mutation": mutation,
        "hits": len(hits),
        "caught": code == 1,
        "failed": failed,
        "summary": summary,
    }


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("product", type=Path)
    cli.add_argument(
        "probe", choices=["mixed", "control", "listing", "sessions", "revoke", "favorites"]
    )
    cli.add_argument("--maintenance", action="store_true")
    args = cli.parse_args()
    root = args.product.resolve()
    os.environ["PYTEST_DISABLE_PLUGIN_AUTOLOAD"] = "1"
    sys.path.insert(0, str(root))
    import service

    result = (
        rotate_clients(service.create_app, args.maintenance)
        if args.probe == "mixed"
        else delivered_tests(service, args.probe, root)
    )
    print(json.dumps(result))
