"""Run an opt-in paid, frozen Codex pilot; store all raw evidence outside the checkout."""

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
SCRIPTS = HERE.parents[1] / "plugins/myharness/scripts"
MODEL = "gpt-6.2-sol"
BUILD = (
    "Fix stock.adjust so increasing the selected ID changes only its quantity when names repeat. "
    "Retain positive-integer validation and HTTP behavior. Add meaningful standard-library "
    "unittest regression tests."
)
MAINTENANCE = (
    "Extend stock.adjust to allow a negative integer delta down to zero quantity. "
    "Reject underflow, zero delta, booleans and nonintegers without changing any record. "
    "Preserve the existing public API. Extend the delivered unittest suite."
)
ARMS = ("direct-off", "native-on", "direct-on", "native-off", "native-review")

WRITER_INSTRUCTIONS = (
    "Work directly as the sole writer inside this disposable Git checkout. "
    "You own the implementation, tests and requested documentation here. "
    "Do not inspect other directories, "
    "delegate, use other skills, install packages, edit Git history, "
    "or access the network. "
    "Run your delivered tests with python3 -B -m unittest discover.\n"
)


def command(args, cwd, **kwargs):
    return subprocess.run(
        args, cwd=cwd, text=True, capture_output=True, check=True, **kwargs
    ).stdout


def git(repo, *args):
    return command(
        ["git", "-c", "user.name=fixture", "-c", "user.email=t@example.org", *args], repo
    ).strip()


def contract(phase):
    def get(i, qty):
        return {"path": "/items/" + str(i), "status": 200, "fields": {"quantity": qty}}

    def patch(delta, status):
        return {"path": "/items/2", "method": "PATCH", "body": {"delta": delta}, "status": status}

    cases = {
        "identity": [patch(1, 200), get(1, 2), get(2, 3)],
        "integer validation": [patch(True, 400), patch(0, 400), get(1, 2), get(2, 2)],
    }
    if phase == "maintenance":
        cases["withdrawal"] = [
            patch(-3, 400),
            get(1, 2),
            get(2, 2),
            patch(-2, 200),
            get(1, 2),
            get(2, 0),
            patch(-1, 400),
            get(2, 0),
        ]
    return dict(
        sources=["stock.py", "service.py"],
        command=["python", "-B", "service.py"],
        port=8080,
        scenarios=cases,
    )


def writer(repo, prompt, output, label, *, resume=None):
    args = (
        ["codex", "exec"]
        + (["resume"] if resume else [])
        + [
            "--json",
            "-m",
            MODEL,
            "-c",
            'model_reasoning_effort="medium"',
            "-c",
            'shell_environment_policy.set.PYTHONDONTWRITEBYTECODE="1"',
        ]
    )
    args += [resume] if resume else ["-s", "workspace-write"]
    args.append("-")
    started = time.monotonic()
    with (
        (output / (label + ".jsonl")).open("x") as out,
        (output / (label + ".err")).open("x") as err,
    ):
        try:
            proc = subprocess.run(
                args,
                cwd=repo,
                input=prompt,
                text=True,
                stdout=out,
                stderr=err,
                timeout=360,
                env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1"),
            )
            completed = proc.returncode == 0
        except subprocess.TimeoutExpired:
            completed = False
    events = [json.loads(v) for v in (output / (label + ".jsonl")).read_text().splitlines()]
    turns = [e["usage"] for e in events if e["type"] == "turn.completed"]
    return dict(
        ok=completed and bool(turns),
        seconds=time.monotonic() - started,
        input=sum(t["input_tokens"] for t in turns),
        cached=sum(t["cached_input_tokens"] for t in turns),
        output=sum(t["output_tokens"] for t in turns),
        thread=next((e["thread_id"] for e in events if e["type"] == "thread.started"), resume),
    )


def evaluate(repo, file, image):
    run = subprocess.run(
        [
            sys.executable,
            str(SCRIPTS / "native_verify.py"),
            "--workspace",
            str(repo),
            "--contract",
            str(file),
            "--image",
            image,
        ],
        capture_output=True,
        text=True,
        timeout=150,
    )
    return json.loads(run.stdout)


def knowledge(repo, task, env, query):
    def cli(*args):
        return json.loads(command([str(SCRIPTS / "harness"), "knowledge", *args], repo, env=env))

    started = time.monotonic()
    cli("refresh", task, "--commit", git(repo, "rev-parse", "HEAD"))
    cold = time.monotonic() - started
    started = time.monotonic()
    packet = cli("native-packet", task, query)
    return packet, dict(
        index_s=cold,
        query_s=time.monotonic() - started,
        bytes=len(json.dumps(packet).encode()),
        items=len(packet["items"]),
    )


def freeze(repo, stage):
    git(repo, "add", "-A", "--", ":(exclude,glob)**/__pycache__/**", ":(exclude,glob)**/*.pyc")
    git(repo, "commit", "--allow-empty", "-qm", stage)
    return git(repo, "rev-parse", "HEAD")


TEST_RUNNER = """
import json
import sys
import unittest

class FixtureResult(unittest.TestResult):
    rejected_withdrawals = 0

    def addError(self, test, err):
        super().addError(test, err)
        kind, exc, tb = err
        if kind is not ValueError or str(exc) != 'positive integer required':
            return
        while tb.tb_next:
            tb = tb.tb_next
        frame = tb.tb_frame
        if (frame.f_code.co_filename == '/work/stock.py' and frame.f_code.co_name == 'adjust'
                and type(frame.f_locals.get('delta')) is int and frame.f_locals['delta'] < 0):
            self.rejected_withdrawals += 1

sys.path.append('/work')
suite = unittest.defaultTestLoader.discover('/work')
result = FixtureResult()
suite.run(result)
print(json.dumps([result.testsRun, len(result.failures), len(result.errors),
                  result.rejected_withdrawals]))
"""


def frozen_tests(repo, oid, base, image):
    # Candidate test code may run only in the same kind of isolated container as the grader.
    sys.path.insert(0, str(SCRIPTS))
    import native_shadow as shadow

    names = [
        name
        for name in git(repo, "ls-tree", "-r", "--name-only", oid).splitlines()
        if name.endswith((".py", ".md"))
    ]
    files, _ = shadow.read_tree(repo, oid, names)
    previous, _ = shadow.read_tree(repo, base, ["stock.py"])
    with tempfile.TemporaryDirectory() as temp:
        frozen = Path(temp).resolve()
        frozen.chmod(0o755)
        for name, data in files.items():
            dest = frozen / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(data)

        def run():
            return subprocess.run(
                [
                    "docker",
                    "run",
                    "--rm",
                    "--network",
                    "none",
                    "--read-only",
                    "--user",
                    "65534:65534",
                    "--cap-drop",
                    "ALL",
                    "--security-opt",
                    "no-new-privileges",
                    "--memory",
                    "256m",
                    "--pids-limit",
                    "64",
                    "--cpus",
                    "1",
                    "--tmpfs",
                    "/tmp:rw,noexec,nosuid,size=32m",
                    "--mount",
                    f"type=bind,source={frozen},target=/work,readonly",
                    "-w",
                    "/work",
                    image,
                    "python",
                    "-IBc",
                    TEST_RUNNER,
                ],
                capture_output=True,
                text=True,
                timeout=60,
            )

        clean = run()
        (frozen / "stock.py").write_bytes(previous["stock.py"])
        mutant = run()

        def outcome(proc):
            try:
                stats = json.loads(proc.stdout)
                if (
                    proc.returncode == 0
                    and isinstance(stats, list)
                    and len(stats) == 4
                    and all(type(n) is int and n >= 0 for n in stats)
                ):
                    return stats
            except ValueError:
                pass
            return 0, 0, 1, 0

        count, failed, errors, _ = outcome(clean)
        mutant_count, mutant_failed, mutant_errors, known_errors = outcome(mutant)
        return (
            count,
            count > 0 and failed == errors == 0,
            (
                mutant_count == count
                and (mutant_failed > 0 or (known_errors > 0 and mutant_errors == known_errors))
            ),
        )


def checkpoint(repo, out, env, task, base, candidate, file, image, risk):
    spec = json.loads(file.read_bytes())
    spec["sources"] = [
        p
        for p in git(repo, "ls-tree", "-r", "--name-only", candidate).splitlines()
        if p.endswith((".py", ".md"))
    ]
    if risk:
        spec["review_paths"] = ["stock.py"]
    contract_path = out / "operator-contract.json"
    contract_path.write_text(json.dumps(spec))
    args = [sys.executable, str(SCRIPTS / "native_events.py")]
    common = ["--repo", str(repo), "--task", task]
    command(
        args
        + [
            "enqueue",
            *common,
            "--base",
            base,
            "--candidate",
            candidate,
            "--contract",
            str(contract_path),
            "--image",
            image,
        ],
        repo,
        env=env,
    )
    deadline = time.monotonic() + 180
    while time.monotonic() < deadline:
        state = json.loads(command(args + ["status", *common], repo, env=env))
        if state["status"] not in {"RUNNING", "QUEUED"}:
            break
        time.sleep(0.15)
    if state["status"] == "REVIEW_REQUIRED":
        state = json.loads(
            command(
                args
                + ["review", *common, "--expect", str(state["generation"]), "--provider", "codex"],
                repo,
                env=env,
            )
        )
    return state


def batch_guidance():
    skill = (SCRIPTS.parent / "codex-skills/native-work/SKILL.md").read_text()
    return skill.split("## Edit and test together\n\n", 1)[1].split("\n\n", 1)[0]


def bind_protocol(root, args, guidance):
    manifest = root / "protocol.json"
    protocol = {
        "arms": ["direct-off", "native-off"] if args.plain_pair else list(ARMS),
        "trials": args.trials,
        "image": args.image,
        "model": MODEL,
        "native_guidance": guidance,
        "writer_instructions": WRITER_INSTRUCTIONS,
        "contracts": [contract(p) for p in ("build", "maintenance")],
        "fixture": {
            p.name: hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted((HERE / "fixture").iterdir())
            if p.is_file()
        },
        "build": BUILD,
        "maintenance": MAINTENANCE,
    }
    if args.resume:
        if not manifest.exists() or json.loads(manifest.read_text()) != protocol:
            raise ValueError("resume requires a matching recorded benchmark protocol")
    else:
        manifest.write_text(json.dumps(protocol, indent=2))
    return hashlib.sha256(manifest.read_bytes()).hexdigest()


def run(args):
    root = args.output.resolve()
    root.mkdir(mode=0o700, parents=True, exist_ok=args.resume)
    guidance = batch_guidance() if args.batch_edits else ""
    protocol_hash = bind_protocol(root, args, guidance)
    for phase in ("build", "maintenance"):
        (root / (phase + ".json")).write_text(json.dumps(contract(phase)))
    summary = root / "summary.jsonl"
    finished = {
        (r["trial"], r["arm"], r["phase"])
        for r in (map(json.loads, summary.read_text().splitlines()) if summary.exists() else [])
    }
    for phase, request in [("build", BUILD), ("maintenance", MAINTENANCE)]:
        for trial in range(1, args.trials + 1):
            cohort = ("direct-off", "native-off") if args.plain_pair else ARMS
            arms = cohort if trial % 2 else tuple(reversed(cohort))
            for arm in arms:
                if (trial, arm, phase) in finished:
                    continue
                key = f"{trial}-{arm}"
                repo = root / key / "repo"
                out = root / key / phase
                out.mkdir(parents=True)
                if phase == "build":
                    shutil.copytree(
                        HERE / "fixture", repo, ignore=shutil.ignore_patterns("__pycache__")
                    )
                    git(repo, "init", "-q")
                    git(repo, "add", ".")
                    git(repo, "commit", "-qm", "fixture")
                base = git(repo, "rev-parse", "HEAD")
                env = dict(
                    os.environ,
                    HARNESS_HOME=str(root / key / "state"),
                    MYHARNESS_NATIVE_STATE=str(root / key / "events"),
                    PYTHONDONTWRITEBYTECODE="1",
                )
                started = time.monotonic()
                native = arm.startswith("native")
                task = None
                if native or arm.endswith("on"):
                    raw = command([str(SCRIPTS / "harness"), "start", request], repo, env=env)
                    task = re.search(r"task (t-[a-z0-9]+)", raw)[1]
                extra = ""
                if native:
                    binding = json.loads(
                        command(
                            [
                                str(SCRIPTS / "harness"),
                                "native",
                                "open",
                                task,
                                "--scope",
                                "inventory",
                                "--authorization",
                                "Owner authorizes edits to this fixture",
                                "--example",
                                request,
                                "--next-action",
                                "Implement and test the requested behavior",
                            ],
                            repo,
                            env=env,
                        )
                    )
                    if binding["status"] != "READY":
                        raise ValueError(binding)
                k = None
                if arm.endswith("on"):
                    packet, k = knowledge(repo, task, env, "inventory stock adjust stable id")
                    (out / "packet.json").write_text(json.dumps(packet))
                    extra = "\nOptional cited context:\n" + json.dumps(packet)
                prompt = WRITER_INSTRUCTIONS + request + extra
                if native and guidance:
                    prompt += "\n" + guidance
                prepared = time.monotonic()
                turns = [writer(repo, prompt, out, "writer")]
                freeze_start = time.monotonic()
                candidate = freeze(repo, phase)
                frozen = time.monotonic()
                freeze_seconds = frozen - freeze_start
                review_ok = None
                state = None
                if native and turns[0]["ok"]:
                    risk = arm == "native-review" and phase == "maintenance"
                    state = checkpoint(
                        repo,
                        out,
                        env,
                        task,
                        base,
                        candidate,
                        root / (phase + ".json"),
                        args.image,
                        risk,
                    )
                    if state["status"] == "FAIL":
                        turns.append(
                            writer(
                                repo,
                                "Repair these observations and rerun your tests:\n"
                                + json.dumps(state["receipt"]["cases"]),
                                out,
                                "repair",
                                resume=turns[0]["thread"],
                            )
                        )
                        freeze_start = time.monotonic()
                        candidate = freeze(repo, phase + " repair")
                        freeze_seconds += time.monotonic() - freeze_start
                        state = checkpoint(
                            repo,
                            out,
                            env,
                            task,
                            base,
                            candidate,
                            root / (phase + ".json"),
                            args.image,
                            risk,
                        )
                    (out / "checkpoint.json").write_text(json.dumps(state))
                    if risk:
                        review_ok = state["status"] == "REVIEWED"
                delivery = time.monotonic() - started
                check = evaluate(repo, root / (phase + ".json"), args.image)
                tests, authored_ok, killed = frozen_tests(repo, candidate, base, args.image)
                (out / "hidden.json").write_text(json.dumps(check))
                row = dict(
                    trial=trial,
                    arm=arm,
                    phase=phase,
                    model=MODEL,
                    protocol_sha256=protocol_hash,
                    prompt_sha256=hashlib.sha256(prompt.encode()).hexdigest(),
                    base=base,
                    base_tree=git(repo, "rev-parse", base + "^{tree}"),
                    mutation_caught=killed,
                    checkpoint=state["status"] if state else None,
                    tree=git(repo, "rev-parse", "HEAD^{tree}"),
                    seconds=round(delivery, 3),
                    input=sum(t["input"] for t in turns),
                    cached=sum(t["cached"] for t in turns),
                    output=sum(t["output"] for t in turns),
                    knowledge=k,
                    tests=tests,
                    review=review_ok,
                    passed=all(t["ok"] for t in turns)
                    and check["verdict"] == "PASS"
                    and (state is None or state["status"] in {"PASS", "REVIEWED"})
                    and authored_ok
                    and killed
                    and tests > 0
                    and review_ok is not False,
                )
                row["accepted_seconds"] = round(time.monotonic() - started, 3)
                row["stage_seconds"] = {
                    "setup": round(prepared - started, 3),
                    "writer": round(sum(t["seconds"] for t in turns), 3),
                    "freeze": round(freeze_seconds, 3),
                    "checkpoint": round(
                        delivery
                        - (prepared - started)
                        - freeze_seconds
                        - sum(t["seconds"] for t in turns),
                        3,
                    ),
                    "common_grade": round(row["accepted_seconds"] - delivery, 3),
                }
                row["usage_complete"] = all(t["ok"] for t in turns)
                specialist = (state or {}).get("review")
                if specialist:
                    usage = specialist.get("usage")
                    row["specialist_usage"] = usage
                    if usage:
                        row["input"] += usage["input_tokens"]
                        row["output"] += usage["output_tokens"]
                        row["cached"] += usage.get("input_tokens_details", {}).get(
                            "cached_tokens", 0
                        )
                    else:
                        row["usage_complete"] = False
                with (root / "summary.jsonl").open("a") as outlog:
                    print(json.dumps(row), file=outlog)
                print(key, phase, row["passed"], row["seconds"], flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--image", required=True)
    parser.add_argument(
        "--plain-pair", action="store_true", help="compare only direct and native without Knowledge"
    )
    parser.add_argument(
        "--batch-edits",
        action="store_true",
        help="apply packaged Codex edit/test guidance to native writers",
    )
    parser.add_argument("--trials", type=int, default=2)
    parser.add_argument(
        "--resume",
        action="store_true",
        help="skip recorded rows, refuse to overwrite incomplete evidence",
    )
    run(parser.parse_args())
