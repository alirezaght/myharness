"""Run four isolated branch comparisons on the same small HTTP contract."""

import argparse
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

RUNNER = Path(__file__).resolve().parents[2] / "plugins/myharness/scripts/native_shadow.py"
FILES = {
    "producer.py": 'def stock():\n    return {"quantity": 2}\n',
    "summary.py": (
        'from producer import stock\n\ndef total():\n    return {"total": stock()["quantity"]}\n'
    ),
    "health.py": 'def health():\n    return {"status": "ok"}\n',
    "server.py": """from flask import Flask
from producer import stock
from summary import total
from health import health

app = Flask(__name__)
app.add_url_rule("/stock", view_func=stock)
app.add_url_rule("/total", view_func=total)
app.add_url_rule("/health", view_func=health)
app.run(port=8080)
""",
}


def run(image):
    contract = {
        "sources": list(FILES),
        "command": ["python", "-B", "server.py"],
        "port": 8080,
        "scenarios": {
            name: [{"path": "/" + name, "status": 200, "json": expected}]
            for name, expected in [
                ("stock", {"quantity": 2}),
                ("total", {"total": 2}),
                ("health", {"status": "ok"}),
            ]
        },
        "shadow": {
            "always": [],
            "external": ["flask", "importlib"],
            "roots": {"stock": ["producer.py"], "total": ["summary.py"], "health": ["health.py"]},
        },
    }
    with tempfile.TemporaryDirectory() as temp:
        repo = Path(temp) / "repo"
        repo.mkdir()

        def git(*args):
            env = dict(
                os.environ,
                GIT_AUTHOR_DATE="2026-01-01T00:00:00Z",
                GIT_COMMITTER_DATE="2026-01-01T00:00:00Z",
                GIT_CONFIG_NOSYSTEM="1",
                GIT_CONFIG_GLOBAL=os.devnull,
            )
            return subprocess.check_output(
                ["git", "-c", "user.name=fixture", "-c", "user.email=fixture@example.org", *args],
                cwd=repo,
                env=env,
                text=True,
            ).strip()

        git("init", "-q")
        for path, contents in FILES.items():
            (repo / path).write_text(contents)
        git("add", ".")
        git("commit", "-qm", "base")
        base = git("rev-parse", "HEAD")
        variants = [
            ("local", "health.py", FILES["health.py"] + "\n# Health check.\n", ["health"], [], []),
            (
                "contract",
                "producer.py",
                FILES["producer.py"].replace("quantity", "count"),
                ["stock", "total"],
                ["stock", "total"],
                [],
            ),
            (
                "unknown",
                "health.py",
                'import importlib\nmodule = "json"\ncodec = importlib.import_module(module)\n'
                + FILES["health.py"],
                ["health", "stock", "total"],
                [],
                [],
            ),
            (
                "mapping control",
                "summary.py",
                FILES["summary.py"].replace('stock()["quantity"]', 'stock()["quantity"] + 1'),
                ["health"],
                ["total"],
                ["total"],
            ),
        ]
        for label, path, content, selected, failing, misses in variants:
            git("checkout", "-q", "--detach", base)
            (repo / path).write_text(content)
            git("commit", "-qam", label)
            candidate = git("rev-parse", "HEAD")
            if label == "mapping control":
                contract["shadow"]["roots"]["total"] = ["health.py"]
                contract["shadow"]["roots"]["health"] = ["summary.py"]
            trusted = Path(temp) / "contract.json"
            trusted.write_text(json.dumps(contract))
            proc = subprocess.run(
                [
                    sys.executable,
                    str(RUNNER),
                    "--repo",
                    str(repo),
                    "--base",
                    base,
                    "--candidate",
                    candidate,
                    "--contract",
                    str(trusted),
                    "--image",
                    image,
                ],
                capture_output=True,
                text=True,
                timeout=180,
            )
            receipt = json.loads(proc.stdout)
            actual = sorted(c["name"] for c in receipt.get("cases", []) if c["outcome"] == "FAIL")
            if (
                proc.returncode != int(bool(failing))
                or actual != failing
                or receipt["shadow"]["gates"] != selected
                or receipt["comparison"]["missed_failing_gates"] != misses
                or (receipt["shadow"]["mode"] == "full_fallback") != (label == "unknown")
            ):
                raise RuntimeError(f"{label}: {receipt}")
            yield {"fixture": label, **receipt}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--image", required=True)
    parser.add_argument("--trials", type=int, default=1)
    args = parser.parse_args()
    if args.trials < 1:
        parser.error("--trials must be positive")
    for trial in range(1, args.trials + 1):
        for result in run(args.image):
            print(json.dumps({"trial": trial, **result}), flush=True)
