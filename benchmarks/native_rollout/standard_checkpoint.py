"""Run a trusted frozen STANDARD fixture writer with an overlapping verifier checkout."""

import argparse
import json
import os
import signal
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

PROVIDERS = {
    "user-listing-service": "tests/contract/test_assistant_connector_pact_provider.py",
    "user-profile-service": "tests/contract/test_pact_provider.py",
}
REQUIRED_AUTH_CASE = {
    "user-listing-service": "tests/component/listing/test_listing_page.py",
    "user-profile-service": "tests/component/assistant_connections/test_identity_provisioning.py",
}
ADDITIONAL_LISTING_CASE = "tests/component/listing/test_assistant_listing_access.py"


def dependency_input(name):
    path = Path(name)
    return (
        path.name
        in {
            "package.json",
            ".npmrc",
            ".pnpmfile.cjs",
            "pnpm-workspace.yaml",
            "pnpm-lock.yaml",
            "pyproject.toml",
            "uv.lock",
            "uv.toml",
        }
        or path.suffix in {".patch", ".tgz", ".whl"}
        or "patches" in path.parts
    )


def git(repo, *args):
    return subprocess.check_output(["git", "-C", repo, *args], text=True).strip()


def install(frozen, log):
    with log.open("wb") as stream:
        subprocess.run(
            ["pnpm", "install", "--offline", "--frozen-lockfile", "--ignore-scripts"],
            cwd=frozen,
            env={**os.environ, "CI": "true"},
            stdout=stream,
            stderr=subprocess.STDOUT,
            check=True,
            timeout=420,
        )


def prepare(source, frozen, base):
    start = time.monotonic()
    frozen.mkdir()
    git(frozen, "init", "-q")
    checkout(frozen, source, base)
    install(frozen, frozen.parent / "baseline-install.log")
    for service in PROVIDERS:
        cwd = frozen / "services" / service
        if cwd.is_dir():
            with (frozen.parent / (service + "-install.log")).open("wb") as stream:
                subprocess.run(
                    ["uv", "sync", "--offline", "--frozen", "--extra", "dev", "--no-install-local"],
                    cwd=cwd,
                    stdout=stream,
                    stderr=subprocess.STDOUT,
                    check=True,
                    timeout=420,
                )
    return start, time.monotonic()


def checkout(frozen, source, revision):
    git(frozen, "fetch", "-q", "--depth=1", str(source), revision)
    git(frozen, "checkout", "-q", "--detach", revision)
    if git(frozen, "rev-parse", "HEAD") != revision:
        raise ValueError("unexpected verifier revision")


def gates(frozen, changed):
    connector = frozen / "apps/assistant-connector"
    yield "connector-suite", connector, ["pnpm", "exec", "vitest", "run"]
    yield "connector-types", connector, ["pnpm", "type-check"]
    # Always execute the complete reference while selection is in shadow mode.
    for service, contract in PROVIDERS.items():
        prefix = f"services/{service}/"
        cwd = frozen / prefix
        pytest = ["uv", "run", "--offline", "--frozen", "--extra", "dev", "pytest", "-q"]
        yield service + "-provider", cwd, [*pytest, contract]
        # Always exercise the known authorization cases, including on consumer-only changes.
        components = {
            p[len(prefix) :]
            for p in changed
            if p.startswith(prefix + "tests/component/")
            and Path(p).match("test_*.py")
            and (frozen / p).is_file()
        }
        components.add(REQUIRED_AUTH_CASE[service])
        if service == "user-listing-service" and (
            (cwd / ADDITIONAL_LISTING_CASE).is_file() or prefix + ADDITIONAL_LISTING_CASE in changed
        ):
            components.add(ADDITIONAL_LISTING_CASE)
        yield service + "-component", cwd, [*pytest, *sorted(components)]


def run(args):
    source, out = args.repo.resolve(), args.output.resolve()
    if out.is_relative_to(source) or source.is_relative_to(out):
        raise ValueError("output must be outside the writer checkout")
    if git(source, "status", "--porcelain", "--untracked-files=normal"):
        raise ValueError("writer must start on a clean committed baseline")
    base = git(source, "rev-parse", "HEAD")
    out.mkdir(parents=True, exist_ok=False)
    frozen = out / "verify-repo"
    with ThreadPoolExecutor(max_workers=1) as pool:
        setup = pool.submit(prepare, source, frozen, base)
        start = time.monotonic()
        subprocess.run(args.writer, cwd=source, check=True)
        if git(source, "status", "--porcelain", "--untracked-files=normal"):
            raise ValueError("writer must freeze all changes before returning")
        revision = git(source, "rev-parse", "HEAD")
        subprocess.run(
            ["git", "-C", source, "merge-base", "--is-ancestor", base, revision], check=True
        )
        finished = time.monotonic()
        setup_start, setup_end = setup.result()
    paths = git(source, "diff", "--no-renames", "--name-only", base, revision).splitlines()
    if any(dependency_input(path) for path in paths):
        # A removed package can leave ignored files in a previously installed workspace.
        frozen = out / "candidate-repo"
        frozen.mkdir()
        git(frozen, "init", "-q")
    checkout(frozen, source, revision)
    install(frozen, out / "candidate-install.log")
    if git(frozen, "status", "--porcelain", "--untracked-files=normal"):
        raise ValueError("installation changed the frozen tree")
    env = {
        k: v
        for k, v in os.environ.items()
        if k
        not in {
            "AMBER_TEST_DATABASE_URL",
            "DATABASE_URL",
            "GOOGLE_APPLICATION_CREDENTIALS",
            "PGDATABASE",
            "PGHOST",
            "PGHOSTADDR",
            "PGPASSWORD",
            "PGUSER",
            "REDIS_URL",
        }
    }
    checks = {}
    for name, cwd, command in gates(frozen, paths):
        began = time.monotonic()
        with (out / (name + ".log")).open("wb") as log:
            with subprocess.Popen(
                command,
                cwd=cwd,
                env=env,
                stdout=log,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            ) as proc:
                try:
                    status = proc.wait(timeout=420)
                except subprocess.TimeoutExpired:
                    os.killpg(proc.pid, signal.SIGKILL)
                    proc.wait()
                    status = 124
        checks[name] = dict(exit_code=status, seconds=round(time.monotonic() - began, 3))
        if git(frozen, "rev-parse", "HEAD") != revision or git(
            frozen, "status", "--porcelain", "--untracked-files=normal"
        ):
            raise ValueError(f"{name} changed the frozen tree")
    planner = (
        Path(__file__).resolve().parents[2] / "plugins/myharness/scripts/native_provider_plan.py"
    )
    catalogue = Path(__file__).with_name("standard-providers.json")
    prediction = json.loads(
        subprocess.check_output(
            [
                sys.executable,
                planner,
                "--repo",
                source,
                "--base",
                base,
                "--candidate",
                revision,
                "--catalogue",
                catalogue,
            ]
        )
    )
    missed = [
        name
        for name, result in checks.items()
        if result["exit_code"]
        and any(
            name.startswith(provider + "-") and provider not in prediction["providers"]
            for provider in PROVIDERS
        )
    ]
    result = dict(
        base=base,
        commit=revision,
        checks=checks,
        reference_passed=all(check["exit_code"] == 0 for check in checks.values()),
        selection_qualified=False,  # Shadow plans never authorize skipping the reference.
        provider_plan=prediction,
        missed_provider_failures=missed,
        setup_seconds=setup_end - setup_start,
        overlap_seconds=max(0, min(finished, setup_end) - max(start, setup_start)),
        writer_seconds=finished - start,
        after_writer_seconds=time.monotonic() - finished,
    )
    (out / "checkpoint.json").write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps(result), flush=True)
    return int(any(check["exit_code"] for check in checks.values()))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("repo", "output"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("writer", nargs="+", help="writer command which commits before exiting")
    sys.exit(run(parser.parse_args()))
