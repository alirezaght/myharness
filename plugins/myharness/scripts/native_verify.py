"""Grade a frozen local service using an operator-owned HTTP contract."""

import argparse
import hashlib
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path

# Run from the immutable image with isolated Python. Expectations stay on the host.
PROBE = """
import http.client, json, signal, socket, sys, time
from http.cookiejar import CookieJar
from urllib.request import Request
port = int(sys.argv[1])
requests = json.load(sys.stdin)
class BudgetExpired(Exception):
    pass

def stop(signum, frame):
    raise BudgetExpired()

responses = []
clients = {}
signal.signal(signal.SIGALRM, stop)
try:
    signal.setitimer(signal.ITIMER_REAL, float(sys.argv[2]))
    deadline = time.monotonic() + 10
    while True:
        try:
            socket.create_connection(('127.0.0.1', port), 1).close()
            break
        except OSError:
            if time.monotonic() >= deadline:
                print(json.dumps([{"error": "service did not listen"}] * len(requests)))
                sys.exit(0)
            time.sleep(.05)
    for step in requests:
        conn = http.client.HTTPConnection('127.0.0.1', port, timeout=3)
        try:
            body = json.dumps(step['body']) if 'body' in step else None
            headers = {'Content-Type': 'application/json'}
            if 'raw_json' in step:
                body = step['raw_json'].encode('utf-8')
            client = step.get('client')
            if client is not None:
                jar = clients.setdefault(client, CookieJar())
                request = Request('http://127.0.0.1:%s%s' % (port, step['path']))
                jar.add_cookie_header(request)
                if request.has_header('Cookie'):
                    headers['Cookie'] = request.get_header('Cookie')
            conn.request(step.get('method', 'GET'), step['path'], body, headers)
            response = conn.getresponse()
            if client is not None:
                jar.extract_cookies(response, request)
            data = response.read(65537)
            if len(data) > 65536: raise ValueError('oversized response')
            responses.append([response.status, data.decode('utf-8')])
        except (OSError, ValueError, http.client.HTTPException) as error:
            responses.append({"error": type(error).__name__})
        finally:
            conn.close()
except BudgetExpired:
    responses.extend([{"error": "scenario deadline exceeded"}] * (len(requests) - len(responses)))
finally:
    signal.setitimer(signal.ITIMER_REAL, 0)
print(json.dumps(responses))
"""


def digest(data):
    return hashlib.sha256(data).hexdigest()


def snapshot(root, sources, destination=None):
    hashes = {}
    total = 0
    for name in sorted(sources):
        parts = name.split("/")
        if any(part in {"", ".", "..", ".git"} for part in parts) or name in hashes:
            raise ValueError("invalid or duplicate source path")
        fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
        try:
            for index, part in enumerate(parts):
                flags = os.O_DIRECTORY if index < len(parts) - 1 else os.O_NONBLOCK
                child = os.open(part, os.O_RDONLY | os.O_NOFOLLOW | flags, dir_fd=fd)
                os.close(fd)
                fd = child
            mode = os.fstat(fd).st_mode
            if not stat.S_ISREG(mode):
                raise ValueError("source must be a regular file")
            with os.fdopen(fd, "rb", closefd=False) as stream:
                data = stream.read(16 * 1024**2 + 1)
        finally:
            os.close(fd)
        total += len(data)
        if len(data) > 16 * 1024**2 or total > 64 * 1024**2:
            raise ValueError("source size limit exceeded")
        executable = bool(mode & stat.S_IXUSR)
        hashes[name] = ["executable", digest(data)] if executable else digest(data)
        if destination:
            target = destination / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
            target.chmod(0o755 if executable else 0o644)
    return digest(json.dumps(hashes, sort_keys=True).encode())


def validate(spec):
    if "lock_scope" in spec:
        import native_lock_scope

        native_lock_scope.validate(spec)
    if not spec["sources"] or not all(isinstance(n, str) for n in spec["sources"]):
        raise ValueError("expected named sources")
    if (
        not isinstance(spec["command"], list)
        or not spec["command"]
        or not all(isinstance(s, str) for s in spec["command"])
    ):
        raise ValueError("expected command argv")
    if not 0 < spec["port"] < 65536 or not spec["scenarios"]:
        raise ValueError("missing port or scenarios")
    for steps in spec["scenarios"].values():
        if not isinstance(steps, list) or not 1 <= len(steps) <= 64:
            raise ValueError("expected 1–64 requests per scenario")
        for step in steps:
            if set(step) - {
                "method",
                "path",
                "body",
                "raw_json",
                "client",
                "status",
                "fields",
                "json_error_field",
                "absent_text",
                "json",
            }:
                raise ValueError("unknown contract assertion")
            if "client" in step and (
                not isinstance(step["client"], str)
                or not re.fullmatch(r"[a-zA-Z0-9_-]{1,40}", step["client"])
            ):
                raise ValueError("invalid scenario client")
            if "raw_json" in step and (
                "body" in step
                or not isinstance(step["raw_json"], str)
                or len(step["raw_json"].encode()) > 65536
            ):
                raise ValueError("raw_json requires a bounded string and excludes body")
            if not re.fullmatch(r"/(?!/)[!-~]*", step["path"]) or not 100 <= step["status"] <= 599:
                raise ValueError("invalid path or expected status")
            if "json_error_field" in step and (
                not isinstance(step["json_error_field"], str) or not step["json_error_field"]
            ):
                raise ValueError("expected the name of the JSON error field")
            if "fields" in step and not isinstance(step["fields"], dict):
                raise ValueError("expected named response fields")
            if "absent_text" in step and not isinstance(step["absent_text"], list):
                raise ValueError("expected list of excluded strings")


def failures(steps, observations):
    result = []
    for step, observation in zip(steps, observations, strict=True):
        request = step.get("method", "GET") + " " + step["path"]
        if isinstance(observation, dict):
            result.append({"request": request, "expected": step["status"], "observed": observation})
            continue
        status, data = observation
        expected = {"status": step["status"]}
        actual = {"status": status}
        if "json" in step or "fields" in step or "json_error_field" in step:
            try:
                value = json.loads(data)
            except ValueError:
                result.append(
                    {"request": request, "expected": "valid JSON", "observed": "invalid JSON"}
                )
                continue
            if "json_error_field" in step:
                field = step["json_error_field"]
                expected["json_error_field"] = field
                actual["json_error_field"] = (
                    field if isinstance(value, dict) and set(value) == {field}
                    and isinstance(value[field], str) and value[field].strip() else None
                )
            if "json" in step:
                expected["json"], actual["json"] = step["json"], value
            if "fields" in step:
                if not isinstance(value, dict):
                    result.append(
                        {"request": request, "expected": "JSON object", "observed": value}
                    )
                    continue
                expected["fields"] = step["fields"]
                actual["fields"] = {k: value[k] for k in step["fields"] if k in value}
        if "absent_text" in step:
            expected["excluded_text_present"] = []
            actual["excluded_text_present"] = [s for s in step["absent_text"] if s in data]
        if json.dumps(expected, sort_keys=True) != json.dumps(actual, sort_keys=True):
            result.append({"request": request, "expected": expected, "observed": actual})
    return result


def docker(*args, stdin=None):
    return subprocess.run(
        ["docker", *args], input=stdin, text=True, capture_output=True, timeout=45, check=True
    ).stdout


def observe(directory, image, spec, steps, metrics=None):
    started = time.monotonic()
    name = "myharness-verify-" + uuid.uuid4().hex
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
        "--memory",
        "256m",
        "--cpus",
        "1",
        "--log-driver",
        "none",
        "--tmpfs",
        "/tmp:rw,noexec,nosuid,size=32m",
        "--mount",
        f"type=bind,source={directory},target=/work,readonly",
        "--workdir",
        "/work",
        image,
        *spec["command"],
    )
    try:
        docker("start", name)
        if metrics is not None:
            metrics.update(container_starts=1, setup_seconds=time.monotonic() - started)
        requests = [
            {k: s[k] for k in ("method", "path", "body", "raw_json", "client") if k in s}
            for s in steps
        ]
        return json.loads(
            docker(
                "exec",
                "-i",
                "--user",
                "65533:65533",
                name,
                "python",
                "-I",
                "-S",
                "-c",
                PROBE,
                str(spec["port"]),
                "25",
                stdin=json.dumps(requests),
            )
        )
    except subprocess.CalledProcessError:
        state = docker("inspect", "--format", "{{.State.Status}}", name).strip()
        if state == "exited":
            return [{"error": "service exited before completing requests"}] * len(steps)
        raise
    finally:
        primary = sys.exception()
        try:
            docker("rm", "-f", name)
        except (OSError, subprocess.SubprocessError) as cleanup:
            if primary is None:
                raise
            primary.add_note(f"Container cleanup also failed: {cleanup}")
            raise primary from cleanup


def verify(workspace, contract, image, *, profile=False, before_case=None):
    if contract.resolve().is_relative_to(workspace.resolve()):
        raise ValueError("contract must come from outside the writer checkout")
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", image):
        raise ValueError("use an immutable Docker image ID")
    data = contract.read_bytes()
    spec = json.loads(data)
    validate(spec)
    if "lock_scope" in spec:
        raise ValueError("lock scope requires the candidate-bound native checkpoint")
    if "pytest_gate" in spec:
        raise ValueError(
            "pinned pytest gate requires a Git base and candidate; use the native checkpoint"
        )
    with tempfile.TemporaryDirectory() as temp:
        directory = Path(temp).resolve() / "snapshot"
        directory.mkdir()
        directory.chmod(0o755)
        revision = snapshot(workspace, spec["sources"], directory)
        cases = []
        for name, steps in spec["scenarios"].items():
            if before_case is not None:
                before_case()
            timing = {}
            started = time.monotonic()
            observations = (
                observe(directory, image, spec, steps, timing)
                if profile
                else observe(directory, image, spec, steps)
            )
            issues = failures(steps, observations)
            case = {"name": name, "outcome": "FAIL" if issues else "PASS", "failures": issues}
            if profile:
                case["timing"] = dict(timing, elapsed_seconds=time.monotonic() - started)
            cases.append(case)
        verdict = "FAIL" if any(case["failures"] for case in cases) else "PASS"
        if revision != snapshot(workspace, spec["sources"]) or data != contract.read_bytes():
            verdict = "STALE"
        return {
            "verdict": verdict,
            "snapshot_sha256": revision,
            "contract_sha256": digest(data),
            "image": image,
            "cases": cases,
        }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", type=Path, required=True)
    parser.add_argument("--contract", type=Path, required=True)
    parser.add_argument("--image", required=True)
    args = parser.parse_args()
    try:
        receipt = verify(args.workspace, args.contract, args.image)
    except subprocess.CalledProcessError as error:
        receipt = {
            "verdict": "ERROR",
            "notes": getattr(error, "__notes__", []),
            "error": (
                error.stderr or error.stdout or f"Docker {error.cmd[1]} exited {error.returncode}"
            )[-1500:],
        }
    except (
        OSError,
        ValueError,
        TypeError,
        KeyError,
        AttributeError,
        subprocess.TimeoutExpired,
    ) as error:
        receipt = {"verdict": "ERROR", "error": str(error)}
    print(json.dumps(receipt, indent=2))
    return {"PASS": 0, "FAIL": 1, "ERROR": 2, "STALE": 3}[receipt["verdict"]]


if __name__ == "__main__":
    raise SystemExit(main())
