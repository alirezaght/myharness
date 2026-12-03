"""Operator-owned acceptance contract for the public local-account workload."""

import hashlib
from pathlib import Path

HERE = Path(__file__).resolve().parent
PUBLIC = {"id": 1, "name": "Public listing", "visibility": "public"}
MEMBER = {"id": 2, "name": "Member listing", "visibility": "members"}
BOUNDARY = (
    "Favorites authentication precedes routing and payload validation, even for a 5,000-digit "
    "positive ID. When authenticated, an unknown positive ID returns JSON 404. Leading zeros "
    "do not change an existing positive ID. Preserve both accounts' favorites on failures."
)


def contract(stage, sources, reviews):
    def login(user):
        return {
            "client": user,
            "method": "POST",
            "path": "/login",
            "status": 200,
            "body": {"username": user, "password": user + "-test-password"},
            "json": {"username": user},
        }

    def favorites(user, listings):
        return {"client": user, "path": "/favorites", "status": 200, "json": listings}

    scenarios = {
        "guest and member visibility": [
            {"path": "/public/listings/2", "status": 404},
            login("alice"),
            {"client": "alice", "path": "/listings/2", "status": 200, "json": MEMBER},
        ]
    }
    requirements = (HERE / "build-spec.md").read_text()
    if stage == "maintenance":
        requirements += "\n" + (HERE / "maintenance-spec.md").read_text() + "\n" + BOUNDARY
        steps = [login("alice"), login("bob")]
        for user, item in (("alice", MEMBER), ("bob", PUBLIC)):
            steps.append(
                {
                    "client": user,
                    "method": "POST",
                    "path": "/favorites",
                    "body": {"id": item["id"]},
                    "status": 200,
                    "json": [item],
                }
            )
        digits = "9" * 5000
        for user, status in (("guest", 401), ("alice", 404)):
            for request in (
                {"method": "POST", "path": "/favorites", "raw_json": '{"id":' + digits + "}"},
                {"method": "DELETE", "path": "/favorites/" + digits},
            ):
                steps.extend(
                    [
                        dict(request, client=user, status=status),
                        favorites("alice", [MEMBER]),
                        favorites("bob", [PUBLIC]),
                    ]
                )
        steps.extend(
            [
                {
                    "client": "alice",
                    "method": "DELETE",
                    "path": "/favorites/" + "0" * 5000 + "2",
                    "status": 204,
                },
                favorites("alice", []),
                favorites("bob", [PUBLIC]),
            ]
        )
        scenarios["favorites authentication and numeric identity boundary"] = steps
    elif stage != "build":
        raise ValueError("unknown workload stage")
    names = {
        "test_access.py": "test_access.py.txt",
        "original-anonymous-contract.json": "original-anonymous-contract.json",
    }
    if stage == "maintenance":
        names["test_favorites.py"] = "test_favorites.py.txt"
    files = {
        "operator_checks/" + dst: hashlib.sha256((HERE / src).read_bytes()).hexdigest()
        for dst, src in names.items()
    }
    return {
        "pytest_gate": {"files": files, "expected_passes": 37 if stage == "maintenance" else 21},
        "sources": sorted(sources),
        "command": ["python", "-B", "service.py"],
        "port": 8080,
        "scenarios": scenarios,
        "required_reviews": reviews,
        "review_requirements": requirements,
    }
