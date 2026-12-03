"""Compare signed-in Codex routes on one public build and maintenance pair."""

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import tarfile
import time
from pathlib import Path

from checkpoint import BOUNDARY, HERE, contract
from prepare_ci import install

SCRIPTS = HERE.parents[2] / "plugins/myharness/scripts"
sys.path.insert(0, str(SCRIPTS))
import native_events as events  # noqa: E402


def git(repo, *args):
    return subprocess.check_output(
        [
            "git",
            "-C",
            str(repo),
            "-c",
            "user.name=Public trial",
            "-c",
            "user.email=fixture@localhost.invalid",
            *args,
        ],
        text=True,
    ).strip()


def save(path, value):
    with path.open("x") as stream:
        json.dump(value, stream, indent=2)


def writer(repo, directory, prompt, previous=None):
    thread = previous["threads"][0] if previous else None
    # Every arm gets the same model, tools, task and fresh writer session, including repairs.
    args = [
        "codex",
        "-a",
        "never",
        "exec",
        "--ignore-user-config",
        "-s",
        "workspace-write",
        "--json",
        "-m",
        "gpt-6.2-sol",
        "-c",
        'model_reasoning_effort="medium"',
        "-c",
        'forced_login_method="chatgpt"',
        "-c",
        'web_search="disabled"',
        "--disable",
        "plugins",
        "--disable",
        "apps",
        "--disable",
        "multi_agent",
        "--disable",
        "multi_agent_v2",
        "-",
    ]
    if thread:
        args[-1:] = ["resume", thread, "-"]
    env = {
        k: v
        for k, v in os.environ.items()
        if k not in {"OPENAI_API_KEY", "CODEX_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_API_KEY"}
    }
    start = time.time()
    with (directory / "native.jsonl").open("x") as out, (directory / "stderr").open("x") as err:
        proc = subprocess.run(
            args, cwd=repo, env=env, input=prompt, text=True, stdout=out, stderr=err, timeout=600
        )
    data = [json.loads(s) for s in (directory / "native.jsonl").read_text().splitlines()]
    threads = [e["thread_id"] for e in data if e["type"] == "thread.started"]
    usage = [e["usage"] for e in data if e["type"] == "turn.completed"]
    meta = {
        "start": start,
        "end": time.time(),
        "exit": proc.returncode,
        "threads": threads,
        "usage": usage,
        "prompt_sha256": hashlib.sha256(prompt.encode()).hexdigest(),
    }
    if len(usage) == 1 and (not thread or threads == [thread]):
        prior = previous["usage"][0] if previous else {}
        meta["turn_usage"] = {key: value - prior.get(key, 0) for key, value in usage[0].items()}
    save(directory / "writer.json", meta)
    if proc.returncode or len(threads) != 1 or len(usage) != 1 or (thread and threads != [thread]):
        raise ValueError("writer interrupted; retain this measured attempt")
    if any(n < 0 for n in meta["turn_usage"].values()):
        raise ValueError("resumed writer usage moved backwards")
    return meta


def listing_baseline(repo, out, base):
    """Run the public checks on the frozen starting product and retain the actual failure."""
    result = subprocess.run(
        [sys.executable, "-B", str(HERE / "replay_access.py"), str(repo)],
        capture_output=True,
        text=True,
        timeout=90,
    )
    receipt = json.loads(result.stdout)
    save(out / "baseline.json", {"base": base, **receipt})
    log = receipt["log"].splitlines()
    expected = "test_unknown_positive_listing_id_has_the_required_json_error"
    failures = [line.rsplit("::", 1)[-1] for line in log if line.startswith("FAILED ")]
    correct_counts = log and re.fullmatch(r"1 failed, 21 passed in [0-9.]+s", log[-1])
    if (
        result.returncode != 1
        or receipt["exit"] != 1
        or failures != [expected]
        or not correct_counts
        or any(line.startswith("ERROR ") for line in log)
    ):
        raise ValueError("unexpected frozen listing baseline; inspect baseline.json")
    detail = " ".join(line[1:].strip() for line in log if line.startswith(("> ", "E ")))
    return f"Frozen baseline: {expected} failed. Pytest reported {detail[:300]}."


def record_approval(out, stage, count, approval, start, attempt, head, base, grader, suite):
    end = time.time()
    save(
        out / "approval.json",
        {
            "approval": approval,
            "start": start,
            "end": end,
            "seconds": end - start,
            "attempts": attempt,
            "candidate": head,
            "base": base,
            "external": json.loads(grader.stdout)["log"].strip().splitlines()[-1],
            "suite": suite.stdout.strip().splitlines()[-1],
        },
    )
    print(stage, count, approval["status"], round(end - start, 2), flush=True)


def checkpoint_input(repo, paths, stage, attempt, d, policy):
    sources = set(paths) | {"service.py", "inventory/__init__.py"}
    sources.update(git(repo, "ls-files", "tests").splitlines())
    c = d / "contract.json"
    save(c, contract(stage, sources, policy))
    task = f"{stage}-{attempt}"
    return c, task


def phase(repo, out, stage, count, image, previous=None, continuous=False):
    out.mkdir()
    start = time.time()
    install(repo, stage)
    git(repo, "add", "--", "operator_checks", ".gitlab-ci.yml", "AGENTS.md")
    git(repo, "commit", "-qm", "Install operator's " + stage + " contract")
    base = git(repo, "rev-parse", "HEAD")
    protected = [
        "AGENTS.md",
        ".gitlab-ci.yml",
        "operator_checks",
        "inventory",
        "test_original_public.py",
    ]
    prompt = (HERE / "build-spec.md").read_text()
    if stage == "maintenance":
        prompt += "\n" + (HERE / "maintenance-spec.md").read_text() + "\n" + BOUNDARY
    if stage == "listing-repair":
        prompt = (HERE / "listing-repair-spec.md").read_text()
        prompt += "\n" + listing_baseline(repo, out, base)
        prompt += (
            "\nSource: service.py, create_app.local_listing. "
            "Existing client and session helpers: tests/test_public_access.py.\n"
        )
    if previous and stage == "maintenance":
        prompt = (HERE / "maintenance-spec.md").read_text() + "\n" + BOUNDARY
    if stage == "listing-repair":
        # Both routes own the identical delivered-test red/green replay before approval.
        brief = (SCRIPTS / "native_regression_handoff.md").read_text()
        prompt += f"\n{brief}\nUse {sys.executable} -B -m pytest -q tests for local feedback.\n"
    else:
        prompt += (
            "\nWork directly as the single writer in this public synthetic checkout. "
            "The operator owns operator_checks, CI, grading and publication. "
            f"Run the delivered and owner tests using {sys.executable} -B -m pytest -q.\n"
        )
    if count == "active" and stage in {"build", "maintenance"}:
        prompt += "\n" + (SCRIPTS / "native_shared_state_handoff.md").read_text()
    prompt += "Follow this fixture's AGENTS.md. Work locally. Leave Git metadata to the operator.\n"
    feedback = ""
    operator_head = base
    for attempt in range(1, 5):
        d = out / str(attempt)
        d.mkdir()
        message = feedback if previous and feedback else prompt + feedback
        meta = writer(repo, d, message, previous)
        if continuous:
            previous = meta
        if git(repo, "rev-parse", "HEAD") != operator_head:
            raise ValueError("writer changed the operator commit")
        if git(repo, "diff", "--name-only", base, "--", *protected) or git(
            repo, "status", "--porcelain", "--", *protected
        ):
            raise ValueError("writer modified an owner-controlled input")
        git(repo, "add", "-A")
        paths = git(repo, "diff", "--cached", "--name-only", base).splitlines()
        permitted = {"service.py", "requirements.txt", "pytest.ini", "pyproject.toml", "README.md"}
        if stage == "listing-repair":
            permitted = {"service.py"}
        if any(p not in permitted and not p.startswith("tests/") for p in paths):
            raise ValueError("candidate contains a change outside writer ownership")
        git(repo, "commit", "--allow-empty", "-qm", "Freeze writer candidate")
        head = git(repo, "rev-parse", "HEAD")
        operator_head = head
        # No model or mutable checkout supplies the authoritative behavioral verdict.
        grader = subprocess.run(
            [
                sys.executable,
                "-B",
                str(HERE / "replay_access.py"),
                str(repo),
                *(["--maintenance"] if stage == "maintenance" else []),
                *(["--listing-repair"] if stage == "listing-repair" else []),
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        (d / "external.json").write_text(grader.stdout)
        suite = subprocess.run(
            [sys.executable, "-B", "-m", "pytest", "-q", "-p", "no:cacheprovider"],
            cwd=repo,
            capture_output=True,
            text=True,
            timeout=90,
        )
        (d / "suite.log").write_text(suite.stdout + suite.stderr)
        common_end = time.time()
        save(
            d / "ordinary.json",
            {"end": common_end, "external_exit": grader.returncode, "suite_exit": suite.returncode},
        )
        if git(repo, "rev-parse", "HEAD") != head or git(repo, "status", "--porcelain"):
            raise ValueError("candidate changed during verification")
        if count == "active" and not (grader.returncode or suite.returncode):
            # Capture when this exact writer output earned ordinary direct approval.
            save(d / "direct-approval.json", {"candidate": head, "end": time.time()})
            c, task = checkpoint_input(repo, paths, stage, attempt, d, "adaptive")
            completed = events.finish(repo, task, base, head, c, image, "codex-cli", 150)
            live = events.live_status(repo, events.directory(repo, task))
            save(d / "verification.json", live)
            if completed["status"] == "APPROVED":
                record_approval(
                    out, stage, count, completed, start, attempt, head, base, grader, suite
                )
                return previous
            save(d / "refused.json", {"status": "REFUSED", "checkpoint": live["status"]})
            if live["status"] not in {"FAIL", "BLOCK"}:
                raise ValueError(f"checkpoint incomplete: {live['status']}")
            feedback = (
                "\nCorrect this checkpoint failure: "
                + json.dumps(live.get("review") or live["receipt"])[:5000]
            )
            continue
        if count in (0, "active"):
            live = {"status": "FAIL" if grader.returncode or suite.returncode else "PASS"}
        else:
            c, task = checkpoint_input(repo, paths, stage, attempt, d, count)
            state = events.enqueue(repo, task, base, head, c, image, [])
            generation = state["generation"]
            folder = events.directory(repo, task)
            events.work(repo, task)
            live = events.live_status(repo, folder)
            save(d / "verification.json", live)
        if grader.returncode or suite.returncode or live["status"] in {"FAIL", "BLOCK"}:
            if count not in (0, "active") and (grader.returncode or live["status"] == "FAIL"):
                try:
                    events.accept(repo, folder, generation)
                except ValueError:
                    pass
                else:
                    raise ValueError("native approval disagrees with a mandatory failing oracle")
            save(
                d / "refused.json",
                {
                    "status": "REFUSED",
                    "external_exit": grader.returncode,
                    "suite_exit": suite.returncode,
                    "checkpoint": live["status"],
                },
            )
            feedback = (
                "\nFix this candidate's observed failure and rerun. "
                + json.loads(grader.stdout)["log"][-4500:]
                + suite.stdout[-1400:]
            )
            if not (grader.returncode or suite.returncode):
                feedback += str([(x["name"], x["outcome"]) for x in live["receipt"]["cases"]])
            continue
        if live["status"] not in {"PASS", "REVIEW_REQUIRED"}:
            cause = live.get("receipt", {}).get("error") or live["status"]
            raise ValueError(f"checkpoint could not verify the frozen operator contract: {cause}")
        reviews = (
            int(bool(live["receipt"]["uncovered_requirements"])) if count == "adaptive" else count
        )
        if live["status"] != ("REVIEW_REQUIRED" if reviews else "PASS"):
            raise ValueError("checkpoint failed: " + str(live)[:500])
        for number in range(1, reviews + 1):
            review_start = time.time()
            live = events.review(repo, task, generation, "codex-cli", 150)
            save(
                d / f"review-{number}.json",
                {
                    "start": review_start,
                    "end": time.time(),
                    "review": live.get("review"),
                    "status": live["status"],
                },
            )
            if live["review"]["result"] != "PASS":
                if live["review"]["result"] != "BLOCK":
                    raise ValueError("review unavailable; retain measured attempt")
                feedback = (
                    "\nRepair the independent review finding and rerun the tests.\n"
                    + live["review"]["summary"]
                )
                break
        if live["status"] == "BLOCK":
            save(d / "refused.json", {"status": "REFUSED", "review": live["review"]})
            continue
        approval = (
            events.accept(repo, folder, generation)
            if count
            else {
                "status": "APPROVED",
                "scope": "ordinary direct public and delivered test gates",
                "candidate": head,
            }
        )
        record_approval(out, stage, count, approval, start, attempt, head, base, grader, suite)
        return previous
    raise ValueError("four measured attempts without approval")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--reviews", type=int, choices=[0, 1, 2])
    mode.add_argument("--route", choices=["direct", "adaptive", "active"])
    parser.add_argument("--image", required=True)
    parser.add_argument("--listing-repair", action="store_true")
    a = parser.parse_args()
    out = a.out.resolve()
    launch = time.time()
    out.mkdir(mode=0o700, parents=True, exist_ok=False)
    os.environ["MYHARNESS_NATIVE_STATE"] = str(out / "state")
    os.environ["PYTHONDONTWRITEBYTECODE"] = "1"
    os.environ["PYTEST_DISABLE_PLUGIN_AUTOLOAD"] = "1"
    archive = HERE.parent / "public-access-v98-replay-2026-12-03.tar.gz"
    prefix = "seed/"
    expected_tree = "00d3ad3738df8222e0f9b44dfc8e1178b7358381"
    if a.listing_repair:
        archive = HERE.parent / "public-access-native-reviews-replay-2026-12-03.tar.gz"
        prefix = "wave1-direct/build/"
        expected_tree = "80b529103cd68daa83ac37a318783e338ebe5f4c"
    with tarfile.open(archive) as tar:
        for member in tar.getmembers():
            if member.isfile() and member.name.startswith(prefix):
                tar.extract(
                    member.replace(name="seed/" + member.name[len(prefix) :]), out, filter="data"
                )
    repo = out / "seed"
    git(repo, "init", "-q")
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "Frozen public seed")
    if git(repo, "rev-parse", "HEAD^{tree}") != expected_tree:
        raise ValueError("incorrect starting product")
    count = (0 if a.route == "direct" else a.route) if a.route else a.reviews
    save(out / "setup.json", {"start": launch, "end": time.time()})
    previous = None
    stages = ("listing-repair",) if a.listing_repair else ("build", "maintenance")
    for stage in stages:
        previous = phase(repo, out / stage, stage, count, a.image, previous, bool(a.route))


if __name__ == "__main__":
    main()
