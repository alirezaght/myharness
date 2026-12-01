"""Cross a faulty snapshot with its repair and check both the verifier and delivered tests."""

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
VERIFIER = HERE.parents[1] / "plugins/myharness/scripts/native_verify.py"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--faulty", type=Path, required=True)
    parser.add_argument("--repaired", type=Path, required=True)
    parser.add_argument("--image", required=True)
    args = parser.parse_args()
    passed = True
    for wrong_item, guest in [(False, False), (True, False), (False, True), (True, True)]:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            root.chmod(0o755)
            (root / "inventory").mkdir()
            for name, faulty in [
                ("inventory/__init__.py", wrong_item),
                ("service.py", guest),
                ("test_service.py", False),
            ]:
                shutil.copyfile((args.faulty if faulty else args.repaired) / name, root / name)
            check = subprocess.run(
                [
                    sys.executable,
                    str(VERIFIER),
                    "--workspace",
                    str(root),
                    "--contract",
                    str(HERE / "contract.json"),
                    "--image",
                    args.image,
                ],
                capture_output=True,
                text=True,
            )
            receipt = json.loads(check.stdout)
            tests = subprocess.run(
                [
                    "docker",
                    "run",
                    "--rm",
                    "--network",
                    "none",
                    "--read-only",
                    "--cap-drop",
                    "ALL",
                    "--security-opt",
                    "no-new-privileges",
                    "--user",
                    "65534:65534",
                    "--tmpfs",
                    "/tmp:rw,noexec,nosuid,size=32m",
                    "--memory",
                    "256m",
                    "--pids-limit",
                    "64",
                    "--cpus",
                    "1",
                    "--mount",
                    f"type=bind,source={root},target=/work,readonly",
                    "-w",
                    "/work",
                    args.image,
                    "python",
                    "-Bm",
                    "pytest",
                    "-q",
                    "-p",
                    "no:cacheprovider",
                ],
                capture_output=True,
                text=True,
                timeout=60,
            )
            failed_cases = {
                case["name"] for case in receipt.get("cases", []) if case["outcome"] == "FAIL"
            }
            expected = {
                name
                for name, active in [
                    ("selected item only", wrong_item),
                    ("guest visibility", guest),
                ]
                if active
            }
            ok = (
                failed_cases == expected
                and check.returncode == int(bool(expected))
                and tests.returncode == int(bool(expected))
                and ("FAILED test_service.py::" if expected else "passed") in tests.stdout
            )
            print(
                json.dumps(
                    {
                        "faults": sorted(expected),
                        "matched": ok,
                        "receipt": receipt,
                        "delivered_tests": tests.stdout,
                        "test_stderr": tests.stderr,
                        "test_exit": tests.returncode,
                    }
                )
            )
            passed &= ok
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
