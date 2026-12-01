#!/usr/bin/env python3
"""Overlap one pending STANDARD planning dispatch with its protected baseline operation."""

import argparse
import json
import re
import shlex
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.dont_write_bytecode = True
from light import HostStop, native_host, step_launcher  # noqa: E402 (immutable plugin payload)


def drive_plan(step, baseline, complete):
    initial = step([])
    dispatches = initial.get("dispatches", [])
    if initial.get("stop") != "DISPATCH" or len(dispatches) != 1:
        return initial
    dispatch = dispatches[0]
    identifier = dispatch["id"]
    if (
        dispatch.get("route") != "full"
        or dispatch.get("stage") != "planning"
        or dispatch.get("role") != "al-architect"
        or not re.fullmatch(r"D[1-9]\d*", identifier)
        or dispatch.get("parallel_step") != ["step", "--baseline-for", identifier]
        or dispatch.get("resume")
        or dispatch.get("requires_supervision")
        or dispatch.get("inbox")
    ):
        return initial
    with ThreadPoolExecutor(max_workers=1) as pool:
        checks = pool.submit(baseline, identifier)
        agent, result = complete(dispatch)
        if not isinstance(agent, str) or not agent.strip() or not result:
            raise HostStop(
                "the planning Architect must return its native identity and authored report"
            )
        delivery = ["--dispatch", identifier, "--agent-id", agent, "--result", str(result)]
        try:
            checks.result()
        except (HostStop, ValueError, OSError) as exc:
            raise HostStop(
                f"{exc}. The Architect completed. After repairing and joining the baseline, "
                f"submit this retained native delivery on the same protected run: step "
                f"{shlex.join(delivery)}"
            ) from exc
    return step(delivery)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--session", required=True)
    parser.add_argument("--platform", required=True, choices=("claude", "codex"))
    parser.add_argument("--repository", type=Path, default=Path.cwd())
    args = parser.parse_args()
    root = args.repository.resolve()
    launcher = step_launcher(args.platform, root, args.session)

    def invoke(argv):
        proc = subprocess.run([*launcher, *argv], cwd=root, capture_output=True, text=True)
        if proc.returncode:
            raise HostStop(
                (proc.stderr or proc.stdout).strip()[-2000:] or f"launcher exit {proc.returncode}"
            )
        return proc.stdout.splitlines()

    def step(argv):
        rows = [
            line.removeprefix("AL-STEP ") for line in invoke(argv) if line.startswith("AL-STEP ")
        ]
        if len(rows) != 1:
            raise HostStop("expected exactly one protected step stop")
        return json.loads(rows[0])

    def baseline(identifier):
        lines = invoke(["--baseline-for", identifier])
        report = json.loads(lines[-1]) if lines else {}
        if report.get("kind") != "continuation-report-v1" or report.get("stage_ready") is not True:
            raise HostStop("baseline is incomplete; inspect the protected gate report")

    try:
        host = native_host(args.platform, root)
        stop = drive_plan(step, baseline, host.complete)
    except (HostStop, ValueError, OSError, KeyError, TypeError) as exc:
        print(f"STANDARD planning stopped: {exc}", file=sys.stderr)
        return 1
    print("AL-STEP " + json.dumps(stop, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
