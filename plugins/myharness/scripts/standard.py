#!/usr/bin/env python3
"""Drive protected STANDARD planning, component feedback, implementation and independent review."""

import argparse
import json
import re
import shlex
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.dont_write_bytecode = True
from light import (  # noqa: E402 (immutable plugin payload)
    HostStop,
    emit_pending_host_dispatch,
    native_host,
    step_launcher,
)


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
        try:
            agent, result = complete(dispatch)
        except (HostStop, ValueError, OSError) as exc:
            handback = getattr(exc, "handback", None)
            if isinstance(handback, dict) and handback.get("kind") == "al-role-host-handback-v1":
                try:
                    checks.result()
                except Exception:
                    handback["baseline_status"] = "INCOMPLETE"
                    handback["baseline_notice"] = (
                        "The baseline check also needs repair; inspect the protected gate "
                        "report before dispatch."
                    )
                    handback["next_action"] = (
                        "Repair and join the protected baseline, then dispatch the retained prompt "
                        "through the active $al supervisor on the same run."
                    )
                else:
                    handback["baseline_status"] = "READY"
            raise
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


def drive_work(step, complete, stop, component):
    """Continue the issued writer and independent review until an owner decision is needed."""
    submitted = set()
    writers = set()
    reviewers = {}
    while (
        len(submitted) < 32
        and stop.get("stop") == "DISPATCH"
        and len(stop.get("dispatches", [])) == 1
    ):
        dispatch = stop["dispatches"][0]
        identifier = dispatch.get("id", "")
        if (
            dispatch.get("route") != "full"
            or dispatch.get("classification") != "STANDARD"
            or not re.fullmatch(r"D[1-9]\d*", identifier)
            or identifier in submitted
            or dispatch.get("requires_supervision")
            or dispatch.get("resume_dispatch")
        ):
            break
        stage = dispatch["stage"]
        role = dispatch["role"]
        warm = dispatch.get("resume")
        if role == "al-engineer" and stage in {"writer", "observations"}:
            if warm and warm not in writers:
                break
        elif (
            role != "al-architect"
            or stage not in {"review-fresh", "review-compare"}
            or (warm and reviewers.get(warm) != stage)
            or not dispatch.get("fresh")
            or dispatch.get("inbox")
        ):
            break
        areas = dispatch.get("component_areas", []) if stage == "writer" else []
        if areas:
            with ThreadPoolExecutor(max_workers=1) as pool:
                checks = [pool.submit(component, area) for area in areas]
                agent, result = complete(dispatch)
                for check in checks:
                    check.result()
        else:
            agent, result = complete(dispatch)
        if not isinstance(agent, str) or not agent.strip() or (warm and agent != warm):
            raise HostStop("native delivery failed to authenticate its assigned agent")
        if role == "al-engineer":
            writers.add(agent)
        elif not result or agent in writers or (not warm and agent in reviewers):
            raise HostStop("independent Architect delivery requires a fresh identity and report")
        else:
            reviewers[agent] = stage
        delivery = ["--dispatch", identifier, "--agent-id", agent]
        if result is not None:
            delivery.extend(["--result", str(result)])
        submitted.add(identifier)
        stop = step(delivery)
    return stop


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--planning-only", action="store_true", help="return after the planning join (default)"
    )
    mode.add_argument(
        "--drive-work", action="store_true", help="opt into the persistent writer and review pilot"
    )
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

    def component(area):
        # The protected evidence command rechecks scope, shared state and prerequisites
        # under its reservation lock. A refusal or failure stays visible for the final barrier.
        if not re.fullmatch(r"[a-zA-Z0-9_-]+", area):
            raise HostStop("invalid protected evidence area")
        proc = subprocess.run(
            [*launcher[:-2], "evidence", "run", "--area", area],
            cwd=root,
            capture_output=True,
            text=True,
        )
        print(
            f"Component {area} (exit {proc.returncode}): "
            + (proc.stdout + proc.stderr).strip()[-1500:],
            file=sys.stderr,
        )

    try:
        host = native_host(args.platform, root, args.session)
        stop = drive_plan(step, baseline, host.complete)
        if args.drive_work:
            stop = drive_work(step, host.complete, stop, component)
    except (HostStop, ValueError, OSError, KeyError, TypeError) as exc:
        if emit_pending_host_dispatch(exc, session=args.session, repository=str(root)):
            return 1
        print(f"STANDARD host stopped: {exc}", file=sys.stderr)
        return 1
    print("AL-STEP " + json.dumps(stop, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
