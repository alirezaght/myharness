#!/usr/bin/env python3
"""Drive a protected LIGHT run through native Codex or Claude role handoffs."""

import argparse
import json
import re
import shutil
import subprocess
import sys
import uuid
from pathlib import Path

# The installed plugin is an immutable payload.
sys.dont_write_bytecode = True
PLUGIN = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PLUGIN / "scripts"))
sys.path.insert(0, str(PLUGIN / "skills/al/scripts"))
from al_step_host import drive_light  # noqa: E402 (loaded from the installed plugin above)
from host_payload import retained_plugin  # noqa: E402


class HostStop(Exception):
    """The host cannot safely finish this dispatch automatically."""


def emit_pending_host_dispatch(exc, *, session=None, repository=None):
    handback = getattr(exc, "handback", None)
    if not isinstance(handback, dict) or handback.get("kind") != "al-role-host-handback-v1":
        return False
    allowed = {
        "kind",
        "status",
        "run_id",
        "dispatch",
        "role",
        "parent_session",
        "prompt",
        "repository",
        "launch_journal",
        "refusal",
        "child_spawned",
        "result_recorded",
        "next_action",
        "baseline_status",
        "baseline_notice",
    }
    report = {key: value for key, value in handback.items() if key in allowed}
    if session:
        report["session"] = session
    if repository:
        report["repository"] = repository
    print(json.dumps(report, sort_keys=True))
    return True


def parse_report(text):
    text = text.strip()
    fenced = re.fullmatch(r"```(?:json)?\s*\n(.*?)\n```", text, re.DOTALL)
    raw = fenced[1] if fenced else text
    if not isinstance(json.loads(raw), dict):
        raise HostStop("the Architect did not return a JSON report object")
    return raw


class ClaudeHost:
    def __init__(self, executable, root, plugin=PLUGIN):
        self.plugin = plugin
        self.executable = executable
        self.root = root
        self.completed = {}

    def complete(self, dispatch):
        if not re.fullmatch(r"D[1-9]\d*", dispatch["id"]):
            raise HostStop("invalid protected dispatch identifier")
        prompt = Path(dispatch["prompt"])
        result = Path(dispatch["result"])
        journal = prompt.parent / (dispatch["id"] + "-claude-launch.json")
        receipt = prompt.parent / (dispatch["id"] + "-claude-result.json")
        architect = dispatch["role"] == "al-architect"
        if architect and dispatch.get("inbox"):
            raise HostStop("conversation-bound Architect inbox delivery requires native handoff")
        warm = dispatch.get("resume")
        if warm and self.completed.get(warm) != dispatch["role"]:
            raise HostStop("the warm session has no authenticated receipt in this invocation")
        if journal.exists() or receipt.exists():
            raise HostStop(
                f"{dispatch['id']} was interrupted or is active. Inspect {journal} before resuming."
            )
        if result.exists():
            raise HostStop("a dispatch result already exists outside this host invocation")
        identity = warm or str(uuid.uuid4())
        with journal.open("x", encoding="utf-8") as stream:
            json.dump(
                {"session_id": identity, "role": dispatch["role"], "dispatch": dispatch["id"]},
                stream,
            )
        role = dispatch["agent"].split(":")[-1]
        if role not in (
            {"al-architect", "al-architect-fallback"} if architect else {"al-engineer"}
        ):
            raise HostStop("the issued host role is unsupported")
        args = [
            self.executable,
            "-p",
            "--output-format",
            "json",
            "--plugin-dir",
            str(self.plugin),
            "--agent",
            "myharness:" + role,
            "--strict-mcp-config",
            "--mcp-config",
            '{"mcpServers":{}}',
        ]
        args.extend(["--resume", identity] if warm else ["--session-id", identity])
        args.extend(
            ["--tools", "Read,Glob,Grep" if architect else "Read,Glob,Grep,Edit,Write,Bash"]
        )
        instruction = "Your instructions are in " + str(prompt)
        writer_final = (
            dispatch.get("route") == "full"
            and dispatch.get("classification") == "STANDARD"
            and dispatch["role"] == role == "al-engineer"
            and dispatch.get("stage") in {"writer", "observations"}
        )
        if architect:
            instruction += "\nReturn the complete report as your final JSON block."
        elif writer_final:
            instruction += (
                "\nFor result delivery, return the complete al-writer-result-v1 from the "
                "issued instructions as your final JSON block. The host submits it for you."
            )
        run = subprocess.run(
            [*args, "--", instruction], cwd=self.root, capture_output=True, text=True
        )
        data = json.loads(run.stdout)
        if not isinstance(data, dict):
            raise HostStop("Claude returned an unsupported native result")
        data["_al_role"] = dispatch["role"]
        data["_al_exit"] = run.returncode
        temporary = receipt.with_suffix(".tmp")
        with temporary.open("x", encoding="utf-8") as stream:
            json.dump(data, stream)
        temporary.replace(receipt)
        if (
            data.get("session_id") != identity
            or run.returncode != 0
            or data.get("is_error")
            or data.get("permission_denials")
        ):
            raise HostStop(f"Claude did not complete {dispatch['id']}. Inspect {receipt}.")
        if writer_final and (
            data.get("type", "result") != "result" or data.get("subtype", "success") != "success"
        ):
            raise HostStop(
                f"Claude did not confirm completion of {dispatch['id']}. Inspect {receipt}."
            )
        if architect:
            authored = parse_report(data["result"])
            with result.open("x", encoding="utf-8") as stream:
                stream.write(authored)
        elif writer_final and isinstance(data.get("result"), str):
            try:
                authored = parse_report(data["result"])
            except (ValueError, HostStop):
                pass  # Existing inbox/file deliveries may end with a prose acknowledgement.
            else:
                if json.loads(authored).get("kind") == "al-writer-result-v1":
                    if (
                        data.get("type") != "result"
                        or data.get("subtype") != "success"
                        or data.get("is_error") is not False
                        or data.get("permission_denials") != []
                    ):
                        raise HostStop(
                            f"Claude did not confirm completion of {dispatch['id']}. "
                            f"Inspect {receipt}."
                        )
                    if result.is_file():
                        if result.read_bytes().strip() != authored.encode("utf-8").strip():
                            raise HostStop(f"Claude's final writer result conflicts with {result}.")
                    else:
                        with result.open("x", encoding="utf-8") as stream:
                            stream.write(authored)
        self.completed[identity] = dispatch["role"]
        return identity, str(result) if result.is_file() else None


def host_plugin():
    plugin = retained_plugin(PLUGIN)
    scripts = str(plugin / "scripts")
    if scripts not in sys.path:
        sys.path.insert(0, scripts)
    return plugin


def native_host(platform, root, session_id=None):
    executable = shutil.which(platform)
    if not executable:
        raise HostStop(f"{platform} CLI is required")
    plugin = host_plugin()
    print(f"AL retained plugin host {plugin.parent.parent.name} {plugin.name}", file=sys.stderr)
    if platform == "codex":
        from codex_light_host import CodexHost

        return CodexHost(executable, root, plugin, parse_report, session_id=session_id)
    return ClaudeHost(executable, root, plugin)


def step_launcher(platform, root, session):
    return [
        sys.executable,
        str(host_plugin() / "scripts/alctl"),
        "run",
        "--repository",
        str(root),
        "--platform",
        platform,
        "--session",
        session,
        "--existing-run",
        "--",
        "step",
        "--host-dispatch",
    ]


def main():
    if sys.argv[1:2] == ["work"]:
        host_plugin()
        import light_work
        return light_work.main(sys.argv[2:])
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--session", required=True, help="existing protected run")
    parser.add_argument("--platform", choices=("claude", "codex"), default="claude")
    parser.add_argument("--repository", type=Path, default=Path.cwd())
    parser.add_argument(
        "--recover-dispatch", metavar="ID", help="recover a completed Codex handoff"
    )
    args = parser.parse_args()
    if args.recover_dispatch and (
        args.platform != "codex" or not re.fullmatch(r"D[1-9]\d*", args.recover_dispatch)
    ):
        parser.error("--recover-dispatch requires Codex and an issued dispatch ID")
    root = args.repository.resolve()
    try:
        host = native_host(args.platform, root, args.session)
    except HostStop as exc:
        parser.error(str(exc))
    launcher = step_launcher(args.platform, root, args.session)
    step_output = []

    def step(argv):
        proc = subprocess.run([*launcher, *argv], cwd=root, capture_output=True, text=True)
        step_output.append((proc.stdout, proc.stderr))
        stops = [
            line.removeprefix("AL-STEP ")
            for line in proc.stdout.splitlines()
            if line.startswith("AL-STEP ")
        ]
        if proc.returncode or len(stops) != 1:
            raise HostStop("the protected launcher did not issue a single step stop")
        return json.loads(stops[0])

    try:
        initial = step([])
        recover = args.recover_dispatch
        if recover and (
            initial["stop"] != "DISPATCH"
            or len(initial["dispatches"]) != 1
            or initial["dispatches"][0]["id"] != recover
        ):
            raise HostStop("the requested recovery dispatch is not pending")

        def complete(dispatch):
            if dispatch["id"] == recover:
                return host.complete(dispatch, recover=True)
            return host.complete(dispatch)

        stop = drive_light(step, complete, initial, recover=recover)
        if recover and stop == initial:
            raise HostStop("the requested dispatch still requires supervision")
    except (HostStop, ValueError, OSError, KeyError, TypeError, IndexError) as exc:
        if emit_pending_host_dispatch(exc, session=args.session, repository=str(root)):
            return 1
        for stdout, stderr in step_output:
            sys.stdout.write(stdout)
            sys.stderr.write(stderr)
        print(f"AL LIGHT stopped: {exc}", file=sys.stderr)
        return 1
    for stdout, stderr in step_output:
        sys.stdout.write(stdout)
        sys.stderr.write(stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
