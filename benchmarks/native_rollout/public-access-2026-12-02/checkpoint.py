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
    elif stage not in {"build", "listing-repair"}:
        raise ValueError("unknown workload stage")
    names = {
        "test_review_finding.py": "test_review_finding.py.txt",
        "test_access.py": "test_access.py.txt",
        "original-anonymous-contract.json": "original-anonymous-contract.json",
    }
    if stage == "maintenance":
        names["test_favorites.py"] = "test_favorites.py.txt"
    if stage == "listing-repair":
        names["test_listing_scope.py"] = "test_listing_scope.py.txt"
        requirements = (HERE / "listing-repair-spec.md").read_text()
    files = {
        "operator_checks/" + dst: hashlib.sha256((HERE / src).read_bytes()).hexdigest()
        for dst, src in names.items()
    }
    gate = {
        "files": files,
        "expected_passes": {"build": 22, "maintenance": 39, "listing-repair": 24}[stage],
    }
    routing = {"required_reviews": reviews}
    if reviews == "adaptive":
        gate["important_requirements"] = important_requirements(stage)
        routing = {}
    return {
        "pytest_gate": gate,
        "sources": sorted(sources),
        "command": ["python", "-B", "service.py"],
        "port": 8080,
        "scenarios": scenarios,
        **routing,
        "review_requirements": requirements,
    }


def important_requirements(stage):
    """Owner mappings. A passing cookie sample cannot establish unpredictable token issuance."""
    access = "test_access.py::test_"
    mapping = {
        "Original public inventory and listing visibility are preserved": [
            access + "original_anonymous_contract[selected item only]",
            access + "original_anonymous_contract[guest visibility]",
            access + "anonymous_and_public_only_access",
        ],
        "Both valid accounts can log in, with correct session cookie attributes and visibility": [
            access + f"real_local_login_grants_member_access_but_not_public_routes[{u}]"
            for u in ("alice", "bob")
        ],
        "Malformed and incorrect login attempts preserve identity": [
            access + "bad_json_and_failed_credentials_cannot_authenticate_or_switch_identity",
            *[
                access + f"bad_login_bodies_preserve_existing_identity[{p}]"
                for p in ["None", *[f"payload{i}" for i in range(1, 8)]]
            ],
        ],
        "Forged identity, replay, login rotation and app or client session isolation": [
            access + "logout_revokes_replay_but_preserves_another_real_session",
            access + "login_rotates_only_presented_session_and_can_switch_accounts",
            access + "session_issued_by_another_factory_is_not_accepted",
            *[
                access + f"forged_cookie_and_authorization_header_are_not_identity[{u}]"
                for u in ("alice", "bob", "alice-test-password", "invented-session-token")
            ],
        ],
        "Unknown positive listing IDs return the JSON error shape for guests and members": [
            "test_review_finding.py::test_unknown_positive_listing_id_has_the_required_json_error"
        ],
        "Session tokens must use unpredictable, cryptographically strong opaque values": [],
        "Delivered tests demonstrate that login, rotation and logout affect "
        "only the presented session, "
        "with an independently usable sibling session for the same account": [],
        "On the session lifecycle path, request-local preparation and token generation "
        "stay outside "
        "shared critical sections, with shared mutations kept atomic": [],
    }
    if stage == "listing-repair":
        return {
            key: nodes
            for key, nodes in mapping.items()
            if key.startswith(
                ("Original public inventory", "Both valid accounts", "Unknown positive")
            )
        } | {
            "Keep the rest of the service byte-identical": [
                "test_listing_scope.py::test_source_outside_listing_detail_is_preserved"
            ],
            (
                "Deliver a regression test that fails on the original detail route "
                "and passes on the fix"
            ): [
                "test_listing_scope.py::test_delivered_flask_client_regression_distinguishes_the_original_handler"
            ],
        }
    if stage == "maintenance":
        fav = "test_favorites.py::test_"
        mapping.update(
            {
                "Favorites preserve account isolation, ordering, idempotency and app isolation": [
                    fav + "per_account_favorites_have_valid_controls_and_independent_readback",
                    fav + "favorites_survive_logout_but_revoked_session_cannot_access_them",
                    fav + "new_app_starts_with_empty_favorites_for_same_account",
                ],
                "Invalid favorite writes preserve both accounts and reject spoofed identity": [
                    fav + "unknown_ids_bad_json_and_spoofing_do_not_mutate_other_account",
                    *[
                        fav + f"rejected_favorite_adds_preserve_both_accounts[{p}]"
                        for p in ["None", *[f"body{i}" for i in range(1, 9)]]
                    ],
                ],
                "Favorites authenticate before validation, including long and padded IDs": [
                    fav
                    + "favorites_large_positive_ids_require_authentication_then_return_not_found",
                    *[
                        fav + f"anonymous_and_forged_favorites_are_denied_before_validation[{p}]"
                        for p in ("None", "alice", "invented-session-token")
                    ],
                ],
            }
        )
    return mapping
