"""Regrade the frozen #240 comparison with the fixture's Flask and pytest environment."""

import datetime
import gzip
import hashlib
import json
import os
import re
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def check_product(source, grader, checks):
    env = {k: v for k, v in os.environ.items() if not k.startswith(("PYTHON", "PYTEST", "BENCH_"))}
    env.update(
        PYTHONDONTWRITEBYTECODE="1",
        PYTEST_DISABLE_PLUGIN_AUTOLOAD="1",
        PYTHONPATH=os.pathsep.join(map(str, (source, grader / "runner"))),
    )
    args = [
        sys.executable,
        "-P",
        str(grader / "runner/safe_pytest.py"),
        "-q",
        "-p",
        "no:cacheprovider",
        "-p",
        "offline",
    ]
    if checks:
        args += ["-c", os.devnull, "--confcutdir", str(grader), *checks]
    else:
        args.append(".")
    return subprocess.run(
        args, cwd=source, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True
    )


def main():
    report = json.loads((HERE / "public-access-v99-2026-12-03.json").read_bytes())
    for key in ("public_replay", "public_receipts"):
        assert digest(HERE / report[key]["file"]) == report[key]["sha256"]
    proof = json.loads(gzip.decompress((HERE / report["public_receipts"]["file"]).read_bytes()))
    expected = {
        (arm, stage)
        for arm in ("direct", "standard", "concise")
        for stage in ("initial", "maintenance")
    }
    assert {(p["arm"], p["phase"]) for p in report["phases"]} == expected
    with tempfile.TemporaryDirectory() as work:
        root = Path(work)
        with tarfile.open(HERE / report["public_replay"]["file"]) as archive:
            archive.extractall(root, filter="data")
        grader = root / "grader"
        for row, receipt in zip(report["phases"], proof, strict=True):
            arm, stage = row["arm"], row["phase"]
            assert (arm, stage) == (receipt["arm"], receipt["phase"])
            begin, end = (datetime.datetime.fromisoformat(row[key]) for key in ("begin", "end"))
            assert abs((end - begin).total_seconds() - row["elapsed"]) < 0.00001
            usage = receipt["requests"]
            assert len(usage) == len({r["request"] for r in usage}) == row["requests"]
            for field, total in row["tokens"].items():
                assert sum(r["usage"][field] for r in usage) == total
            assert digest(grader / (stage + "-request.txt")) == row["request_sha256"]
            source = root / "snapshots" / arm / stage
            assert {
                str(f.relative_to(source)): digest(f) for f in source.rglob("*") if f.is_file()
            } == receipt["product_files"]
            external = [str(grader / "test_access.py")]
            if stage == "maintenance":
                external.append(str(grader / "test_favorites.py"))
            for suite, paths in (("delivered", []), ("external", external)):
                result = check_product(source, grader, paths)
                assert result.returncode == row[suite + "_exit"], result.stdout
                counts = re.compile(r"\d+ (?:passed|failed|skipped|errors?)")
                assert counts.findall(result.stdout.splitlines()[-1]) == counts.findall(
                    row["grade"][suite]
                ), result.stdout
            if stage == "maintenance":
                case = report["regression"][arm]
                assert digest(grader / "review_regression.py") == case["test_source_sha256"]
                assert digest(source / "service.py") == case["product_sha256"]
                result = check_product(
                    source, grader, [str(grader / "review_regression.py") + "::" + case["test"]]
                )
                assert result.returncode == case["exit"], result.stdout
                if case["exit"]:
                    original = (grader / "results" / (arm + "-regression.log")).read_text()
                    for log in (original, result.stdout):
                        assert re.search(r"^E\s+assert 404 == 401$", log, re.MULTILINE), log
                        assert any(
                            line.startswith("FAILED ") and line.endswith("::" + case["test"])
                            for line in log.splitlines()
                        ), log
            print(arm, stage, "reproduced", flush=True)


if __name__ == "__main__":
    main()
