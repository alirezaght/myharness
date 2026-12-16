"""The compact report keeps the evidence needed to understand open findings."""

import pytest

from harness.core.report import compact

TEST_FINDING = "The test suite fails on your change (`uv run pytest -q tests`):\n"
LONG_TRACE = "    " + "stack context " * 40 + "\n"


def excerpt(finding):
    result = dict(
        task="test-task",
        status="needs_attention",
        files=["README.md"],
        review="APPROVE",
        rounds=1,
        usage={"tokens": 0},
        seconds=1,
        notes=[],
        open_findings=[finding],
    )
    return compact(result).split("\nopen findings:\n- ", 1)[1]


def test_outer_pytest_failures_outrank_the_nested_approval():
    # The saved tail can start partway through pytest's captured stdout.
    child_stdout = (
        "0:00 checks and review (fable)\n"
        "0:00 review (fable): APPROVE, 0 finding(s) (0:00)\n"
        "0:00 checks: tests: pass (2 passed) (0:00)\n"
        "0:00 preparing the final result\n"
        "0:01 APPROVED · 1 round(s) · 2,220 tokens\n"
        "task test-child: APPROVED; 2 file(s) captured (uncommitted in your checkout); "
        "+4/-0 lines; tests pass; review APPROVE; 1 writer round(s), 2,220 tokens, 1 s\n"
    )
    shown = excerpt(
        TEST_FINDING + child_stdout + "\n"
        "______________ test_wait_completes_in_restricted_environment ______________\n"
        "E   PermissionError: process status unavailable\n"
        "=========================== short test summary info ===========================\n"
        "FAILED tests/test_core_executor.py::test_docker_flag_opts_the_run_in_to_the_local_daemon"
        " - AssertionError: expected a reachable Docker socket\n"
        "FAILED tests/test_core_executor.py::test_wait_completes_in_restricted_environment"
        "\n"
        "======================== 2 failed, 384 passed in 10.00s ========================\n"
    )

    assert shown.startswith(TEST_FINDING)
    assert (
        "FAILED tests/test_core_executor.py::test_docker_flag_opts_the_run_in_to_the_local_daemon"
        in shown
    )
    assert (
        "FAILED tests/test_core_executor.py::test_wait_completes_in_restricted_environment" in shown
    )
    assert "AssertionError: expected a reachable Docker socket" in shown
    assert "PermissionError: process status unavailable" in shown
    assert "APPROVE" not in shown and "2 passed" not in shown
    assert len(shown) <= 400


def test_colored_pytest_output_retains_the_outer_failure():
    shown = excerpt(
        TEST_FINDING + "task test-child: APPROVED; tests pass\n"
        "\x1b[31m============================= FAILURES =============================\x1b[0m\n"
        "\x1b[31m____________________________ test_charge ____________________________\x1b[0m\n"
        "\x1b[1m\x1b[31mE       assert 8 == 10\x1b[0m\n"
        "\x1b[31m========================= short test summary info ==================\x1b[0m\n"
        "\x1b[31mFAILED\x1b[0m tests/test_api.py::test_charge\n"
    )

    assert shown == TEST_FINDING + "FAILED tests/test_api.py::test_charge\nassert 8 == 10"


def test_pytest_error_summary_retains_the_exception():
    shown = excerpt(
        TEST_FINDING + "============================== ERRORS ==============================\n"
        "___________________ ERROR collecting tests/test_api.py ___________________\n"
        + LONG_TRACE
        + "E   ModuleNotFoundError: No module named 'api'\n"
        "=========================== short test summary info ===========================\n"
        "ERROR tests/test_api.py - ModuleNotFoundError: No module named 'api'\n"
        "!!!!!!!!!!!!!!!!!!!! Interrupted: 1 error during collection !!!!!!!!!!!!!!!!!!!\n"
    )

    assert "ERROR tests/test_api.py - ModuleNotFoundError: No module named 'api'" in shown
    assert "stack context" not in shown


def test_pytest_assertion_without_a_summary_survives_captured_output():
    shown = excerpt(
        TEST_FINDING + "============================= FAILURES =============================\n"
        "____________________________ test_charge ____________________________\n"
        + LONG_TRACE
        + ">       assert charge == 10\n"
        "E       assert 8 == 10\n"
        "------------------------ Captured stdout call ------------------------\n"
        "E   RuntimeError: from a child command\n"
        "======================== 1 failed, 2 passed ========================\n"
    )

    assert "assert 8 == 10" in shown
    assert "from a child command" not in shown


def test_a_long_pytest_reason_leaves_room_for_the_other_failed_test():
    reason = "AssertionError: expected a smaller response: " + "x" * 500
    shown = excerpt(
        TEST_FINDING
        + "=========================== short test summary info ===========================\n"
        f"FAILED tests/test_api.py::test_response_size - {reason}\n"
        "FAILED tests/test_api.py::test_request_headers - ValueError: invalid header\n"
    )

    assert (
        "FAILED tests/test_api.py::test_response_size - AssertionError: expected a smaller response"
        in shown
    )
    assert "FAILED tests/test_api.py::test_request_headers - ValueError: invalid header" in shown
    assert len(shown) <= 400


@pytest.mark.parametrize(
    "finding",
    [
        "src/report.py:14 The retry uses the previous response.",
        "The report prints an unbounded identifier: " + "x" * 500,
        TEST_FINDING + "test command quit before producing a summary\nexit status 1",
        "The test suite fails on your change (`npm test`):\n"
        "ERROR connection refused during setup\n"
        "\x1b[31mFAIL\x1b[0m src/widget.test.ts\nExpected: 2\nReceived: 0",
    ],
)
def test_other_findings_keep_the_original_excerpt(finding):
    assert excerpt(finding) == finding[:400]
