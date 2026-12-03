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
    def pytest_runtest_logreport(self, report):
        xfailed = hasattr(report, 'wasxfail')
        self.passed += int(report.when == 'call' and report.passed and not xfailed)
        self.skipped += int(report.skipped or hasattr(report, 'wasxfail'))
counts = Count()
sys.path.insert(0, '/work')
output = os.dup(1)
with open('/tmp/test.log','w') as log:
    os.dup2(log.fileno(),1)
    os.dup2(log.fileno(),2)
    result = int(pytest.main(['-q','--disable-warnings','-p','no:cacheprovider','-c','/dev/null',
                              '--confcutdir','/oracle','/oracle'], plugins=[counts]))
    sys.stdout.flush()
with os.fdopen(output, 'w') as stream:
    print(json.dumps({'exit':result,'passed':counts.passed,'skipped':counts.skipped}),file=stream)
"""


def validate(policy):
    if not isinstance(policy, dict) or set(policy) != {"files", "expected_passes"}:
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


def run(repo, base, candidate, frozen, destination, policy, image):
    import native_shadow
    from native_verify import docker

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
    )
    try:
        result = json.loads(docker("start", "-a", name))
        if docker("inspect", "--format", "{{.State.ExitCode}}", name).strip() != "0":
            raise ValueError("pytest verifier did not exit cleanly")
    finally:
        docker("rm", "-f", name)
    if (
        not isinstance(result, dict)
        or set(result) != {"exit", "passed", "skipped"}
        or any(type(v) is not int or v < 0 for v in result.values())
    ):
        raise ValueError("invalid pytest verifier result")
    ok = result == {"exit": 0, "passed": policy["expected_passes"], "skipped": 0}
    return dict(result, expected_passes=policy["expected_passes"], verdict="PASS" if ok else "FAIL")
