"""Measure packaged Knowledge lookups and inactive edit-hook invocation on the frozen fixture."""

import json
import os
import re
import shutil
import statistics
import subprocess
import tempfile
import time
from pathlib import Path

from paired import HERE, SCRIPTS, command, git


def measure():
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        repo = root / "repo"
        shutil.copytree(HERE / "fixture", repo, ignore=shutil.ignore_patterns("__pycache__"))
        git(repo, "init", "-q")
        git(repo, "add", ".")
        git(repo, "commit", "-qm", "seed")
        env = dict(os.environ, HARNESS_HOME=str(root / "state"))
        env.pop("MYHARNESS_NATIVE_TASK", None)
        task = re.search(
            r"task (t-[a-z0-9]+)",
            command([str(SCRIPTS / "harness"), "start", "stock"], repo, env=env),
        )[1]
        metrics = {}

        def step(label, *args):
            start = time.monotonic()
            data = command([str(SCRIPTS / "harness"), "knowledge", *args], repo, env=env)
            metrics[label + "_ms"] = round(1000 * (time.monotonic() - start), 2)
            return json.loads(data)

        lookup = ["native-packet", task, "inventory stock adjust stable id"]
        metrics["before_index"] = step("empty_lookup", *lookup)["status"]
        step("cold_index", "refresh", task, "--commit", "HEAD")
        packet = step("warm_lookup", *lookup)
        metrics.update(
            packet_bytes=len(json.dumps(packet).encode()),
            cited_files=sorted({c["locator"] for i in packet["items"] for c in i["citations"]}),
        )
        with (repo / "DECISIONS.md").open("a") as out:
            out.write("\nInventory withdrawals must preserve every unrelated record.\n")
        git(repo, "commit", "-qam", "new decision")
        metrics["before_incremental"] = step("stale_lookup", *lookup)["status"]
        step("incremental_index", "refresh", task, "--commit", "HEAD")
        metrics["after_incremental"] = step("incremental_lookup", *lookup)["status"]
        metrics["state_files_bytes"] = sum(
            f.stat().st_size for f in (root / "state").rglob("*") if f.is_file()
        )
        manifest = json.loads((SCRIPTS.parent / "hooks/hooks.json").read_bytes())
        hook = manifest["hooks"]["PostToolUse"][0]["hooks"][0]["command"]
        for label, script in [("shell_baseline", ":"), ("inactive_edit_hook", hook)]:
            times = []
            for _ in range(30):
                start = time.monotonic()
                subprocess.run(["/bin/sh", "-c", script], cwd=repo, env=env, check=True)
                times.append(1000 * (time.monotonic() - start))
            metrics[label + "_median_ms"] = round(statistics.median(times), 3)
        return metrics


if __name__ == "__main__":
    print(json.dumps(measure(), indent=2))
