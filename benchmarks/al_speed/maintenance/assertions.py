"""Record assertion failures separately from collection, setup and infrastructure errors."""

import json

import pytest


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    outcome = yield
    report = outcome.get_result()
    if report.failed and call.excinfo and call.when == "call":
        if call.excinfo.errisinstance(AssertionError):
            report.user_properties.append(("assertion_failure", item.nodeid))


def pytest_terminal_summary(terminalreporter):
    failed = terminalreporter.stats.get("failed", [])
    assertions = [
        value
        for report in failed
        for key, value in report.user_properties
        if key == "assertion_failure"
    ]
    print("MUTATION_ASSERTIONS=" + json.dumps(assertions))
