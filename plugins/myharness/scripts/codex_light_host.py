"""Codex native role handoff through an isolated launch session."""

import hashlib
import json
import os
import re
import subprocess
import time
import tomllib
import uuid
from pathlib import Path


class CodexDeliveryError(ValueError):
    """The host cannot authenticate or complete a native role delivery."""


def events(path):
    with path.open(encoding="utf-8") as stream:
        return [json.loads(line) for line in stream if line.strip()]


def native_child(sessions, parent, role, started_at):
    """The V2 tool may expose only an agent path. Recover its UUID from native SessionMeta."""
    candidates = []
    for path in sessions.glob("*/*/*/*.jsonl"):
        if path.stat().st_mtime < started_at or path.resolve() != path or path.stat().st_nlink != 1:
            continue
        with path.open(encoding="utf-8") as stream:
            first = stream.readline(262145)
        if not first.endswith("\n") or len(first) > 262144:
            continue
        try:
            row = json.loads(first)
        except ValueError:
            continue
        meta = row.get("payload", {})
        if (
            row.get("type") == "session_meta"
            and meta.get("parent_thread_id") == parent
            and meta.get("agent_role") == role
        ):
            candidates.append(meta["id"])
    if len(candidates) != 1:
        raise CodexDeliveryError("exactly one native child receipt is required")
    return candidates[0]


def native_transcript(sessions, identifier):
    if not isinstance(identifier, str) or str(uuid.UUID(identifier)) != identifier:
        raise CodexDeliveryError("Codex did not supply a canonical native thread ID")
    matches = list(sessions.glob(f"*/*/*/*-{identifier}.jsonl"))
    if len(matches) != 1:
        raise CodexDeliveryError("the native transcript is unavailable or ambiguous")
    path = matches[0]
    if path.resolve() != path or path.stat().st_nlink != 1:
        raise CodexDeliveryError("aliased native transcript")
    return events(path)


def require_independent_transcripts(sessions, meta):
    roots = meta.get("runtime_workspace_roots", [])
    if not isinstance(roots, list) or any(
        sessions.resolve().is_relative_to(Path(path).resolve()) for path in roots
    ):
        raise CodexDeliveryError("native transcript location overlaps a workspace root")


def verify_launcher(sessions, parent, role, root, profile, *, offset=0, followup_target=None):
    rows = native_transcript(sessions, parent)
    header = rows[0]
    meta = header["payload"]
    if (
        header["type"] != "session_meta"
        or meta.get("id") != parent
        or meta.get("source") not in ("exec", "cli")
        or meta.get("session_id") != parent
        or Path(meta["cwd"]).resolve() != root
    ):
        raise CodexDeliveryError("launcher session or workspace did not match")
    require_independent_transcripts(sessions, meta)
    calls = [
        r["payload"]
        for r in rows[offset:]
        if r["type"] == "response_item"
        and r["payload"]["type"] in ("function_call", "custom_tool_call")
    ]
    launch_tool = "followup_task" if followup_target else "spawn_agent"
    if any(
        c.get("namespace") != "collaboration"
        or c["name"] not in (launch_tool, "wait_agent", "wait")
        for c in calls
    ):
        raise CodexDeliveryError("launcher called a tool outside native role delivery and wait")
    if followup_target:
        followups = [json.loads(c["arguments"]) for c in calls if c["name"] == launch_tool]
        if len(followups) != 1 or followups[0].get("target") != followup_target:
            raise CodexDeliveryError("launcher did not re-enter exactly the authorized warm role")
        return
    spawns = [json.loads(c["arguments"]) for c in calls if c["name"] == "spawn_agent"]
    wanted = {
        "agent_type": role,
        "fork_turns": "none",
        "model": profile["model"],
        "reasoning_effort": profile["model_reasoning_effort"],
    }
    if len(spawns) != 1 or any(spawns[0].get(k) != v for k, v in wanted.items()):
        raise CodexDeliveryError("launcher did not make exactly one policy-matched native spawn")


def native_receipt(sessions, parent, child, role, root, profile, prompt):
    if parent == child:
        raise CodexDeliveryError("the launcher cannot be its own role")
    rows = native_transcript(sessions, child)
    header = rows[0]
    meta = header["payload"]
    source = meta.get("source", {})
    source = source.get("subagent", {}).get("thread_spawn", {}) if isinstance(source, dict) else {}
    if (
        header["type"] != "session_meta"
        or meta.get("id") != child
        or source.get("parent_thread_id") != parent
        or source.get("agent_role") != role
        or meta.get("parent_thread_id") != parent
        or meta.get("agent_role") != role
        or meta.get("session_id") != parent
        or source.get("depth") != 1
        or Path(meta["cwd"]).resolve() != root
    ):
        raise CodexDeliveryError(
            "native role, parent or workspace did not match the issued dispatch"
        )
    require_independent_transcripts(sessions, meta)
    turns = [r["payload"] for r in rows if r["type"] == "turn_context"]
    if not turns or any(
        t.get("model") != profile["model"]
        or t.get("effort") != profile["model_reasoning_effort"]
        or t.get("sandbox_policy", {}).get("type") != profile["sandbox_mode"]
        for t in turns
    ):
        raise CodexDeliveryError(
            "native role model, effort or sandbox did not match the issued policy"
        )
    prompt_paths = (str(prompt), prompt.relative_to(root).as_posix())
    heading = prompt.read_text(encoding="utf-8").splitlines()[0]
    call_ids = {
        r["payload"].get("call_id")
        for r in rows
        if r["type"] == "response_item"
        and r["payload"]["type"] in ("function_call", "custom_tool_call")
        and r["payload"].get("name") in ("exec", "exec_command")
        and any(
            path in str(r["payload"].get("arguments") or r["payload"].get("input") or "")
            for path in prompt_paths
        )
    }
    reads = [
        index
        for index, row in enumerate(rows)
        if row["type"] == "response_item"
        for p in (row["payload"],)
        if p.get("call_id") in call_ids
        and p.get("call_id")
        and p["type"] in ("function_call_output", "custom_tool_call_output")
        and heading in str(p.get("output"))
        and (
            re.search(r'"exit_code":\s*0(?:,|})', str(p.get("output")))
            or "Process exited with code 0" in str(p.get("output"))
        )
    ]
    if not reads:
        raise CodexDeliveryError("no successful read of the issued dispatch path was recorded")
    done = [
        r["payload"]
        for r in rows[reads[-1] + 1 :]
        if r.get("payload", {}).get("type") == "task_complete"
    ]
    if not done:
        raise CodexDeliveryError(
            "native role completion was not recorded after reading the issued prompt"
        )
    turn_id = done[-1].get("turn_id")
    usage = [
        r["payload"]["usage"]
        for r in rows
        if r["type"] == "token_usage_record" and r["payload"].get("turn_id") == turn_id
    ]
    return done[-1].get("last_agent_message"), usage


class CodexHost:
    def __init__(self, executable, root, plugin, parse_report):
        self.executable = executable
        self.root = root.resolve()
        self.plugin = plugin
        self.parse_report = parse_report
        native_home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
        self.sessions = native_home / "sessions"
        if (
            native_home.resolve() != native_home
            or not native_home.is_relative_to(Path.home())
            or self.sessions.resolve() != self.sessions
            or self.sessions.is_relative_to(self.root)
            or self.root.is_relative_to(self.sessions)
        ):
            raise CodexDeliveryError(
                "Codex transcripts must use an independent native home directory"
            )
        self.continuations = {}

    def complete(self, dispatch, *, recover=False):
        identifier = dispatch["id"]
        role = dispatch["agent"]
        expected = (
            {"al-engineer"}
            if dispatch["role"] == "al-engineer"
            else {"al-architect", "al-architect-fallback"}
        )
        if not re.fullmatch(r"D[1-9]\d*", identifier) or role not in expected:
            raise CodexDeliveryError("unsupported protected Codex role dispatch")
        warm = dispatch.get("resume")
        if recover and warm:
            raise CodexDeliveryError(
                "a warm dispatch requires its live authenticated native launcher"
            )
        if warm and (warm not in self.continuations or self.continuations[warm][1] != role):
            raise CodexDeliveryError(
                "warm delivery requires the same authenticated native launcher"
            )
        if dispatch.get("inbox") and dispatch["role"] == "al-architect":
            raise CodexDeliveryError("an inbox-only Architect requires native supervision")
        prompt = Path(dispatch["prompt"])
        result = Path(dispatch["result"])
        journal = prompt.parent / (identifier + "-codex-launch.json")
        stdout = prompt.parent / (identifier + "-codex-launch.jsonl")
        stderr = prompt.parent / (identifier + "-codex-launch.stderr")
        exit_file = prompt.parent / (identifier + "-codex-launch.exit")
        receipt = prompt.parent / (identifier + "-codex-result.json")
        if not recover and any(
            path.exists() for path in (journal, stdout, stderr, exit_file, receipt, result)
        ):
            raise CodexDeliveryError(
                "a prior launch or delivery exists; inspect it before native recovery"
            )

        profile_path = self.plugin / "vendor/al/codex/agents" / (role + ".toml")
        with profile_path.open("rb") as stream:
            profile = tomllib.load(stream)
        if profile["sandbox_mode"] != ("workspace-write" if role == "al-engineer" else "read-only"):
            raise CodexDeliveryError("packaged Codex sandbox policy does not match the role")
        if recover:
            if exit_file.exists() and exit_file.read_text(encoding="utf-8").strip() != "0":
                raise CodexDeliveryError("the original Codex launcher exited unsuccessfully")
            entry = json.loads(journal.read_text(encoding="utf-8"))
            if (
                entry.get("dispatch") != identifier
                or entry.get("agent_type") != role
                or entry.get("prompt_sha256") != hashlib.sha256(prompt.read_bytes()).hexdigest()
            ):
                raise CodexDeliveryError("launch journal does not match the issued dispatch")
            if role == "al-engineer" and not dispatch.get("stored_inbox"):
                raise CodexDeliveryError("recovering a writer requires its protected inbox result")
            return self._deliver(
                dispatch,
                profile,
                events(stdout),
                entry["started_at"],
                elapsed_seconds=None,
                recover=True,
            )

        with (profile_path.parent / "al-engineer.toml").open("rb") as stream:
            launcher_model = tomllib.load(stream)["model"]
        args = [
            self.executable,
            "exec",
            "--json",
            "-C",
            str(self.root),
            "-s",
            profile["sandbox_mode"],
            "-m",
            launcher_model,
            "-c",
            'model_reasoning_effort="low"',
            "-c",
            f"agents.{role}.config_file=" + json.dumps(str(profile_path)),
        ]
        if role != "al-engineer":
            args.extend(["-c", 'approval_policy="never"'])
        previous_parent = target = None
        offset = 0
        if warm:
            previous_parent, _, target = self.continuations[warm]
            offset = len(native_transcript(self.sessions, previous_parent))
            args.extend(["resume", previous_parent])
            launch = (
                f"Use native followup_task once for target {target} with the sole message "
                f'"Your instructions are in {prompt}". Do not spawn a new role. '
            )
        else:
            launch = (
                "Use the native spawn_agent tool once with fork_turns=none, "
                f"agent_type={role}, model={profile['model']}, "
                f"reasoning_effort={profile['model_reasoning_effort']}, "
                f'and the sole child instruction "Your instructions are in {prompt}". '
            )
        args.append("-")
        request = (
            "You are the launch session for a protected AL operation. "
            + launch
            + "Await this named child using the native wait tool, with a bounded wait. "
            "Do not relay its content or use shell, file or other tools. "
            "When the native tool confirms completion, return DONE. "
            "If dispatch is unavailable or rejected, report the refusal and stop."
        )
        epoch = time.time()
        with journal.open("x", encoding="utf-8") as stream:
            json.dump(
                {
                    "dispatch": identifier,
                    "agent_type": role,
                    "started_at": epoch,
                    "prompt_sha256": hashlib.sha256(prompt.read_bytes()).hexdigest(),
                },
                stream,
            )
        started = time.monotonic()
        try:
            with (
                stdout.open("x", encoding="utf-8") as output,
                stderr.open("x", encoding="utf-8") as errors,
            ):
                process = subprocess.run(
                    args,
                    cwd=self.root,
                    input=request,
                    text=True,
                    stdout=output,
                    stderr=errors,
                    timeout=900,
                )
        except subprocess.TimeoutExpired as exc:
            raise CodexDeliveryError(
                f"Codex timed out on {identifier}; preserve the native handoff for recovery"
            ) from exc
        with exit_file.open("x", encoding="utf-8") as output:
            output.write(str(process.returncode) + "\n")
        if process.returncode:
            raise CodexDeliveryError(f"Codex could not complete {identifier}; see {stdout}")
        return self._deliver(
            dispatch,
            profile,
            events(stdout),
            epoch,
            elapsed_seconds=time.monotonic() - started,
            previous_parent=previous_parent,
            offset=offset,
            target=target,
        )

    def _deliver(
        self,
        dispatch,
        profile,
        messages,
        epoch,
        *,
        elapsed_seconds,
        recover=False,
        previous_parent=None,
        offset=0,
        target=None,
    ):
        role = dispatch["agent"]
        warm = dispatch.get("resume")
        prompt = Path(dispatch["prompt"])
        result = Path(dispatch["result"])
        receipt = prompt.parent / (dispatch["id"] + "-codex-result.json")
        parents = [e["thread_id"] for e in messages if e["type"] == "thread.started"]
        completed = [e["usage"] for e in messages if e["type"] == "turn.completed"]
        if (
            len(parents) != 1
            or len(completed) != 1
            or messages[-1]["type"] != "turn.completed"
            or any(e["type"] in ("error", "turn.failed") for e in messages)
        ):
            raise CodexDeliveryError("no unambiguous successful native launcher completion")
        if warm and parents[0] != previous_parent:
            raise CodexDeliveryError("Codex resumed a different launcher")
        verify_launcher(
            self.sessions,
            parents[0],
            role,
            self.root,
            profile,
            offset=offset,
            followup_target=target,
        )
        child = warm or native_child(self.sessions, parents[0], role, epoch)
        authored, usage = native_receipt(
            self.sessions, parents[0], child, role, self.root, profile, prompt
        )
        child_meta = native_transcript(self.sessions, child)[0]["payload"]
        agent_path = child_meta["source"]["subagent"]["thread_spawn"].get("agent_path")
        if isinstance(agent_path, str) and agent_path.startswith("/root/"):
            self.continuations[child] = (parents[0], role, agent_path)
        data = {
            "agent_id": child,
            "parent_id": parents[0],
            "role": role,
            "elapsed_seconds": elapsed_seconds,
            "role_usage": usage,
            "launcher_usage": completed,
        }
        if recover and receipt.exists():
            prior = json.loads(receipt.read_text(encoding="utf-8"))
            if any(prior.get(key) != data[key] for key in data if key != "elapsed_seconds"):
                raise CodexDeliveryError("existing receipt conflicts with native completion")
        if role != "al-engineer":
            report = self.parse_report(authored)
            if recover and result.exists():
                if result.read_bytes() != report.encode():
                    raise CodexDeliveryError("existing result conflicts with native completion")
            else:
                with result.open("x", encoding="utf-8") as output:
                    output.write(report)
        elif recover and result.exists():
            raise CodexDeliveryError("writer recovery only accepts the protected inbox")
        if not receipt.exists() or not recover:
            with receipt.open("x", encoding="utf-8") as output:
                json.dump(data, output, indent=2)
        return child, str(result) if result.is_file() else None
