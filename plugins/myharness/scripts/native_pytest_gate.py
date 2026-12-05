"""Run operator-pinned pytest checks against a frozen source snapshot in the verifier image."""

import hashlib
import json
import re
import uuid
from pathlib import Path

# Only the summary crosses the container boundary. Test output is bounded by the disposable tmpfs.
RUN = """
import json, os, sys
import pytest
class Count:
    def __init__(self):
        self.passed = self.skipped = 0
        self.observed = set()
        self.observed_bytes = 0
        self.truncated = False
    def pytest_runtest_makereport(self, item, call):
        if (witness and call.when == 'call' and call.excinfo is not None
                and call.excinfo.errisinstance(AssertionError) and len(failed) < 16
                and len(item.nodeid.encode()) <= 512):
            failed.add(item.nodeid)
    def pytest_runtest_logreport(self, report):
        xfailed = hasattr(report, 'wasxfail')
        if report.when == "call" and report.passed and not xfailed:
            if wanted is None and report.nodeid not in self.observed:
                size = len(json.dumps(report.nodeid)) + 2
                if size > 512 or self.observed_bytes + size > 16384:
                    self.truncated = True
                else:
                    self.observed_bytes += size
                    self.observed.add(report.nodeid)
            elif wanted is not None and report.nodeid in wanted:
                self.observed.add(report.nodeid)
        self.passed += int(report.when == 'call' and report.passed and not xfailed)
        self.skipped += int(report.skipped or hasattr(report, 'wasxfail'))
selection = json.loads(sys.argv[1])
wanted = None if selection is None else set(selection)
witness = len(sys.argv) > 2
failed = set()
counts = Count()
sys.path.insert(0, '/work')
output = os.dup(1)
with open('/tmp/test.log','w') as log:
    os.dup2(log.fileno(),1)
    os.dup2(log.fileno(),2)
    result = int(pytest.main(['-q','--disable-warnings','-p','no:cacheprovider','-c','/dev/null',
                              '--rootdir=/oracle','--confcutdir','/oracle','/oracle'],
                             plugins=[counts]))
    sys.stdout.flush()
with os.fdopen(output, 'w') as stream:
    summary = dict(exit=result, passed=counts.passed, skipped=counts.skipped)
    if witness:
        summary["assertion_failures"] = sorted(failed)
    if wanted is None:
        summary['python_version'] = '.'.join(map(str, sys.version_info[:3]))
        summary['delivered_checks'] = sorted(counts.observed)
        summary['delivered_checks_complete'] = not counts.truncated
    if wanted:
        summary['passed_checks'] = sorted(counts.observed)
    print(json.dumps(summary),file=stream)
"""


def validate(policy):
    if (
        not isinstance(policy, dict)
        or set(policy) - {"files", "expected_passes", "important_requirements"}
        or not {"files", "expected_passes"} <= policy.keys()
    ):
        raise ValueError("invalid pinned pytest policy")
    files = policy["files"]
    if (
        type(policy["expected_passes"]) is not int
        or policy["expected_passes"] < 1
        or not isinstance(files, dict)
        or not 1 <= len(files) <= 128
    ):
        raise ValueError("pytest requires pinned files and a positive expected pass count")
    for path, digest in files.items():
        parts = path.split("/")
        if (
            len(parts) < 2
            or not all(re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]*", p) for p in parts)
            or not isinstance(digest, str)
            or not re.fullmatch(r"[a-f0-9]{64}", digest)
        ):
            raise ValueError("invalid pinned pytest source")
    if len({Path(p).parent for p in files}) != 1:
        raise ValueError("operator pytest files must share a directory")

    if "important_requirements" in policy:
        mapping = policy["important_requirements"]
        if not isinstance(mapping, dict) or not 1 <= len(mapping) <= 128:
            raise ValueError("declare the important requirements for adaptive review")
        for requirement, checks in mapping.items():
            if (
                not isinstance(requirement, str)
                or not requirement.strip()
                or len(requirement) > 1024
                or not isinstance(checks, list)
                or len(checks) > 128
                or any(
                    not isinstance(c, str) or "::" not in c or not 1 <= len(c) <= 512
                    for c in checks
                )
            ):
                raise ValueError("invalid requirement or pytest node ID")
        if len(json.dumps(sorted(selected_checks(policy)) if policy else []).encode()) > 32768:
            raise ValueError("requirement test mapping exceeds checkpoint budget")


def selected_checks(policy):
    return {node for checks in policy.get("important_requirements", {}).values() for node in checks}


def review_gaps(policy, result):
    """Only operator-mapped tests observed passing in the pinned suite count."""
    mapped = policy.get("important_requirements", {})
    wanted = selected_checks(policy)
    observed = result.get("passed_checks", [])
    if (
        ("passed_checks" in result) != bool(wanted)
        or not isinstance(observed, list)
        or any(not isinstance(s, str) or s not in wanted for s in observed)
        or len(set(observed)) != len(observed)
    ):
        raise ValueError("invalid pinned pytest coverage receipt")
    return sorted(req for req, nodes in mapped.items() if not nodes or set(nodes) - set(observed))


def run(repo, base, candidate, frozen, destination, policy, image):
    import native_shadow

    validate(policy)
    paths = list(policy["files"])
    original, _ = native_shadow.read_tree(repo, base, paths)
    current, _ = native_shadow.read_tree(repo, candidate, paths)
    if {p: hashlib.sha256(b).hexdigest() for p, b in original.items()} != policy[
        "files"
    ] or original != current:
        raise ValueError("pinned pytest suite differs from the operator contract or accepted base")
    destination.mkdir(mode=0o755)
    for path, data in original.items():
        (destination / Path(path).name).write_bytes(data)
        (destination / Path(path).name).chmod(0o644)
    return _run_container(frozen, destination, policy, image)


def delivered(repo, candidate, frozen, directory, image):
    """Run the complete declared candidate suite independently of the pinned operator oracle."""
    import native_shadow

    if not isinstance(directory, str) or not re.fullmatch(
        r"[a-zA-Z0-9_-]+(?:/[a-zA-Z0-9_-]+)*", directory
    ):
        raise ValueError("invalid candidate pytest directory")
    entries = native_shadow.git(
        repo,
        "--literal-pathspecs",
        "ls-tree",
        "-r",
        "--name-only",
        "-z",
        candidate,
        "--",
        directory,
    )
    paths = [path.decode() for path in entries.split(b"\0") if path]
    files, _ = native_shadow.read_tree(repo, candidate, paths)
    for name, data in files.items():
        path = frozen / name
        if not path.is_file() or path.read_bytes() != data:
            raise ValueError("candidate test file missing from frozen contract sources: " + name)
    return _run_container(frozen, frozen / directory, None, image)


def _run_container(frozen, destination, policy, image, *, witness=False):
    from native_verify import docker

    name = "myharness-pytest-" + uuid.uuid4().hex
    docker(
        "create",
        "--name",
        name,
        "--network",
        "none",
        "--read-only",
        "--user",
        "65534:65534",
        "--cap-drop",
        "ALL",
        "--security-opt",
        "no-new-privileges",
        "--pids-limit",
        "64",
        "--cpus",
        "1",
        "--memory",
        "256m",
        "--log-driver",
        "none",
        "--tmpfs",
        "/tmp:rw,noexec,nosuid,size=32m",
        "--mount",
        f"type=bind,source={frozen},target=/work,readonly",
        "--mount",
        f"type=bind,source={destination},target=/oracle,readonly",
        "--workdir",
        "/oracle",
        "--env",
        "PYTEST_DISABLE_PLUGIN_AUTOLOAD=1",
        "--entrypoint",
        "python",
        image,
        "-I",
        "-B",
        "-c",
        RUN,
        json.dumps(sorted(selected_checks(policy)) if policy is not None else None),
        *(["witness"] if witness else []),
    )
    try:
        result = json.loads(docker("start", "-a", name))
        if docker("inspect", "--format", "{{.State.ExitCode}}", name).strip() != "0":
            raise ValueError("pytest verifier did not exit cleanly")
    finally:
        docker("rm", "-f", name)
    if not isinstance(result, dict):
        raise ValueError("invalid pytest verifier result")
    if policy is not None:
        review_gaps(policy, result)
    failed = result.pop("assertion_failures") if witness else None
    if witness and (
        not isinstance(failed, list)
        or len(failed) > 16
        or any(not isinstance(node, str) or len(node.encode()) > 512 for node in failed)
    ):
        raise ValueError("invalid mutation assertions")
    delivered_checks = result.pop("delivered_checks") if policy is None else None
    version = result.pop("python_version") if policy is None else None
    complete = result.pop("delivered_checks_complete") if policy is None else None
    observed = result.pop("passed_checks", None)
    if (
        not isinstance(result, dict)
        or set(result) != {"exit", "passed", "skipped"}
        or any(type(v) is not int or v < 0 for v in result.values())
    ):
        raise ValueError("invalid pytest verifier result")
    if policy is None:
        ok = result["exit"] == 0 and result["passed"] > 0 and result["skipped"] == 0
        if (
            not isinstance(version, str)
            or not re.fullmatch(r"[0-9]{1,3}(?:\.[0-9]{1,3}){2}", version)
            or type(complete) is not bool
            or not isinstance(delivered_checks, list)
            or any(not isinstance(node, str) or not node for node in delivered_checks)
            or len(delivered_checks) != len(set(delivered_checks))
            or len(delivered_checks) > result["passed"]
            or len(json.dumps(delivered_checks)) > 16386
        ):
            raise ValueError("invalid delivered test observations")
        return dict(
            result,
            **({"assertion_failures": failed} if witness else {}),
            python_version=version,
            delivered_checks=delivered_checks,
            delivered_checks_complete=complete,
            verdict="PASS" if ok else "FAIL",
        )
    ok = result == {"exit": 0, "passed": policy["expected_passes"], "skipped": 0}
    if observed is not None:
        result["passed_checks"] = observed
    return dict(result, expected_passes=policy["expected_passes"], verdict="PASS" if ok else "FAIL")
