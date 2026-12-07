#!/usr/bin/env python3
"""Drive protected STANDARD planning, component feedback, implementation and independent review."""

import argparse
import hashlib
import json
import re
import shlex
import subprocess
import sys
import uuid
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


def drive_work(step, complete, stop, component, startup=None, *, recovered_dispatch=None, prepare=None):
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

        def deliver(dispatch=dispatch, role=role, stage=stage):
            try:
                return complete(dispatch)
            except (HostStop, ValueError, OSError) as exc:
                if startup is not None and role == "al-engineer" and stage == "writer":
                    try:
                        startup(dispatch, diagnostic=True)
                    except Exception as diagnosis:
                        exc.add_note(str(diagnosis))
                        print(f"Startup diagnosis: {diagnosis}", file=sys.stderr)
                raise

        if prepare and identifier != recovered_dispatch:
            prepare(dispatch)
        areas = (
            dispatch.get("component_areas", [])
            if stage == "writer" and identifier != recovered_dispatch
            else []
        )
        if areas:
            with ThreadPoolExecutor(max_workers=1) as pool:
                checks = [pool.submit(component, area) for area in areas]
                agent, result = deliver()
                for check in checks:
                    check.result()
        else:
            agent, result = deliver()
        if not isinstance(agent, str) or not agent.strip() or (warm and agent != warm):
            raise HostStop("native delivery failed to authenticate its assigned agent")
        if role == "al-engineer":
            if startup is not None:
                try:
                    startup(dispatch)
                except HostStop as exc:
                    receipt = getattr(exc, "startup_receipt", None)
                    delivery = ["--dispatch", identifier, "--agent-id", agent]
                    if result is not None:
                        delivery.extend(["--result", str(result)])
                    exc.startup_handback = {
                        "kind": "al-startup-handback-v1",
                        "dispatch": identifier,
                        "agent_id": agent,
                        "role": role,
                        "startup_receipt": receipt,
                        "automatic_recovery": False,
                        "recheck_argv": startup.recheck_command(),
                        "guarded_delivery": delivery,
                        "next_action": (
                            "Run recheck_argv without inference and compare its snapshot_sha256 "
                            "with the retained startup receipt. This rechecks declared service "
                            "sources only and does not submit writer output. The active $al "
                            "supervisor must reconcile the complete candidate, including tests "
                            "and unlisted modules, reauthenticate the native completion and "
                            "confirm the original protected inbox or authored result is present "
                            "and accepted before using guarded_delivery with the same protected "
                            "step launcher. Changed product requires corrective work. Warm "
                            "delivery requires its live authenticated native launcher. "
                            "Do not relaunch the completed dispatch or substitute a result."
                        ),
                    }
                    raise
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


class StartupCheck:
    """An optional operator-owned readiness request, executed only in disposable Docker."""

    def __init__(self, root, contract, image):
        import native_verify

        self.root, self.contract, self.image = root.resolve(), contract.resolve(), image
        if self.contract.is_relative_to(self.root):
            raise HostStop("startup contract must be outside the writer checkout")
        if not re.fullmatch(r"sha256:[0-9a-f]{64}", image):
            raise HostStop("startup requires an immutable Docker image ID")
        self.last_pass = None
        self.raw = self.contract.read_bytes()
        if len(self.raw) > 1024**2:
            raise HostStop("startup contract exceeds 1 MiB")
        try:
            self.spec = json.loads(self.raw)
            if (
                not isinstance(self.spec, dict)
                or not isinstance(self.spec.get("sources"), list)
                or not self.spec["sources"]
                or not all(isinstance(p, str) and p for p in self.spec["sources"])
                or not isinstance(self.spec.get("scenarios"), dict)
                or len(self.spec["scenarios"]) != 1
                or type(self.spec.get("port")) is not int
            ):
                raise ValueError("expected named sources, port and one readiness scenario")
            requests = next(iter(self.spec["scenarios"].values()))
            if (
                not isinstance(requests, list)
                or len(requests) != 1
                or not isinstance(requests[0], dict)
                or requests[0].get("method", "GET") not in {"GET", "HEAD"}
                or "body" in requests[0]
                or type(requests[0].get("status")) is not int
                or not 200 <= requests[0]["status"] < 300
            ):
                raise ValueError("expected one healthy GET or HEAD readiness expectation")
            native_verify.validate(self.spec)
        except (ValueError, TypeError, KeyError, AttributeError) as exc:
            raise HostStop(f"invalid startup contract: {exc}") from exc

    def recheck_command(self):
        import native_verify

        return [
            sys.executable,
            str(Path(native_verify.__file__).resolve()),
            "--workspace",
            str(self.root),
            "--contract",
            str(self.contract),
            "--image",
            self.image,
        ]

    def binding(self, dispatch):
        prompt = Path(dispatch["prompt"])
        role_receipt = prompt.with_name(dispatch["id"] + "-codex-result.json")
        return {
            "kind": "al-service-startup-v1",
            "dispatch": dispatch["id"],
            "role": dispatch["role"],
            "repository": str(self.root),
            "image": self.image,
            "sources": self.spec["sources"],
            "contract_sha256": hashlib.sha256(self.raw).hexdigest(),
            "prompt_sha256": hashlib.sha256(prompt.read_bytes()).hexdigest()
            if prompt.is_file()
            else None,
            "role_receipt_sha256": hashlib.sha256(role_receipt.read_bytes()).hexdigest()
            if role_receipt.is_file()
            else None,
        }

    def __call__(self, dispatch, *, diagnostic=False):
        import native_verify

        if diagnostic and not all((self.root / p).is_file() for p in self.spec["sources"]):
            return
        path = Path(dispatch["prompt"]).with_name(
            dispatch["id"] + "-startup-" + uuid.uuid4().hex + ".json"
        )
        receipt = dict(self.binding(dispatch), diagnostic_only=diagnostic)
        try:
            if self.contract.read_bytes() != self.raw:
                raise ValueError("operator startup contract changed after admission")
            receipt["snapshot_sha256"] = native_verify.snapshot(self.root, self.spec["sources"])
            if (
                dispatch.get("stage") == "observations"
                and not diagnostic
                and self.last_pass is not None
                and receipt["snapshot_sha256"] == self.last_pass
            ):
                return
            result = native_verify.verify(self.root, self.contract, self.image)
            if result.get("contract_sha256") != receipt["contract_sha256"]:
                raise ValueError("operator startup contract changed during verification")
            receipt.update(result)
        except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError) as exc:
            self.last_pass = None
            detail = getattr(exc, "stderr", None) or str(exc)
            if isinstance(detail, bytes):
                detail = detail.decode("utf-8", errors="replace")
            receipt.update(
                verdict="ERROR",
                error=str(detail)[-2000:],
                notes=[str(note) for note in getattr(exc, "__notes__", [])],
            )
        serialized = json.dumps(receipt, indent=2)
        with path.open("x", encoding="utf-8") as output:
            output.write(serialized)
        status = receipt.get("verdict")
        print(f"Startup {dispatch['id']}: {status}; receipt {path}", file=sys.stderr)
        if status == "PASS":
            self.last_pass = receipt["snapshot_sha256"]
        else:
            failure = HostStop(
                f"service startup {status}; inspect {path} for the isolated readiness result; "
                "repair the service entrypoint or verification infrastructure before review"
            )
            failure.startup_receipt = str(path)
            raise failure


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--planning-only", action="store_true", help="return after the planning join (default)"
    )
    mode.add_argument(
        "--drive-work", action="store_true", help="opt into the persistent writer and review pilot"
    )
    parser.add_argument(
        "--startup-contract", type=Path, help="external operator readiness contract"
    )
    parser.add_argument("--startup-image", help="immutable Docker image ID for service startup")
    parser.add_argument(
        "--recover-dispatch", metavar="ID", help="collect the original retained Codex writer"
    )
    parser.add_argument("--session", required=True)
    parser.add_argument("--platform", required=True, choices=("claude", "codex"))
    parser.add_argument("--repository", type=Path, default=Path.cwd())
    args = parser.parse_args()
    if bool(args.startup_contract) != bool(args.startup_image):
        parser.error("--startup-contract and --startup-image must be supplied together")
    if args.recover_dispatch and (
        not args.drive_work
        or args.platform != "codex"
        or not re.fullmatch(r"D[1-9]\d*", args.recover_dispatch)
    ):
        parser.error("--recover-dispatch requires Codex, --drive-work and an issued writer ID")
    root = args.repository.resolve()
    launcher = step_launcher(args.platform, root, args.session)

    def invoke(argv):
        proc = subprocess.run([*launcher, *argv], cwd=root, capture_output=True, text=True)
        if proc.returncode:
            raise HostStop(
                (proc.stderr or proc.stdout).strip()[-2000:] or f"launcher exit {proc.returncode}"
            )
        return proc.stdout.splitlines()

    shown_proposals = set()

    def step(argv):
        rows = [
            line.removeprefix("AL-STEP ") for line in invoke(argv) if line.startswith("AL-STEP ")
        ]
        if len(rows) != 1:
            raise HostStop("expected exactly one protected step stop")
        stop = json.loads(rows[0])
        proposals = [stop.get("repair_proposal")]
        proposals.extend(d.get("repair_proposal") for d in stop.get("dispatches", []))
        for proposal in proposals:
            if proposal and proposal not in shown_proposals:
                print(proposal, file=sys.stderr, flush=True)
                shown_proposals.add(proposal)
        return stop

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
        startup = (
            StartupCheck(root, args.startup_contract, args.startup_image)
            if args.startup_contract
            else None
        )
        host = native_host(args.platform, root, args.session)
        if args.platform == "codex":
            host.startup_policy = (
                {
                    "contract": str(startup.contract),
                    "sha256": hashlib.sha256(startup.raw).hexdigest(),
                    "image": startup.image,
                }
                if startup is not None
                else None
            )
        complete = host.complete
        if args.recover_dispatch:
            stop = step([])
            pending = stop.get("dispatches", [])
            if (
                stop.get("stop") != "DISPATCH"
                or len(pending) != 1
                or pending[0].get("id") != args.recover_dispatch
                or pending[0].get("classification") != "STANDARD"
                or pending[0].get("stage") != "writer"
                or pending[0].get("requires_supervision")
                or pending[0].get("delivery", {}).get("mode") != "native-final"
            ):
                raise HostStop("the requested retained STANDARD writer is not pending")
            if pending[0].get("resume"):
                raise HostStop(
                    f"Warm writer correction {args.recover_dispatch} is pending. "
                    "Delivery requires the original authenticated launcher. If it has exited, "
                    "settle outstanding work, reconcile the writer with evidence, and record "
                    "the handoff before continuing."
                )
            host.check_recovery_ready(pending[0])
            invoke(["--resume-writer", args.recover_dispatch])

            def complete(dispatch):
                if dispatch["id"] == args.recover_dispatch:
                    return host.complete(dispatch, recover=True)
                return host.complete(dispatch)
        else:
            stop = drive_plan(step, baseline, complete)
        if args.drive_work:
            def prepare(dispatch):
                if args.platform == "codex":
                    from codex_light_host import retains_writer

                    if retains_writer(dispatch):
                        try:
                            invoke(["--resume-writer", dispatch["id"]])
                        except HostStop as exc:
                            raise HostStop(
                                f"Stopped before launching or starting component checks in this invocation. "
                                f"Retained writer {dispatch['id']} needs a current passing local base smoke "
                                f"for its assigned paths. {exc}"
                            ) from exc

            stop = drive_work(
                step, complete, stop, component, startup,
                recovered_dispatch=args.recover_dispatch, prepare=prepare,
            )
    except (HostStop, ValueError, OSError, KeyError, TypeError) as exc:
        if emit_pending_host_dispatch(exc, session=args.session, repository=str(root)):
            return 1
        handback = getattr(exc, "startup_handback", None)
        if handback:
            print(
                json.dumps(
                    dict(
                        handback, session=args.session, repository=str(root), platform=args.platform
                    )
                )
            )
        print(f"STANDARD host stopped: {exc}", file=sys.stderr)
        return 1
    print("AL-STEP " + json.dumps(stop, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
