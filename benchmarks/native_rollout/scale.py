"""Measure the frozen maintenance implementations' single-process adjustment cost."""

import argparse
import hashlib
import json
import subprocess
import sys
import tempfile
from pathlib import Path

from paired import SCRIPTS

sys.path.insert(0, str(SCRIPTS))
from native_shadow import read_tree  # noqa: E402

PROBE = """
import json, statistics, sys, time
sys.path.append('/work')
from stock import adjust
result = {}
for size in (100, 10000, 100000):
    records = {str(i): {'name':'same', 'quantity':2} for i in range(size)}
    target = str(size - 1)
    times = []
    for _ in range(7):
        start = time.perf_counter_ns()
        for i in range(10000):
            adjust(records, target, -1)
            adjust(records, target, 1)
        times.append((time.perf_counter_ns() - start) / 20000)
        assert records[target]['quantity'] == records['0']['quantity'] == 2
    result[str(size)] = round(statistics.median(times), 1)
print(json.dumps(result))
"""


def run(root, image):
    results, aliases = {}, {}
    for row in map(json.loads, (root / "summary.jsonl").read_text().splitlines()):
        if row["phase"] != "maintenance":
            continue
        key = f"{row['trial']}-{row['arm']}"
        files, _ = read_tree(root / key / "repo", row["tree"], ["stock.py"])
        digest = hashlib.sha256(files["stock.py"]).hexdigest()
        aliases[key] = digest
        if digest in results:
            continue
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp).resolve()
            path.chmod(0o755)
            (path / "stock.py").write_bytes(files["stock.py"])
            output = subprocess.run(
                [
                    "docker",
                    "run",
                    "--rm",
                    "--network",
                    "none",
                    "--read-only",
                    "--cap-drop",
                    "ALL",
                    "--user",
                    "65534:65534",
                    "--security-opt",
                    "no-new-privileges",
                    "--cpus",
                    "1",
                    "--memory",
                    "256m",
                    "--pids-limit",
                    "64",
                    "--mount",
                    f"type=bind,source={path},target=/work,readonly",
                    image,
                    "python",
                    "-IBc",
                    PROBE,
                ],
                text=True,
                capture_output=True,
                check=True,
                timeout=30,
            )
            results[digest] = json.loads(output.stdout)
    return {
        "unit": "median ns per adjustment, single process, seven samples per size",
        "image": image,
        "implementations": results,
        "arms": aliases,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("--image", required=True)
    args = parser.parse_args()
    print(json.dumps(run(args.root, args.image), indent=2))
